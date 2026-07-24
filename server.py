"""
AI Software Factory — Web UI + API
Run: uvicorn server:app --reload --port 8000

Phase 5 hardening:
- jobs mirrored to SQLite (jobs.db) and reloaded on startup
- bounded concurrency via a semaphore (AI_SWARM_MAX_CONCURRENCY)
- Server-Sent Events at /api/jobs/{id}/stream for the live swarm view
- optional API-key auth (AI_SWARM_API_KEY → X-API-Key header / ?api_key=)
- project search (?q=), per-project cost + security status
- the single-page pixel-art UI lives in static/ (no build step, no CDN deps)
"""
import asyncio
import json
import logging
import os
import secrets
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import job_store
from config import get_settings
from cost_tracker import load_costs
from model_registry import ModelRegistryError, health_report, parse_spec
from pipeline import (
    run_pipeline, normalize_model_overrides, OPUS_ID, SONNET_ID,
    _resolve_specialists,
)

logger = logging.getLogger(__name__)

app = FastAPI(title="AI Software Factory")

STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory job store  {job_id -> job_dict}; mirrored to SQLite for restarts.
jobs: dict[str, dict] = {}

_semaphore = threading.Semaphore(
    int(get_settings().get("server", "max_concurrent_jobs", default=2))
)

SSE_MAX_LIFETIME_S = 3600


def _db_path() -> str:
    return os.getenv("AI_SWARM_DB_PATH",
                     get_settings().get("server", "db_path", default="jobs.db"))


# Job ids first seen via the SQLite mirror rather than created in this process
# (uvicorn multi-worker): these are re-read from the DB while non-terminal so
# GET/stream polling stays fresh across workers.
_remote_jobs: set[str] = set()


def _lookup_job(job_id: str) -> Optional[dict]:
    """In-memory dict first (the hot store), falling back to the SQLite
    mirror for jobs created by another worker process. DB hits are cached
    into `jobs`; non-terminal remote jobs are refreshed from the DB on each
    call so their progress is visible from this worker."""
    job = jobs.get(job_id)
    if job is not None and (
        job_id not in _remote_jobs or job.get("status") in ("done", "error")
    ):
        return job
    fresh = job_store.load_job(_db_path(), job_id)
    if fresh is not None:
        _remote_jobs.add(job_id)
        jobs[job_id] = fresh
        return fresh
    return job


@app.on_event("startup")
def _load_persisted_jobs() -> None:
    db_path = _db_path()
    for job_id, job in job_store.load_jobs(db_path).items():
        if jobs.setdefault(job_id, job) is job and \
                job.get("error") == "interrupted by server restart":
            # load_jobs rewrote a queued/running row in memory only; persist
            # the rewrite so the DB agrees with the state we now serve.
            job_store.save_job(db_path, job)


# ---------------------------------------------------------------------------
# Optional API-key auth (Phase 5)
# ---------------------------------------------------------------------------
@app.middleware("http")
async def _api_key_guard(request: Request, call_next):
    key = os.getenv("AI_SWARM_API_KEY")
    if key and request.url.path.startswith("/api"):
        provided = (request.headers.get("x-api-key")
                    or request.query_params.get("api_key") or "")
        # Constant-time comparison: a plain != short-circuits on the first
        # differing byte and leaks the correct-prefix length via timing.
        if not secrets.compare_digest(provided.encode("utf-8"), key.encode("utf-8")):
            return JSONResponse({"detail": "Invalid or missing API key"}, status_code=401)
    return await call_next(request)


# ---------------------------------------------------------------------------
# Background runner
# ---------------------------------------------------------------------------
def _run_job(job_id: str, requirement: str, repo_path: Optional[str] = None,
             agents: Optional[list] = None,
             model_overrides: Optional[dict] = None,
             use_spec_cache: Optional[bool] = None) -> None:
    job = jobs[job_id]

    def on_event(event: dict) -> None:
        entry = {"ts": datetime.now().isoformat(timespec="seconds"), **event}
        job["events"].append(entry)
        if event.get("pr_url"):
            job["pr_url"] = event["pr_url"]
        if "cost_usd" in event:
            job["cost_usd"] = event["cost_usd"]
        job_store.save_job(_db_path(), job)

    with _semaphore:
        try:
            job["status"] = "running"
            job_store.save_job(_db_path(), job)
            project_dir = run_pipeline(
                requirement,
                repo_path=repo_path,
                on_event=on_event,
                agents=agents,
                model_overrides=model_overrides,
                use_spec_cache=use_spec_cache,
            )
            # Result fields BEFORE the status flip (dict writes are atomic
            # under the GIL): any SSE/poll snapshot that observes a terminal
            # status is guaranteed to already carry its result fields.
            job["project_dir"] = str(project_dir)
            job["status"]      = "done"
        except Exception as exc:   # noqa: BLE001 — job errors surface via the API
            job["error"]  = str(exc)
            job["status"] = "error"
        # Terminal save must stick — retried + logged on failure so a finished
        # job can't be resurrected as "interrupted" after a restart.
        job_store.save_job(_db_path(), job, critical=True)


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------
class RunRequest(BaseModel):
    requirement: str
    repo_path: Optional[str] = None
    agents: Optional[list[str]] = None            # specialist selection (Phase 4)
    model_overrides: Optional[dict[str, str]] = None  # agent → provider/model (Phase 6)
    use_spec_cache: Optional[bool] = None         # RFC-001 OPT-5


@app.post("/api/jobs")
def create_job(body: RunRequest) -> dict:
    overrides = body.model_overrides
    if overrides:
        try:
            overrides = normalize_model_overrides(overrides)   # 'devops' → 'devops_agent'
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        for agent_name, spec in overrides.items():
            try:
                parse_spec(spec)
            except ModelRegistryError as exc:
                raise HTTPException(400, f"Invalid model for {agent_name!r}: {exc}")

    job_id = uuid.uuid4().hex[:8]
    jobs[job_id] = {
        "id":              job_id,
        "requirement":     body.requirement,
        "repo_path":       body.repo_path,
        "agents":          body.agents,
        "model_overrides": overrides,
        "status":          "queued",
        "events":          [],
        "project_dir":     None,
        "pr_url":          None,
        "error":           None,
        "cost_usd":        None,
        "created_at":      datetime.now().isoformat(timespec="seconds"),
    }
    job_store.save_job(_db_path(), jobs[job_id])
    t = threading.Thread(
        target=_run_job,
        args=(job_id, body.requirement, body.repo_path,
              body.agents, overrides, body.use_spec_cache),
        daemon=True,
    )
    t.start()
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = _lookup_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@app.get("/api/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> StreamingResponse:
    """Server-Sent Events: pushes the job snapshot whenever it changes.

    Frames: `update` (job JSON on every change), `end` (terminal — its data
    carries the final job JSON), `expired` (lifetime cap hit while the job is
    still live; clients should re-attach or fall back to polling).
    """
    if _lookup_job(job_id) is None:
        raise HTTPException(404, "Job not found")

    poll = float(get_settings().get("server", "poll_interval_s", default=0.5))

    async def event_source():
        last_payload = None
        elapsed = 0.0
        while elapsed < SSE_MAX_LIFETIME_S:
            job = _lookup_job(job_id)
            if job is None:
                break
            # Snapshot once; both the update payload and the end-of-stream
            # decision use it, so the final update frame can never be a stale
            # non-terminal view of a job that just flipped to done/error.
            snapshot = dict(job)
            payload = json.dumps(snapshot, default=str)
            if payload != last_payload:
                last_payload = payload
                yield f"event: update\ndata: {payload}\n\n"
            if snapshot.get("status") in ("done", "error"):
                yield f"event: end\ndata: {payload}\n\n"
                return
            await asyncio.sleep(poll)
            elapsed += poll
        # Lifetime cap reached while the job is still live — distinct from
        # the terminal `end` frame so clients reconnect instead of freezing.
        yield "event: expired\ndata: {}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/projects")
def list_projects(q: Optional[str] = None) -> list:
    base = Path("projects")
    if not base.exists():
        return []
    needle = (q or "").strip().lower()
    result = []
    for p in sorted(base.iterdir(), reverse=True):
        if not p.is_dir():
            continue
        req_file          = p / "requirement.txt"
        test_results_file = p / "audit" / "test_results.txt"

        requirement = req_file.read_text(encoding="utf-8").strip() if req_file.exists() else ""
        if needle and needle not in p.name.lower() and needle not in requirement.lower():
            continue

        test_status = None
        if test_results_file.exists():
            first_line = test_results_file.read_text(encoding="utf-8").split("\n", 1)[0]
            test_status = "passed" if first_line == "PASSED" else "failed"

        pr_url_file = p / "pr_url.txt"
        pr_url = pr_url_file.read_text(encoding="utf-8").strip() if pr_url_file.exists() else None

        security_status = None
        if (p / "audit" / "security_block.txt").exists():
            security_status = "blocked"
        elif (p / "audit" / "security_report.md").exists():
            security_status = "clean"

        costs = load_costs(p)

        result.append({
            "id":              p.name,
            "requirement":     requirement,
            "files":           [str(f.relative_to(p)) for f in sorted(p.rglob("*")) if f.is_file()],
            "test_status":     test_status,
            "pr_url":          pr_url,
            "security_status": security_status,
            "cost_usd":        costs.get("total_usd") if costs else None,
        })
    return result


@app.get("/api/projects/{project_id}/files/{file_path:path}")
def get_file(project_id: str, file_path: str) -> JSONResponse:
    projects_root = Path("projects").resolve()
    base = (projects_root / project_id).resolve()
    target = (base / file_path).resolve()
    # Path-traversal guard: both the project dir and the file must stay
    # inside projects/.
    if not (base.is_relative_to(projects_root) and target.is_relative_to(base)):
        raise HTTPException(404, "File not found")
    if not target.exists() or not target.is_file():
        raise HTTPException(404, "File not found")
    return JSONResponse(
        {"content": target.read_text(encoding="utf-8", errors="replace")}
    )


# ---------------------------------------------------------------------------
# Configuration + health (Phase 6)
# ---------------------------------------------------------------------------
@app.get("/api/config")
def get_config() -> dict:
    settings = get_settings()
    agent_models = settings.agent_models()

    rag_info: dict = {"available": False, "reason": None}
    try:
        import rag
        kb = rag.get_knowledge_base()
        if kb is not None and getattr(kb, "available", True):
            rag_info = {"available": True, "reason": None}
        else:
            reason = getattr(kb, "unavailable_reason", None) if kb is not None else None
            rag_info = {"available": False,
                        "reason": reason or
                        "RAG disabled or dependencies/embeddings unavailable"}
    except Exception as exc:   # noqa: BLE001 — config endpoint must never 500
        rag_info = {"available": False, "reason": str(exc)}

    return {
        "agents": agent_models,
        "specialists": {
            "available": ["security_agent", "devops_agent", "docs_agent"],
            "default":   list(_resolve_specialists(None)),
        },
        "providers": health_report(list(agent_models.values())),
        "model_suggestions": settings.get("ui", "model_suggestions", default=[]) or [],
        "spec_cache_enabled": bool(settings.get("spec_cache", "enabled", default=True)),
        "rag": rag_info,
        "auth_required": bool(os.getenv("AI_SWARM_API_KEY")),
        "models": {"opus": OPUS_ID, "sonnet": SONNET_ID},
        "max_concurrent_jobs": settings.get("server", "max_concurrent_jobs", default=2),
    }


# ---------------------------------------------------------------------------
# Knowledge base (Phase 7)
# ---------------------------------------------------------------------------
class KnowledgeRequest(BaseModel):
    url: Optional[str] = None
    text: Optional[str] = None
    source: Optional[str] = None      # label for raw text ingests
    namespace: str = "global"


def _knowledge_base_or_503():
    try:
        import rag
    except ImportError:
        raise HTTPException(503, "RAG module not available")
    kb = rag.get_knowledge_base()
    if kb is None or not getattr(kb, "available", True):
        reason = getattr(kb, "unavailable_reason", None) if kb is not None else None
        raise HTTPException(
            503, reason or "Knowledge base unavailable — install RAG extras "
                 "(pip install -r requirements-optional.txt) and check embeddings"
        )
    return kb


@app.post("/api/knowledge")
def ingest_knowledge(body: KnowledgeRequest) -> dict:
    if not body.url and not body.text:
        raise HTTPException(400, "Provide 'url' or 'text'")
    kb = _knowledge_base_or_503()
    try:
        if body.url:
            chunks = kb.ingest_url(body.url, namespace=body.namespace)
            source = body.url
        else:
            source = body.source or "pasted-text"
            chunks = kb.ingest_text(body.text, source=source, namespace=body.namespace)
    except Exception as exc:   # noqa: BLE001 — surface ingestion errors as 422
        # Generic detail only: the raw exception can echo internal URLs/status
        # codes back to the caller (SSRF oracle). Details stay server-side.
        logger.warning("Knowledge ingestion failed (url=%r, source=%r): %s",
                       body.url, body.source, exc)
        raise HTTPException(422, "Ingestion failed")
    return {"source": source, "namespace": body.namespace, "chunks": chunks}


@app.get("/api/knowledge/stats")
def knowledge_stats() -> dict:
    try:
        import rag
        kb = rag.get_knowledge_base()
        if kb is None or not getattr(kb, "available", True):
            return {"available": False, "namespaces": {}}
        return {"available": True, "namespaces": kb.stats()}
    except Exception:   # noqa: BLE001
        return {"available": False, "namespaces": {}}


# ---------------------------------------------------------------------------
# Web UI
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return HTMLResponse(index_file.read_text(encoding="utf-8"))
    return HTMLResponse(
        "<h1>AI Software Factory</h1><p>static/index.html is missing.</p>",
        status_code=200,
    )
