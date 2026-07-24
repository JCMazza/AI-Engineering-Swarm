"""
Shared infrastructure for agent nodes (pipeline.py and specialists.py).

Provides:
- run-scoped event sink + cost tracker (contextvars, isolated per job thread)
- retrying LLM invocation with exponential backoff (tech debt: 429/503)
- verdict parsing that reads a trailing VERDICT line (RFC-001 OPT-3)
- prompt-cache-marked system messages (RFC-001 OPT-1, best effort)
- message/tag helpers and safe multi-file extraction from LLM output
"""
import random
import re
import time
from contextvars import ContextVar
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Optional

from langchain_core.messages import AIMessage, SystemMessage

from config import get_settings
from cost_tracker import CostTracker, extract_usage

# ---------------------------------------------------------------------------
# Run-scoped context (one pipeline run == one thread == one context)
# ---------------------------------------------------------------------------

EVENT_SINK: ContextVar[Optional[Callable[[dict], None]]] = ContextVar(
    "ai_swarm_event_sink", default=None
)
COST_TRACKER: ContextVar[Optional[CostTracker]] = ContextVar(
    "ai_swarm_cost_tracker", default=None
)


def emit(event: dict) -> None:
    """Send an event to the current run's sink, if any. Never raises."""
    sink = EVENT_SINK.get()
    if sink is None:
        return
    try:
        sink(event)
    except Exception:   # noqa: BLE001 — a broken UI callback must not kill the run
        pass


# ---------------------------------------------------------------------------
# Message / tag helpers (shared contract between agents)
# ---------------------------------------------------------------------------

def _last_tagged(messages: list, tag: str) -> str:
    return next(
        (m.content for m in reversed(messages)
         if isinstance(m, AIMessage) and tag in m.content),
        "",
    )


def _first_human(messages: list) -> str:
    """The original requirement — first HumanMessage regardless of position."""
    from langchain_core.messages import HumanMessage
    return next(
        (m.content for m in messages if isinstance(m, HumanMessage)),
        messages[0].content if messages else "",
    )


def _extract_code(text: str) -> str:
    """Pull code from fenced blocks; fall back to raw text."""
    blocks = re.findall(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    return "\n\n".join(blocks) if blocks else text


def _save(project_dir: str, rel_path: str, content: str) -> Path:
    p = Path(project_dir) / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def _strip_tag(content: str, tag: str) -> str:
    return content.replace(f"{tag}\n", "", 1)


# ---------------------------------------------------------------------------
# Multi-file extraction (devops_agent output → several artefacts)
# ---------------------------------------------------------------------------

_FILE_BLOCK_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:#+\s*)?FILE:[ \t]*([^\n`]+?)[ \t]*\n+```[\w.+-]*\n(.*?)```",
    re.DOTALL,
)


def is_safe_relpath(path: str) -> bool:
    """True when *path* is a plain relative path with no traversal tricks."""
    if not path or path.startswith(("/", "\\")):
        return False
    if PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute():
        return False
    parts = re.split(r"[\\/]+", path)
    return all(part not in ("", ".", "..") for part in parts)


def extract_named_files(text: str, allowed: Optional[set[str]] = None) -> dict[str, str]:
    """
    Parse 'FILE: <relpath>' + fenced-block pairs from LLM output.
    Unsafe paths are dropped; when *allowed* is given, only those exact
    (normalised, forward-slash) paths are kept. Returns {relpath: content}.
    """
    files: dict[str, str] = {}
    for raw_path, content in _FILE_BLOCK_RE.findall(text):
        rel = raw_path.strip().strip('"').strip("'")
        rel = rel.replace("\\", "/")
        if not is_safe_relpath(rel):
            continue
        if allowed is not None and rel not in allowed:
            continue
        files[rel] = content
    return files


# ---------------------------------------------------------------------------
# Verdict parsing (RFC-001 OPT-3)
# ---------------------------------------------------------------------------

def parse_verdict(text: str) -> bool:
    """
    True == approved. Prefers an explicit trailing 'VERDICT: APPROVED|REJECTED'
    line (reliable even when the review starts with 'APPROVED with caveats');
    falls back to the legacy first-word convention.
    """
    lines = [l.strip() for l in (text or "").strip().splitlines() if l.strip()]
    for line in reversed(lines):
        upper = line.upper()
        if upper.startswith("VERDICT:"):
            # Fail closed: only an affirmative leading APPROVED counts, so
            # 'NOT APPROVED', 'UNAPPROVED' and 'REJECTED (…APPROVED…)' reject.
            tail = upper.split(":", 1)[1].strip()
            return tail.startswith("APPROVED")
    return (text or "").strip().upper().startswith("APPROVED")


# ---------------------------------------------------------------------------
# System prompts with best-effort prompt caching (RFC-001 OPT-1)
# ---------------------------------------------------------------------------

def system_message(text: str) -> SystemMessage:
    """
    SystemMessage whose content stays a plain string (test/back-compat) but
    carries an Anthropic cache_control hint when prompt caching is enabled.
    Providers that ignore additional_kwargs are unaffected.
    """
    if get_settings().get("cost", "prompt_caching", default=False):
        return SystemMessage(
            content=text,
            additional_kwargs={"cache_control": {"type": "ephemeral"}},
        )
    return SystemMessage(content=text)


# ---------------------------------------------------------------------------
# Retrying invocation with cost tracking
# ---------------------------------------------------------------------------

_TRANSIENT_MARKERS = (
    "429", "503", "500", "rate limit", "ratelimit", "overloaded",
    "resource exhausted", "resourceexhausted", "service unavailable",
    "serviceunavailable", "quota", "deadline exceeded", "timed out",
    "timeout", "connection", "temporarily",
)


def is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    haystack = f"{type(exc).__name__} {exc}".lower()
    return any(marker in haystack for marker in _TRANSIENT_MARKERS)


def invoke_with_retry(llm: Any, messages: list, **kwargs: Any) -> Any:
    """
    llm.invoke with exponential backoff + jitter on transient failures
    (429/503/timeouts). Non-transient errors surface immediately.
    """
    retry_cfg = get_settings().get("retry", default={}) or {}
    attempts = max(1, int(retry_cfg.get("attempts", 4)))
    delay = float(retry_cfg.get("base_delay_s", 1.0))
    multiplier = float(retry_cfg.get("multiplier", 2.0))
    max_delay = float(retry_cfg.get("max_delay_s", 30.0))

    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return llm.invoke(messages, **kwargs)
        except Exception as exc:   # noqa: BLE001 — classified right below
            if not is_transient_error(exc) or attempt == attempts:
                raise
            last_exc = exc
            sleep_for = min(delay, max_delay) * (0.5 + random.random() / 2)
            emit({
                "node": "retry",
                "status": "retrying",
                "detail": f"attempt {attempt}/{attempts} failed "
                          f"({type(exc).__name__}); retrying in {sleep_for:.1f}s",
            })
            time.sleep(sleep_for)
            delay *= multiplier
    raise last_exc  # pragma: no cover — loop always returns or raises


def invoke_agent(agent: str, llm: Any, model_spec: str, messages: list) -> Any:
    """
    The one call-path every LLM-backed agent uses:
    per-agent max_tokens (OPT-4) → retry → usage extraction → cost tracking
    → live usage event.
    """
    settings = get_settings()
    kwargs: dict[str, Any] = {}
    max_tokens = settings.max_tokens_for(agent)
    if max_tokens:
        kwargs["max_tokens"] = max_tokens

    response = invoke_with_retry(llm, messages, **kwargs)

    usage = extract_usage(response)
    tracker = COST_TRACKER.get()
    if tracker is not None and not usage.empty:
        tracker.record(agent, model_spec, usage)
        event: dict[str, Any] = {
            "node": agent,
            "status": "usage",
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cost_usd": tracker.total_usd,
        }
        cap = settings.get("cost", "max_cost_per_run")
        if cap is not None and tracker.total_usd > float(cap):
            event["warning"] = (
                f"run cost ${tracker.total_usd:.2f} exceeds "
                f"MAX_COST_PER_RUN=${float(cap):.2f}"
            )
        emit(event)
    return response
