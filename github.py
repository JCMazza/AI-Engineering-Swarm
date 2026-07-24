"""
GitHub integration — git-push generated project files and open a PR.

Required env vars:
  GITHUB_TOKEN        PAT or fine-grained token (contents: write, pull_requests: write)
  GITHUB_REPO         owner/repo of the target repository

Optional env vars:
  GITHUB_BASE_BRANCH  Branch PRs target (default: config github.base_branch, else main)

Security invariants:
- The token is NEVER placed in a command-line argument or written to any git
  config file. git receives it through an ephemeral credential helper injected
  via GIT_CONFIG_* environment variables; the helper shell function reads
  $GITHUB_TOKEN from the environment at invocation time (git runs helpers
  through its own bundled sh, including on Windows).
- Defense in depth: _run() redacts URL userinfo and the literal token value
  from every raised error message, so a leak can't reach persisted jobs or
  API responses even if a future change reintroduces a credentialed URL.
"""
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

import requests

from config import get_settings

# Ephemeral credential helper: reads the token from the environment when git
# asks for credentials. Nothing token-shaped appears in argv or on disk.
_CREDENTIAL_HELPER = (
    '!f(){ echo "username=x-access-token"; echo "password=$GITHUB_TOKEN"; };f'
)


def _redact(text: str) -> str:
    """Scrub URL userinfo and the literal GITHUB_TOKEN value from *text*."""
    if not text:
        return text
    text = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", text)
    token = os.getenv("GITHUB_TOKEN")
    if token:
        text = text.replace(token, "***")
    return text


def _run(cmd: list[str], cwd: str, env: dict | None = None) -> str:
    result = subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, env=env or os.environ.copy()
    )
    if result.returncode != 0:
        raise RuntimeError(_redact(
            f"Command failed: {' '.join(cmd)}\n{result.stdout}\n{result.stderr}"
        ))
    return result.stdout.strip()


def publish_pr(project_dir: Path, slug: str, ts: str) -> Optional[str]:
    """
    Push project files to a new branch on GitHub and open a PR.
    Returns the PR URL, or None if GITHUB_TOKEN / GITHUB_REPO are not set.
    Raises RuntimeError on git or API failures.
    """
    token = os.getenv("GITHUB_TOKEN")
    repo  = os.getenv("GITHUB_REPO")  # owner/repo
    # Env wins, then the config.yaml layer, then the built-in default.
    base  = os.getenv("GITHUB_BASE_BRANCH") or get_settings().get(
        "github", "base_branch", default="main"
    )

    if not token or not repo:
        return None

    branch  = f"ai/{ts}-{slug}"
    cwd     = str(project_dir)
    env     = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        # Ephemeral credential config: applied only to these git invocations,
        # never written to .git/config. Entry 0 clears any inherited helpers
        # (e.g. the Windows credential manager, which could prompt); entry 1
        # supplies the token from $GITHUB_TOKEN via a shell helper.
        "GIT_CONFIG_COUNT":   "2",
        "GIT_CONFIG_KEY_0":   "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1":   "credential.helper",
        "GIT_CONFIG_VALUE_1": _CREDENTIAL_HELPER,
    }
    remote  = f"https://github.com/{repo}.git"  # no credentials in argv or on disk

    # --- git setup -------------------------------------------------------
    _run(["git", "init"], cwd=cwd, env=env)
    _run(["git", "config", "user.email", "bot@ai-swarm"], cwd=cwd, env=env)
    _run(["git", "config", "user.name",  "ai-swarm-bot"], cwd=cwd, env=env)
    _run(["git", "add", "-A"], cwd=cwd, env=env)
    _run(["git", "commit", "-m", f"feat: AI-generated {slug}"], cwd=cwd, env=env)
    _run(["git", "remote", "add", "origin", remote], cwd=cwd, env=env)
    _run(
        ["git", "push", "origin", f"HEAD:refs/heads/{branch}", "--force"],
        cwd=cwd, env=env,
    )

    # --- GitHub REST API -------------------------------------------------
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    api = f"https://api.github.com/repos/{repo}"

    # Read PR body from spec.md
    spec_file = project_dir / "spec.md"
    pr_body   = spec_file.read_text(encoding="utf-8") if spec_file.exists() else ""

    title = f"AI: {slug}"[:72]

    pr_resp = requests.post(
        f"{api}/pulls",
        headers=headers,
        json={"title": title, "body": pr_body, "head": branch, "base": base},
        timeout=30,
    )
    pr_resp.raise_for_status()
    pr_data   = pr_resp.json()
    pr_number = pr_data["number"]
    pr_url    = pr_data["html_url"]

    # Post test results as a PR comment
    test_results_file = project_dir / "audit" / "test_results.txt"
    if test_results_file.exists():
        test_output = test_results_file.read_text(encoding="utf-8")
        comment_body = f"## Pytest results\n\n```\n{test_output}\n```"
        comment_resp = requests.post(
            f"{api}/issues/{pr_number}/comments",
            headers=headers,
            json={"body": comment_body},
            timeout=30,
        )
        comment_resp.raise_for_status()

    # Persist URL so other callers can read it without a network call
    (project_dir / "pr_url.txt").write_text(pr_url, encoding="utf-8")

    return pr_url
