"""
Pytest suite for ingest.py (Phase 7 knowledge-base CLI).

rag.get_knowledge_base is patched everywhere, so no chromadb, network,
or embedding calls happen. argv is patched per test.

Run with:
    cd "c:/Users/jchri/Documents/ai agents" && .venv/Scripts/python -m pytest tests/test_ingest.py -v
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import ingest
import rag


def _run(argv, kb):
    """Invoke ingest.main() with *argv* and a patched knowledge base."""
    with patch.object(sys, "argv", ["ingest.py"] + argv), \
         patch("rag.get_knowledge_base", return_value=kb):
        ingest.main()


@pytest.fixture
def kb():
    mock = MagicMock(spec=rag.KnowledgeBase)
    mock.ingest_url.return_value = 5
    mock.ingest_file.return_value = 3
    mock.ingest_directory.return_value = 12
    mock.stats.return_value = {}
    return mock


# ===========================================================================
# Unavailable / bad invocation paths
# ===========================================================================

class TestUnavailable:
    def test_exits_1_when_kb_unavailable(self, capsys):
        with pytest.raises(SystemExit) as exc:
            _run(["--file", "notes.md"], kb=None)
        assert exc.value.code == 1
        assert "unavailable" in capsys.readouterr().out.lower()

    def test_prints_disabled_reason_when_rag_off(self, capsys, monkeypatch):
        import config
        monkeypatch.setenv("AI_SWARM_RAG", "0")
        config.reload_settings()
        try:
            with pytest.raises(SystemExit) as exc:
                _run(["--stats"], kb=None)
        finally:
            monkeypatch.undo()
            config.reload_settings()
        assert exc.value.code == 1
        assert "disabled" in capsys.readouterr().out

    def test_no_flags_is_a_usage_error(self, kb):
        with pytest.raises(SystemExit) as exc:
            _run([], kb=kb)
        assert exc.value.code == 2                  # argparse usage error


# ===========================================================================
# Source dispatch
# ===========================================================================

class TestDispatch:
    def test_url_flag_calls_ingest_url(self, kb, capsys):
        _run(["--url", "https://a.com", "--url", "https://b.com"], kb=kb)
        assert kb.ingest_url.call_count == 2
        kb.ingest_url.assert_any_call("https://a.com", namespace="global")
        kb.ingest_url.assert_any_call("https://b.com", namespace="global")
        assert "5 chunks" in capsys.readouterr().out

    def test_file_and_pdf_flags_call_ingest_file(self, kb):
        _run(["--file", "notes.md", "--pdf", "spec.pdf"], kb=kb)
        assert kb.ingest_file.call_count == 2
        kb.ingest_file.assert_any_call("notes.md", namespace="global")
        kb.ingest_file.assert_any_call("spec.pdf", namespace="global")

    def test_dir_flag_calls_ingest_directory(self, kb):
        _run(["--dir", "./codebase"], kb=kb)
        kb.ingest_directory.assert_called_once_with("./codebase", namespace="global")

    def test_namespace_flag_propagates(self, kb):
        _run(["--file", "styleguide.md", "--namespace", "styleguides"], kb=kb)
        kb.ingest_file.assert_called_once_with("styleguide.md",
                                               namespace="styleguides")

    def test_total_summarised(self, kb, capsys):
        _run(["--url", "https://a.com", "--file", "n.md", "--dir", "./x"], kb=kb)
        out = capsys.readouterr().out
        assert "20 chunks" in out                    # 5 + 3 + 12

    def test_failed_source_reported_not_fatal(self, kb, capsys):
        kb.ingest_url.side_effect = RuntimeError("boom")
        _run(["--url", "https://a.com", "--file", "n.md"], kb=kb)
        out = capsys.readouterr().out
        assert "FAILED" in out
        assert "boom" in out
        assert "3 chunks" in out                     # the file still ingested

    def test_ssrf_rejected_url_reported_not_fatal(self, kb, capsys):
        # Finding [9]: the ValueError raised by rag._validate_ingest_url
        # surfaces as a per-source FAILED line; other sources still ingest.
        kb.ingest_url.side_effect = ValueError(
            "ingest URL resolves to a non-public address")
        _run(["--url", "http://169.254.169.254/latest", "--file", "n.md"], kb=kb)
        out = capsys.readouterr().out
        assert "FAILED" in out
        assert "non-public" in out
        assert "3 chunks" in out                     # the file still ingested


# ===========================================================================
# --stats
# ===========================================================================

class TestStats:
    def test_prints_per_namespace_counts(self, kb, capsys):
        kb.stats.return_value = {"global": 10, "past_projects": 4}
        _run(["--stats"], kb=kb)
        out = capsys.readouterr().out
        assert "global" in out and "10" in out
        assert "past_projects" in out and "4" in out
        assert "14" in out                           # total

    def test_empty_kb_message(self, kb, capsys):
        _run(["--stats"], kb=kb)
        assert "empty" in capsys.readouterr().out

    def test_stats_skips_ingestion(self, kb):
        _run(["--stats", "--file", "notes.md"], kb=kb)
        kb.ingest_file.assert_not_called()
        kb.stats.assert_called_once()
