"""
Integration tests that exercise the REAL compiled LangGraph (no _graph mock),
the spec-cache paths of run_pipeline, and the regression fixes from the
adversarial review: absolute/collision-proof project dirs, subprocess
PYTHONPATH resolution, verdict-driven event shapes, and override validation.
"""
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import AIMessage

import config
import pipeline
import specialists
from spec_cache import load_cached_spec, save_spec

from tests.conftest import settings_with


APPROVE_SPEC = AIMessage(content="APPROVED: solid spec.\nVERDICT: APPROVED")
REJECT_SPEC  = AIMessage(content="REJECTED: missing error handling.\nVERDICT: REJECTED")
ENGINEER_MSG = AIMessage(content=(
    "APPROVED: fine\n"
    "```python\ndef test_ok():\n    assert True\n```\n"
    "VERDICT: APPROVED"
))


def _mock_llm(*responses):
    llm = MagicMock()
    if len(responses) == 1:
        llm.invoke.return_value = responses[0]
    else:
        llm.invoke.side_effect = list(responses)
    return llm


@pytest.fixture
def swarm(monkeypatch, tmp_path):
    """Patch every LLM seam + scanners, chdir to tmp; yields the event list."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pipeline, "opus", _mock_llm(APPROVE_SPEC))
    monkeypatch.setattr(pipeline, "sonnet", _mock_llm(ENGINEER_MSG))
    monkeypatch.setattr(specialists, "devops_llm", _mock_llm(
        AIMessage(content="FILE: Dockerfile\n```dockerfile\nFROM python:3.12-slim\n```")
    ))
    monkeypatch.setattr(specialists, "docs_llm",
                        _mock_llm(AIMessage(content="# Generated Readme")))
    # Hermetic security scan (CLEAN) — never touches real bandit/safety.
    monkeypatch.setattr(specialists, "_run_tool",
                        lambda cmd, cwd, timeout: (True, '{"results": []}', ""))
    monkeypatch.setattr(pipeline, "publish_pr", MagicMock(return_value=None))
    events: list[dict] = []
    yield events


class TestRealGraphWiring:
    """Runs the actual compiled graph — only the LLM handles are mocked."""

    def test_full_default_chain_in_order(self, swarm):
        project_dir = pipeline.run_pipeline("Build a tiny module",
                                            on_event=swarm.append)

        started = [e["node"] for e in swarm if e.get("status") == "started"]
        assert started == [
            "spec_writer", "spec_auditor", "qa_engineer", "coder",
            "test_runner", "code_auditor",
            "security_agent", "devops_agent", "docs_agent",
        ]
        # test_runner really ran pytest against the generated code.
        results = (project_dir / "audit" / "test_results.txt").read_text(
            encoding="utf-8")
        assert results.startswith("PASSED")
        # Specialist artifacts landed.
        assert (project_dir / "Dockerfile").exists()
        assert (project_dir / "README.md").exists()
        assert (project_dir / "audit" / "security_report.md").exists()
        assert swarm[-1] == {"node": "pipeline", "status": "completed",
                             "files": [], "cost_usd": 0}

    def test_spec_rejection_loops_back_to_writer(self, swarm):
        pipeline.opus.invoke.side_effect = [
            AIMessage(content="# Spec v1"), REJECT_SPEC,
            AIMessage(content="# Spec v2"), APPROVE_SPEC,
        ]
        pipeline.run_pipeline("Build a tiny module", on_event=swarm.append)

        started = [e["node"] for e in swarm if e.get("status") == "started"]
        assert started[:4] == ["spec_writer", "spec_auditor",
                               "spec_writer", "spec_auditor"]
        rejects = [e for e in swarm
                   if e.get("node") == "spec_auditor" and e.get("next")]
        assert rejects[0]["next"] == "spec_writer"   # drives the UI red arrow
        assert rejects[1]["next"] == "qa_engineer"

    def test_agents_none_runs_core_six_only(self, swarm):
        pipeline.run_pipeline("Build a tiny module", agents=[],
                              on_event=swarm.append)
        started = [e["node"] for e in swarm if e.get("status") == "started"]
        assert started == ["spec_writer", "spec_auditor", "qa_engineer",
                           "coder", "test_runner", "code_auditor"]

    def test_spec_cache_hit_skips_architects(self, swarm, monkeypatch):
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "1")
        config.reload_settings()
        save_spec("Build a tiny module", "# CACHED SPEC", ".spec_cache")

        project_dir = pipeline.run_pipeline("Build a tiny module",
                                            on_event=swarm.append)

        started = [e["node"] for e in swarm if e.get("status") == "started"]
        assert started[0] == "qa_engineer"
        assert "spec_writer" not in started and "spec_auditor" not in started
        pipeline.opus.invoke.assert_not_called()
        hits = [e for e in swarm if e.get("node") == "spec_cache"]
        assert hits and hits[0]["status"] == "hit"
        assert (project_dir / "spec.md").read_text(encoding="utf-8") == "# CACHED SPEC"


class TestSpecCachePersistence:
    def test_approved_run_populates_cache(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "1")
        config.reload_settings()

        def stream(state):
            proj = Path(state["project_dir"])
            (proj / "spec.md").write_text("# THE SPEC", encoding="utf-8")
            (proj / "audit").mkdir(exist_ok=True)
            (proj / "audit" / "spec_review.md").write_text(
                "APPROVED: good\nVERDICT: APPROVED", encoding="utf-8")
            return iter([])

        with patch("pipeline._graph") as mock_graph, \
             patch("pipeline.publish_pr", return_value=None):
            mock_graph.stream.side_effect = stream
            pipeline.run_pipeline("Build cached thing")

        assert load_cached_spec("Build cached thing", ".spec_cache") == "# THE SPEC"

    def test_rejected_spec_is_not_cached(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "1")
        config.reload_settings()

        def stream(state):
            proj = Path(state["project_dir"])
            (proj / "spec.md").write_text("# SPEC", encoding="utf-8")
            (proj / "audit").mkdir(exist_ok=True)
            (proj / "audit" / "spec_review.md").write_text(
                "Hard stop.\nVERDICT: NOT APPROVED", encoding="utf-8")
            return iter([])

        with patch("pipeline._graph") as mock_graph, \
             patch("pipeline.publish_pr", return_value=None):
            mock_graph.stream.side_effect = stream
            pipeline.run_pipeline("Build rejected thing")

        assert load_cached_spec("Build rejected thing", ".spec_cache") is None

    def test_repo_runs_never_touch_the_cache(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "1")
        config.reload_settings()

        with patch("pipeline._graph") as mock_graph, \
             patch("pipeline.publish_pr", return_value=None), \
             patch("pipeline.clone_if_url", return_value=(str(tmp_path), None)), \
             patch("pipeline.summarize_repo", return_value="ctx"), \
             patch("pipeline.load_cached_spec") as mock_load:
            mock_graph.stream.return_value = iter([])
            pipeline.run_pipeline("Add feature", repo_path=str(tmp_path))
        mock_load.assert_not_called()


class TestTestRunnerSubprocessPath:
    def test_relative_project_dir_still_imports_generated_src(self, tmp_path,
                                                              monkeypatch):
        """Regression: relative PYTHONPATH used to double-resolve against the
        child's cwd, making generated code unimportable in real runs."""
        monkeypatch.chdir(tmp_path)
        proj = Path("projects") / "run1"
        (proj / "src").mkdir(parents=True)
        (proj / "tests").mkdir()
        (proj / "src" / "main.py").write_text("VALUE = 42\n", encoding="utf-8")
        (proj / "tests" / "test_main.py").write_text(
            "import main\n\ndef test_value():\n    assert main.VALUE == 42\n",
            encoding="utf-8",
        )
        result = pipeline.test_runner(
            {"messages": [], "next_agent": "", "project_dir": str(proj),
             "model_overrides": {}}
        )
        assert result["messages"][0].content.startswith("[TEST_RESULTS]\nPASSED")


class TestUniqueProjectDir:
    def test_returns_absolute_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = pipeline._unique_project_dir(Path("projects") / "x-y")
        assert result.is_absolute()
        assert result.exists()

    def test_collision_gets_suffix(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        first  = pipeline._unique_project_dir(Path("projects") / "same-slug")
        second = pipeline._unique_project_dir(Path("projects") / "same-slug")
        third  = pipeline._unique_project_dir(Path("projects") / "same-slug")
        assert first.name == "same-slug"
        assert second.name == "same-slug-2"
        assert third.name == "same-slug-3"


class TestEventContract:
    def test_next_field_mirrors_verdict_routing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        events = []
        with patch("pipeline._graph") as mock_graph, \
             patch("pipeline.publish_pr", return_value=None):
            mock_graph.stream.return_value = [
                {"spec_auditor": {"next_agent": "spec_writer"}},
                {"code_auditor": {"next_agent": "coder"}},
                {"spec_writer": {}},
            ]
            pipeline.run_pipeline("Build events", on_event=events.append)

        by_node = {e["node"]: e for e in events if e.get("status") == "done"
                   and e["node"] != "pipeline"}
        assert by_node["spec_auditor"]["next"] == "spec_writer"
        assert by_node["code_auditor"]["next"] == "coder"
        assert "next" not in by_node["spec_writer"]

    def test_broken_on_event_never_kills_the_run(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        def broken(event):
            raise RuntimeError("UI went away")

        with patch("pipeline._graph") as mock_graph, \
             patch("pipeline.publish_pr", return_value=None):
            mock_graph.stream.return_value = [{"spec_writer": {}}]
            project_dir = pipeline.run_pipeline("Build resilient",
                                                on_event=broken)
        assert project_dir.exists()


class TestOverrideValidation:
    def test_short_names_normalised(self):
        assert pipeline.normalize_model_overrides(
            {"devops": "ollama/x", "Coder": "groq/y"}
        ) == {"devops_agent": "ollama/x", "coder": "groq/y"}

    def test_unknown_agent_rejected(self):
        with pytest.raises(ValueError, match="bogus"):
            pipeline.normalize_model_overrides({"bogus": "ollama/x"})

    def test_security_agent_takes_no_model(self):
        with pytest.raises(ValueError, match="security_agent"):
            pipeline.normalize_model_overrides({"security": "ollama/x"})

    def test_malformed_config_spec_fails_before_any_llm_call(self, tmp_path,
                                                             monkeypatch):
        monkeypatch.chdir(tmp_path)
        config._CACHED = settings_with(agents={"coder": "codestral"})  # no '/'
        with patch("pipeline._graph") as mock_graph:
            with pytest.raises(ValueError, match="coder"):
                pipeline.run_pipeline("Build broken config")
            mock_graph.stream.assert_not_called()
        assert not any(Path(tmp_path / "projects").glob("*")) \
            if (tmp_path / "projects").exists() else True


class TestSpecialistsStringConfig:
    def test_bare_string_yaml_value_resolved(self):
        config._CACHED = settings_with(pipeline={"specialists": "security_agent"})
        assert pipeline._resolve_specialists(None) == ("security_agent",)

    def test_comma_string_yaml_value_resolved(self):
        config._CACHED = settings_with(pipeline={"specialists": "security, docs"})
        assert pipeline._resolve_specialists(None) == ("security_agent",
                                                       "docs_agent")


class TestComputeDiffsEncoding:
    def test_non_utf8_original_does_not_crash(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "main.py").write_bytes(b"# caf\xe9 legacy\nOLD = 1\n")  # latin-1
        project = tmp_path / "project"
        (project / "src").mkdir(parents=True)
        (project / "src" / "main.py").write_text("NEW = 2\n", encoding="utf-8")

        pipeline._compute_diffs(project, str(repo))   # must not raise

        diff = project / "audit" / "diffs" / "main.py.diff"
        assert diff.exists()
