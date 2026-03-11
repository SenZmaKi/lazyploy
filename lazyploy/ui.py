"""
ui — interactive CLI prompts and Rich output helpers.
"""

from __future__ import annotations

import re
import sys
from typing import Any

import questionary
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

console = Console()
err_console = Console(stderr=True)

# Dokploy's allowed password character set (mirrors server-side validation).
# Forbidden: $ ! ' " \ / and whitespace.
_PG_PASSWORD_RE = re.compile(r"^[a-zA-Z0-9@#%^&*()\-_+=\[\]{}|;:,.<>?~`]+$")


# ---------------------------------------------------------------------------
# Styling helpers
# ---------------------------------------------------------------------------

STYLE_PROMPT = questionary.Style(
    [
        ("qmark", "fg:#00b4d8 bold"),
        ("question", "bold"),
        ("answer", "fg:#48cae4 bold"),
        ("pointer", "fg:#00b4d8 bold"),
        ("highlighted", "fg:#00b4d8 bold"),
        ("selected", "fg:#48cae4"),
        ("separator", "fg:#6c757d"),
        ("instruction", "fg:#6c757d italic"),
    ]
)


def _q(prompt_fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Wrap questionary to inject shared style and handle Ctrl-C gracefully."""
    kwargs.setdefault("style", STYLE_PROMPT)
    result = prompt_fn(*args, **kwargs).ask()
    if result is None:
        # User pressed Ctrl-C or Ctrl-D
        console.print("\n[yellow]Aborted.[/yellow]")
        sys.exit(0)
    return result


# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------


def print_banner() -> None:
    text = Text("lazyploy", style="bold cyan")
    text.append("  —  from repo to live in seconds", style="dim")
    console.print(Panel(text, border_style="cyan", padding=(0, 2)))


# ---------------------------------------------------------------------------
# Setup wizard
# ---------------------------------------------------------------------------


def prompt_initial_config() -> tuple[str, str, str, str]:
    """
    Ask for the initial organisation config when no lazyploy.json exists.
    Returns (org_name, api_key, dokploy_url, github_org).
    """
    console.print(
        "\n[bold yellow]No config found.[/bold yellow] "
        "Let's set up your organisation.\n"
    )
    org_name: str = _q(
        questionary.text,
        "Organisation name (short identifier, e.g. 'acme'):",
        validate=lambda v: True if v.strip() else "Cannot be empty",
    )
    github_org: str = _q(
        questionary.text,
        "GitHub organisation / username (as it appears on github.com):",
        default=org_name,
        validate=lambda v: True if v.strip() else "Cannot be empty",
    )
    dokploy_url: str = _q(
        questionary.text,
        "Dokploy instance URL (e.g. https://dokploy.example.com):",
        validate=lambda v: (
            True
            if v.strip().startswith("http")
            else "Must start with http:// or https://"
        ),
    )
    api_key: str = _q(
        questionary.password,
        "Dokploy API key:",
        validate=lambda v: True if v.strip() else "Cannot be empty",
    )
    return org_name.strip(), api_key.strip(), dokploy_url.strip(), github_org.strip()


def prompt_select_org(org_names: list[str]) -> str:
    """Let the user pick an organisation from the config."""
    return _q(
        questionary.select,
        "Select organisation:",
        choices=org_names,
    )


# ---------------------------------------------------------------------------
# Deploy wizard
# ---------------------------------------------------------------------------


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*$")


def _slug_validate(v: str) -> bool | str:
    s = v.strip()
    if not s:
        return "Cannot be empty"
    if not _SLUG_RE.match(s):
        return "Only lowercase letters, digits, and hyphens allowed; must start with a letter or digit"
    return True


def prompt_app_name(default: str | None = None) -> tuple[str, str]:
    """
    Returns (display_name, swarm_service_name).
    Asks for the display name first, then the Docker Swarm service name prefix
    (pre-filled as the slugified display name).
    """
    name_kwargs: dict[str, Any] = {
        "validate": lambda v: True if v.strip() else "Cannot be empty",
    }
    if default:
        name_kwargs["default"] = default
    display_name: str = _q(
        questionary.text,
        "Application name (display name in Dokploy):",
        **name_kwargs,
    )

    slug_default = display_name.strip().lower().replace(" ", "-")
    slug: str = _q(
        questionary.text,
        "Docker Swarm service name prefix (Dokploy will append a short random suffix):",
        default=slug_default,
        validate=_slug_validate,
    )
    return display_name.strip(), slug.strip()


def prompt_project_name(
    existing_projects: list[str],
    default: str | None = None,
) -> tuple[str, bool]:
    """
    Returns (project_name, is_existing).
    The user can type an existing project name or enter a new one.
    """
    NEW_PROJECT = "<create new project>"
    choices = existing_projects + [NEW_PROJECT]
    if default and default in existing_projects:
        # Move default to top
        choices = [default] + [c for c in choices if c != default]

    choice = _q(
        questionary.select,
        "Select a Dokploy project or create a new one:",
        choices=choices,
    )
    if choice == NEW_PROJECT:
        kwargs: dict[str, Any] = {
            "validate": lambda v: True if v.strip() else "Cannot be empty",
        }
        if default:
            kwargs["default"] = default
        name = _q(questionary.text, "New project name:", **kwargs)
        return name.strip(), False
    return choice, True


def prompt_setup_database(has_postgres_config: bool) -> bool:
    """
    Ask whether to create a PostgreSQL database service in Dokploy.
    Pre-selects True if a Postgres config was detected in the env file.
    """
    return _q(
        questionary.confirm,
        "Set up a PostgreSQL database service in Dokploy for this application?",
        default=has_postgres_config,
    )


def prompt_postgres_config(
    db_name: str | None = None,
    db_user: str | None = None,
    db_password: str | None = None,
    db_service_name: str | None = None,
) -> tuple[str, str, str, str, str]:
    """
    Prompt for PostgreSQL connection details, pre-filling from parsed env.
    Returns (service_name, swarm_name_slug, db_name, db_user, db_password).
    service_name is the Dokploy display name; swarm_name_slug is the Docker
    Swarm service name prefix (Dokploy appends a 6-char random suffix).
    """
    svc_kwargs: dict[str, Any] = {
        "validate": lambda v: True if v.strip() else "Cannot be empty",
    }
    if db_service_name:
        svc_kwargs["default"] = db_service_name

    service_name: str = _q(
        questionary.text,
        "Database service name in Dokploy (display name):",
        **svc_kwargs,
    )

    slug_default = service_name.strip().lower().replace(" ", "-")
    swarm_slug: str = _q(
        questionary.text,
        "Docker Swarm service name prefix (Dokploy will append a short random suffix):",
        default=slug_default,
        validate=_slug_validate,
    )

    name_kwargs: dict[str, Any] = {
        "validate": lambda v: True if v.strip() else "Cannot be empty",
    }
    if db_name:
        name_kwargs["default"] = db_name

    database_name: str = _q(
        questionary.text, "PostgreSQL database name:", **name_kwargs
    )

    user_kwargs: dict[str, Any] = {
        "validate": lambda v: True if v.strip() else "Cannot be empty",
    }
    if db_user:
        user_kwargs["default"] = db_user

    database_user: str = _q(questionary.text, "PostgreSQL user:", **user_kwargs)

    pass_kwargs: dict[str, Any] = {
        "validate": lambda v: (
            True
            if _PG_PASSWORD_RE.match(v)
            else (
                "Password contains forbidden characters. "
                "Dokploy does not allow: $ ! ' \" \\ / or spaces. "
                "Use letters, digits, and: @ # % ^ & * ( ) _ + - = [ ] { } | ; : , . < > ? ~ `"
            )
        ),
    }
    if db_password:
        # If the pre-filled password is invalid, don't pass it as default —
        # force the user to enter a clean one.
        if _PG_PASSWORD_RE.match(db_password):
            pass_kwargs["default"] = db_password
        else:
            console.print(
                "[yellow]![/yellow] The password from your env file contains "
                "characters that Dokploy does not allow — please enter a new one."
            )

    database_password: str = _q(
        questionary.password,
        "PostgreSQL password:",
        **pass_kwargs,
    )

    return (
        service_name.strip(),
        swarm_slug.strip(),
        database_name.strip(),
        database_user.strip(),
        database_password,
    )


def prompt_domain_config(
    default_host: str,
    default_port: int = 8000,
    default_https: bool = True,
) -> tuple[str, int, bool, str]:
    """
    Prompt for domain configuration.
    Returns (host, port, https, certificate_type).
    certificate_type is "letsencrypt" when https=True, "none" otherwise.
    """
    host: str = _q(
        questionary.text,
        "Domain (hostname only, no https:// prefix):",
        default=default_host,
        validate=lambda v: True if v.strip() else "Cannot be empty",
    )

    port_raw: str = _q(
        questionary.text,
        "Container port (the port your app listens on inside Docker):",
        default=str(default_port),
        validate=lambda v: (
            True
            if v.strip().isdigit() and 1 <= int(v.strip()) <= 65535
            else "Must be a number between 1 and 65535"
        ),
    )
    port = int(port_raw.strip())

    https: bool = _q(
        questionary.confirm,
        "Enable HTTPS (Let's Encrypt)?",
        default=default_https,
    )
    certificate_type = "letsencrypt" if https else "none"

    return host.strip(), port, https, certificate_type


def prompt_confirm_summary(summary: dict[str, str]) -> bool:
    """Show a summary of what will be done and ask for confirmation."""
    lines = "\n".join(f"  [cyan]{k}[/cyan]: {v}" for k, v in summary.items())
    console.print(
        Panel(lines, title="[bold]Deployment plan[/bold]", border_style="green")
    )
    return _q(
        questionary.confirm,
        "Proceed?",
        default=True,
    )


# ---------------------------------------------------------------------------
# Status / progress helpers
# ---------------------------------------------------------------------------


def step(msg: str) -> None:
    console.print(f"[cyan]→[/cyan] {msg}")


def success(msg: str) -> None:
    console.print(f"[green]✓[/green] {msg}")


def warning(msg: str) -> None:
    console.print(f"[yellow]![/yellow] {msg}")


def error(msg: str) -> None:
    err_console.print(f"[bold red]✗[/bold red] {msg}")
