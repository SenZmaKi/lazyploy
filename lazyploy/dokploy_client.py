"""
dokploy_client — thin async wrapper around the Dokploy REST API.

All methods raise DokployError on non-2xx responses.
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass

import httpx

# Dokploy enforces this regex on Postgres passwords at the API level.
# Forbidden chars: $ ! ' " \ / and spaces.
_PG_PASSWORD_PATTERN = re.compile(r"^[a-zA-Z0-9@#%^&*()\-_+=\[\]{}|;:,.<>?~`]*$")
_PG_SAFE_CHARS = string.ascii_letters + string.digits + "@#%^&*()_+-=[]{}|;:,.<>?~`"


def sanitize_pg_password(password: str) -> str:
    """
    Remove characters forbidden by Dokploy's postgres password regex so we
    don't fail the API validation.  Forbidden chars: $  !  '  "  \\  /  space.
    """
    return "".join(c for c in password if c in _PG_SAFE_CHARS)


def is_valid_pg_password(password: str) -> bool:
    return bool(_PG_PASSWORD_PATTERN.match(password))


class DokployError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"Dokploy API error {status_code}: {message}")


@dataclass
class Domain:
    domain_id: str
    host: str
    port: int
    https: bool
    # "letsencrypt" | "none" | "custom"
    certificate_type: str
    application_id: str


@dataclass
class Project:
    project_id: str
    name: str
    # The default environment (production) created alongside the project
    environment_id: str


@dataclass
class Application:
    application_id: str
    name: str
    app_name: str  # Docker service name (slug)
    refresh_token: str


@dataclass
class PostgresDatabase:
    postgres_id: str
    name: str
    # Docker Swarm service name — also the internal DNS hostname on dokploy-network
    app_name: str
    database_name: str
    database_user: str
    database_password: str
    internal_port: int = 5432


class DokployClient:
    """Synchronous Dokploy API client (uses httpx)."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self._base = base_url.rstrip("/")
        self._headers = {
            "x-api-key": api_key,
            "Content-Type": "application/json",
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get(self, path: str, params: dict | None = None) -> dict | bool:
        url = f"{self._base}{path}"
        with httpx.Client(timeout=30) as client:
            r = client.get(url, headers=self._headers, params=params)
        return self._handle(r)

    def _post(self, path: str, body: dict) -> dict | bool:
        url = f"{self._base}{path}"
        with httpx.Client(timeout=30) as client:
            r = client.post(url, headers=self._headers, json=body)
        return self._handle(r)

    @staticmethod
    def _handle(r: httpx.Response) -> dict | bool:
        if r.status_code == 204 or r.text.strip() in ("true", ""):
            return True
        if not r.is_success:
            # Try to extract a message from tRPC error envelope
            try:
                data = r.json()
                msg = (
                    data.get("message")
                    or data.get("error", {}).get("message")
                    or r.text[:200]
                )
            except Exception:
                msg = r.text[:200]
            raise DokployError(r.status_code, msg)
        try:
            return r.json()
        except Exception:
            return True

    # ------------------------------------------------------------------
    # Project API
    # ------------------------------------------------------------------

    def list_projects(self) -> list[Project]:
        raw = self._get("/api/project.all")
        data: list[dict] = raw if isinstance(raw, list) else []
        projects: list[Project] = []
        for p in data:
            # Find the default (production) environment
            env_id = ""
            for env in p.get("environments", []):
                if env.get("isDefault"):
                    env_id = env["environmentId"]
                    break
            # Fall back to first environment if none is default
            if not env_id and p.get("environments"):
                env_id = p["environments"][0]["environmentId"]
            projects.append(
                Project(
                    project_id=p["projectId"],
                    name=p["name"],
                    environment_id=env_id,
                )
            )
        return projects

    def create_project(self, name: str, description: str = "") -> Project:
        data = self._post(
            "/api/project.create",
            {"name": name, "description": description or None},
        )
        assert isinstance(data, dict)
        return Project(
            project_id=data["project"]["projectId"],
            name=data["project"]["name"],
            environment_id=data["environment"]["environmentId"],
        )

    def get_project(self, project_id: str) -> Project:
        data = self._get("/api/project.one", {"projectId": project_id})
        assert isinstance(data, dict)
        env_id = ""
        for env in data.get("environments", []):
            if env.get("isDefault"):
                env_id = env["environmentId"]
                break
        if not env_id and data.get("environments"):
            env_id = data["environments"][0]["environmentId"]
        return Project(
            project_id=data["projectId"],
            name=data["name"],
            environment_id=env_id,
        )

    # ------------------------------------------------------------------
    # Application API
    # ------------------------------------------------------------------

    def create_application(
        self, name: str, app_name: str, environment_id: str
    ) -> Application:
        # Pass appName so the Docker service name uses the user's chosen prefix
        # (Dokploy will still append a 6-char random suffix, e.g. my-api-a3kx9z).
        data = self._post(
            "/api/application.create",
            {"name": name, "appName": app_name, "environmentId": environment_id},
        )
        assert isinstance(data, dict)
        return Application(
            application_id=data["applicationId"],
            name=data["name"],
            app_name=data["appName"],
            refresh_token=data["refreshToken"],
        )

    def set_docker_source(
        self,
        application_id: str,
        docker_image: str,
        username: str = "",
        password: str = "",
        registry_url: str = "",
    ) -> None:
        """Set the application source to a Docker image (e.g. GHCR public image).
        username/password/registryUrl are required by the API schema even for
        public images — pass empty strings for public registries."""
        self._post(
            "/api/application.saveDockerProvider",
            {
                "applicationId": application_id,
                "dockerImage": docker_image,
                "username": username,
                "password": password,
                "registryUrl": registry_url,
            },
        )

    def set_environment_variables(
        self,
        application_id: str,
        env_content: str,
    ) -> None:
        """
        Set environment variables on an application.
        env_content should be newline-separated KEY=VALUE pairs.
        """
        self._post(
            "/api/application.saveEnvironment",
            {
                "applicationId": application_id,
                "env": env_content,
                "buildArgs": None,
                "buildSecrets": None,
                "createEnvFile": True,
            },
        )

    def get_application(self, application_id: str) -> dict:
        data = self._get(
            "/api/application.one",
            {"applicationId": application_id},
        )
        assert isinstance(data, dict)
        return data

    def find_application_in_project(
        self,
        project_id: str,
        app_name: str,
    ) -> Application | None:
        """Return an existing application by name within a project, or None."""
        data = self._get("/api/project.one", {"projectId": project_id})
        assert isinstance(data, dict)
        for env in data.get("environments", []):
            for app in env.get("applications", []):
                if app["name"] == app_name:
                    full = self.get_application(app["applicationId"])
                    return Application(
                        application_id=full["applicationId"],
                        name=full["name"],
                        app_name=full["appName"],
                        refresh_token=full["refreshToken"],
                    )
        return None

    # ------------------------------------------------------------------
    # PostgreSQL API
    # ------------------------------------------------------------------

    def create_postgres(
        self,
        name: str,
        app_name: str,
        environment_id: str,
        database_name: str,
        database_user: str,
        database_password: str,
        docker_image: str = "postgres:18",
    ) -> PostgresDatabase:
        """Create a managed PostgreSQL service under the given environment."""
        # Pass appName so the Docker service name uses the user's chosen prefix
        # (Dokploy will still append a 6-char random suffix, e.g. my-db-a3kx9z).
        data = self._post(
            "/api/postgres.create",
            {
                "name": name,
                "appName": app_name,
                "environmentId": environment_id,
                "databaseName": database_name,
                "databaseUser": database_user,
                "databasePassword": database_password,
                "dockerImage": docker_image,
            },
        )
        assert isinstance(data, dict)
        return PostgresDatabase(
            postgres_id=data["postgresId"],
            name=data["name"],
            app_name=data["appName"],
            database_name=data["databaseName"],
            database_user=data["databaseUser"],
            database_password=data["databasePassword"],
        )

    def update_postgres(
        self,
        postgres_id: str,
        database_name: str | None = None,
        database_user: str | None = None,
        database_password: str | None = None,
    ) -> None:
        """Partially update an existing PostgreSQL service's credentials."""
        body: dict = {"postgresId": postgres_id}
        if database_name is not None:
            body["databaseName"] = database_name
        if database_user is not None:
            body["databaseUser"] = database_user
        if database_password is not None:
            body["databasePassword"] = database_password
        self._post("/api/postgres.update", body)

    def deploy_postgres(self, postgres_id: str) -> None:
        """Start/deploy the PostgreSQL service."""
        self._post("/api/postgres.deploy", {"postgresId": postgres_id})

    def get_postgres(self, postgres_id: str) -> PostgresDatabase:
        data = self._get("/api/postgres.one", {"postgresId": postgres_id})
        assert isinstance(data, dict)
        return PostgresDatabase(
            postgres_id=data["postgresId"],
            name=data["name"],
            app_name=data["appName"],
            database_name=data["databaseName"],
            database_user=data["databaseUser"],
            database_password=data["databasePassword"],
        )

    def find_postgres_in_project(
        self,
        project_id: str,
        db_name: str,
    ) -> PostgresDatabase | None:
        """Return an existing Postgres service by name within a project, or None."""
        data = self._get("/api/project.one", {"projectId": project_id})
        assert isinstance(data, dict)
        for env in data.get("environments", []):
            for pg in env.get("postgres", []):
                if pg["name"] == db_name:
                    return self.get_postgres(pg["postgresId"])
        return None

    # ------------------------------------------------------------------
    # Domain API
    # ------------------------------------------------------------------

    def _parse_domain(self, data: dict) -> Domain:
        return Domain(
            domain_id=data["domainId"],
            host=data["host"],
            port=int(data.get("port") or 3000),
            https=bool(data.get("https", False)),
            certificate_type=data.get("certificateType", "none"),
            application_id=data.get("applicationId", ""),
        )

    def list_domains(self, application_id: str) -> list[Domain]:
        """Return all domains attached to an application."""
        data = self._get(
            "/api/domain.byApplicationId",
            {"applicationId": application_id},
        )
        items: list[dict] = data if isinstance(data, list) else []
        return [self._parse_domain(d) for d in items]

    def create_domain(
        self,
        application_id: str,
        host: str,
        port: int,
        https: bool,
        certificate_type: str = "none",
    ) -> Domain:
        """Create a domain entry for an application."""
        data = self._post(
            "/api/domain.create",
            {
                "applicationId": application_id,
                "host": host,
                "port": port,
                "https": https,
                "certificateType": certificate_type,
            },
        )
        assert isinstance(data, dict)
        return self._parse_domain(data)

    def update_domain(
        self,
        domain_id: str,
        host: str,
        port: int,
        https: bool,
        certificate_type: str = "none",
    ) -> None:
        """Update an existing domain entry."""
        self._post(
            "/api/domain.update",
            {
                "domainId": domain_id,
                "host": host,
                "port": port,
                "https": https,
                "certificateType": certificate_type,
            },
        )
