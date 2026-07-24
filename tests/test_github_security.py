"""
Security & config regression tests for github.py.

Finding [3]: GITHUB_TOKEN must never appear in subprocess argv, in on-disk git
config, or in raised/persisted error messages (git failures used to splice a
token-bearing remote URL into RuntimeError, which flowed into jobs.db and API
responses).

Finding [11]: config.yaml github.base_branch was a dead setting — publish_pr
only read the GITHUB_BASE_BRANCH env var. It must now honour the yaml layer,
with env still winning.
"""
import re
from unittest.mock import MagicMock, patch

import pytest

import config
from tests.conftest import settings_with

TOKEN = "ghp_supersecrettoken1234567890"


def _pr_response(number=1, url="https://github.com/owner/repo/pull/1"):
    resp = MagicMock()
    resp.json.return_value = {"number": number, "html_url": url}
    resp.raise_for_status = MagicMock()
    return resp


class TestTokenNeverLeaks:
    def test_git_failure_message_contains_no_token_or_userinfo(
        self, tmp_path, monkeypatch
    ):
        """A failing git step must raise a RuntimeError that is safe to persist:
        no token, no https://<userinfo>@ credentials — even when git itself
        echoes a credentialed URL in stderr."""
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        def fake_run(cmd, cwd=None, capture_output=None, text=None, env=None):
            result = MagicMock()
            if cmd[:3] == ["git", "remote", "add"]:
                result.returncode = 3
                result.stdout = ""
                # Worst case: git prints a credentialed URL and the bare token.
                result.stderr = (
                    "error: remote origin already exists.\n"
                    f"fatal: unable to access "
                    f"'https://x-access-token:{TOKEN}@github.com/owner/repo.git'\n"
                    f"hint: token {TOKEN} rejected"
                )
            else:
                result.returncode = 0
                result.stdout = ""
                result.stderr = ""
            return result

        with patch("github.subprocess.run", side_effect=fake_run):
            with pytest.raises(RuntimeError, match="Command failed") as excinfo:
                publish_pr(tmp_path, "my-slug", "20260101-120000")

        msg = str(excinfo.value)
        assert TOKEN not in msg
        # Any surviving URL userinfo must be the redaction placeholder only.
        for match in re.finditer(r"https?://([^/@\s]+)@", msg):
            assert match.group(1) == "***", f"unredacted userinfo: {match.group(0)}"
        assert "x-access-token:" not in msg

    def test_happy_path_argv_never_contains_token(self, tmp_path, monkeypatch):
        """No element of any subprocess argv may contain the token; git gets it
        via the env-injected ephemeral credential helper instead."""
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        ok = MagicMock()
        ok.returncode = 0
        ok.stdout = ""
        ok.stderr = ""

        with patch("github.subprocess.run", return_value=ok) as mock_subprocess, \
             patch("github.requests.post", return_value=_pr_response()):
            result = publish_pr(tmp_path, "my-feature", "20260101-120000")

        assert result == "https://github.com/owner/repo/pull/1"
        assert mock_subprocess.call_count > 0

        for call in mock_subprocess.call_args_list:
            cmd = call.args[0] if call.args else call.kwargs["cmd"]
            for elem in cmd:
                assert TOKEN not in str(elem), f"token leaked into argv: {cmd}"
            # The remote URL passed to git must be credential-free.
            for elem in cmd:
                assert "@github.com" not in str(elem)

        # The credential helper is wired through GIT_CONFIG_* env vars and
        # references $GITHUB_TOKEN rather than embedding the literal token.
        push_call = next(
            c for c in mock_subprocess.call_args_list
            if (c.args[0] if c.args else c.kwargs["cmd"])[:2] == ["git", "push"]
        )
        env = push_call.kwargs["env"]
        helper_values = [
            env[k] for k in env if k.startswith("GIT_CONFIG_VALUE_")
        ]
        keys = [env[k] for k in env if k.startswith("GIT_CONFIG_KEY_")]
        assert "credential.helper" in keys
        assert any("$GITHUB_TOKEN" in v for v in helper_values)
        assert all(TOKEN not in v for v in helper_values)


class TestBaseBranchConfig:
    @patch("github.requests.post")
    @patch("github._run")
    def test_config_yaml_base_branch_used_when_env_unset(
        self, mock_run, mock_post, tmp_path, monkeypatch
    ):
        """Finding [11]: a config.yaml-layer github.base_branch must reach the
        PR POST body when GITHUB_BASE_BRANCH is not set."""
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")
        monkeypatch.delenv("GITHUB_BASE_BRANCH", raising=False)
        # Simulate the yaml layer (conftest points AI_SWARM_CONFIG at a
        # nonexistent file, so we install the merged Settings directly).
        config._CACHED = settings_with(github={"base_branch": "develop"})

        mock_post.return_value = _pr_response()
        publish_pr(tmp_path, "my-slug", "20260101-120000")

        body = mock_post.call_args_list[0].kwargs["json"]
        assert body["base"] == "develop"

    @patch("github.requests.post")
    @patch("github._run")
    def test_env_base_branch_beats_config_yaml(
        self, mock_run, mock_post, tmp_path, monkeypatch
    ):
        """Documented precedence: env var wins over the yaml layer."""
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")
        monkeypatch.setenv("GITHUB_BASE_BRANCH", "release")
        config._CACHED = settings_with(github={"base_branch": "develop"})

        mock_post.return_value = _pr_response()
        publish_pr(tmp_path, "my-slug", "20260101-120000")

        body = mock_post.call_args_list[0].kwargs["json"]
        assert body["base"] == "release"

    @patch("github.requests.post")
    @patch("github._run")
    def test_defaults_to_main_when_nothing_configured(
        self, mock_run, mock_post, tmp_path, monkeypatch
    ):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")
        monkeypatch.delenv("GITHUB_BASE_BRANCH", raising=False)

        mock_post.return_value = _pr_response()
        publish_pr(tmp_path, "my-slug", "20260101-120000")

        body = mock_post.call_args_list[0].kwargs["json"]
        assert body["base"] == "main"
