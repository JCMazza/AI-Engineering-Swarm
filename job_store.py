"""
SQLite-backed job persistence (ROADMAP Phase 5).

The in-memory `server.jobs` dict stays the hot store the API serves from;
every mutation is mirrored here so jobs survive server restarts. Jobs are
stored as one JSON blob per row — resilient to schema drift, and the only
queries we need are "load everything" and "upsert one".
"""
import json
import logging
import sqlite3
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    status     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data       TEXT NOT NULL
)
"""

INTERRUPTED_STATUSES = ("queued", "running")

# Terminal saves (status done/error) matter: if they are lost, a finished job
# is resurrected as "interrupted by server restart" on the next startup.
_CRITICAL_ATTEMPTS = 3
_RETRY_DELAY_S = 0.2


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def save_job(db_path: str | Path, job: dict, critical: bool = False) -> None:
    """Insert or update one job. Failures never raise — persistence is a
    durability nicety, never worth killing a request over — but they are
    logged so they stay observable.

    ``critical=True`` marks a must-persist save (terminal done/error states):
    transient DB failures are retried with a short backoff before giving up.
    """
    attempts = _CRITICAL_ATTEMPTS if critical else 1
    for attempt in range(1, attempts + 1):
        try:
            with _connect(db_path) as conn:
                conn.execute(
                    "INSERT INTO jobs (id, status, created_at, data) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET status = excluded.status, "
                    "data = excluded.data",
                    (
                        job["id"],
                        job.get("status", "unknown"),
                        job.get("created_at", ""),
                        json.dumps(job),
                    ),
                )
            return
        except (TypeError, KeyError) as exc:
            # Unserialisable/malformed job dict — deterministic, no retry.
            logger.warning("Job not persistable (id=%s): %s", job.get("id"), exc)
            return
        except (sqlite3.Error, OSError) as exc:
            if attempt < attempts:
                time.sleep(_RETRY_DELAY_S * attempt)
                continue
            logger.warning(
                "Failed to persist job %s (status=%s) after %d attempt(s): %s",
                job.get("id"), job.get("status"), attempts, exc,
            )


def load_job(db_path: str | Path, job_id: str) -> dict | None:
    """
    Load one persisted job by id — the read-through path for multi-worker
    deployments where a job was created in another process's memory.

    Unlike load_jobs(), the status is returned exactly as stored: the job may
    be actively queued/running in another worker, so it must NOT be rewritten
    as interrupted.
    """
    path = Path(db_path)
    if not path.exists():
        return None
    try:
        with _connect(path) as conn:
            row = conn.execute(
                "SELECT data FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
    except (sqlite3.Error, OSError):
        return None
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return None


def load_jobs(db_path: str | Path) -> dict[str, dict]:
    """
    Load all persisted jobs keyed by id. Jobs that were queued/running when
    the server died are marked as interrupted errors — their threads are gone.
    """
    path = Path(db_path)
    if not path.exists():
        return {}
    jobs: dict[str, dict] = {}
    try:
        with _connect(path) as conn:
            rows = conn.execute(
                "SELECT data FROM jobs ORDER BY created_at"
            ).fetchall()
    except (sqlite3.Error, OSError):
        return {}
    for (data,) in rows:
        try:
            job = json.loads(data)
        except json.JSONDecodeError:
            continue
        if job.get("status") in INTERRUPTED_STATUSES:
            job["status"] = "error"
            job["error"] = "interrupted by server restart"
        jobs[job["id"]] = job
    return jobs
