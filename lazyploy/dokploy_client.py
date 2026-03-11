"""
dokploy_client — thin async wrapper around the Dokploy REST API.

All methods raise DokployError on non-2xx responses.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx


class DokployError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"Dokploy API error {status_code}: {message}")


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

    def create_application(self, name: str, environment_id: str) -> Application:
        data = self._post(
            "/api/application.create",
            {"name": name, "environmentId": environment_id},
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
    ) -> None:
        """Set the application source to a Docker image (GHCR)."""
        self._post(
            "/api/application.saveDockerProvider",
            {
                "applicationId": application_id,
                "dockerImage": docker_image,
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
        environment_id: str,
        database_name: str,
        database_user: str,
        database_password: str,
        docker_image: str = "postgres:16",
    ) -> PostgresDatabase:
        """Create a managed PostgreSQL service under the given environment."""
        data = self._post(
            "/api/postgres.create",
            {
                "name": name,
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
