"""
github_client — manages GitHub repository secrets required by dokploy-sentry.

Uses the `gh` CLI (GitHub CLI) which handles auth transparently, instead of
requiring the user to supply a personal access token.

Secrets set:
  DOKPLOY_URL      — base URL of the Dokploy instance
  DOKPLOY_API_KEY  — Dokploy API key
  DOKPLOY_APP_ID   — applicationId of the created Dokploy application
"""

from __future__ import annotations

import json
import subprocess


class GitHubError(Exception):
    pass


def _run_gh(*args: str, input: str | None = None) -> str:
    """Run `gh` with the given args and return stdout.  Raise on failure."""
    try:
        result = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            input=input,
        )
    except FileNotFoundError:
        raise GitHubError(
            "GitHub CLI (`gh`) not found. "
            "Install it from https://cli.github.com and run `gh auth login`."
        )
    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise GitHubError(f"gh command failed: {msg}")
    return result.stdout.strip()


def gh_available() -> bool:
    """Return True if `gh` is installed and the user is authenticated."""
    try:
        _run_gh("auth", "status")
        return True
    except GitHubError:
        return False


def get_repo_from_cwd() -> str | None:
    """
    Return the GitHub repo slug (owner/repo) for the current directory, or
    None if it cannot be determined.
    """
    try:
        out = _run_gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner")
        return out.strip() or None
    except GitHubError:
        return None


def set_secret(repo: str, name: str, value: str) -> None:
    """Set a GitHub Actions secret on a repository."""
    _run_gh("secret", "set", name, "--repo", repo, "--body", value)


def set_dokploy_secrets(
    repo: str,
    dokploy_url: str,
    api_key: str,
    application_id: str,
) -> None:
    """
    Set the three secrets that dokploy-sentry needs on the given GitHub repo.
    """
    set_secret(repo, "DOKPLOY_URL", dokploy_url)
    set_secret(repo, "DOKPLOY_API_KEY", api_key)
    set_secret(repo, "DOKPLOY_APP_ID", application_id)


def list_secrets(repo: str) -> list[str]:
    """Return the names of all secrets currently set on the repo."""
    try:
        out = _run_gh("secret", "list", "--repo", repo, "--json", "name")
        data = json.loads(out)
        return [item["name"] for item in data]
    except (GitHubError, json.JSONDecodeError):
        return []
