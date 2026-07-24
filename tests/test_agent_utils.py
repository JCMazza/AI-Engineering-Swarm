"""Unit tests for agent_utils.py — events, parsing, retry, invoke_agent."""
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import agent_utils
import config
from agent_utils import (
    COST_TRACKER,
    EVENT_SINK,
    _extract_code,
    _first_human,
    _last_tagged,
    _strip_tag,
    emit,
    extract_named_files,
    invoke_agent,
    invoke_with_retry,
    is_safe_relpath,
    is_transient_error,
    parse_verdict,
    system_message,
)
from cost_tracker import CostTracker

from tests.conftest import settings_with


class TestEmit:
    def test_no_sink_is_a_noop(self):
        emit({"node": "x"})  # must not raise

    def test_sink_receives_events(self, event_capture):
        emit({"node": "coder", "status": "started"})
        assert event_capture == [{"node": "coder", "status": "started"}]

    def test_broken_sink_never_raises(self):
        token = EVENT_SINK.set(lambda e: 1 / 0)
        try:
            emit({"node": "x"})
        finally:
            EVENT_SINK.reset(token)


class TestMessageHelpers:
    def test_last_tagged_returns_most_recent(self):
        msgs = [
            AIMessage(content="[SPEC]\nfirst"),
            HumanMessage(content="[SPEC] not an AIMessage"),
            AIMessage(content="[SPEC]\nsecond"),
        ]
        assert _last_tagged(msgs, "[SPEC]") == "[SPEC]\nsecond"

    def test_last_tagged_empty_when_absent(self):
        assert _last_tagged([AIMessage(content="nothing")], "[SPEC]") == ""

    def test_first_human_skips_leading_ai_messages(self):
        msgs = [
            AIMessage(content="[REPO_CONTEXT]\nsummary"),
            HumanMessage(content="the requirement"),
        ]
        assert _first_human(msgs) == "the requirement"

    def test_first_human_falls_back_to_first_message(self):
        assert _first_human([AIMessage(content="only-ai")]) == "only-ai"
        assert _first_human([]) == ""

    def test_extract_code_joins_fenced_blocks(self):
        text = "intro\n```python\na = 1\n```\nmid\n```\nb = 2\n```"
        assert _extract_code(text) == "a = 1\n\n\nb = 2\n"

    def test_extract_code_falls_back_to_raw(self):
        assert _extract_code("no fences here") == "no fences here"

    def test_strip_tag(self):
        assert _strip_tag("[SPEC]\ncontent", "[SPEC]") == "content"


class TestSafePaths:
    @pytest.mark.parametrize("path", ["a.txt", "a/b.txt", ".github/workflows/ci.yml"])
    def test_safe(self, path):
        assert is_safe_relpath(path) is True

    @pytest.mark.parametrize("path", [
        "", "/etc/passwd", "\\windows", "C:\\evil", "..", "../up",
        "a/../b", "a/./b",
    ])
    def test_unsafe(self, path):
        assert is_safe_relpath(path) is False


class TestExtractNamedFiles:
    def test_parses_file_blocks(self):
        text = (
            "FILE: Dockerfile\n```dockerfile\nFROM python:3.12\n```\n"
            "some prose\n"
            "### FILE: docker-compose.yml\n```yaml\nservices: {}\n```\n"
        )
        files = extract_named_files(text)
        assert files == {
            "Dockerfile": "FROM python:3.12\n",
            "docker-compose.yml": "services: {}\n",
        }

    def test_allowed_filter(self):
        text = (
            "FILE: Dockerfile\n```\nFROM x\n```\n"
            "FILE: evil.sh\n```\nrm -rf /\n```\n"
        )
        files = extract_named_files(text, allowed={"Dockerfile"})
        assert list(files) == ["Dockerfile"]

    def test_traversal_paths_dropped(self):
        text = "FILE: ../../escape.txt\n```\nboo\n```\n"
        assert extract_named_files(text) == {}

    def test_backslashes_normalised(self):
        text = "FILE: .github\\workflows\\ci.yml\n```yaml\non: push\n```\n"
        assert ".github/workflows/ci.yml" in extract_named_files(text)


class TestParseVerdict:
    def test_legacy_first_word(self):
        assert parse_verdict("APPROVED: ship it") is True
        assert parse_verdict("REJECTED: fix the tests") is False

    def test_trailing_verdict_line_wins(self):
        text = "APPROVED in spirit, but the error handling is missing.\nVERDICT: REJECTED"
        assert parse_verdict(text) is False

    def test_trailing_verdict_approves_despite_prose(self):
        text = "The review found minor nits only.\nVERDICT: APPROVED"
        assert parse_verdict(text) is True

    def test_negated_verdicts_fail_closed(self):
        # Regression: 'APPROVED' as a substring must not read as approval.
        assert parse_verdict("Review.\nVERDICT: NOT APPROVED") is False
        assert parse_verdict("VERDICT: UNAPPROVED") is False
        assert parse_verdict(
            "REJECTED: x\nVERDICT: REJECTED (will be APPROVED once fixed)"
        ) is False

    def test_approved_with_qualifier_still_approves(self):
        assert parse_verdict("VERDICT: APPROVED with minor caveats") is True

    def test_empty_and_garbage_are_rejections(self):
        assert parse_verdict("") is False
        assert parse_verdict("no verdict at all") is False


class TestSystemMessage:
    def test_cache_control_added_when_enabled(self):
        config._CACHED = settings_with(cost={"prompt_caching": True})
        msg = system_message("You are a coder.")
        assert msg.content == "You are a coder."
        assert msg.additional_kwargs["cache_control"] == {"type": "ephemeral"}

    def test_plain_message_when_disabled(self):
        config._CACHED = settings_with(cost={"prompt_caching": False})
        msg = system_message("You are a coder.")
        assert "cache_control" not in msg.additional_kwargs


class TestTransientClassification:
    @pytest.mark.parametrize("exc", [
        ConnectionError("reset"),
        TimeoutError(),
        Exception("429 Too Many Requests"),
        Exception("503 Service Unavailable"),
        RuntimeError("Resource exhausted: quota"),
        Exception("model overloaded, please retry"),
    ])
    def test_transient(self, exc):
        assert is_transient_error(exc) is True

    @pytest.mark.parametrize("exc", [
        ValueError("bad input"),
        KeyError("missing"),
        Exception("401 unauthorized"),
    ])
    def test_permanent(self, exc):
        assert is_transient_error(exc) is False


class TestInvokeWithRetry:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        monkeypatch.setattr(agent_utils.time, "sleep", lambda s: None)

    def test_retries_transient_then_succeeds(self, event_capture):
        response = AIMessage(content="ok")
        llm = MagicMock()
        llm.invoke.side_effect = [Exception("429 rate limit"), response]
        assert invoke_with_retry(llm, []) is response
        assert llm.invoke.call_count == 2
        assert any(e.get("status") == "retrying" for e in event_capture)

    def test_permanent_error_raises_immediately(self):
        llm = MagicMock()
        llm.invoke.side_effect = ValueError("bad request")
        with pytest.raises(ValueError):
            invoke_with_retry(llm, [])
        assert llm.invoke.call_count == 1

    def test_exhausted_attempts_raise_last_error(self):
        config._CACHED = settings_with(retry={"attempts": 3})
        llm = MagicMock()
        llm.invoke.side_effect = Exception("503 unavailable")
        with pytest.raises(Exception, match="503"):
            invoke_with_retry(llm, [])
        assert llm.invoke.call_count == 3

    def test_kwargs_forwarded(self):
        llm = MagicMock()
        invoke_with_retry(llm, ["m"], max_tokens=42)
        llm.invoke.assert_called_once_with(["m"], max_tokens=42)


class TestInvokeAgent:
    def _response(self, input_tokens=1000, output_tokens=100):
        return AIMessage(
            content="done",
            usage_metadata={
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            },
        )

    def test_passes_per_agent_max_tokens(self):
        llm = MagicMock()
        llm.invoke.return_value = self._response()
        invoke_agent("coder", llm, "vertex/claude-sonnet-4-6", [])
        assert llm.invoke.call_args.kwargs["max_tokens"] == 4000

    def test_records_cost_and_emits_usage_event(self, event_capture):
        tracker = CostTracker()
        token = COST_TRACKER.set(tracker)
        try:
            llm = MagicMock()
            llm.invoke.return_value = self._response()
            invoke_agent("coder", llm, "vertex/claude-sonnet-4-6", [])
        finally:
            COST_TRACKER.reset(token)

        assert len(tracker.entries) == 1
        assert tracker.entries[0].agent == "coder"
        usage_events = [e for e in event_capture if e.get("status") == "usage"]
        assert usage_events and usage_events[0]["input_tokens"] == 1000
        assert usage_events[0]["cost_usd"] == tracker.total_usd

    def test_budget_warning_when_over_cap(self, event_capture):
        config._CACHED = settings_with(cost={"max_cost_per_run": 0.000001})
        tracker = CostTracker()
        token = COST_TRACKER.set(tracker)
        try:
            llm = MagicMock()
            llm.invoke.return_value = self._response()
            invoke_agent("coder", llm, "vertex/claude-sonnet-4-6", [])
        finally:
            COST_TRACKER.reset(token)
        usage_events = [e for e in event_capture if e.get("status") == "usage"]
        assert "warning" in usage_events[0]

    def test_mock_responses_without_usage_are_fine(self):
        tracker = CostTracker()
        token = COST_TRACKER.set(tracker)
        try:
            llm = MagicMock()
            llm.invoke.return_value = AIMessage(content="mocked")
            invoke_agent("coder", llm, "vertex/claude-sonnet-4-6", [])
        finally:
            COST_TRACKER.reset(token)
        assert tracker.entries == []
