"""
deploy — core orchestration logic for the deploy command.

Ties together: config, env_parser, dokploy_client, github_client, and ui.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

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
    import re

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
    Interactively configure and create (or reuse) a PostgreSQL service.
    Returns the PostgresDatabase with its internal hostname (app_name).
    """
    # Suggest a service name derived from the app: "<app-name>-db"
    suggested_service_name = f"{app_name}-db"

    pg_service_name, db_name, db_user, db_password = ui.prompt_postgres_config(
        db_name=parsed_postgres.db_name if parsed_postgres else None,
        db_user=parsed_postgres.db_user if parsed_postgres else None,
        db_password=parsed_postgres.db_password if parsed_postgres else None,
        db_service_name=suggested_service_name,
    )

    # Check if a service with this name already exists
    existing = client.find_postgres_in_project(project_id, pg_service_name)
    if existing:
        ui.warning(
            f"PostgreSQL service [cyan]{pg_service_name}[/cyan] already exists "
            f"in this project — reusing it."
        )
        return existing

    ui.step(f"Creating PostgreSQL service [cyan]{pg_service_name}[/cyan]…")
    db = client.create_postgres(
        name=pg_service_name,
        environment_id=environment_id,
        database_name=db_name,
        database_user=db_user,
        database_password=db_password,
    )
    ui.success(
        f"PostgreSQL service created (id: {db.postgres_id}, "
        f"internal host: [cyan]{db.app_name}[/cyan])"
    )

    ui.step(f"Deploying PostgreSQL service…")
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
    app_name = ui.prompt_app_name(default=app_name_default)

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

    # 8. Determine GitHub repo
    remote_url = _git_remote_url(cwd)
    github_repo: str | None = None
    if remote_url:
        github_repo = _parse_github_repo(remote_url)
    if not github_repo:
        github_repo = gh.get_repo_from_cwd()

    setup_gh_secrets = bool(github_repo) and gh.gh_available()

    # 9. Show confirmation summary
    summary: dict[str, str] = {
        "App name": app_name,
        "Project": project_name,
        "Docker image": docker_image,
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

    # 10. Create application in Dokploy
    ui.step(f"Creating Dokploy application [cyan]{app_name}[/cyan]…")
    try:
        existing_app = client.find_application_in_project(project.project_id, app_name)
        if existing_app:
            application = existing_app
            ui.warning(
                f"Application [cyan]{app_name}[/cyan] already exists in project "
                f"[cyan]{project_name}[/cyan] — reusing it."
            )
        else:
            application = client.create_application(
                name=app_name,
                environment_id=project.environment_id,
            )
            ui.success(f"Application created (id: {application.application_id})")
    except DokployError as e:
        ui.error(str(e))
        raise SystemExit(1)

    # 11. Set Docker source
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

    # 12. Build env content and upload to Dokploy
    #
    #     If an env file was found, use its raw content directly.
    #     If a Postgres database was created, override POSTGRES_HOST with the
    #     internal Dokploy hostname (the Docker service's appName) so the app
    #     container can reach the database on the shared dokploy-network.
    overrides: dict[str, str] = {}
    if postgres_db:
        overrides["POSTGRES_HOST"] = postgres_db.app_name
        overrides["POSTGRES_PORT"] = "5432"

    env_content = ""
    if parsed_env and parsed_env.raw:
        env_content = parsed_env.env_content(overrides=overrides)
    elif overrides:
        # No env file but we still need to inject the DB host
        env_content = "\n".join(f'{k}="{v}"' for k, v in overrides.items())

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

    # 13. Configure GitHub secrets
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

    # 14. Done
    ui.console.print(
        f"\n[bold green]All done![/bold green]  "
        f"Application [cyan]{app_name}[/cyan] is configured in Dokploy.\n"
        f"Push to your main branch and the [dim]dokploy-sentry[/dim] action "
        f"will trigger a deployment automatically."
    )


def _print_manual_secrets(dokploy_url: str, api_key: str, app_id: str) -> None:
    ui.warning(f"  DOKPLOY_URL     = {dokploy_url}")
    ui.warning(f"  DOKPLOY_API_KEY = {api_key}")
    ui.warning(f"  DOKPLOY_APP_ID  = {app_id}")
