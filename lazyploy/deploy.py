"""
deploy — core orchestration logic for the deploy command.

Ties together: config, env_parser, dokploy_client, github_client, and ui.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from lazyploy import ui
from lazyploy.config import LazyployConfig, OrgConfig, load_config, save_config
from lazyploy.dokploy_client import DokployClient, DokployError, PostgresDatabase
from lazyploy.env_parser import ParsedEnv, PostgresConfig, find_env_file, parse_env_file
from lazyploy import github_client as gh


# ---------------------------------------------------------------------------
# Git helpers (no external deps)
# ---------------------------------------------------------------------------


def _git_remote_url(cwd: Path) -> str | None:
    """Return the origin remote URL of the git repo at cwd, or None."""
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except FileNotFoundError:
        pass
    return None


def _parse_github_repo(remote_url: str) -> str | None:
    """
    Extract 'owner/repo' from a GitHub remote URL.
    Handles both SSH (git@github.com:owner/repo.git) and HTTPS forms.
    """
    # SSH: git@github.com:owner/repo.git
    m = re.match(r"git@github\.com:([^/]+/[^/]+?)(?:\.git)?$", remote_url)
    if m:
        return m.group(1)
    # HTTPS: https://github.com/owner/repo.git
    m = re.match(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?$", remote_url)
    if m:
        return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Domain helpers
# ---------------------------------------------------------------------------


def _default_domain(app_name: str, dokploy_url: str) -> str:
    """
    Derive a default domain from the app name and Dokploy URL.
    e.g. app_name="gukas", dokploy_url="https://dokploy.gukas.com"
         → "gukas.gukas.com"
    Falls back to "<app-slug>.example.com" if the URL can't be parsed.
    """
    slug = app_name.strip().lower().replace(" ", "-")
    try:
        hostname = urlparse(dokploy_url).hostname or ""
        # Take the last two labels: dokploy.gukas.com → gukas.com
        parts = hostname.split(".")
        if len(parts) >= 2:
            base = ".".join(parts[-2:])
            return f"{slug}.{base}"
    except Exception:
        pass
    return f"{slug}.example.com"


# ---------------------------------------------------------------------------
# Config setup flow
# ---------------------------------------------------------------------------


def ensure_config() -> tuple[LazyployConfig, OrgConfig]:
    """
    Load or interactively create the lazyploy config.
    Returns (config, active_org_config).
    """
    config = load_config()

    if config is None:
        org_name, api_key, dokploy_url, github_org = ui.prompt_initial_config()
        from lazyploy.config import create_initial_config

        config = create_initial_config(org_name, api_key, dokploy_url, github_org)
        ui.success(f"Config saved to ~/.config/lazyploy/lazyploy.json")
    elif len(config.organizations) > 1:
        # Let user pick the active org if more than one exists
        selected = ui.prompt_select_org(list(config.organizations.keys()))
        config.default_org = selected

    return config, config.active_org


# ---------------------------------------------------------------------------
# Database setup helper
# ---------------------------------------------------------------------------


def _setup_postgres(
    client: DokployClient,
    project_id: str,
    environment_id: str,
    app_name: str,
    parsed_postgres: PostgresConfig | None,
) -> PostgresDatabase:
    """
    Interactively configure and create (or update) a PostgreSQL service.
    Idempotent: if a service with the given display name already exists,
    its credentials are updated and it is re-deployed.
    Returns the PostgresDatabase with its internal hostname (app_name).
    """
    # Suggest a service name derived from the app: "<app-name>-database"
    suggested_service_name = f"{app_name}-database"

    pg_service_name, pg_swarm_slug, db_name, db_user, db_password = (
        ui.prompt_postgres_config(
            db_name=parsed_postgres.db_name if parsed_postgres else None,
            db_user=parsed_postgres.db_user if parsed_postgres else None,
            db_password=parsed_postgres.db_password if parsed_postgres else None,
            db_service_name=suggested_service_name,
        )
    )

    # Check if a service with this display name already exists
    existing = client.find_postgres_in_project(project_id, pg_service_name)
    if existing:
        ui.warning(
            f"PostgreSQL service [cyan]{pg_service_name}[/cyan] already exists — "
            f"updating credentials and re-deploying."
        )
        client.update_postgres(
            postgres_id=existing.postgres_id,
            database_name=db_name,
            database_user=db_user,
            database_password=db_password,
        )
        ui.step("Re-deploying PostgreSQL service…")
        client.deploy_postgres(existing.postgres_id)
        ui.success("PostgreSQL re-deployment triggered.")
        return existing

    ui.step(f"Creating PostgreSQL service [cyan]{pg_service_name}[/cyan]…")
    db = client.create_postgres(
        name=pg_service_name,
        app_name=pg_swarm_slug,
        environment_id=environment_id,
        database_name=db_name,
        database_user=db_user,
        database_password=db_password,
    )
    ui.success(
        f"PostgreSQL service created (id: {db.postgres_id}, "
        f"internal host: [cyan]{db.app_name}[/cyan])"
    )

    ui.step("Deploying PostgreSQL service…")
    client.deploy_postgres(db.postgres_id)
    ui.success("PostgreSQL deployment triggered.")

    return db


# ---------------------------------------------------------------------------
# Main deploy flow
# ---------------------------------------------------------------------------


def run_deploy() -> None:
    ui.print_banner()

    cwd = Path.cwd()

    # 1. Load/create config
    config, org = ensure_config()
    client = DokployClient(base_url=org.dokploy_url, api_key=org.api_key)

    # 2. Parse env file
    env_file = find_env_file(cwd)
    parsed_env: ParsedEnv | None = None

    if env_file:
        ui.step(f"Found env file: [dim]{env_file.name}[/dim]")
        parsed_env = parse_env_file(env_file)
        if parsed_env.is_create_fastapi_app:
            ui.success("Detected create-fastapi-app project — pre-filling values.")

    # 3. Determine app name
    app_name_default = parsed_env.app_name if parsed_env else None
    app_name, app_name_slug = ui.prompt_app_name(default=app_name_default)

    # 4. Fetch existing projects and ask which one to use
    ui.step("Fetching Dokploy projects…")
    try:
        projects = client.list_projects()
    except DokployError as e:
        ui.error(str(e))
        raise SystemExit(1)

    project_names = [p.name for p in projects]
    project_name, is_existing = ui.prompt_project_name(
        existing_projects=project_names,
        default=app_name,
    )

    # 5. Resolve project → environment_id
    if is_existing:
        project = next(p for p in projects if p.name == project_name)
        ui.step(f"Using existing project [cyan]{project_name}[/cyan]")
    else:
        ui.step(f"Creating new project [cyan]{project_name}[/cyan]…")
        try:
            project = client.create_project(name=project_name)
        except DokployError as e:
            ui.error(str(e))
            raise SystemExit(1)
        ui.success(f"Project created (id: {project.project_id})")

    # 6. Ask about database setup
    has_postgres_cfg = bool(parsed_env and parsed_env.postgres)
    setup_db = ui.prompt_setup_database(has_postgres_config=has_postgres_cfg)

    postgres_db: PostgresDatabase | None = None
    if setup_db:
        try:
            postgres_db = _setup_postgres(
                client=client,
                project_id=project.project_id,
                environment_id=project.environment_id,
                app_name=app_name,
                parsed_postgres=parsed_env.postgres if parsed_env else None,
            )
        except DokployError as e:
            ui.error(f"Failed to set up database: {e}")
            raise SystemExit(1)

    # 7. Docker image name: ghcr.io/<github_org>/<app_name>:latest
    image_slug = app_name.lower().replace(" ", "-")
    docker_image = f"ghcr.io/{org.github_org.lower()}/{image_slug}:latest"

    # 8. Domain configuration
    default_domain = _default_domain(app_name, org.dokploy_url)
    default_port = parsed_env.api_port if (parsed_env and parsed_env.api_port) else 8000
    domain_host, domain_port, domain_https, certificate_type = ui.prompt_domain_config(
        default_host=default_domain,
        default_port=default_port,
        default_https=True,
    )

    # 9. Determine GitHub repo
    remote_url = _git_remote_url(cwd)
    github_repo: str | None = None
    if remote_url:
        github_repo = _parse_github_repo(remote_url)
    if not github_repo:
        github_repo = gh.get_repo_from_cwd()

    setup_gh_secrets = bool(github_repo) and gh.gh_available()

    # 10. Show confirmation summary
    summary: dict[str, str] = {
        "App name": app_name,
        "Project": project_name,
        "Docker image": docker_image,
        "Domain": f"{'https' if domain_https else 'http'}://{domain_host} → port {domain_port}",
    }
    if parsed_env and parsed_env.raw:
        n_keys = len(parsed_env.raw)
        summary["Env vars"] = (
            f"{n_keys} keys (from {env_file.name if env_file else 'env file'})"
        )
    else:
        summary["Env vars"] = "none"

    if postgres_db:
        summary["Database"] = f"{postgres_db.name} (host: {postgres_db.app_name}:5432)"

    if github_repo and setup_gh_secrets:
        summary["GitHub repo"] = github_repo
        summary["Secrets"] = "DOKPLOY_URL, DOKPLOY_API_KEY, DOKPLOY_APP_ID"
    elif github_repo:
        summary["GitHub repo"] = f"{github_repo} (gh CLI unavailable — secrets skipped)"

    if not ui.prompt_confirm_summary(summary):
        ui.warning("Aborted.")
        return

    # 11. Create or update application in Dokploy
    ui.step(f"Configuring Dokploy application [cyan]{app_name}[/cyan]…")
    try:
        existing_app = client.find_application_in_project(project.project_id, app_name)
        if existing_app:
            application = existing_app
            ui.warning(
                f"Application [cyan]{app_name}[/cyan] already exists in project "
                f"[cyan]{project_name}[/cyan] — updating its configuration."
            )
        else:
            application = client.create_application(
                name=app_name,
                app_name=app_name_slug,
                environment_id=project.environment_id,
            )
            ui.success(f"Application created (id: {application.application_id})")
    except DokployError as e:
        ui.error(str(e))
        raise SystemExit(1)

    # 12. Set Docker source
    ui.step(f"Setting Docker image to [cyan]{docker_image}[/cyan]…")
    try:
        client.set_docker_source(
            application_id=application.application_id,
            docker_image=docker_image,
        )
        ui.success("Docker source configured.")
    except DokployError as e:
        ui.error(f"Failed to set Docker source: {e}")
        raise SystemExit(1)

    # 13. Build env content and upload to Dokploy.
    #     Detect mismatches between user-provided port / postgres creds and
    #     what's in the env file, warn, and override both on disk and in the
    #     payload sent to Dokploy.
    overrides: dict[str, str] = {}
    env_file_updates: dict[str, str] = {}

    if postgres_db:
        overrides["POSTGRES_HOST"] = postgres_db.app_name
        overrides["POSTGRES_PORT"] = "5432"

    # Port override: if user changed port away from what's in FASTAPI_PORT
    if parsed_env and parsed_env.api_port is not None:
        if domain_port != parsed_env.api_port:
            ui.warning(
                f"Container port [cyan]{domain_port}[/cyan] differs from "
                f"[cyan]FASTAPI_PORT={parsed_env.api_port}[/cyan] in your env file. "
                f"Overriding FASTAPI_PORT to [cyan]{domain_port}[/cyan] in both "
                f"the env file and the values sent to Dokploy."
            )
            overrides["FASTAPI_PORT"] = str(domain_port)
            env_file_updates["FASTAPI_PORT"] = str(domain_port)
    elif parsed_env and "FASTAPI_PORT" not in (parsed_env.raw or {}):
        # No FASTAPI_PORT in env — include it in what we send to Dokploy
        overrides["FASTAPI_PORT"] = str(domain_port)

    # Postgres user/password: if user changed them away from what's in the env file
    if parsed_env and parsed_env.postgres and postgres_db:
        env_pg = parsed_env.postgres
        # We don't have the final prompted values here (they're inside _setup_postgres),
        # but we can compare what the db record holds against the env file values.
        if postgres_db.database_user != env_pg.db_user:
            ui.warning(
                f"PostgreSQL user was changed from [cyan]{env_pg.db_user}[/cyan] "
                f"to [cyan]{postgres_db.database_user}[/cyan]. "
                f"Overriding POSTGRES_USER in env file."
            )
            overrides["POSTGRES_USER"] = postgres_db.database_user
            env_file_updates["POSTGRES_USER"] = postgres_db.database_user

        if postgres_db.database_password != env_pg.db_password:
            ui.warning(
                f"PostgreSQL password was changed. "
                f"Overriding POSTGRES_PASSWORD in env file."
            )
            overrides["POSTGRES_PASSWORD"] = postgres_db.database_password
            env_file_updates["POSTGRES_PASSWORD"] = postgres_db.database_password

    env_content = ""
    if parsed_env and parsed_env.raw:
        env_content = parsed_env.env_content(overrides=overrides)
    elif overrides:
        env_content = "\n".join(f'{k}="{v}"' for k, v in overrides.items())

    # Write back any changes to the env file on disk
    if env_file and env_file_updates:
        try:
            parsed_env.write_back(env_file, env_file_updates)  # type: ignore[union-attr]
            ui.success(
                f"Updated [dim]{env_file.name}[/dim] on disk with overridden values."
            )
        except Exception as exc:
            ui.warning(f"Could not update env file on disk: {exc}")

    if env_content.strip():
        ui.step("Uploading environment variables to Dokploy…")
        try:
            client.set_environment_variables(
                application_id=application.application_id,
                env_content=env_content.strip(),
            )
            if postgres_db:
                ui.success(
                    f"Environment variables set "
                    f"(POSTGRES_HOST → [cyan]{postgres_db.app_name}[/cyan])."
                )
            else:
                ui.success("Environment variables set.")
        except DokployError as e:
            ui.error(f"Failed to set env vars: {e}")
            raise SystemExit(1)
    else:
        ui.warning("No environment variables to upload.")

    # 14. Configure domain
    ui.step(f"Configuring domain [cyan]{domain_host}[/cyan]…")
    try:
        existing_domains = client.list_domains(application.application_id)
        if existing_domains:
            # Update the first existing domain (most deployments have one)
            dom = existing_domains[0]
            client.update_domain(
                domain_id=dom.domain_id,
                host=domain_host,
                port=domain_port,
                https=domain_https,
                certificate_type=certificate_type,
            )
            ui.success(f"Domain updated: [cyan]{domain_host}[/cyan]")
        else:
            client.create_domain(
                application_id=application.application_id,
                host=domain_host,
                port=domain_port,
                https=domain_https,
                certificate_type=certificate_type,
            )
            ui.success(f"Domain created: [cyan]{domain_host}[/cyan]")
    except DokployError as e:
        ui.error(f"Failed to configure domain: {e}")
        raise SystemExit(1)

    # 15. Configure GitHub secrets
    if setup_gh_secrets and github_repo:
        ui.step(f"Setting GitHub secrets on [cyan]{github_repo}[/cyan]…")
        try:
            gh.set_dokploy_secrets(
                repo=github_repo,
                dokploy_url=org.dokploy_url,
                api_key=org.api_key,
                application_id=application.application_id,
            )
            ui.success(
                "GitHub secrets set: DOKPLOY_URL, DOKPLOY_API_KEY, DOKPLOY_APP_ID"
            )
        except gh.GitHubError as e:
            ui.warning(f"Could not set GitHub secrets: {e}")
    elif github_repo and not setup_gh_secrets:
        ui.warning(
            "GitHub CLI not available. Set these secrets manually on "
            f"https://github.com/{github_repo}/settings/secrets/actions:"
        )
        _print_manual_secrets(org.dokploy_url, org.api_key, application.application_id)
    else:
        ui.warning(
            "No GitHub remote detected. Set these secrets manually in your "
            "GitHub Actions workflow:"
        )
        _print_manual_secrets(org.dokploy_url, org.api_key, application.application_id)

    # 16. Done
    scheme = "https" if domain_https else "http"
    ui.console.print(
        f"\n[bold green]All done![/bold green]  "
        f"Application [cyan]{app_name}[/cyan] is configured in Dokploy.\n"
        f"Live at: [bold cyan]{scheme}://{domain_host}[/bold cyan]\n"
        f"Push to your main branch and the [dim]SenZmaKi/dokploy-sentry[/dim] action "
        f"will trigger a deployment automatically if it is configured."
    )


def _print_manual_secrets(dokploy_url: str, api_key: str, app_id: str) -> None:
    ui.warning(f"  DOKPLOY_URL     = {dokploy_url}")
    ui.warning(f"  DOKPLOY_API_KEY = {api_key}")
    ui.warning(f"  DOKPLOY_APP_ID  = {app_id}")
