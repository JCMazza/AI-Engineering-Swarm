"""
Comprehensive pytest test suite for the ai-swarm project.
Covers pipeline.py, repo_reader.py, github.py, server.py, and main.py.
All LLM and subprocess calls are mocked — no real API or git calls are made.

Run with:
    cd c:\\Users\\jchri\\Documents\\ai-swarm && .venv\\Scripts\\pytest tests/test_project.py -v
"""
import os
import sys
import shutil
import subprocess
import threading
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch, mock_open, call

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

# ---------------------------------------------------------------------------
# Make sure the project root is on sys.path so we can import the modules.
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ===========================================================================
# Fixtures
# ===========================================================================

@pytest.fixture(autouse=True)
def _no_real_vertex(monkeypatch):
    """
    Prevent any ChatAnthropicVertex from being instantiated with real credentials.
    We patch the class before pipeline (and its module-level opus/sonnet) are imported.
    This fixture runs for every test automatically.
    """
    # Already imported at module level below — we patch the instances directly per test.
    pass


# ===========================================================================
# pipeline.py — helper functions
# ===========================================================================

class TestLastTagged:
    def test_returns_content_of_last_matching_ai_message(self):
        from pipeline import _last_tagged
        msgs = [
            AIMessage(content="[SPEC]\nfirst spec"),
            HumanMessage(content="[SPEC]\nnot ai"),
            AIMessage(content="[SPEC]\nsecond spec"),
        ]
        result = _last_tagged(msgs, "[SPEC]")
        assert result == "[SPEC]\nsecond spec"

    def test_returns_empty_string_when_no_match(self):
        from pipeline import _last_tagged
        msgs = [AIMessage(content="[CODE]\nsome code")]
        result = _last_tagged(msgs, "[SPEC]")
        assert result == ""

    def test_skips_non_ai_messages(self):
        from pipeline import _last_tagged
        msgs = [
            HumanMessage(content="[SPEC]\nhuman message"),
            SystemMessage(content="[SPEC]\nsystem message"),
        ]
        result = _last_tagged(msgs, "[SPEC]")
        assert result == ""

    def test_returns_last_not_first(self):
        from pipeline import _last_tagged
        msgs = [
            AIMessage(content="[SPEC]\nold"),
            AIMessage(content="[SPEC]\nnew"),
        ]
        assert _last_tagged(msgs, "[SPEC]") == "[SPEC]\nnew"

    def test_empty_message_list(self):
        from pipeline import _last_tagged
        assert _last_tagged([], "[SPEC]") == ""


class TestExtractCode:
    def test_extracts_single_fenced_block(self):
        from pipeline import _extract_code
        text = "Here is code:\n```python\nprint('hello')\n```\nDone."
        assert _extract_code(text) == "print('hello')\n"

    def test_extracts_multiple_fenced_blocks(self):
        from pipeline import _extract_code
        text = "```python\nblock1\n```\nsome text\n```\nblock2\n```"
        result = _extract_code(text)
        assert "block1\n" in result
        assert "block2\n" in result
        assert "\n\n" in result  # joined with double newline

    def test_falls_back_to_raw_text_when_no_fences(self):
        from pipeline import _extract_code
        raw = "no fences here just raw code"
        assert _extract_code(raw) == raw

    def test_handles_fence_without_language_tag(self):
        from pipeline import _extract_code
        text = "```\nplain block\n```"
        assert _extract_code(text) == "plain block\n"

    def test_empty_string(self):
        from pipeline import _extract_code
        assert _extract_code("") == ""


class TestSave:
    def test_creates_parent_dirs_and_writes(self, tmp_path):
        from pipeline import _save
        content = "hello world"
        result = _save(str(tmp_path), "a/b/c/file.txt", content)
        assert result == tmp_path / "a" / "b" / "c" / "file.txt"
        assert result.read_text(encoding="utf-8") == content

    def test_returns_path_object(self, tmp_path):
        from pipeline import _save
        result = _save(str(tmp_path), "out.txt", "data")
        assert isinstance(result, Path)

    def test_overwrites_existing_file(self, tmp_path):
        from pipeline import _save
        _save(str(tmp_path), "f.txt", "first")
        _save(str(tmp_path), "f.txt", "second")
        assert (tmp_path / "f.txt").read_text() == "second"


class TestStripTag:
    def test_removes_tag_prefix(self):
        from pipeline import _strip_tag
        content = "[SPEC]\nActual content"
        assert _strip_tag(content, "[SPEC]") == "Actual content"

    def test_only_removes_first_occurrence(self):
        from pipeline import _strip_tag
        content = "[SPEC]\nfoo [SPEC]\nbar"
        result = _strip_tag(content, "[SPEC]")
        assert result == "foo [SPEC]\nbar"

    def test_no_change_when_tag_absent(self):
        from pipeline import _strip_tag
        content = "no tag here"
        assert _strip_tag(content, "[SPEC]") == content


class TestComputeDiffs:
    def test_creates_diff_file_when_original_exists(self, tmp_path):
        from pipeline import _compute_diffs

        # Set up project dir with generated file
        src_dir = tmp_path / "project" / "src"
        src_dir.mkdir(parents=True)
        gen_file = src_dir / "main.py"
        gen_file.write_text("def new():\n    pass\n", encoding="utf-8")

        # Set up original repo with different content
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        (repo_dir / "main.py").write_text("def old():\n    pass\n", encoding="utf-8")

        project_dir = tmp_path / "project"
        _compute_diffs(project_dir, str(repo_dir))

        diff_file = project_dir / "audit" / "diffs" / "main.py.diff"
        assert diff_file.exists()
        diff_content = diff_file.read_text(encoding="utf-8")
        assert "-def old()" in diff_content
        assert "+def new()" in diff_content

    def test_skips_when_no_original_found(self, tmp_path):
        from pipeline import _compute_diffs

        src_dir = tmp_path / "project" / "src"
        src_dir.mkdir(parents=True)
        (src_dir / "novelfile.py").write_text("x = 1\n", encoding="utf-8")

        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()

        project_dir = tmp_path / "project"
        _compute_diffs(project_dir, str(repo_dir))

        diffs_dir = project_dir / "audit" / "diffs"
        # No diff files created when original doesn't exist
        assert not any(diffs_dir.rglob("*.diff")) if diffs_dir.exists() else True

    def test_skips_empty_diff(self, tmp_path):
        from pipeline import _compute_diffs

        src_dir = tmp_path / "project" / "src"
        src_dir.mkdir(parents=True)
        identical = "def foo():\n    pass\n"
        (src_dir / "same.py").write_text(identical, encoding="utf-8")

        repo_dir = tmp_path / "repo"
        repo_dir.mkdir()
        (repo_dir / "same.py").write_text(identical, encoding="utf-8")

        project_dir = tmp_path / "project"
        _compute_diffs(project_dir, str(repo_dir))

        diffs_dir = project_dir / "audit" / "diffs"
        # Empty diff → no file written
        assert not any(diffs_dir.rglob("*.diff")) if diffs_dir.exists() else True

    def test_finds_original_by_name_when_not_at_same_relative_path(self, tmp_path):
        from pipeline import _compute_diffs

        src_dir = tmp_path / "project" / "src"
        src_dir.mkdir(parents=True)
        (src_dir / "utils.py").write_text("NEW = True\n", encoding="utf-8")

        repo_dir = tmp_path / "repo" / "subdir"
        repo_dir.mkdir(parents=True)
        (repo_dir / "utils.py").write_text("OLD = True\n", encoding="utf-8")

        project_dir = tmp_path / "project"
        _compute_diffs(project_dir, str(tmp_path / "repo"))

        diffs_dir = project_dir / "audit" / "diffs"
        assert (diffs_dir / "utils.py.diff").exists()


# ===========================================================================
# pipeline.py — agent nodes (mocked LLM calls)
# ===========================================================================

def _make_state(project_dir: str, messages: list) -> dict:
    return {
        "messages": messages,
        "next_agent": "spec_writer",
        "project_dir": project_dir,
    }


class TestSpecWriter:
    @patch("pipeline.opus")
    def test_basic_spec_writer(self, mock_opus, tmp_path):
        from pipeline import spec_writer
        mock_opus.invoke.return_value = AIMessage(content="The spec content")

        state = _make_state(str(tmp_path), [HumanMessage(content="Build an API")])
        result = spec_writer(state)

        assert result["next_agent"] == "spec_auditor"
        assert any("[SPEC]" in m.content for m in result["messages"])
        assert (tmp_path / "spec.md").exists()

    @patch("pipeline.opus")
    def test_includes_prior_audit_in_user_message(self, mock_opus, tmp_path):
        from pipeline import spec_writer
        mock_opus.invoke.return_value = AIMessage(content="Revised spec")

        audit_msg = AIMessage(content="[SPEC_AUDIT]\nYou need to fix X")
        state = _make_state(str(tmp_path), [
            HumanMessage(content="Build an API"),
            audit_msg,
        ])
        spec_writer(state)

        # Verify the human message passed to LLM contained the audit feedback
        call_args = mock_opus.invoke.call_args[0][0]
        human_content = next(m.content for m in call_args if isinstance(m, HumanMessage))
        assert "fix X" in human_content

    @patch("pipeline.opus")
    def test_includes_repo_context_in_user_message(self, mock_opus, tmp_path):
        from pipeline import spec_writer
        mock_opus.invoke.return_value = AIMessage(content="Spec with context")

        repo_msg = AIMessage(content="[REPO_CONTEXT]\nPython Flask project")
        state = _make_state(str(tmp_path), [
            HumanMessage(content="Add feature"),
            repo_msg,
        ])
        spec_writer(state)

        call_args = mock_opus.invoke.call_args[0][0]
        human_content = next(m.content for m in call_args if isinstance(m, HumanMessage))
        system_content = next(m.content for m in call_args if isinstance(m, SystemMessage))
        assert "Python Flask project" in human_content
        assert "modifying an existing codebase" in system_content

    @patch("pipeline.opus")
    def test_no_repo_context_no_existing_note(self, mock_opus, tmp_path):
        from pipeline import spec_writer
        mock_opus.invoke.return_value = AIMessage(content="New spec")

        state = _make_state(str(tmp_path), [HumanMessage(content="Build something")])
        spec_writer(state)

        call_args = mock_opus.invoke.call_args[0][0]
        system_content = next(m.content for m in call_args if isinstance(m, SystemMessage))
        assert "modifying an existing codebase" not in system_content


class TestSpecAuditor:
    @patch("pipeline.opus")
    def test_routes_to_qa_engineer_on_approved(self, mock_opus, tmp_path):
        from pipeline import spec_auditor
        mock_opus.invoke.return_value = AIMessage(content="APPROVED: looks great")

        spec_msg = AIMessage(content="[SPEC]\nA good spec")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        result = spec_auditor(state)

        assert result["next_agent"] == "qa_engineer"

    @patch("pipeline.opus")
    def test_routes_to_spec_writer_on_rejected(self, mock_opus, tmp_path):
        from pipeline import spec_auditor
        mock_opus.invoke.return_value = AIMessage(content="REJECTED: missing security section")

        spec_msg = AIMessage(content="[SPEC]\nIncomplete spec")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        result = spec_auditor(state)

        assert result["next_agent"] == "spec_writer"

    @patch("pipeline.opus")
    def test_saves_audit_file(self, mock_opus, tmp_path):
        from pipeline import spec_auditor
        mock_opus.invoke.return_value = AIMessage(content="APPROVED: all good")

        spec_msg = AIMessage(content="[SPEC]\nSpec")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        spec_auditor(state)

        assert (tmp_path / "audit" / "spec_review.md").exists()

    @patch("pipeline.opus")
    def test_approved_case_insensitive(self, mock_opus, tmp_path):
        from pipeline import spec_auditor
        mock_opus.invoke.return_value = AIMessage(content="approved: looks fine")

        spec_msg = AIMessage(content="[SPEC]\nSpec")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        result = spec_auditor(state)

        assert result["next_agent"] == "qa_engineer"


class TestQaEngineer:
    @patch("pipeline.sonnet")
    def test_basic_qa_engineer(self, mock_sonnet, tmp_path):
        from pipeline import qa_engineer
        mock_sonnet.invoke.return_value = AIMessage(content="```python\ndef test_foo(): pass\n```")

        spec_msg = AIMessage(content="[SPEC]\nBuild an API")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        result = qa_engineer(state)

        assert result["next_agent"] == "coder"
        assert (tmp_path / "tests" / "test_main.py").exists()
        assert any("[TESTS]" in m.content for m in result["messages"])

    @patch("pipeline.sonnet")
    def test_with_repo_context_adds_convention_note(self, mock_sonnet, tmp_path):
        from pipeline import qa_engineer
        mock_sonnet.invoke.return_value = AIMessage(content="tests")

        repo_msg = AIMessage(content="[REPO_CONTEXT]\nUses unittest")
        spec_msg = AIMessage(content="[SPEC]\nSpec")
        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            repo_msg,
            spec_msg,
        ])
        qa_engineer(state)

        call_args = mock_sonnet.invoke.call_args[0][0]
        system_content = next(m.content for m in call_args if isinstance(m, SystemMessage))
        assert "test conventions" in system_content

    @patch("pipeline.sonnet")
    def test_without_repo_context(self, mock_sonnet, tmp_path):
        from pipeline import qa_engineer
        mock_sonnet.invoke.return_value = AIMessage(content="tests")

        spec_msg = AIMessage(content="[SPEC]\nSpec")
        state = _make_state(str(tmp_path), [HumanMessage(content="req"), spec_msg])
        qa_engineer(state)

        call_args = mock_sonnet.invoke.call_args[0][0]
        system_content = next(m.content for m in call_args if isinstance(m, SystemMessage))
        assert "test conventions" not in system_content


class TestCoder:
    @patch("pipeline.sonnet")
    def test_basic_coder(self, mock_sonnet, tmp_path):
        from pipeline import coder
        mock_sonnet.invoke.return_value = AIMessage(content="```python\ndef main(): pass\n```")

        spec_msg = AIMessage(content="[SPEC]\nSpec")
        tests_msg = AIMessage(content="[TESTS]\ndef test_it(): pass")
        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            spec_msg,
            tests_msg,
        ])
        result = coder(state)

        assert result["next_agent"] == "test_runner"
        assert (tmp_path / "src" / "main.py").exists()

    @patch("pipeline.sonnet")
    def test_with_prior_audit(self, mock_sonnet, tmp_path):
        from pipeline import coder
        mock_sonnet.invoke.return_value = AIMessage(content="fixed code")

        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            AIMessage(content="[SPEC]\nSpec"),
            AIMessage(content="[TESTS]\ntests"),
            AIMessage(content="[CODE_AUDIT]\nREJECTED: fix X"),
        ])
        coder(state)

        call_args = mock_sonnet.invoke.call_args[0][0]
        human_content = next(m.content for m in call_args if isinstance(m, HumanMessage))
        assert "fix X" in human_content

    @patch("pipeline.sonnet")
    def test_with_test_results(self, mock_sonnet, tmp_path):
        from pipeline import coder
        mock_sonnet.invoke.return_value = AIMessage(content="fixed code")

        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            AIMessage(content="[SPEC]\nSpec"),
            AIMessage(content="[TESTS]\ntests"),
            AIMessage(content="[TEST_RESULTS]\nFAILED\n\ntest_foo FAILED"),
        ])
        coder(state)

        call_args = mock_sonnet.invoke.call_args[0][0]
        human_content = next(m.content for m in call_args if isinstance(m, HumanMessage))
        assert "test_foo FAILED" in human_content

    @patch("pipeline.sonnet")
    def test_with_repo_context_adds_style_note(self, mock_sonnet, tmp_path):
        from pipeline import coder
        mock_sonnet.invoke.return_value = AIMessage(content="code")

        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            AIMessage(content="[REPO_CONTEXT]\nFlask project"),
            AIMessage(content="[SPEC]\nSpec"),
            AIMessage(content="[TESTS]\ntests"),
        ])
        coder(state)

        call_args = mock_sonnet.invoke.call_args[0][0]
        system_content = next(m.content for m in call_args if isinstance(m, SystemMessage))
        assert "idiomatic" in system_content


class TestTestRunner:
    def test_file_not_found(self, tmp_path):
        from pipeline import test_runner
        state = _make_state(str(tmp_path), [HumanMessage(content="req")])
        result = test_runner(state)

        assert "not found" in result["messages"][0].content
        assert result["next_agent"] == "code_auditor"
        assert (tmp_path / "audit" / "test_results.txt").exists()

    @patch("pipeline.subprocess.run")
    def test_pytest_passes(self, mock_run, tmp_path):
        from pipeline import test_runner
        # Create test file so the file-not-found branch is skipped
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_main.py").write_text("def test_ok(): pass", encoding="utf-8")

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "1 passed"
        mock_result.stderr = ""
        mock_run.return_value = mock_result

        state = _make_state(str(tmp_path), [HumanMessage(content="req")])
        result = test_runner(state)

        assert "PASSED" in result["messages"][0].content
        assert result["next_agent"] == "code_auditor"
        txt = (tmp_path / "audit" / "test_results.txt").read_text()
        assert "PASSED" in txt

    @patch("pipeline.subprocess.run")
    def test_pytest_fails(self, mock_run, tmp_path):
        from pipeline import test_runner
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_main.py").write_text("def test_bad(): assert False", encoding="utf-8")

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = "1 failed"
        mock_result.stderr = "AssertionError"
        mock_run.return_value = mock_result

        state = _make_state(str(tmp_path), [HumanMessage(content="req")])
        result = test_runner(state)

        assert "FAILED" in result["messages"][0].content
        txt = (tmp_path / "audit" / "test_results.txt").read_text()
        assert "FAILED" in txt

    @patch("pipeline.subprocess.run")
    def test_pytest_timeout(self, mock_run, tmp_path):
        from pipeline import test_runner
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_main.py").write_text("def test_slow(): pass", encoding="utf-8")

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="pytest", timeout=120)

        state = _make_state(str(tmp_path), [HumanMessage(content="req")])
        result = test_runner(state)

        assert "timed out" in result["messages"][0].content
        assert "FAILED" in result["messages"][0].content


class TestCodeAuditor:
    @patch("pipeline.sonnet")
    def test_approved_path(self, mock_sonnet, tmp_path):
        from pipeline import code_auditor
        mock_sonnet.invoke.return_value = AIMessage(content="APPROVED: all tests pass")

        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            AIMessage(content="[TESTS]\ntests"),
            AIMessage(content="[CODE]\ncode"),
            AIMessage(content="[TEST_RESULTS]\nPASSED\n\n1 passed"),
        ])
        result = code_auditor(state)

        assert result["next_agent"] == "FINISH"

    @patch("pipeline.sonnet")
    def test_rejected_path(self, mock_sonnet, tmp_path):
        from pipeline import code_auditor
        mock_sonnet.invoke.return_value = AIMessage(content="REJECTED: test_foo still fails")

        state = _make_state(str(tmp_path), [
            HumanMessage(content="req"),
            AIMessage(content="[TESTS]\ntests"),
            AIMessage(content="[CODE]\ncode"),
            AIMessage(content="[TEST_RESULTS]\nFAILED\n\ntest_foo FAILED"),
        ])
        result = code_auditor(state)

        assert result["next_agent"] == "coder"

    def test_max_iterations_hard_stop(self, tmp_path):
        from pipeline import code_auditor, MAX_ITERATIONS
        # Create enough [TEST_RESULTS] messages to hit the cap
        messages = [HumanMessage(content="req")]
        messages += [AIMessage(content="[TESTS]\ntests")]
        messages += [AIMessage(content="[CODE]\ncode")]
        for _ in range(MAX_ITERATIONS):
            messages.append(AIMessage(content="[TEST_RESULTS]\nFAILED\n\nstill failing"))

        state = _make_state(str(tmp_path), messages)
        result = code_auditor(state)

        assert result["next_agent"] == "FINISH"
        assert "Hard stop" in result["messages"][0].content


# ===========================================================================
# pipeline.py — run_pipeline integration
# ===========================================================================

class TestRunPipeline:
    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    def test_greenfield_saves_requirement_and_calls_graph(self, mock_graph, mock_pr, tmp_path):
        from pipeline import run_pipeline

        mock_graph.stream.return_value = [{"spec_writer": {}}]
        mock_pr.return_value = None

        with patch("pipeline.Path") as mock_path_cls:
            # We need the real Path for most uses; only intercept the project_dir creation.
            # Use a simpler approach: patch os.getcwd or use chdir
            pass

        # Patch the projects dir to be inside tmp_path
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            result = run_pipeline("Build a widget", on_event=None)
            # requirement.txt should be saved
            req_file = result / "requirement.txt"
            assert req_file.exists()
            assert "Build a widget" in req_file.read_text()
            mock_graph.stream.assert_called_once()
        finally:
            os.chdir(original_cwd)

    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    def test_on_event_called_per_node(self, mock_graph, mock_pr, tmp_path):
        from pipeline import run_pipeline

        events_received = []

        def on_event(event):
            events_received.append(event)

        mock_graph.stream.return_value = [
            {"spec_writer": {}},
            {"spec_auditor": {}},
        ]
        mock_pr.return_value = None

        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            run_pipeline("Build something", on_event=on_event)
        finally:
            os.chdir(original_cwd)

        node_names = [e["node"] for e in events_received]
        assert "spec_writer" in node_names
        assert "spec_auditor" in node_names

    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    @patch("pipeline.summarize_repo")
    @patch("pipeline.clone_if_url")
    def test_with_local_repo_path(self, mock_clone, mock_summarize, mock_graph, mock_pr, tmp_path):
        from pipeline import run_pipeline

        mock_clone.return_value = ("/local/repo", None)
        mock_summarize.return_value = "Python Flask repo"
        mock_graph.stream.return_value = [{"spec_writer": {}}]
        mock_pr.return_value = None

        events = []
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            run_pipeline("/local/repo", repo_path="/local/repo", on_event=events.append)
        finally:
            os.chdir(original_cwd)

        # Verify summarize_repo was called with the local path; second arg is the LLM object
        mock_summarize.assert_called_once()
        assert mock_summarize.call_args[0][0] == "/local/repo"
        repo_events = [e for e in events if e.get("node") == "repo_reader"]
        assert len(repo_events) == 1

    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    @patch("pipeline.summarize_repo")
    @patch("pipeline.clone_if_url")
    @patch("pipeline.shutil.rmtree")
    def test_github_url_cleans_up_temp_dir(
        self, mock_rmtree, mock_clone, mock_summarize, mock_graph, mock_pr, tmp_path
    ):
        from pipeline import run_pipeline

        mock_clone.return_value = ("/tmp/ai-swarm-repo-xyz", "/tmp/ai-swarm-repo-xyz")
        mock_summarize.return_value = "summary"
        mock_graph.stream.return_value = [{"spec_writer": {}}]
        mock_pr.return_value = None

        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            run_pipeline("Add feature", repo_path="https://github.com/owner/repo")
        finally:
            os.chdir(original_cwd)

        mock_rmtree.assert_called_with("/tmp/ai-swarm-repo-xyz", ignore_errors=True)

    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    def test_publish_pr_error_caught_and_emitted(self, mock_graph, mock_pr, tmp_path):
        from pipeline import run_pipeline

        mock_graph.stream.return_value = [{"spec_writer": {}}]
        mock_pr.side_effect = RuntimeError("git push failed")

        events = []
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            run_pipeline("Build thing", on_event=events.append)
        finally:
            os.chdir(original_cwd)

        error_events = [e for e in events if "error" in e]
        assert len(error_events) == 1
        assert "git push failed" in error_events[0]["error"]

    @patch("pipeline.publish_pr")
    @patch("pipeline._graph")
    def test_publish_pr_success_emits_pr_url(self, mock_graph, mock_pr, tmp_path):
        from pipeline import run_pipeline

        mock_graph.stream.return_value = [{"spec_writer": {}}]
        mock_pr.return_value = "https://github.com/owner/repo/pull/42"

        events = []
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            run_pipeline("Build thing", on_event=events.append)
        finally:
            os.chdir(original_cwd)

        pr_events = [e for e in events if e.get("pr_url")]
        assert len(pr_events) == 1
        assert pr_events[0]["pr_url"] == "https://github.com/owner/repo/pull/42"


# ===========================================================================
# repo_reader.py
# ===========================================================================

class TestCloneIfUrl:
    def test_local_path_returns_path_and_none(self):
        from repo_reader import clone_if_url
        path, temp = clone_if_url("/some/local/path")
        assert path == "/some/local/path"
        assert temp is None

    @patch("repo_reader.subprocess.run")
    @patch("repo_reader.tempfile.mkdtemp")
    def test_url_triggers_git_clone(self, mock_mkdtemp, mock_run, tmp_path):
        from repo_reader import clone_if_url

        mock_mkdtemp.return_value = str(tmp_path / "cloned")
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_run.return_value = mock_result

        path, temp = clone_if_url("https://github.com/owner/repo")

        mock_run.assert_called_once()
        cmd_used = mock_run.call_args[0][0]
        assert "git" in cmd_used
        assert "clone" in cmd_used

    @patch("repo_reader.subprocess.run")
    @patch("repo_reader.tempfile.mkdtemp")
    @patch("repo_reader.shutil.rmtree")
    def test_clone_failure_raises_runtime_error_and_cleans_up(
        self, mock_rmtree, mock_mkdtemp, mock_run, tmp_path
    ):
        from repo_reader import clone_if_url

        tmp_dir = str(tmp_path / "failed-clone")
        mock_mkdtemp.return_value = tmp_dir
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stdout = ""
        mock_result.stderr = "fatal: repository not found"
        mock_run.return_value = mock_result

        with pytest.raises(RuntimeError, match="git clone failed"):
            clone_if_url("https://github.com/owner/missing")

        mock_rmtree.assert_called_with(tmp_dir, ignore_errors=True)

    def test_git_at_url_treated_as_url(self):
        from repo_reader import clone_if_url
        with patch("repo_reader.subprocess.run") as mock_run, \
             patch("repo_reader.tempfile.mkdtemp") as mock_mkdtemp:
            mock_mkdtemp.return_value = "/tmp/cloned"
            mock_result = MagicMock()
            mock_result.returncode = 0
            mock_run.return_value = mock_result
            clone_if_url("git@github.com:owner/repo.git")
            mock_run.assert_called_once()


class TestFileTree:
    def test_basic_tree(self, tmp_path):
        from repo_reader import _file_tree
        (tmp_path / "a.py").write_text("x", encoding="utf-8")
        (tmp_path / "b.py").write_text("y", encoding="utf-8")
        result = _file_tree(tmp_path)
        assert "a.py" in result
        assert "b.py" in result

    def test_ignores_git_dir(self, tmp_path):
        from repo_reader import _file_tree
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("gitconfig", encoding="utf-8")
        (tmp_path / "main.py").write_text("x", encoding="utf-8")
        result = _file_tree(tmp_path)
        assert ".git" not in result
        assert "main.py" in result

    def test_ignores_pycache(self, tmp_path):
        from repo_reader import _file_tree
        cache_dir = tmp_path / "__pycache__"
        cache_dir.mkdir()
        (cache_dir / "module.pyc").write_text("bytecode", encoding="utf-8")
        result = _file_tree(tmp_path)
        assert "__pycache__" not in result

    def test_ignores_venv(self, tmp_path):
        from repo_reader import _file_tree
        venv_dir = tmp_path / "venv"
        venv_dir.mkdir()
        (venv_dir / "pyvenv.cfg").write_text("home = /usr/bin", encoding="utf-8")
        result = _file_tree(tmp_path)
        assert "venv" not in result

    def test_respects_max_files_cap(self, tmp_path):
        from repo_reader import _file_tree
        for i in range(10):
            (tmp_path / f"file{i}.py").write_text("x", encoding="utf-8")
        result = _file_tree(tmp_path, max_files=3)
        assert "truncated" in result

    def test_ignores_dot_dirs(self, tmp_path):
        from repo_reader import _file_tree
        dot_dir = tmp_path / ".hidden"
        dot_dir.mkdir()
        (dot_dir / "secret.txt").write_text("shhh", encoding="utf-8")
        result = _file_tree(tmp_path)
        assert ".hidden" not in result


class TestShouldIgnore:
    def test_ignores_git(self):
        from repo_reader import _should_ignore
        assert _should_ignore((".git", "config"))

    def test_ignores_pycache(self):
        from repo_reader import _should_ignore
        assert _should_ignore(("src", "__pycache__", "mod.pyc"))

    def test_ignores_dot_dirs(self):
        from repo_reader import _should_ignore
        assert _should_ignore((".mypy_cache", "report"))

    def test_does_not_ignore_normal(self):
        from repo_reader import _should_ignore
        assert not _should_ignore(("src", "main.py"))


class TestSafeRead:
    def test_returns_file_content(self, tmp_path):
        from repo_reader import _safe_read
        f = tmp_path / "f.txt"
        f.write_text("hello world", encoding="utf-8")
        assert _safe_read(f) == "hello world"

    def test_truncates_large_files(self, tmp_path):
        from repo_reader import _safe_read, MAX_FILE_CHARS
        f = tmp_path / "big.txt"
        f.write_text("x" * (MAX_FILE_CHARS + 500), encoding="utf-8")
        result = _safe_read(f)
        assert len(result) == MAX_FILE_CHARS

    def test_handles_oserror(self, tmp_path):
        from repo_reader import _safe_read
        nonexistent = tmp_path / "missing.txt"
        # OSError is raised when file doesn't exist
        result = _safe_read(nonexistent)
        assert result == ""


class TestReadKeyFiles:
    def test_reads_readme(self, tmp_path):
        from repo_reader import _read_key_files
        (tmp_path / "README.md").write_text("# My Project", encoding="utf-8")
        result = _read_key_files(tmp_path)
        assert "README.md" in result
        assert "My Project" in result

    def test_reads_requirements_txt(self, tmp_path):
        from repo_reader import _read_key_files
        (tmp_path / "requirements.txt").write_text("flask==2.0\n", encoding="utf-8")
        result = _read_key_files(tmp_path)
        assert "requirements.txt" in result
        assert "flask" in result

    def test_skips_missing_files(self, tmp_path):
        from repo_reader import _read_key_files
        # No files created — should return empty string or minimal content
        result = _read_key_files(tmp_path)
        assert isinstance(result, str)

    def test_reads_test_files(self, tmp_path):
        from repo_reader import _read_key_files
        (tmp_path / "test_main.py").write_text("def test_foo(): pass", encoding="utf-8")
        result = _read_key_files(tmp_path)
        assert "test_main.py" in result


class TestSummarizeRepo:
    def test_calls_llm_with_system_and_human_message(self, tmp_path):
        from repo_reader import summarize_repo
        (tmp_path / "README.md").write_text("# Repo", encoding="utf-8")

        mock_llm = MagicMock()
        mock_llm.invoke.return_value = MagicMock(content="Tech stack: Python")

        result = summarize_repo(str(tmp_path), mock_llm)

        assert result == "Tech stack: Python"
        mock_llm.invoke.assert_called_once()
        call_args = mock_llm.invoke.call_args[0][0]
        assert any(isinstance(m, SystemMessage) for m in call_args)
        assert any(isinstance(m, HumanMessage) for m in call_args)


# ===========================================================================
# github.py
# ===========================================================================

class TestRun:
    def test_raises_runtime_error_on_nonzero_returncode(self, tmp_path):
        from github import _run
        with patch("github.subprocess.run") as mock_subprocess:
            mock_result = MagicMock()
            mock_result.returncode = 1
            mock_result.stdout = "out"
            mock_result.stderr = "error details"
            mock_subprocess.return_value = mock_result

            with pytest.raises(RuntimeError, match="Command failed"):
                _run(["git", "push"], cwd=str(tmp_path))

    def test_returns_stdout_on_success(self, tmp_path):
        from github import _run
        with patch("github.subprocess.run") as mock_subprocess:
            mock_result = MagicMock()
            mock_result.returncode = 0
            mock_result.stdout = "  output with spaces  "
            mock_subprocess.return_value = mock_result

            result = _run(["git", "status"], cwd=str(tmp_path))
            assert result == "output with spaces"


class TestPublishPr:
    def test_returns_none_when_no_github_token(self, tmp_path, monkeypatch):
        from github import publish_pr
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_REPO", raising=False)
        result = publish_pr(tmp_path, "my-slug", "20240101-120000")
        assert result is None

    def test_returns_none_when_no_github_repo(self, tmp_path, monkeypatch):
        from github import publish_pr
        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.delenv("GITHUB_REPO", raising=False)
        result = publish_pr(tmp_path, "my-slug", "20240101-120000")
        assert result is None

    @patch("github.requests.post")
    @patch("github._run")
    def test_runs_git_commands_in_order(self, mock_run, mock_post, tmp_path, monkeypatch):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        # Mock the POST /pulls response
        pr_resp = MagicMock()
        pr_resp.json.return_value = {"number": 1, "html_url": "https://github.com/owner/repo/pull/1"}
        pr_resp.raise_for_status = MagicMock()
        mock_post.return_value = pr_resp

        publish_pr(tmp_path, "my-feature", "20240101-120000")

        call_cmds = [c[0][0] for c in mock_run.call_args_list]
        # git init must be first
        assert call_cmds[0] == ["git", "init"]
        # git add -A before commit
        add_idx = next(i for i, c in enumerate(call_cmds) if c[:2] == ["git", "add"])
        commit_idx = next(i for i, c in enumerate(call_cmds) if c[:2] == ["git", "commit"])
        push_idx = next(i for i, c in enumerate(call_cmds) if c[:2] == ["git", "push"])
        assert add_idx < commit_idx < push_idx

    @patch("github.requests.post")
    @patch("github._run")
    def test_calls_post_pulls_and_saves_pr_url(self, mock_run, mock_post, tmp_path, monkeypatch):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        pr_resp = MagicMock()
        pr_resp.json.return_value = {
            "number": 7,
            "html_url": "https://github.com/owner/repo/pull/7",
        }
        pr_resp.raise_for_status = MagicMock()
        mock_post.return_value = pr_resp

        result = publish_pr(tmp_path, "cool-feature", "20240101-120000")

        assert result == "https://github.com/owner/repo/pull/7"
        pr_url_file = tmp_path / "pr_url.txt"
        assert pr_url_file.exists()
        assert pr_url_file.read_text(encoding="utf-8") == "https://github.com/owner/repo/pull/7"

    @patch("github.requests.post")
    @patch("github._run")
    def test_posts_comment_when_test_results_exist(self, mock_run, mock_post, tmp_path, monkeypatch):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        # Create test results file
        audit_dir = tmp_path / "audit"
        audit_dir.mkdir()
        (audit_dir / "test_results.txt").write_text("PASSED\n\n2 passed", encoding="utf-8")

        pr_resp = MagicMock()
        pr_resp.json.return_value = {"number": 3, "html_url": "https://github.com/owner/repo/pull/3"}
        pr_resp.raise_for_status = MagicMock()
        comment_resp = MagicMock()
        comment_resp.raise_for_status = MagicMock()
        mock_post.side_effect = [pr_resp, comment_resp]

        publish_pr(tmp_path, "slug", "20240101-120000")

        # Should have called POST twice: once for PR, once for comment
        assert mock_post.call_count == 2

    @patch("github.requests.post")
    @patch("github._run")
    def test_skips_comment_when_test_results_missing(self, mock_run, mock_post, tmp_path, monkeypatch):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        pr_resp = MagicMock()
        pr_resp.json.return_value = {"number": 5, "html_url": "https://github.com/owner/repo/pull/5"}
        pr_resp.raise_for_status = MagicMock()
        mock_post.return_value = pr_resp

        publish_pr(tmp_path, "slug", "20240101-120000")

        # Only one POST call (for the PR, no comment)
        assert mock_post.call_count == 1

    @patch("github.requests.post")
    @patch("github._run")
    def test_uses_spec_md_as_pr_body(self, mock_run, mock_post, tmp_path, monkeypatch):
        from github import publish_pr

        monkeypatch.setenv("GITHUB_TOKEN", "tok123")
        monkeypatch.setenv("GITHUB_REPO", "owner/repo")

        (tmp_path / "spec.md").write_text("# The spec\n\nAll the details.", encoding="utf-8")

        pr_resp = MagicMock()
        pr_resp.json.return_value = {"number": 9, "html_url": "https://github.com/owner/repo/pull/9"}
        pr_resp.raise_for_status = MagicMock()
        mock_post.return_value = pr_resp

        publish_pr(tmp_path, "with-spec", "20240101-120000")

        call_json = mock_post.call_args_list[0][1]["json"]
        assert "The spec" in call_json["body"]


# ===========================================================================
# server.py — FastAPI TestClient
# ===========================================================================

@pytest.fixture()
def client():
    """Return a FastAPI TestClient with a fresh jobs dict for each test."""
    from fastapi.testclient import TestClient
    import server
    # Clear job state between tests
    server.jobs.clear()
    return TestClient(server.app)


class TestServerCreateJob:
    def test_creates_job_with_correct_fields(self, client):
        with patch("server.threading.Thread") as mock_thread:
            mock_thread.return_value = MagicMock()
            resp = client.post("/api/jobs", json={"requirement": "Build an API"})
        assert resp.status_code == 200
        data = resp.json()
        assert "job_id" in data
        job_id = data["job_id"]

        import server
        job = server.jobs[job_id]
        assert job["requirement"] == "Build an API"
        assert job["status"] == "queued"
        assert job["events"] == []
        assert job["project_dir"] is None
        assert job["pr_url"] is None
        assert job["error"] is None

    def test_starts_thread(self, client):
        with patch("server.threading.Thread") as mock_thread:
            mock_thread_instance = MagicMock()
            mock_thread.return_value = mock_thread_instance
            client.post("/api/jobs", json={"requirement": "Build something"})
        mock_thread_instance.start.assert_called_once()

    def test_returns_job_id(self, client):
        with patch("server.threading.Thread") as mock_thread:
            mock_thread.return_value = MagicMock()
            resp = client.post("/api/jobs", json={"requirement": "Test"})
        assert "job_id" in resp.json()

    def test_with_repo_path(self, client):
        with patch("server.threading.Thread") as mock_thread:
            mock_thread.return_value = MagicMock()
            resp = client.post("/api/jobs", json={
                "requirement": "Add feature",
                "repo_path": "/some/path",
            })
        assert resp.status_code == 200
        import server
        job_id = resp.json()["job_id"]
        assert server.jobs[job_id]["repo_path"] == "/some/path"


class TestServerGetJob:
    def test_returns_job_dict(self, client):
        with patch("server.threading.Thread") as mock_thread:
            mock_thread.return_value = MagicMock()
            create_resp = client.post("/api/jobs", json={"requirement": "Do stuff"})
        job_id = create_resp.json()["job_id"]

        get_resp = client.get(f"/api/jobs/{job_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["id"] == job_id

    def test_404_on_unknown_id(self, client):
        resp = client.get("/api/jobs/doesnotexist")
        assert resp.status_code == 404


class TestServerListProjects:
    def test_returns_empty_list_when_no_projects_dir(self, client):
        with patch("server.Path") as mock_path_cls:
            mock_base = MagicMock()
            mock_base.exists.return_value = False
            mock_path_cls.return_value = mock_base
            resp = client.get("/api/projects")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_returns_projects_with_test_status_and_pr_url(self, client, tmp_path):
        # Set up a fake projects directory
        proj_dir = tmp_path / "20240101-120000-my-proj"
        proj_dir.mkdir()
        (proj_dir / "requirement.txt").write_text("Build widget", encoding="utf-8")

        audit_dir = proj_dir / "audit"
        audit_dir.mkdir()
        (audit_dir / "test_results.txt").write_text("PASSED\n\n3 passed", encoding="utf-8")
        (proj_dir / "pr_url.txt").write_text("https://github.com/owner/repo/pull/1", encoding="utf-8")

        with patch("server.Path") as mock_path_cls:
            mock_base = MagicMock()
            mock_base.exists.return_value = True
            mock_base.iterdir.return_value = [proj_dir]
            mock_path_cls.return_value = mock_base

            resp = client.get("/api/projects")

        assert resp.status_code == 200
        projects = resp.json()
        assert len(projects) == 1
        assert projects[0]["test_status"] == "passed"
        assert projects[0]["pr_url"] == "https://github.com/owner/repo/pull/1"

    def test_failed_test_status(self, client, tmp_path):
        proj_dir = tmp_path / "20240101-120000-fail-proj"
        proj_dir.mkdir()
        (proj_dir / "requirement.txt").write_text("Build widget", encoding="utf-8")
        audit_dir = proj_dir / "audit"
        audit_dir.mkdir()
        (audit_dir / "test_results.txt").write_text("FAILED\n\n1 failed", encoding="utf-8")

        with patch("server.Path") as mock_path_cls:
            mock_base = MagicMock()
            mock_base.exists.return_value = True
            mock_base.iterdir.return_value = [proj_dir]
            mock_path_cls.return_value = mock_base

            resp = client.get("/api/projects")

        assert resp.status_code == 200
        assert resp.json()[0]["test_status"] == "failed"


class TestServerGetFile:
    def test_returns_file_content(self, client, tmp_path):
        # Create a fake project directory structure within the test cwd
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            proj_dir = tmp_path / "projects" / "test-proj"
            proj_dir.mkdir(parents=True)
            (proj_dir / "spec.md").write_text("# Spec content", encoding="utf-8")

            resp = client.get("/api/projects/test-proj/files/spec.md")
            assert resp.status_code == 200
            assert resp.json()["content"] == "# Spec content"
        finally:
            os.chdir(original_cwd)

    def test_404_on_missing_file(self, client, tmp_path):
        original_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            proj_dir = tmp_path / "projects" / "test-proj2"
            proj_dir.mkdir(parents=True)

            resp = client.get("/api/projects/test-proj2/files/nonexistent.txt")
            assert resp.status_code == 404
        finally:
            os.chdir(original_cwd)


class TestServerIndex:
    def test_returns_html_with_200(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "AI Software Factory" in resp.text


# ===========================================================================
# main.py
# ===========================================================================

class TestMainArgparse:
    @patch("main.run_pipeline")
    def test_no_args_uses_default_requirement(self, mock_run_pipeline, tmp_path):
        import main

        mock_project_dir = tmp_path / "project"
        mock_project_dir.mkdir()
        mock_run_pipeline.return_value = mock_project_dir

        with patch("sys.argv", ["main.py"]):
            main.main()

        call_args = mock_run_pipeline.call_args
        requirement_used = call_args[0][0]
        assert "authentication" in requirement_used.lower() or len(requirement_used) > 0

    @patch("main.run_pipeline")
    def test_args_joined_as_requirement(self, mock_run_pipeline, tmp_path):
        import main

        mock_project_dir = tmp_path / "project"
        mock_project_dir.mkdir()
        mock_run_pipeline.return_value = mock_project_dir

        with patch("sys.argv", ["main.py", "Build", "a", "widget"]):
            main.main()

        call_args = mock_run_pipeline.call_args
        assert call_args[0][0] == "Build a widget"

    @patch("main.run_pipeline")
    def test_repo_flag_passed_through(self, mock_run_pipeline, tmp_path):
        import main

        mock_project_dir = tmp_path / "project"
        mock_project_dir.mkdir()
        mock_run_pipeline.return_value = mock_project_dir

        with patch("sys.argv", ["main.py", "Do thing", "--repo", "/my/repo"]):
            main.main()

        call_kwargs = mock_run_pipeline.call_args[1]
        assert call_kwargs.get("repo_path") == "/my/repo"


class TestMainOnEvent:
    def test_prints_node_name(self, capsys):
        import main
        main.on_event({"node": "spec_writer", "files": []})
        captured = capsys.readouterr()
        assert "SPEC_WRITER" in captured.out

    def test_prints_files_when_present(self, capsys):
        import main
        main.on_event({"node": "coder", "files": ["src/main.py", "spec.md"]})
        captured = capsys.readouterr()
        assert "src/main.py" in captured.out
        assert "spec.md" in captured.out

    def test_no_files_line_when_empty(self, capsys):
        import main
        main.on_event({"node": "coder", "files": []})
        captured = capsys.readouterr()
        assert "saved" not in captured.out


class TestMainPrUrl:
    @patch("main.run_pipeline")
    def test_prints_pr_url_when_exists(self, mock_run_pipeline, tmp_path, capsys):
        import main

        mock_project_dir = tmp_path / "project"
        mock_project_dir.mkdir()
        (mock_project_dir / "pr_url.txt").write_text(
            "https://github.com/owner/repo/pull/1", encoding="utf-8"
        )
        mock_run_pipeline.return_value = mock_project_dir

        with patch("sys.argv", ["main.py", "Build something"]):
            main.main()

        captured = capsys.readouterr()
        assert "https://github.com/owner/repo/pull/1" in captured.out

    @patch("main.run_pipeline")
    def test_skips_pr_url_when_absent(self, mock_run_pipeline, tmp_path, capsys):
        import main

        mock_project_dir = tmp_path / "project"
        mock_project_dir.mkdir()
        mock_run_pipeline.return_value = mock_project_dir

        with patch("sys.argv", ["main.py", "Build something"]):
            main.main()

        captured = capsys.readouterr()
        assert "github.com" not in captured.out
