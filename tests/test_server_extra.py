"""
Phase 5/6/7 server tests: SSE streaming, API-key auth, path-traversal guard,
project search + metadata, /api/config, knowledge endpoints, job lifecycle
(_run_job) and startup restart recovery.
Complements the original server tests in test_project.py.
"""
import json
import os
import sys
import threading
import time
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import job_store
import server


client = TestClient(server.app)


@pytest.fixture(autouse=True)
def _isolated_jobs():
    snapshot = dict(server.jobs)
    remote_snapshot = set(server._remote_jobs)
    server.jobs.clear()
    server._remote_jobs.clear()
    yield
    server.jobs.clear()
    server.jobs.update(snapshot)
    server._remote_jobs.clear()
    server._remote_jobs.update(remote_snapshot)


def _finished_job(job_id="sse1", status="done"):
    return {
        "id": job_id,
        "requirement": "Build a thing",
        "status": status,
        "events": [{"ts": "t", "node": "coder", "status": "done"}],
        "project_dir": None,
        "pr_url": None,
        "error": None,
        "cost_usd": 0.12,
        "created_at": "2026-07-20T10:00:00",
    }


def _fast_poll_settings(poll=0.01):
    """Settings stub: tiny SSE poll interval, defaults for everything else."""
    class _S:
        def get(self, *path, default=None):
            if path == ("server", "poll_interval_s"):
                return poll
            return default
    return _S()


def _parse_sse(text):
    """Parse an SSE body into [(event_name, parsed_data_or_None), ...]."""
    frames = []
    for block in text.split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: "):]
            elif line.startswith("data: "):
                raw = line[len("data: "):]
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    data = None
        if name:
            frames.append((name, data))
    return frames


# ---------------------------------------------------------------------------
# API-key auth
# ---------------------------------------------------------------------------
class TestApiKeyAuth:
    def test_api_routes_locked_without_key(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        assert client.get("/api/projects").status_code == 401

    def test_header_unlocks(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        resp = client.get("/api/projects", headers={"X-API-Key": "sekret"})
        assert resp.status_code == 200

    def test_query_param_unlocks_for_sse(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        server.jobs["sse1"] = _finished_job()
        resp = client.get("/api/jobs/sse1/stream?api_key=sekret")
        assert resp.status_code == 200

    def test_wrong_key_rejected(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        resp = client.get("/api/projects", headers={"X-API-Key": "wrong"})
        assert resp.status_code == 401

    def test_non_api_paths_stay_open(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        assert client.get("/").status_code == 200

    def test_no_key_configured_means_open(self):
        assert client.get("/api/projects").status_code == 200


# ---------------------------------------------------------------------------
# SSE streaming
# ---------------------------------------------------------------------------
class TestSse:
    def test_stream_of_finished_job_yields_update_then_end(self):
        server.jobs["sse1"] = _finished_job()
        resp = client.get("/api/jobs/sse1/stream")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert "event: update" in resp.text
        assert "event: end" in resp.text
        # The update payload is the whole job snapshot.
        data_line = next(l for l in resp.text.splitlines() if l.startswith("data: {"))
        payload = json.loads(data_line[len("data: "):])
        assert payload["id"] == "sse1"
        assert payload["cost_usd"] == 0.12

    def test_error_job_also_terminates_stream(self):
        server.jobs["sse2"] = _finished_job("sse2", status="error")
        resp = client.get("/api/jobs/sse2/stream")
        assert "event: end" in resp.text

    def test_unknown_job_404(self):
        assert client.get("/api/jobs/nope/stream").status_code == 404

    def test_end_event_data_carries_final_job_snapshot(self):
        # Finding 22: stream-only consumers must get the terminal state from
        # the end frame itself, not have to refetch.
        server.jobs["sse3"] = _finished_job("sse3")
        frames = _parse_sse(client.get("/api/jobs/sse3/stream").text)
        end_payloads = [d for name, d in frames if name == "end"]
        assert end_payloads
        assert end_payloads[-1]["id"] == "sse3"
        assert end_payloads[-1]["status"] == "done"

    def test_lifetime_expiry_emits_expired_not_end(self, monkeypatch):
        # Finding 7: the 1-hour cap must be distinguishable from terminal
        # completion so clients re-attach instead of freezing.
        monkeypatch.setattr(server, "SSE_MAX_LIFETIME_S", 0)
        server.jobs["sse4"] = _finished_job("sse4", status="running")
        resp = client.get("/api/jobs/sse4/stream")
        assert resp.status_code == 200
        assert "event: expired" in resp.text
        assert "event: end" not in resp.text

    def test_last_update_before_end_is_terminal_snapshot(self, monkeypatch):
        # Finding 22: a job flipping to done mid-stream must never leave a
        # stale non-terminal snapshot as the final update frame, and the
        # terminal frame must already carry project_dir (writes are ordered
        # result-fields-then-status in _run_job).
        monkeypatch.setattr(server, "get_settings", lambda: _fast_poll_settings())
        job = _finished_job("race1", status="running")
        server.jobs["race1"] = job

        def flip():
            time.sleep(0.05)
            job["project_dir"] = "projects/x"   # result field first...
            job["status"] = "done"              # ...status flip last

        t = threading.Thread(target=flip)
        t.start()
        try:
            resp = client.get("/api/jobs/race1/stream")
        finally:
            t.join()
        frames = _parse_sse(resp.text)
        updates = [d for name, d in frames if name == "update"]
        assert updates[-1]["status"] == "done"
        assert updates[-1]["project_dir"] == "projects/x"
        end_payloads = [d for name, d in frames if name == "end"]
        assert end_payloads[-1]["status"] == "done"
        assert end_payloads[-1]["project_dir"] == "projects/x"


# ---------------------------------------------------------------------------
# Multi-worker read-through: in-memory miss falls back to the SQLite mirror
# ---------------------------------------------------------------------------
class TestMultiWorkerReadThrough:
    def test_get_job_falls_back_to_db_and_caches(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("w1"))
        resp = client.get("/api/jobs/w1")
        assert resp.status_code == 200
        assert resp.json()["id"] == "w1"
        assert resp.json()["status"] == "done"
        assert "w1" in server.jobs          # cached into the hot store

    def test_db_running_job_is_not_marked_interrupted(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("w2", status="running"))
        body = client.get("/api/jobs/w2").json()
        assert body["status"] == "running"  # live in another worker
        assert body["error"] is None

    def test_remote_running_job_is_refreshed_from_db(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("w3", status="running"))
        assert client.get("/api/jobs/w3").json()["status"] == "running"
        done = _finished_job("w3", status="done")
        done["project_dir"] = "projects/x"
        job_store.save_job(db, done)        # the other worker finished it
        body = client.get("/api/jobs/w3").json()
        assert body["status"] == "done"
        assert body["project_dir"] == "projects/x"

    def test_get_job_still_404_when_nowhere(self):
        assert client.get("/api/jobs/absent").status_code == 404

    def test_stream_falls_back_to_db(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("w4"))
        resp = client.get("/api/jobs/w4/stream")
        assert resp.status_code == 200
        assert "event: update" in resp.text
        assert "event: end" in resp.text

    def test_stream_follows_db_updates_for_remote_job(self, monkeypatch):
        monkeypatch.setattr(server, "get_settings", lambda: _fast_poll_settings())
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("w5", status="running"))

        def finish_in_other_worker():
            time.sleep(0.05)
            done = _finished_job("w5", status="done")
            done["project_dir"] = "projects/y"
            job_store.save_job(db, done)

        t = threading.Thread(target=finish_in_other_worker)
        t.start()
        try:
            resp = client.get("/api/jobs/w5/stream")
        finally:
            t.join()
        frames = _parse_sse(resp.text)
        assert any(name == "end" for name, _ in frames)
        updates = [d for name, d in frames if name == "update"]
        assert updates[-1]["status"] == "done"
        assert updates[-1]["project_dir"] == "projects/y"


# ---------------------------------------------------------------------------
# _run_job lifecycle (finding 29) + terminal write ordering (finding 22)
# ---------------------------------------------------------------------------
class _RecordingDict(dict):
    """Job dict that records the order of key assignments."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_order = []

    def __setitem__(self, key, value):
        self.set_order.append(key)
        super().__setitem__(key, value)


class TestRunJob:
    def _seed(self, job_id="j1", cls=dict):
        job = cls(_finished_job(job_id, status="queued"))
        job["events"] = []
        job["cost_usd"] = None
        server.jobs[job_id] = job
        return job

    def _assert_semaphore_released(self):
        assert server._semaphore.acquire(blocking=False)
        server._semaphore.release()

    def test_success_path(self, monkeypatch):
        job = self._seed()

        def fake_pipeline(requirement, repo_path=None, on_event=None,
                          agents=None, model_overrides=None, use_spec_cache=None):
            assert requirement == "Build X"
            on_event({"node": "coder", "status": "done"})
            on_event({"node": "github_publisher",
                      "pr_url": "http://pr/1", "cost_usd": 0.5})
            return "projects/20260721-x"

        monkeypatch.setattr(server, "run_pipeline", fake_pipeline)
        server._run_job("j1", "Build X")

        assert job["status"] == "done"
        assert job["project_dir"] == "projects/20260721-x"
        assert job["pr_url"] == "http://pr/1"        # mirrored from event
        assert job["cost_usd"] == 0.5                # mirrored from event
        assert len(job["events"]) == 2
        assert all("ts" in e for e in job["events"])
        persisted = job_store.load_job(os.environ["AI_SWARM_DB_PATH"], "j1")
        assert persisted["status"] == "done"
        assert persisted["project_dir"] == "projects/20260721-x"
        self._assert_semaphore_released()

    def test_error_path(self, monkeypatch):
        job = self._seed("j2")
        monkeypatch.setattr(
            server, "run_pipeline",
            MagicMock(side_effect=RuntimeError("boom")))
        server._run_job("j2", "Build X")

        assert job["status"] == "error"
        assert job["error"] == "boom"
        persisted = job_store.load_job(os.environ["AI_SWARM_DB_PATH"], "j2")
        assert persisted["status"] == "error"
        assert persisted["error"] == "boom"
        self._assert_semaphore_released()

    def test_success_sets_project_dir_before_status(self, monkeypatch):
        # Finding 22: the status flip must be the LAST terminal write so any
        # snapshot observing status=done already sees project_dir.
        job = self._seed("j3", cls=_RecordingDict)
        monkeypatch.setattr(
            server, "run_pipeline",
            MagicMock(return_value="projects/x"))
        server._run_job("j3", "Build X")
        assert job.set_order[-1] == "status"
        assert "project_dir" in job.set_order[:-1]
        assert job["status"] == "done"

    def test_error_sets_error_before_status(self, monkeypatch):
        job = self._seed("j4", cls=_RecordingDict)
        monkeypatch.setattr(
            server, "run_pipeline",
            MagicMock(side_effect=RuntimeError("boom")))
        server._run_job("j4", "Build X")
        assert job.set_order[-1] == "status"
        assert "error" in job.set_order[:-1]
        assert job["status"] == "error"

    def test_terminal_save_is_critical(self, monkeypatch):
        saves = []
        real_save = job_store.save_job

        def spy_save(db_path, job, critical=False):
            saves.append((job.get("status"), critical))
            real_save(db_path, job, critical=critical)

        monkeypatch.setattr(server.job_store, "save_job", spy_save)
        self._seed("j5")
        monkeypatch.setattr(
            server, "run_pipeline", MagicMock(return_value="projects/x"))
        server._run_job("j5", "Build X")
        assert saves[-1] == ("done", True)   # terminal save retried+logged


# ---------------------------------------------------------------------------
# Startup restart recovery (findings 29 + 21)
# ---------------------------------------------------------------------------
class TestStartupRecovery:
    def test_startup_loads_persisted_jobs(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("boot1"))
        with TestClient(server.app) as c:      # context manager fires startup
            assert "boot1" in server.jobs
            assert c.get("/api/jobs/boot1").json()["status"] == "done"

    def test_startup_persists_interrupted_rewrite(self):
        # Finding 21: the queued/running -> interrupted rewrite must be
        # written back so DB and served state agree.
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("boot2", status="running"))
        with TestClient(server.app):
            assert server.jobs["boot2"]["status"] == "error"
            assert "interrupted" in server.jobs["boot2"]["error"]
        row = job_store.load_job(db, "boot2")   # raw persisted row
        assert row["status"] == "error"
        assert "interrupted" in row["error"]

    def test_startup_does_not_overwrite_in_memory_job(self):
        db = os.environ["AI_SWARM_DB_PATH"]
        job_store.save_job(db, _finished_job("boot3", status="running"))
        in_mem = _finished_job("boot3", status="done")
        server.jobs["boot3"] = in_mem
        with TestClient(server.app):
            assert server.jobs["boot3"] is in_mem   # setdefault semantics


# ---------------------------------------------------------------------------
# Job creation extensions (Phase 4/6 fields)
# ---------------------------------------------------------------------------
class TestCreateJobExtensions:
    def test_invalid_model_override_rejected(self):
        resp = client.post("/api/jobs", json={
            "requirement": "Build X",
            "model_overrides": {"coder": "not-a-spec"},
        })
        assert resp.status_code == 400
        assert "coder" in resp.json()["detail"]

    def test_custom_fields_stored_on_job(self, monkeypatch):
        monkeypatch.setattr(server.threading, "Thread", MagicMock())
        resp = client.post("/api/jobs", json={
            "requirement": "Build X",
            "agents": ["security", "docs"],
            "model_overrides": {"coder": "ollama/codestral"},
            "use_spec_cache": False,
        })
        job_id = resp.json()["job_id"]
        job = server.jobs[job_id]
        assert job["agents"] == ["security", "docs"]
        assert job["model_overrides"] == {"coder": "ollama/codestral"}
        assert job["status"] == "queued"

    def test_unknown_override_agent_rejected_with_400(self):
        resp = client.post("/api/jobs", json={
            "requirement": "Build X",
            "model_overrides": {"bogus": "ollama/codestral"},
        })
        assert resp.status_code == 400
        assert "bogus" in resp.json()["detail"]

    def test_short_override_names_normalised(self, monkeypatch):
        monkeypatch.setattr(server.threading, "Thread", MagicMock())
        resp = client.post("/api/jobs", json={
            "requirement": "Build X",
            "model_overrides": {"devops": "ollama/codestral"},
        })
        job = server.jobs[resp.json()["job_id"]]
        assert job["model_overrides"] == {"devops_agent": "ollama/codestral"}


# ---------------------------------------------------------------------------
# Project listing: search + metadata
# ---------------------------------------------------------------------------
class TestProjectSearchAndMetadata:
    @pytest.fixture
    def projects_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        base = tmp_path / "projects"
        inv = base / "20260101-inventory-api"
        inv.mkdir(parents=True)
        (inv / "requirement.txt").write_text("Inventory REST API", encoding="utf-8")
        (inv / "audit").mkdir()
        (inv / "audit" / "test_results.txt").write_text("PASSED\n1 passed",
                                                        encoding="utf-8")
        (inv / "audit" / "costs.json").write_text(
            json.dumps({"total_usd": 1.23}), encoding="utf-8")
        (inv / "audit" / "security_report.md").write_text("# clean",
                                                          encoding="utf-8")

        blog = base / "20260102-blog-engine"
        blog.mkdir()
        (blog / "requirement.txt").write_text("Blog engine", encoding="utf-8")
        (blog / "audit").mkdir()
        (blog / "audit" / "security_block.txt").write_text("blocked",
                                                           encoding="utf-8")
        return base

    def test_search_filters_by_requirement(self, projects_dir):
        result = client.get("/api/projects?q=inventory").json()
        assert [p["id"] for p in result] == ["20260101-inventory-api"]

    def test_search_matches_directory_name(self, projects_dir):
        result = client.get("/api/projects?q=blog-engine").json()
        assert [p["id"] for p in result] == ["20260102-blog-engine"]

    def test_no_query_returns_all(self, projects_dir):
        assert len(client.get("/api/projects").json()) == 2

    def test_metadata_fields(self, projects_dir):
        by_id = {p["id"]: p for p in client.get("/api/projects").json()}
        inv = by_id["20260101-inventory-api"]
        assert inv["test_status"] == "passed"
        assert inv["cost_usd"] == 1.23
        assert inv["security_status"] == "clean"
        blog = by_id["20260102-blog-engine"]
        assert blog["security_status"] == "blocked"
        assert blog["cost_usd"] is None


# ---------------------------------------------------------------------------
# Path-traversal guard on the file API
# ---------------------------------------------------------------------------
class TestFileTraversalGuard:
    @pytest.fixture
    def project_tree(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        p1 = tmp_path / "projects" / "p1"
        p1.mkdir(parents=True)
        (p1 / "ok.txt").write_text("legit content", encoding="utf-8")
        (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
        (tmp_path / "projects" / "stray.txt").write_text("stray", encoding="utf-8")
        return tmp_path

    def test_legitimate_file_served(self, project_tree):
        resp = server.get_file("p1", "ok.txt")
        assert json.loads(resp.body)["content"] == "legit content"

    def test_dotdot_in_file_path_rejected(self, project_tree):
        with pytest.raises(HTTPException) as exc:
            server.get_file("p1", "../../secret.txt")
        assert exc.value.status_code == 404

    def test_escape_to_sibling_project_dir_rejected(self, project_tree):
        with pytest.raises(HTTPException) as exc:
            server.get_file("p1", "../stray.txt")
        assert exc.value.status_code == 404

    def test_dotdot_project_id_rejected(self, project_tree):
        with pytest.raises(HTTPException) as exc:
            server.get_file("..", "secret.txt")
        assert exc.value.status_code == 404

    def test_missing_file_404(self, project_tree):
        with pytest.raises(HTTPException):
            server.get_file("p1", "absent.txt")


# ---------------------------------------------------------------------------
# /api/config
# ---------------------------------------------------------------------------
class TestConfigEndpoint:
    def test_shape(self):
        cfg = client.get("/api/config").json()
        for key in ("agents", "specialists", "providers", "model_suggestions",
                    "spec_cache_enabled", "rag", "auth_required", "models",
                    "max_concurrent_jobs"):
            assert key in cfg
        assert cfg["auth_required"] is False
        assert set(cfg["specialists"]["available"]) == {
            "security_agent", "devops_agent", "docs_agent"
        }
        assert "coder" in cfg["agents"]

    def test_auth_required_reflects_env(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_API_KEY", "sekret")
        cfg = client.get("/api/config", headers={"X-API-Key": "sekret"}).json()
        assert cfg["auth_required"] is True


# ---------------------------------------------------------------------------
# Knowledge endpoints (Phase 7) — RAG faked at the module boundary
# ---------------------------------------------------------------------------
def _fake_rag(kb):
    mod = types.ModuleType("rag")
    mod.get_knowledge_base = lambda: kb
    return mod


class TestKnowledgeEndpoints:
    def test_requires_url_or_text(self):
        assert client.post("/api/knowledge", json={}).status_code == 400

    def test_503_when_kb_unavailable(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(None))
        resp = client.post("/api/knowledge", json={"text": "hello"})
        assert resp.status_code == 503

    def test_503_when_kb_reports_unavailable(self, monkeypatch):
        kb = SimpleNamespace(available=False, unavailable_reason="chromadb missing")
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.post("/api/knowledge", json={"text": "hello"})
        assert resp.status_code == 503
        assert "chromadb" in resp.json()["detail"]

    def test_text_ingest(self, monkeypatch):
        kb = SimpleNamespace(
            available=True,
            ingest_text=MagicMock(return_value=3),
        )
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.post("/api/knowledge",
                           json={"text": "domain knowledge", "source": "notes"})
        assert resp.status_code == 200
        assert resp.json() == {"source": "notes", "namespace": "global", "chunks": 3}
        kb.ingest_text.assert_called_once_with(
            "domain knowledge", source="notes", namespace="global")

    def test_url_ingest(self, monkeypatch):
        kb = SimpleNamespace(
            available=True,
            ingest_url=MagicMock(return_value=7),
        )
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.post("/api/knowledge",
                           json={"url": "https://example.com/doc",
                                 "namespace": "team"})
        assert resp.json()["chunks"] == 7
        kb.ingest_url.assert_called_once_with("https://example.com/doc",
                                              namespace="team")

    def test_ingest_failure_becomes_422(self, monkeypatch):
        kb = SimpleNamespace(
            available=True,
            ingest_url=MagicMock(side_effect=RuntimeError(
                "500 error for url: http://169.254.169.254/latest/meta-data")),
        )
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.post("/api/knowledge", json={"url": "https://x.example"})
        assert resp.status_code == 422
        # Finding 9: no raw-exception echo — the detail must not leak the
        # underlying error text (internal URL / status oracle).
        assert resp.json()["detail"] == "Ingestion failed"

    def test_ingest_validation_error_also_generic(self, monkeypatch):
        # rag.py may raise ValueError for rejected/unsafe URLs — same generic
        # detail applies.
        kb = SimpleNamespace(
            available=True,
            ingest_url=MagicMock(side_effect=ValueError(
                "URL resolves to a private address")),
        )
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.post("/api/knowledge", json={"url": "http://internal"})
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Ingestion failed"

    def test_stats_available(self, monkeypatch):
        kb = SimpleNamespace(available=True,
                             stats=lambda: {"global": 5, "proj": 2})
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(kb))
        resp = client.get("/api/knowledge/stats")
        assert resp.json() == {"available": True,
                               "namespaces": {"global": 5, "proj": 2}}

    def test_stats_unavailable(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "rag", _fake_rag(None))
        resp = client.get("/api/knowledge/stats")
        assert resp.json() == {"available": False, "namespaces": {}}
