"""Unit tests for specialists.py (Phase 4) and the specialist chain resolution."""
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import config
import specialists
from pipeline import _resolve_specialists
from specialists import (
    SECURITY_BLOCK_FILE,
    SECURITY_REPORT_FILE,
    devops_agent,
    docs_agent,
    security_agent,
)

from tests.conftest import settings_with


def _proc(stdout="", stderr=""):
    return MagicMock(stdout=stdout, stderr=stderr)


def _bandit_json(severity="HIGH"):
    return json.dumps({"results": [{
        "issue_severity": severity,
        "issue_confidence": "HIGH",
        "filename": "src/main.py",
        "line_number": 10,
        "issue_text": "Use of eval detected",
        "test_id": "B307",
    }]})


def _state(tmp_path, messages=None):
    return {
        "messages": messages or [],
        "next_agent": "",
        "project_dir": str(tmp_path),
    }


class TestSecurityAgent:
    def test_high_finding_blocks(self, tmp_path, monkeypatch):
        monkeypatch.setattr(specialists.subprocess, "run",
                            MagicMock(return_value=_proc(stdout=_bandit_json("HIGH"))))
        result = security_agent(_state(tmp_path))

        report = (tmp_path / SECURITY_REPORT_FILE).read_text(encoding="utf-8")
        assert "BLOCKED" in report
        assert "B307" in report
        assert (tmp_path / SECURITY_BLOCK_FILE).exists()
        assert result["next_agent"] == "FINISH"
        assert "[SECURITY]" in result["messages"][0].content

    def test_low_finding_does_not_block(self, tmp_path, monkeypatch):
        monkeypatch.setattr(specialists.subprocess, "run",
                            MagicMock(return_value=_proc(stdout=_bandit_json("LOW"))))
        security_agent(_state(tmp_path))
        report = (tmp_path / SECURITY_REPORT_FILE).read_text(encoding="utf-8")
        assert "CLEAN" in report
        assert not (tmp_path / SECURITY_BLOCK_FILE).exists()

    def test_clean_scan(self, tmp_path, monkeypatch):
        monkeypatch.setattr(specialists.subprocess, "run",
                            MagicMock(return_value=_proc(stdout='{"results": []}')))
        result = security_agent(_state(tmp_path))
        assert "CLEAN" in result["messages"][0].content
        assert not (tmp_path / SECURITY_BLOCK_FILE).exists()

    def test_bandit_not_installed_noted(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            specialists.subprocess, "run",
            MagicMock(return_value=_proc(stderr="No module named bandit")),
        )
        security_agent(_state(tmp_path))
        report = (tmp_path / SECURITY_REPORT_FILE).read_text(encoding="utf-8")
        assert "not installed" in report

    def test_scanner_timeout_noted(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            specialists.subprocess, "run",
            MagicMock(side_effect=subprocess.TimeoutExpired(cmd="bandit", timeout=1)),
        )
        result = security_agent(_state(tmp_path))
        assert "timed out" in result["messages"][0].content
        assert not (tmp_path / SECURITY_BLOCK_FILE).exists()

    def test_safety_runs_when_requirements_exist(self, tmp_path, monkeypatch):
        (tmp_path / "requirements.txt").write_text("flask==0.1\n", encoding="utf-8")
        safety_json = json.dumps({"vulnerabilities": [{
            "severity": "MEDIUM", "package_name": "flask",
            "advisory": "old flask CVE", "vulnerability_id": "CVE-1",
        }]})
        runner = MagicMock(side_effect=[
            _proc(stdout='{"results": []}'),      # bandit
            _proc(stdout=safety_json),            # safety
        ])
        monkeypatch.setattr(specialists.subprocess, "run", runner)
        security_agent(_state(tmp_path))
        assert runner.call_count == 2
        report = (tmp_path / SECURITY_REPORT_FILE).read_text(encoding="utf-8")
        assert "flask" in report
        assert not (tmp_path / SECURITY_BLOCK_FILE).exists()   # MEDIUM ≠ blocking

    def test_configurable_block_severities(self, tmp_path, monkeypatch):
        config._CACHED = settings_with(
            security={"block_on_severities": ["MEDIUM", "HIGH"]}
        )
        monkeypatch.setattr(
            specialists.subprocess, "run",
            MagicMock(return_value=_proc(stdout=_bandit_json("MEDIUM"))),
        )
        security_agent(_state(tmp_path))
        assert (tmp_path / SECURITY_BLOCK_FILE).exists()

    def test_appends_to_code_review(self, tmp_path, monkeypatch):
        review = tmp_path / "audit" / "code_review.md"
        review.parent.mkdir(parents=True)
        review.write_text("original review", encoding="utf-8")
        monkeypatch.setattr(specialists.subprocess, "run",
                            MagicMock(return_value=_proc(stdout='{"results": []}')))
        security_agent(_state(tmp_path))
        text = review.read_text(encoding="utf-8")
        assert "original review" in text
        assert "Security scan" in text


class TestDevopsAgent:
    MESSAGES = [
        HumanMessage(content="Build an API"),
        AIMessage(content="[SPEC]\nA REST API"),
        AIMessage(content="[CODE]\nfrom fastapi import FastAPI"),
    ]

    def _mock_llm(self, content):
        llm = MagicMock()
        llm.invoke.return_value = AIMessage(content=content)
        return llm

    def test_writes_all_three_artifacts(self, tmp_path, monkeypatch):
        content = (
            "FILE: Dockerfile\n```dockerfile\nFROM python:3.12-slim\n```\n"
            "FILE: docker-compose.yml\n```yaml\nservices: {}\n```\n"
            "FILE: .github/workflows/ci.yml\n```yaml\non: push\n```\n"
        )
        monkeypatch.setattr(specialists, "devops_llm", self._mock_llm(content))
        result = devops_agent(_state(tmp_path, list(self.MESSAGES)))

        assert (tmp_path / "Dockerfile").read_text(encoding="utf-8") == "FROM python:3.12-slim\n"
        assert (tmp_path / "docker-compose.yml").exists()
        assert (tmp_path / ".github" / "workflows" / "ci.yml").exists()
        assert result["next_agent"] == "FINISH"
        assert "[DEVOPS]" in result["messages"][0].content

    def test_unlisted_files_are_dropped(self, tmp_path, monkeypatch):
        content = (
            "FILE: Dockerfile\n```\nFROM x\n```\n"
            "FILE: install.sh\n```\ncurl | sh\n```\n"
        )
        monkeypatch.setattr(specialists, "devops_llm", self._mock_llm(content))
        devops_agent(_state(tmp_path, list(self.MESSAGES)))
        assert (tmp_path / "Dockerfile").exists()
        assert not (tmp_path / "install.sh").exists()

    def test_lone_fence_salvaged_as_dockerfile(self, tmp_path, monkeypatch):
        content = "Here is the container setup:\n```dockerfile\nFROM python:3.12\n```"
        monkeypatch.setattr(specialists, "devops_llm", self._mock_llm(content))
        devops_agent(_state(tmp_path, list(self.MESSAGES)))
        assert (tmp_path / "Dockerfile").read_text(encoding="utf-8") == "FROM python:3.12\n"

    def test_unparseable_output_writes_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(specialists, "devops_llm",
                            self._mock_llm("I could not produce files, sorry."))
        result = devops_agent(_state(tmp_path, list(self.MESSAGES)))
        assert not (tmp_path / "Dockerfile").exists()
        assert "none" in result["messages"][0].content

    def test_model_override_bypasses_module_handle(self, tmp_path, monkeypatch):
        override_llm = self._mock_llm("FILE: Dockerfile\n```\nFROM y\n```\n")
        module_llm = self._mock_llm("unused")
        monkeypatch.setattr(specialists, "devops_llm", module_llm)
        monkeypatch.setattr(specialists, "get_model",
                            MagicMock(return_value=override_llm))

        state = _state(tmp_path, list(self.MESSAGES))
        state["model_overrides"] = {"devops_agent": "ollama/codestral"}
        devops_agent(state)

        override_llm.invoke.assert_called_once()
        module_llm.invoke.assert_not_called()


class TestDocsAgent:
    MESSAGES = TestDevopsAgent.MESSAGES

    def test_writes_readme(self, tmp_path, monkeypatch):
        llm = MagicMock()
        llm.invoke.return_value = AIMessage(content="# My Project\n\nUsage...")
        monkeypatch.setattr(specialists, "docs_llm", llm)
        result = docs_agent(_state(tmp_path, list(self.MESSAGES)))
        assert (tmp_path / "README.md").read_text(encoding="utf-8").startswith("# My Project")
        assert result["next_agent"] == "FINISH"
        assert "[DOCS]" in result["messages"][0].content

    def test_unfences_wrapped_markdown(self, tmp_path, monkeypatch):
        llm = MagicMock()
        llm.invoke.return_value = AIMessage(content="```markdown\n# Wrapped\n```")
        monkeypatch.setattr(specialists, "docs_llm", llm)
        docs_agent(_state(tmp_path, list(self.MESSAGES)))
        readme = (tmp_path / "README.md").read_text(encoding="utf-8")
        assert readme.strip() == "# Wrapped"


class TestResolveSpecialists:
    def test_none_uses_config_default(self):
        assert _resolve_specialists(None) == (
            "security_agent", "devops_agent", "docs_agent"
        )

    def test_short_names_accepted(self):
        assert _resolve_specialists(["security", "docs"]) == (
            "security_agent", "docs_agent"
        )

    def test_canonical_order_enforced(self):
        assert _resolve_specialists(["docs_agent", "security_agent"]) == (
            "security_agent", "docs_agent"
        )

    def test_empty_disables_chain(self):
        assert _resolve_specialists([]) == ()

    def test_unknown_names_ignored(self):
        assert _resolve_specialists(["banana", "devops"]) == ("devops_agent",)

    def test_config_driven_selection(self):
        config._CACHED = settings_with(pipeline={"specialists": ["docs"]})
        assert _resolve_specialists(None) == ("docs_agent",)
