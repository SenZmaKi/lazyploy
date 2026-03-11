"""
env_parser — parses .production.env files (or any .env file) to extract
pre-fill values for CLI prompts.

Has first-class support for projects scaffolded with create-fastapi-app,
recognising all keys produced by .env.jinja.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class PostgresConfig:
    """PostgreSQL connection settings parsed from an env file."""

    db_name: str
    db_user: str
    db_password: str
    db_port: int = 5432

    @property
    def is_complete(self) -> bool:
        return bool(self.db_name and self.db_user and self.db_password)


@dataclass
class ParsedEnv:
    """Values extracted from a .env file that are useful during setup."""

    # create-fastapi-app fields
    app_name: str | None = None
    app_name_ui: str | None = None
    app_description: str | None = None

    # PostgreSQL config (from POSTGRES_* keys)
    postgres: PostgresConfig | None = None

    # Raw dict of every key found (for forwarding to Dokploy env vars)
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def is_create_fastapi_app(self) -> bool:
        """True when the env file looks like it came from create-fastapi-app."""
        return bool(self.app_name and self.app_name_ui)

    def env_content(self, overrides: dict[str, str] | None = None) -> str:
        """
        Return the env file as a newline-separated KEY=VALUE string suitable
        for uploading to Dokploy, with optional key overrides applied.
        """
        merged = dict(self.raw)
        if overrides:
            merged.update(overrides)
        return "\n".join(f'{k}="{v}"' for k, v in merged.items())


def _strip_quotes(value: str) -> str:
    """Remove surrounding single or double quotes from an env value."""
    for q in ('"', "'"):
        if value.startswith(q) and value.endswith(q) and len(value) >= 2:
            return value[1:-1]
    return value


def parse_env_file(path: Path) -> ParsedEnv:
    """
    Parse an env file into a ParsedEnv.  Handles:
      - KEY=value
      - KEY="value"
      - KEY='value'
      - inline # comments
      - blank lines and comment-only lines
    """
    result = ParsedEnv()
    raw: dict[str, str] = {}

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        # Skip blanks and comment lines
        if not line or line.startswith("#"):
            continue
        # Match KEY=VALUE (allow optional spaces around =)
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            continue
        key = m.group(1)
        value = _strip_quotes(m.group(2).split("#")[0].strip())
        raw[key] = value

    result.raw = raw

    # Extract create-fastapi-app specific fields
    if "APP_NAME" in raw:
        result.app_name = raw["APP_NAME"]
    if "APP_NAME_UI" in raw:
        result.app_name_ui = raw["APP_NAME_UI"]
    if "APP_DESCRIPTION" in raw:
        result.app_description = raw["APP_DESCRIPTION"]

    # Extract PostgreSQL config (present in create-fastapi-app projects)
    pg_db = raw.get("POSTGRES_DB", "")
    pg_user = raw.get("POSTGRES_USER", "")
    pg_password = raw.get("POSTGRES_PASSWORD", "")
    pg_port_raw = raw.get("POSTGRES_PORT", "5432")
    try:
        pg_port = int(pg_port_raw)
    except ValueError:
        pg_port = 5432

    if pg_db and pg_user and pg_password:
        result.postgres = PostgresConfig(
            db_name=pg_db,
            db_user=pg_user,
            db_password=pg_password,
            db_port=pg_port,
        )

    return result


def find_env_file(cwd: Path | None = None) -> Path | None:
    """
    Look for an env file in the current working directory, trying common names
    in priority order:
      1. .production.env
      2. .env.production
      3. .env
    """
    base = cwd or Path.cwd()
    candidates = [
        base / ".production.env",
        base / ".env.production",
        base / ".env",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None
