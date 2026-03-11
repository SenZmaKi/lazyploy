"""
main — CLI entrypoint for lazyploy.

Usage:
  lazyploy           # run the deploy wizard (default command)
  lazyploy deploy    # same
  lazyploy config    # add/update organisation config

Run from inside a project's git repo directory.
"""

from __future__ import annotations

import sys

from lazyploy import ui
from lazyploy.config import (
    OrgConfig,
    load_config,
    save_config,
)


def cmd_deploy() -> None:
    from lazyploy.deploy import run_deploy

    run_deploy()


def cmd_config() -> None:
    """Interactively add or update an organisation in the config."""
    config = load_config()

    import questionary

    if config:
        action = ui._q(
            questionary.select,
            "What would you like to do?",
            choices=[
                "Add a new organisation",
                "Edit an existing organisation",
                "Set default organisation",
                "Show current config",
            ],
        )
    else:
        action = "Add a new organisation"

    if action == "Show current config":
        assert config is not None
        import json

        # Mask API keys for display
        display = {
            "default_org": config.default_org,
            "organizations": {
                k: {
                    "dokploy_url": v.dokploy_url,
                    "github_org": v.github_org,
                    "api_key": v.api_key[:8] + "…" if len(v.api_key) > 8 else "***",
                }
                for k, v in config.organizations.items()
            },
        }
        ui.console.print_json(json.dumps(display))
        return

    if action == "Set default organisation":
        assert config is not None
        selected = ui._q(
            questionary.select,
            "Select default organisation:",
            choices=list(config.organizations.keys()),
        )
        config.default_org = selected
        save_config(config)
        ui.success(f"Default organisation set to [cyan]{selected}[/cyan]")
        return

    if action in ("Add a new organisation", None):
        org_name, api_key, dokploy_url, github_org = ui.prompt_initial_config()
        new_org = OrgConfig(
            api_key=api_key, dokploy_url=dokploy_url, github_org=github_org
        )
        if config is None:
            from lazyploy.config import LazyployConfig

            config = LazyployConfig(
                default_org=org_name,
                organizations={org_name: new_org},
            )
        else:
            config.organizations[org_name] = new_org
        save_config(config)
        ui.success(f"Organisation [cyan]{org_name}[/cyan] saved.")
        return

    if action == "Edit an existing organisation":
        assert config is not None
        org_name = ui._q(
            questionary.select,
            "Select organisation to edit:",
            choices=list(config.organizations.keys()),
        )
        existing = config.organizations[org_name]
        import questionary as q

        new_url = ui._q(
            q.text,
            "Dokploy URL:",
            default=existing.dokploy_url,
        )
        new_github_org = ui._q(
            q.text,
            "GitHub organisation:",
            default=existing.github_org,
        )
        change_key = ui._q(
            q.confirm,
            "Update API key?",
            default=False,
        )
        if change_key:
            new_key = ui._q(
                q.password,
                "New Dokploy API key:",
            )
        else:
            new_key = existing.api_key
        config.organizations[org_name] = OrgConfig(
            api_key=new_key,
            dokploy_url=new_url,
            github_org=new_github_org,
        )
        save_config(config)
        ui.success(f"Organisation [cyan]{org_name}[/cyan] updated.")


COMMANDS: dict[str, str] = {
    "deploy": "Set up and configure a Dokploy application for this project",
    "config": "Add or update organisation configuration",
    "help": "Show this help message",
}


def print_help() -> None:
    ui.print_banner()
    ui.console.print("\n[bold]Usage:[/bold]  lazyploy [command]\n")
    ui.console.print("[bold]Commands:[/bold]")
    for cmd, desc in COMMANDS.items():
        ui.console.print(f"  [cyan]{cmd:<12}[/cyan] {desc}")
    ui.console.print()


def main() -> None:
    args = sys.argv[1:]
    command = args[0] if args else "deploy"

    if command in ("help", "--help", "-h"):
        print_help()
        return

    if command == "deploy" or command == "":
        cmd_deploy()
    elif command == "config":
        cmd_config()
    else:
        ui.error(f"Unknown command: [bold]{command}[/bold]")
        print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
