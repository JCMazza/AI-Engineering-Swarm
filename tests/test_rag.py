"""
Pytest suite for rag.py (ROADMAP Phase 7).

Everything external is faked: a deterministic in-memory embedder and a
dict-backed chroma client are injected via KnowledgeBase's constructor
params, and `requests` is mocked for the Ollama embedder / URL fallback
tests. No network, no chromadb install, no disk beyond tmp_path.

Run with:
    cd "c:/Users/jchri/Documents/ai agents" && .venv/Scripts/python -m pytest tests/test_rag.py -v
"""
import hashlib
import math
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import rag
from rag import KnowledgeBase, KnowledgeBaseUnavailable, RetrievedChunk


# ===========================================================================
# Fakes
# ===========================================================================

class FakeEmbedder:
    """Deterministic small vectors derived from the text's sha256."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [self._vector(t) for t in texts]

    @staticmethod
    def _vector(text):
        digest = hashlib.sha256(text.encode("utf-8", "replace")).digest()
        return [b / 255.0 + 0.01 for b in digest[:4]]


class FakeCollection:
    """Dict-backed stand-in for a chroma collection (cosine distance)."""

    def __init__(self, name, metadata=None):
        self.name = name
        self.metadata = metadata
        self.rows = {}      # id -> (embedding, document, metadata)

    def upsert(self, ids, embeddings, documents, metadatas):
        for i, e, d, m in zip(ids, embeddings, documents, metadatas):
            self.rows[i] = (e, d, m)

    def delete(self, ids=None, where=None):
        if ids:
            for rid in ids:
                self.rows.pop(rid, None)
        if where:
            matched = [rid for rid, (_, _, meta) in self.rows.items()
                       if all((meta or {}).get(k) == v for k, v in where.items())]
            for rid in matched:
                self.rows.pop(rid, None)

    def count(self):
        return len(self.rows)

    def query(self, query_embeddings, n_results, include=None, where=None):
        q = query_embeddings[0]
        rows = self.rows.values()
        if where:
            rows = [(vec, doc, meta) for vec, doc, meta in rows
                    if all((meta or {}).get(k) == v for k, v in where.items())]
        scored = sorted(
            ((self._distance(q, vec), doc, meta)
             for vec, doc, meta in rows),
            key=lambda t: t[0],
        )[:n_results]
        return {
            "documents": [[d for _, d, _ in scored]],
            "metadatas": [[m for _, _, m in scored]],
            "distances": [[dist for dist, _, _ in scored]],
        }

    @staticmethod
    def _distance(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a)) or 1.0
        nb = math.sqrt(sum(x * x for x in b)) or 1.0
        return 1.0 - dot / (na * nb)


class FakeClient:
    """Dict-backed stand-in for chromadb.PersistentClient."""

    def __init__(self):
        self.collections = {}

    def get_or_create_collection(self, name, metadata=None):
        if name not in self.collections:
            self.collections[name] = FakeCollection(name, metadata)
        return self.collections[name]

    def get_collection(self, name):
        return self.collections[name]

    def list_collections(self):
        return list(self.collections.values())


# ===========================================================================
# Fixtures
# ===========================================================================

@pytest.fixture
def fake_client():
    return FakeClient()


@pytest.fixture
def fake_embedder():
    return FakeEmbedder()


@pytest.fixture
def kb(fake_client, fake_embedder):
    return KnowledgeBase(
        persist_dir="unused",
        embedder=fake_embedder,
        client_factory=lambda persist_dir: fake_client,
    )


@pytest.fixture
def no_chromadb(monkeypatch):
    """Force `import chromadb` to raise ImportError, whether or not the
    package is installed, so unavailability tests are deterministic."""
    monkeypatch.setitem(sys.modules, "chromadb", None)


class _FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def fake_clock(monkeypatch):
    """Replace rag's time.monotonic with a controllable clock."""
    clock = _FakeClock()
    monkeypatch.setattr(rag, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


# ===========================================================================
# Fallback sliding-window splitter
# ===========================================================================

class TestSlidingWindowSplit:
    def test_empty_text_gives_no_chunks(self):
        assert rag._sliding_window_split("", 10, 3) == []

    def test_short_text_is_single_chunk(self):
        assert rag._sliding_window_split("hello", 10, 3) == ["hello"]

    def test_chunk_and_overlap_math(self):
        text = "abcdefghijklmnopqrst"  # 20 chars
        chunks = rag._sliding_window_split(text, 10, 3)
        assert chunks == ["abcdefghij", "hijklmnopq", "opqrst"]
        # each successive chunk starts with the previous chunk's overlap
        assert chunks[1][:3] == chunks[0][-3:]
        assert chunks[2][:3] == chunks[1][-3:]

    def test_covers_entire_text(self):
        text = "x" * 95
        chunks = rag._sliding_window_split(text, 10, 2)
        assert chunks[-1].endswith("x")
        assert sum(len(c) for c in chunks) >= len(text)

    def test_overlap_equal_to_size_still_terminates(self):
        chunks = rag._sliding_window_split("abcdef", 3, 3)
        assert chunks[0] == "abc"
        assert "".join(c[-1] for c in chunks).endswith("f")


# ===========================================================================
# Collection naming (namespace sanitisation)
# ===========================================================================

class TestCollectionName:
    def test_plain_namespace_gets_prefix(self):
        assert rag._collection_name("global") == "ns_global"

    def test_underscores_and_dots_preserved(self):
        assert rag._collection_name("past_projects") == "ns_past_projects"
        assert rag._collection_name("v1.2") == "ns_v1.2"

    def test_unsafe_chars_collapse_to_dash_with_digest(self):
        name = rag._collection_name("my ns!!bad")
        assert name.startswith("ns_my-ns-bad-")       # readable stem kept
        assert len(name) <= rag.CHROMA_NAME_MAX
        assert name[-1].isalnum()

    def test_long_namespace_truncated_to_max(self):
        name = rag._collection_name("x" * 200)
        assert len(name) == rag.CHROMA_NAME_MAX

    def test_empty_namespace_padded_to_min(self):
        name = rag._collection_name("")
        assert len(name) >= rag.CHROMA_NAME_MIN
        assert name[-1].isalnum()

    def test_never_ends_with_punctuation(self):
        assert rag._collection_name("weird---")[-1].isalnum()

    # -- finding [27]: sanitisation must be injective -------------------------

    def test_distinct_namespaces_never_collide(self):
        namespaces = ["team a", "team-a", "team/a", "team_a", "team.a", "team!a"]
        names = [rag._collection_name(ns) for ns in namespaces]
        assert len(set(names)) == len(namespaces)

    def test_long_shared_prefix_namespaces_do_not_collide(self):
        a = rag._collection_name("x" * 80)
        b = rag._collection_name("x" * 80 + "y")
        assert a != b
        assert len(a) <= rag.CHROMA_NAME_MAX
        assert len(b) <= rag.CHROMA_NAME_MAX

    def test_trailing_punctuation_does_not_collide_with_bare_name(self):
        assert rag._collection_name("v1.") != rag._collection_name("v1")

    def test_sanitised_names_are_deterministic(self):
        assert rag._collection_name("team a") == rag._collection_name("team a")

    def test_lossy_names_keep_ns_prefix(self):
        # stats() filters on this prefix; digest-suffixed names must keep it
        assert rag._collection_name("my ns!!").startswith("ns_")
        assert rag._collection_name("").startswith("ns_")


# ===========================================================================
# KnowledgeBase availability
# ===========================================================================

class TestAvailability:
    def test_available_with_injected_fakes(self, kb):
        assert kb.available is True
        assert kb.unavailable_reason is None

    def test_unavailable_without_chromadb(self, fake_embedder, no_chromadb):
        # No client_factory injected → the real chromadb import is attempted;
        # the no_chromadb fixture forces it to fail regardless of the venv.
        base = KnowledgeBase(persist_dir="unused", embedder=fake_embedder)
        assert base.available is False
        assert "chromadb" in base.unavailable_reason

    def test_unavailable_when_embedder_probe_fails(self, fake_client):
        failing = Mock()
        failing.probe.return_value = "model not pulled"
        base = KnowledgeBase(persist_dir="unused", embedder=failing,
                             client_factory=lambda p: fake_client)
        assert base.available is False
        assert base.unavailable_reason == "model not pulled"

    def test_ingest_raises_when_unavailable(self, fake_embedder, no_chromadb):
        base = KnowledgeBase(persist_dir="unused", embedder=fake_embedder)
        with pytest.raises(KnowledgeBaseUnavailable):
            base.ingest_text("text", source="a.txt")

    def test_retrieve_raises_when_unavailable(self, fake_embedder, no_chromadb):
        base = KnowledgeBase(persist_dir="unused", embedder=fake_embedder)
        with pytest.raises(KnowledgeBaseUnavailable):
            base.retrieve("query")

    # -- finding [13]: availability verdicts must not be latched forever ------

    def test_probe_failure_recovers_after_ttl(self, fake_client, fake_clock):
        embedder = Mock()
        embedder.probe.return_value = "Ollama unreachable"
        base = KnowledgeBase(persist_dir="unused", embedder=embedder,
                             client_factory=lambda p: fake_client)
        assert base.available is False
        embedder.probe.return_value = None          # Ollama came up
        assert base.available is False              # still cached within TTL
        fake_clock.advance(rag.KB_AVAILABILITY_TTL_S + 1)
        assert base.available is True               # re-probed after TTL

    def test_healthy_verdict_expires_after_ttl(self, fake_client, fake_clock):
        embedder = Mock()
        embedder.probe.return_value = None
        base = KnowledgeBase(persist_dir="unused", embedder=embedder,
                             client_factory=lambda p: fake_client)
        assert base.available is True
        embedder.probe.return_value = "Ollama unreachable"  # went down
        assert base.available is True               # still cached within TTL
        fake_clock.advance(rag.KB_AVAILABILITY_TTL_S + 1)
        assert base.available is False
        assert "unreachable" in base.unavailable_reason

    def test_verdict_cached_within_ttl(self, fake_client, fake_clock):
        embedder = Mock()
        embedder.probe.return_value = None
        base = KnowledgeBase(persist_dir="unused", embedder=embedder,
                             client_factory=lambda p: fake_client)
        assert base.available is True
        assert base.available is True
        assert embedder.probe.call_count == 1       # single probe within TTL

    def test_missing_chromadb_is_permanent_never_reprobed(
            self, fake_embedder, no_chromadb, fake_clock):
        base = KnowledgeBase(persist_dir="unused", embedder=fake_embedder)
        assert base.available is False
        with patch.object(base, "_probe") as probe:
            fake_clock.advance(rag.KB_AVAILABILITY_TTL_S * 10)
            assert base.available is False
        probe.assert_not_called()


# ===========================================================================
# Ingestion
# ===========================================================================

class TestIngestText:
    def test_short_text_is_one_chunk(self, kb, fake_client):
        count = kb.ingest_text("A short note.", source="note.txt")
        assert count == 1
        assert fake_client.collections["ns_global"].count() == 1

    def test_long_text_chunk_count_matches_store(self, kb, fake_client):
        count = kb.ingest_text("word " * 2000, source="long.txt")
        assert count > 1
        assert fake_client.collections["ns_global"].count() == count

    def test_empty_text_ingests_nothing(self, kb, fake_client):
        assert kb.ingest_text("   \n  ", source="empty.txt") == 0
        assert "ns_global" not in fake_client.collections

    def test_one_batched_embed_call_per_ingest(self, kb, fake_embedder):
        count = kb.ingest_text("word " * 2000, source="long.txt")
        assert count > 1
        assert len(fake_embedder.calls) == 1           # batched, not per-chunk
        assert len(fake_embedder.calls[0]) == count

    def test_reingesting_same_source_upserts_not_duplicates(self, kb, fake_client):
        first = kb.ingest_text("word " * 500, source="doc.md")
        second = kb.ingest_text("word " * 500, source="doc.md")
        assert first == second
        assert fake_client.collections["ns_global"].count() == first

    # -- finding [14]: re-ingest must not leave stale chunks ------------------

    def test_reingesting_modified_source_removes_stale_chunks(self, kb, fake_client):
        first = kb.ingest_text("word " * 2000, source="doc.md")
        assert first > 1
        second = kb.ingest_text("totally rewritten and much shorter now.",
                                source="doc.md")
        assert second == 1
        assert fake_client.collections["ns_global"].count() == second

    def test_reingest_leaves_other_sources_untouched(self, kb, fake_client):
        kb.ingest_text("other doc content", source="other.md")
        kb.ingest_text("version one " * 300, source="doc.md")
        kb.ingest_text("v2", source="doc.md")
        collection = fake_client.collections["ns_global"]
        sources = {meta["source"] for _, _, meta in collection.rows.values()}
        assert sources == {"other.md", "doc.md"}
        assert collection.count() == 2              # 1 other.md + 1 new doc.md

    def test_different_sources_do_not_collide(self, kb, fake_client):
        kb.ingest_text("same content", source="a.txt")
        kb.ingest_text("same content", source="b.txt")
        assert fake_client.collections["ns_global"].count() == 2

    def test_namespace_routes_to_own_collection(self, kb, fake_client):
        kb.ingest_text("alpha", source="a.txt", namespace="docs")
        kb.ingest_text("beta", source="b.txt", namespace="past_projects")
        assert set(fake_client.collections) == {"ns_docs", "ns_past_projects"}

    def test_unsafe_namespace_sanitised(self, kb, fake_client):
        kb.ingest_text("alpha", source="a.txt", namespace="my ns!!")
        name = rag._collection_name("my ns!!")
        assert name in fake_client.collections
        assert name.startswith("ns_my-ns")

    def test_metadata_records_source_and_namespace(self, kb, fake_client):
        kb.ingest_text("alpha", source="a.txt", namespace="docs")
        (_, _, meta), = fake_client.collections["ns_docs"].rows.values()
        assert meta["source"] == "a.txt"
        assert meta["namespace"] == "docs"


class TestChunkId:
    """Finding [12]: ids must cover the full chunk content, not a prefix."""

    def test_identical_inputs_share_id(self):
        assert rag._chunk_id("s.md", 0, "same content") == \
               rag._chunk_id("s.md", 0, "same content")

    def test_id_covers_full_content_not_just_prefix(self):
        prefix = "## API Reference\n\nshared boilerplate header " * 3
        assert len(prefix) > 64
        a = rag._chunk_id("pasted-text", 0, prefix + "doc A tail")
        b = rag._chunk_id("pasted-text", 0, prefix + "doc B tail")
        assert a != b

    def test_source_and_index_disambiguate(self):
        assert rag._chunk_id("a.md", 0, "c") != rag._chunk_id("b.md", 0, "c")
        assert rag._chunk_id("a.md", 0, "c") != rag._chunk_id("a.md", 1, "c")


class TestIngestFile:
    def test_reads_text_file(self, kb, fake_client, tmp_path):
        p = tmp_path / "notes.md"
        p.write_text("Some project notes.", encoding="utf-8")
        assert kb.ingest_file(p) == 1
        (_, doc, meta), = fake_client.collections["ns_global"].rows.values()
        assert doc == "Some project notes."
        assert meta["source"] == str(p)

    def test_pdf_without_pypdf_raises_with_pip_hint(self, kb, tmp_path):
        p = tmp_path / "doc.pdf"
        p.write_bytes(b"%PDF-1.4 fake")
        with pytest.raises(KnowledgeBaseUnavailable, match="pypdf"):
            kb.ingest_file(p)


class TestIngestDirectory:
    def test_walks_code_and_docs_skipping_vendored_dirs(self, kb, fake_client, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("def main():\n    pass\n")
        (tmp_path / "README.md").write_text("# Readme")
        (tmp_path / "node_modules").mkdir()
        (tmp_path / "node_modules" / "junk.js").write_text("var x = 1;")
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config.txt").write_text("[core]")
        (tmp_path / ".venv").mkdir()
        (tmp_path / ".venv" / "lib.py").write_text("x = 1")
        (tmp_path / "image.png").write_bytes(b"\x89PNG")
        (tmp_path / ".hidden.md").write_text("secret")

        total = kb.ingest_directory(tmp_path)
        assert total == 2
        sources = {meta["source"]
                   for _, _, meta in fake_client.collections["ns_global"].rows.values()}
        assert str(tmp_path / "src" / "app.py") in sources
        assert str(tmp_path / "README.md") in sources
        assert not any("junk" in s or "lib.py" in s or "hidden" in s for s in sources)

    def test_skips_oversized_files(self, kb, fake_client, tmp_path, monkeypatch):
        monkeypatch.setattr(rag, "MAX_INGEST_FILE_BYTES", 10)
        (tmp_path / "big.md").write_text("far more than ten bytes of text")
        assert kb.ingest_directory(tmp_path) == 0


class TestIngestUrl:
    HTML = ("<html><head><title>T</title><script>var x = 1;</script>"
            "<style>.a { color: red }</style></head>"
            "<body><h1>Stripe Docs</h1><p>Charges &amp; refunds</p></body></html>")

    def test_fallback_strips_tags_and_unescapes(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.get.return_value = Mock(text=self.HTML,
                                                  raise_for_status=Mock())
            text = rag._fetch_url_fallback("https://example.com/docs")
        assert "Stripe Docs" in text
        assert "Charges & refunds" in text
        assert "var x" not in text
        assert "color: red" not in text
        assert "<" not in text

    def test_ingest_url_uses_url_as_source(self, kb, fake_client):
        url = "https://example.com/docs"
        with patch("rag._validate_ingest_url") as validate, \
             patch("rag.requests") as mock_requests:
            mock_requests.get.return_value = Mock(text=self.HTML,
                                                  raise_for_status=Mock())
            count = kb.ingest_url(url)
        validate.assert_called_once_with(url)       # SSRF guard consulted
        assert count == 1
        (_, _, meta), = fake_client.collections["ns_global"].rows.values()
        assert meta["source"] == url


class TestValidateIngestUrl:
    """Finding [9]: SSRF guard on user-supplied ingest URLs."""

    @staticmethod
    def _addrinfo(ip):
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, 0))]

    @pytest.mark.parametrize("url", [
        "file:///etc/passwd",
        "gopher://internal/1",
        "ftp://internal/x",
        "javascript:alert(1)",
        "docs.example.com/page",                    # no scheme at all
    ])
    def test_rejects_non_http_schemes(self, url):
        with pytest.raises(ValueError, match="http"):
            rag._validate_ingest_url(url)

    def test_rejects_url_without_host(self):
        with pytest.raises(ValueError, match="host"):
            rag._validate_ingest_url("http://")

    @pytest.mark.parametrize("ip", [
        "127.0.0.1",            # loopback
        "10.1.2.3",             # private
        "172.16.0.9",           # private
        "192.168.1.1",          # private
        "169.254.169.254",      # link-local (cloud metadata)
        "0.0.0.0",              # unspecified
        "224.0.0.1",            # multicast
        "::1",                  # v6 loopback
        "fd00::1",              # v6 unique-local
        "fe80::1",              # v6 link-local
    ])
    def test_rejects_non_public_addresses(self, ip):
        with patch("rag.socket.getaddrinfo", return_value=self._addrinfo(ip)):
            with pytest.raises(ValueError, match="non-public"):
                rag._validate_ingest_url("https://internal.example/path")

    def test_rejects_unresolvable_host(self):
        with patch("rag.socket.getaddrinfo",
                   side_effect=socket.gaierror("no such host")):
            with pytest.raises(ValueError, match="resolve"):
                rag._validate_ingest_url("https://nope.invalid/")

    def test_accepts_public_address(self):
        with patch("rag.socket.getaddrinfo",
                   return_value=self._addrinfo("93.184.216.34")):
            rag._validate_ingest_url("https://example.com/docs")  # no raise

    def test_rejects_if_any_resolved_address_is_non_public(self):
        # DNS returning a public AND a private address must still be refused
        infos = self._addrinfo("93.184.216.34") + self._addrinfo("10.0.0.5")
        with patch("rag.socket.getaddrinfo", return_value=infos):
            with pytest.raises(ValueError, match="non-public"):
                rag._validate_ingest_url("https://tricky.example/")

    def test_error_message_is_clean(self):
        # Surfaced to API clients: no resolved IPs, no internal detail
        with patch("rag.socket.getaddrinfo", return_value=self._addrinfo("10.9.8.7")):
            with pytest.raises(ValueError) as exc:
                rag._validate_ingest_url("http://internal.corp/secret")
        assert "10.9.8.7" not in str(exc.value)

    def test_ingest_url_blocks_before_any_fetch(self, kb):
        with patch("rag.socket.getaddrinfo",
                   return_value=self._addrinfo("127.0.0.1")), \
             patch("rag.requests") as mock_requests:
            with pytest.raises(ValueError, match="non-public"):
                kb.ingest_url("http://localhost/admin")
        mock_requests.get.assert_not_called()


# ===========================================================================
# Retrieval
# ===========================================================================

class TestRetrieve:
    def test_returns_retrieved_chunks_sorted_by_score(self, kb):
        kb.ingest_text("alpha beta gamma", source="a.txt")
        kb.ingest_text("totally unrelated words here", source="b.txt")
        kb.ingest_text("delta epsilon zeta", source="c.txt")
        chunks = kb.retrieve("alpha beta gamma", k=3)
        assert len(chunks) == 3
        assert all(isinstance(c, RetrievedChunk) for c in chunks)
        assert [c.score for c in chunks] == sorted(
            (c.score for c in chunks), reverse=True)

    def test_exact_match_ranks_first_with_top_score(self, kb):
        kb.ingest_text("alpha beta gamma", source="a.txt")
        kb.ingest_text("totally unrelated words here", source="b.txt")
        chunks = kb.retrieve("alpha beta gamma", k=2)
        assert chunks[0].source == "a.txt"
        assert chunks[0].score > 0.999          # cosine distance ~0 → score ~1

    def test_score_is_one_minus_distance(self, kb, fake_client):
        kb.ingest_text("alpha", source="a.txt")
        collection = fake_client.collections["ns_global"]
        original_query = collection.query

        def spy(query_embeddings, n_results, include=None, where=None):
            result = original_query(query_embeddings, n_results, include, where)
            spy.distance = result["distances"][0][0]
            return result

        collection.query = spy
        chunk, = kb.retrieve("beta", k=1)
        assert chunk.score == pytest.approx(1.0 - spy.distance)

    def test_namespace_and_source_populated(self, kb):
        kb.ingest_text("alpha", source="a.txt", namespace="docs")
        chunk, = kb.retrieve("alpha", namespace="docs", k=1)
        assert chunk.namespace == "docs"
        assert chunk.source == "a.txt"

    def test_empty_namespace_returns_empty(self, kb):
        assert kb.retrieve("anything", namespace="nowhere") == []

    def test_zero_k_returns_empty(self, kb):
        kb.ingest_text("alpha", source="a.txt")
        assert kb.retrieve("alpha", k=0) == []

    def test_k_capped_at_collection_count(self, kb):
        kb.ingest_text("alpha", source="a.txt")
        assert len(kb.retrieve("alpha", k=10)) == 1

    def test_retrieve_filters_on_stored_namespace_metadata(self, kb, fake_client):
        # Finding [27] defence-in-depth: even if a collection somehow holds
        # chunks from another namespace (legacy collision), retrieve() must
        # not leak them.
        kb.ingest_text("alpha doc", source="a.txt", namespace="docs")
        collection = fake_client.collections[rag._collection_name("docs")]
        collection.upsert(
            ids=["foreign"],
            embeddings=[[0.5, 0.5, 0.5, 0.5]],
            documents=["intruder content"],
            metadatas=[{"source": "x.txt", "namespace": "other", "chunk": 0}],
        )
        chunks = kb.retrieve("alpha doc", namespace="docs", k=10)
        assert [c.source for c in chunks] == ["a.txt"]


class TestStats:
    def test_counts_per_namespace(self, kb):
        kb.ingest_text("alpha", source="a.txt", namespace="global")
        kb.ingest_text("beta", source="b.txt", namespace="global")
        kb.ingest_text("gamma", source="c.txt", namespace="past_projects")
        assert kb.stats() == {"global": 2, "past_projects": 1}

    def test_empty_kb_has_empty_stats(self, kb):
        assert kb.stats() == {}

    def test_sanitised_namespace_reported_raw(self, kb):
        # Finding [27]: stats keys are the raw namespace (from collection
        # metadata), not the sanitised collection name.
        kb.ingest_text("alpha", source="a.txt", namespace="my ns!!")
        assert kb.stats() == {"my ns!!": 1}


# ===========================================================================
# retrieve_for_agent (budget merging)
# ===========================================================================

def _budget_settings(budgets):
    return config.Settings({"rag": {"budgets": budgets}})


class TestRetrieveForAgent:
    @pytest.fixture
    def loaded_kb(self, kb):
        kb.ingest_text("global doc one", source="g1.md", namespace="global")
        kb.ingest_text("global doc two", source="g2.md", namespace="global")
        kb.ingest_text("global doc three", source="g3.md", namespace="global")
        kb.ingest_text("past project spec", source="project:old/spec.md",
                       namespace="past_projects")
        kb.ingest_text("current project code", source="p.py", namespace="proj-x")
        return kb

    def test_merges_budgeted_namespaces_sorted_by_score(self, loaded_kb):
        settings = _budget_settings({"coder": {"global": 2, "past_projects": 1}})
        with patch("rag.get_knowledge_base", return_value=loaded_kb), \
             patch("rag.get_settings", return_value=settings):
            block, chunks = rag.retrieve_for_agent("coder", "global doc one")
        assert len(chunks) == 3                       # 2 global + 1 past_projects
        assert {c.namespace for c in chunks} == {"global", "past_projects"}
        assert [c.score for c in chunks] == sorted(
            (c.score for c in chunks), reverse=True)
        assert block.startswith("### Source: ")
        assert "(past_projects)" in block

    def test_project_key_maps_to_project_namespace(self, loaded_kb):
        settings = _budget_settings({"coder": {"project": 1}})
        with patch("rag.get_knowledge_base", return_value=loaded_kb), \
             patch("rag.get_settings", return_value=settings):
            _, chunks = rag.retrieve_for_agent(
                "coder", "code", project_namespace="proj-x")
        assert len(chunks) == 1
        assert chunks[0].namespace == "proj-x"

    def test_project_key_skipped_without_project_namespace(self, loaded_kb):
        settings = _budget_settings({"coder": {"project": 2, "global": 1}})
        with patch("rag.get_knowledge_base", return_value=loaded_kb), \
             patch("rag.get_settings", return_value=settings):
            _, chunks = rag.retrieve_for_agent("coder", "doc")
        assert {c.namespace for c in chunks} == {"global"}

    def test_unknown_agent_returns_empty(self, loaded_kb):
        settings = _budget_settings({"coder": {"global": 2}})
        with patch("rag.get_knowledge_base", return_value=loaded_kb), \
             patch("rag.get_settings", return_value=settings):
            assert rag.retrieve_for_agent("mystery_agent", "doc") == ("", [])

    def test_no_knowledge_base_returns_empty(self):
        with patch("rag.get_knowledge_base", return_value=None):
            assert rag.retrieve_for_agent("coder", "doc") == ("", [])

    def test_nothing_found_returns_empty(self, kb):
        settings = _budget_settings({"coder": {"global": 3}})
        with patch("rag.get_knowledge_base", return_value=kb), \
             patch("rag.get_settings", return_value=settings):
            assert rag.retrieve_for_agent("coder", "doc") == ("", [])

    def test_block_format_per_chunk(self, loaded_kb):
        settings = _budget_settings({"coder": {"past_projects": 1}})
        with patch("rag.get_knowledge_base", return_value=loaded_kb), \
             patch("rag.get_settings", return_value=settings):
            block, _ = rag.retrieve_for_agent("coder", "spec")
        assert block == ("### Source: project:old/spec.md (past_projects)\n"
                         "past project spec")


# ===========================================================================
# index_project (project memory)
# ===========================================================================

class TestIndexProject:
    @pytest.fixture
    def project_dir(self, tmp_path):
        root = tmp_path / "20260720-inventory-api"
        (root / "src" / "pkg").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "spec.md").write_text("# Spec\nBuild an API.")
        (root / "src" / "main.py").write_text("def main():\n    return 1\n")
        (root / "src" / "pkg" / "util.py").write_text("X = 1\n")
        (root / "tests" / "test_main.py").write_text("def test_main():\n    assert 1\n")
        return root

    def test_indexes_spec_src_and_tests_into_past_projects(
            self, kb, fake_client, project_dir):
        with patch("rag.get_knowledge_base", return_value=kb):
            total = rag.index_project(project_dir)
        assert total == 4
        sources = {meta["source"] for _, _, meta in
                   fake_client.collections["ns_past_projects"].rows.values()}
        assert sources == {
            "project:20260720-inventory-api/spec.md",
            "project:20260720-inventory-api/src/main.py",
            "project:20260720-inventory-api/src/pkg/util.py",
            "project:20260720-inventory-api/tests/test_main.py",
        }

    def test_missing_dir_returns_zero(self, kb, tmp_path):
        with patch("rag.get_knowledge_base", return_value=kb):
            assert rag.index_project(tmp_path / "nope") == 0

    def test_returns_zero_without_knowledge_base(self, project_dir):
        with patch("rag.get_knowledge_base", return_value=None):
            assert rag.index_project(project_dir) == 0

    def test_never_raises(self, project_dir):
        with patch("rag.get_knowledge_base", side_effect=RuntimeError("boom")):
            assert rag.index_project(project_dir) == 0


# ===========================================================================
# get_knowledge_base singleton
# ===========================================================================

class TestGetKnowledgeBase:
    @pytest.fixture
    def rag_env(self, monkeypatch):
        """Env patching that is undone *before* settings/KB caches reset."""
        rag.reset_knowledge_base()
        yield monkeypatch
        monkeypatch.undo()
        config.reload_settings()
        rag.reset_knowledge_base()

    def test_returns_none_when_rag_disabled(self, rag_env):
        rag_env.setenv("AI_SWARM_RAG", "0")
        config.reload_settings()
        assert rag.get_knowledge_base() is None

    def test_returns_none_when_unavailable(self, rag_env):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = False
            assert rag.get_knowledge_base() is None

    def test_caches_available_instance(self, rag_env):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = True
            first = rag.get_knowledge_base()
            second = rag.get_knowledge_base()
        assert first is kb_cls.return_value
        assert first is second
        assert kb_cls.call_count == 1

    def test_never_raises(self, rag_env):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase", side_effect=RuntimeError("boom")):
            assert rag.get_knowledge_base() is None

    def test_reset_clears_cache(self, rag_env):
        rag_env.setenv("AI_SWARM_RAG", "0")
        config.reload_settings()
        assert rag.get_knowledge_base() is None
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        rag.reset_knowledge_base()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = True
            assert rag.get_knowledge_base() is kb_cls.return_value

    # -- finding [13]: transient unavailability must not be latched forever ---

    def test_transient_unavailability_reprobes_after_interval(
            self, rag_env, fake_clock):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = False
            kb_cls.return_value._availability_permanent = False
            assert rag.get_knowledge_base() is None     # probe 1 fails
            assert rag.get_knowledge_base() is None     # rate-limited: no probe
            assert kb_cls.call_count == 1
            fake_clock.advance(rag.KB_PROBE_RETRY_INTERVAL_S + 1)
            kb_cls.return_value.available = True        # Ollama came up
            assert rag.get_knowledge_base() is kb_cls.return_value
            assert kb_cls.call_count == 2

    def test_recovered_kb_is_then_cached(self, rag_env, fake_clock):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = False
            kb_cls.return_value._availability_permanent = False
            assert rag.get_knowledge_base() is None
            fake_clock.advance(rag.KB_PROBE_RETRY_INTERVAL_S + 1)
            kb_cls.return_value.available = True
            first = rag.get_knowledge_base()
            second = rag.get_knowledge_base()
        assert first is second is kb_cls.return_value
        assert kb_cls.call_count == 2                   # no rebuild once resolved

    def test_permanent_unavailability_is_latched(self, rag_env, fake_clock):
        rag_env.setenv("AI_SWARM_RAG", "1")
        config.reload_settings()
        with patch("rag.KnowledgeBase") as kb_cls:
            kb_cls.return_value.available = False
            kb_cls.return_value._availability_permanent = True  # e.g. no chromadb
            assert rag.get_knowledge_base() is None
            fake_clock.advance(rag.KB_PROBE_RETRY_INTERVAL_S * 100)
            assert rag.get_knowledge_base() is None
            assert kb_cls.call_count == 1               # never re-probed


# ===========================================================================
# Embedder builders
# ===========================================================================

class TestBuildEmbedder:
    def test_ollama_spec_builds_ollama_embedder(self):
        settings = config.Settings({
            "rag": {"embedding": "ollama/nomic-embed-text"},
            "providers": {"ollama": {"base_url": "http://gpu-box:11434"}},
        })
        embedder, reason = rag._build_embedder(settings)
        assert reason is None
        assert isinstance(embedder, rag._OllamaEmbedder)
        assert embedder.model == "nomic-embed-text"
        assert embedder.base_url == "http://gpu-box:11434"

    def test_openai_spec_builds_openai_embedder(self):
        settings = config.Settings({
            "rag": {"embedding": "openai/text-embedding-3-small"},
        })
        embedder, reason = rag._build_embedder(settings)
        assert reason is None
        assert isinstance(embedder, rag._OpenAIEmbedder)
        assert embedder.model == "text-embedding-3-small"
        assert embedder.api_key_env == "OPENAI_API_KEY"

    def test_openai_probe_unavailable_in_this_venv(self, monkeypatch):
        # langchain_openai is not installed here; even if it were, the key is unset.
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        embedder, _ = rag._build_embedder(config.Settings({
            "rag": {"embedding": "openai/text-embedding-3-small"},
        }))
        assert embedder.probe() is not None

    def test_unknown_provider_gives_reason(self):
        embedder, reason = rag._build_embedder(config.Settings({
            "rag": {"embedding": "cohere/embed-v3"},
        }))
        assert embedder is None
        assert "unknown embedding provider" in reason

    def test_malformed_spec_gives_reason(self):
        embedder, reason = rag._build_embedder(config.Settings({
            "rag": {"embedding": "nomic-embed-text"},
        }))
        assert embedder is None
        assert "malformed" in reason


class TestOllamaEmbedder:
    def _embedder(self):
        return rag._OllamaEmbedder("nomic-embed-text", "http://localhost:11434/")

    def test_embed_posts_batched_request(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.post.return_value = Mock(
                raise_for_status=Mock(),
                json=Mock(return_value={"embeddings": [[0.1, 0.2], [0.3, 0.4]]}),
            )
            vectors = self._embedder().embed(["one", "two"])
        mock_requests.post.assert_called_once_with(
            "http://localhost:11434/api/embed",
            json={"model": "nomic-embed-text", "input": ["one", "two"]},
            timeout=rag.OLLAMA_EMBED_TIMEOUT_S,
        )
        assert vectors == [[0.1, 0.2], [0.3, 0.4]]

    def test_embed_handles_legacy_single_embedding_shape(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.post.return_value = Mock(
                raise_for_status=Mock(),
                json=Mock(return_value={"embedding": [0.1, 0.2]}),
            )
            assert self._embedder().embed(["one"]) == [[0.1, 0.2]]

    def test_embed_handles_flat_embeddings_shape(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.post.return_value = Mock(
                raise_for_status=Mock(),
                json=Mock(return_value={"embeddings": [0.1, 0.2]}),
            )
            assert self._embedder().embed(["one"]) == [[0.1, 0.2]]

    def test_probe_ok_when_model_tag_matches_prefix(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.get.return_value = Mock(
                status_code=200,
                json=Mock(return_value={"models": [{"name": "nomic-embed-text:latest"}]}),
            )
            assert self._embedder().probe() is None
        mock_requests.get.assert_called_once_with(
            "http://localhost:11434/api/tags",
            timeout=rag.OLLAMA_PROBE_TIMEOUT_S,
        )

    def test_probe_reports_missing_model(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.get.return_value = Mock(
                status_code=200,
                json=Mock(return_value={"models": [{"name": "llama3:latest"}]}),
            )
            reason = self._embedder().probe()
        assert "not found" in reason
        assert "ollama pull" in reason

    def test_probe_reports_unreachable_server(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.get.side_effect = ConnectionError("refused")
            reason = self._embedder().probe()
        assert "unreachable" in reason

    def test_probe_reports_http_error(self):
        with patch("rag.requests") as mock_requests:
            mock_requests.get.return_value = Mock(status_code=500)
            assert "500" in self._embedder().probe()


# ===========================================================================
# RetrievedChunk dataclass
# ===========================================================================

class TestRetrievedChunk:
    def test_frozen(self):
        chunk = RetrievedChunk(content="c", source="s", namespace="n", score=0.5)
        with pytest.raises(Exception):
            chunk.score = 0.9

    def test_fields(self):
        chunk = RetrievedChunk(content="c", source="s", namespace="n", score=0.5)
        assert (chunk.content, chunk.source, chunk.namespace, chunk.score) == \
               ("c", "s", "n", 0.5)
