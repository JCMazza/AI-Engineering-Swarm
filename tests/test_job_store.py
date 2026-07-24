"""Unit tests for job_store.py — SQLite job persistence (Phase 5)."""
import json
import logging
import sqlite3

import job_store


def _job(job_id="j1", status="done", **extra):
    return {
        "id": job_id,
        "status": status,
        "created_at": "2026-07-20T10:00:00",
        "requirement": "Build a thing",
        "events": [{"node": "coder", "status": "done"}],
        **extra,
    }


class TestRoundtrip:
    def test_save_then_load(self, tmp_path):
        db = tmp_path / "jobs.db"
        job = _job()
        job_store.save_job(db, job)
        loaded = job_store.load_jobs(db)
        assert loaded == {"j1": job}

    def test_upsert_updates_in_place(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job(status="queued"))
        job_store.save_job(db, _job(status="done", pr_url="http://pr"))
        loaded = job_store.load_jobs(db)
        assert len(loaded) == 1
        assert loaded["j1"]["status"] == "done"
        assert loaded["j1"]["pr_url"] == "http://pr"

    def test_multiple_jobs(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job("a"))
        job_store.save_job(db, _job("b"))
        assert set(job_store.load_jobs(db)) == {"a", "b"}


class TestInterruptedJobs:
    def test_queued_and_running_marked_as_errors(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job("q", status="queued"))
        job_store.save_job(db, _job("r", status="running"))
        job_store.save_job(db, _job("d", status="done"))
        loaded = job_store.load_jobs(db)
        assert loaded["q"]["status"] == "error"
        assert "interrupted" in loaded["q"]["error"]
        assert loaded["r"]["status"] == "error"
        assert loaded["d"]["status"] == "done"


class TestResilience:
    def test_load_missing_db_returns_empty(self, tmp_path):
        assert job_store.load_jobs(tmp_path / "absent.db") == {}

    def test_corrupt_row_skipped(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job("good"))
        with sqlite3.connect(db) as conn:
            conn.execute(
                "INSERT INTO jobs (id, status, created_at, data) "
                "VALUES ('bad', 'done', '', '{not json')"
            )
        loaded = job_store.load_jobs(db)
        assert set(loaded) == {"good"}

    def test_save_to_invalid_path_is_swallowed(self, tmp_path):
        job_store.save_job(tmp_path / "no-such-dir" / "jobs.db", _job())

    def test_save_unserialisable_job_is_swallowed(self, tmp_path):
        job = _job()
        job["thread"] = object()   # not JSON-serialisable
        job_store.save_job(tmp_path / "jobs.db", job)
        assert job_store.load_jobs(tmp_path / "jobs.db") == {}

    def test_save_failure_logs_warning(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="job_store"):
            job_store.save_job(tmp_path / "no-such-dir" / "jobs.db", _job())
        assert any("Failed to persist job" in r.message for r in caplog.records)

    def test_unserialisable_job_logs_warning(self, tmp_path, caplog):
        job = _job()
        job["thread"] = object()
        with caplog.at_level(logging.WARNING, logger="job_store"):
            job_store.save_job(tmp_path / "jobs.db", job)
        assert any("not persistable" in r.message for r in caplog.records)


class TestCriticalSave:
    def test_critical_save_retries_transient_failure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(job_store, "_RETRY_DELAY_S", 0)
        db = tmp_path / "jobs.db"
        real_connect = job_store._connect
        calls = {"n": 0}

        def flaky_connect(path):
            calls["n"] += 1
            if calls["n"] < 3:
                raise sqlite3.OperationalError("database is locked")
            return real_connect(path)

        monkeypatch.setattr(job_store, "_connect", flaky_connect)
        job_store.save_job(db, _job(), critical=True)
        assert calls["n"] == 3
        assert job_store.load_jobs(db)["j1"]["status"] == "done"

    def test_critical_save_gives_up_after_retries_and_logs(
            self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(job_store, "_RETRY_DELAY_S", 0)
        calls = {"n": 0}

        def broken_connect(path):
            calls["n"] += 1
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(job_store, "_connect", broken_connect)
        with caplog.at_level(logging.WARNING, logger="job_store"):
            job_store.save_job(tmp_path / "jobs.db", _job(), critical=True)  # no raise
        assert calls["n"] == job_store._CRITICAL_ATTEMPTS
        assert any("Failed to persist job" in r.message for r in caplog.records)

    def test_non_critical_save_does_not_retry(self, tmp_path, monkeypatch):
        monkeypatch.setattr(job_store, "_RETRY_DELAY_S", 0)
        calls = {"n": 0}

        def broken_connect(path):
            calls["n"] += 1
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(job_store, "_connect", broken_connect)
        job_store.save_job(tmp_path / "jobs.db", _job())
        assert calls["n"] == 1


class TestLoadJob:
    def test_load_single_job(self, tmp_path):
        db = tmp_path / "jobs.db"
        job = _job()
        job_store.save_job(db, job)
        job_store.save_job(db, _job("other"))
        assert job_store.load_job(db, "j1") == job

    def test_missing_id_returns_none(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job())
        assert job_store.load_job(db, "nope") is None

    def test_missing_db_returns_none_without_creating_file(self, tmp_path):
        db = tmp_path / "absent.db"
        assert job_store.load_job(db, "j1") is None
        assert not db.exists()

    def test_does_not_mark_running_job_interrupted(self, tmp_path):
        # Unlike load_jobs(), the job may be live in ANOTHER worker process:
        # the stored status must come back untouched.
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job(status="running"))
        loaded = job_store.load_job(db, "j1")
        assert loaded["status"] == "running"
        assert "error" not in loaded

    def test_corrupt_row_returns_none(self, tmp_path):
        db = tmp_path / "jobs.db"
        job_store.save_job(db, _job("good"))
        with sqlite3.connect(db) as conn:
            conn.execute(
                "INSERT INTO jobs (id, status, created_at, data) "
                "VALUES ('bad', 'done', '', '{not json')"
            )
        assert job_store.load_job(db, "bad") is None
        assert job_store.load_job(db, "good") is not None
