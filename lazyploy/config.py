"""
Config module — manages ~/.config/lazyploy/lazyploy.json

Schema:
{
  "default_org": "my-org",
  "organizations": {
    "my-org": {
      "api_key": "...",
      "dokploy_url": "https://dokploy.example.com",
      "github_org": "MyOrg"   // org name as it appears on GitHub
    }
  }
}
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

CONFIG_DIR = Path.home() / ".config" / "lazyploy"
CONFIG_FILE = CONFIG_DIR / "lazyploy.json"


class OrgConfig:
    def __init__(self, api_key: str, dokploy_url: str, github_org: str) -> None:
        self.api_key = api_key
        # Normalize: strip trailing slash
        self.dokploy_url = dokploy_url.rstrip("/")
        self.github_org = github_org

    def to_dict(self) -> dict[str, str]:
        return {
            "api_key": self.api_key,
            "dokploy_url": self.dokploy_url,
            "github_org": self.github_org,
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> "OrgConfig":
        return cls(
            api_key=data["api_key"],
            dokploy_url=data["dokploy_url"],
            github_org=data["github_org"],
        )


class LazyployConfig:
    def __init__(
        self,
        default_org: str,
        organizations: dict[str, OrgConfig],
    ) -> None:
        self.default_org = default_org
        self.organizations = organizations

    @property
    def active_org(self) -> OrgConfig:
        return self.organizations[self.default_org]

    def to_dict(self) -> dict:
        return {
            "default_org": self.default_org,
            "organizations": {k: v.to_dict() for k, v in self.organizations.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LazyployConfig":
        orgs = {
            k: OrgConfig.from_dict(v) for k, v in data.get("organizations", {}).items()
        }
        return cls(default_org=data["default_org"], organizations=orgs)


def config_exists() -> bool:
    return CONFIG_FILE.exists()


def load_config() -> LazyployConfig | None:
    if not CONFIG_FILE.exists():
        return None
    try:
        with CONFIG_FILE.open() as f:
            data = json.load(f)
        return LazyployConfig.from_dict(data)
    except (json.JSONDecodeError, KeyError):
        return None


def save_config(config: LazyployConfig) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_FILE.open("w") as f:
        json.dump(config.to_dict(), f, indent=2)
    CONFIG_FILE.chmod(0o600)


def create_initial_config(
    org_name: str,
    api_key: str,
    dokploy_url: str,
    github_org: str,
) -> LazyployConfig:
    org = OrgConfig(api_key=api_key, dokploy_url=dokploy_url, github_org=github_org)
    config = LazyployConfig(default_org=org_name, organizations={org_name: org})
    save_config(config)
    return config
