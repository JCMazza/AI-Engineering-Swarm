"""
Core TDD Software Factory pipeline.
Import and call run_pipeline(requirement, on_event=None) from anywhere.

The graph:

spec_writer → spec_auditor ─APPROVED→ qa_engineer → coder → test_runner → code_auditor
                   │                                            ▲                │
                   └─REJECTED→ spec_writer                      └────REJECTED────┘
                                                    APPROVED│
                              security_agent → devops_agent → docs_agent → END
                              (specialist chain configurable per run — Phase 4)

Models are resolved lazily through model_registry (Phase 6): any agent can run
on any provider via config.yaml or per-run overrides. `opus` / `sonnet` remain
the module-level handles for the default architect/engineering roles — tests
and the benchmark harness patch them directly.
"""
import difflib
import operator
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, Callable, Optional, Sequence, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, StateGraph

from agent_utils import (
    COST_TRACKER,
    EVENT_SINK,
    _extract_code,
    _first_human,
    _last_tagged,
    _save,
    _strip_tag,
    emit,
    invoke_agent,
    parse_verdict,
    system_message,
)
from config import get_settings
from cost_tracker import CostTracker
from github import publish_pr
from model_registry import LazyChatModel, ModelRegistryError, get_model, parse_spec
from repo_reader import clone_if_url, summarize_repo
from spec_cache import load_cached_spec, save_spec

_settings = get_settings()

# ---------------------------------------------------------------------------
# Model config (kept as module constants for CLI banners / back-compat)
# ---------------------------------------------------------------------------
PROJECT   = _settings.vertex_project
LOCATION  = _settings.vertex_location
OPUS_ID   = _settings.opus_model
SONNET_ID = _settings.sonnet_model

MAX_ITERATIONS = int(_settings.get("pipeline", "max_iterations", default=5))

# Lazy: nothing is constructed (no credentials touched) until first .invoke().
opus   = LazyChatModel(lambda: get_model(get_settings().opus_spec),   label="opus")
sonnet = LazyChatModel(lambda: get_model(get_settings().sonnet_spec), label="sonnet")

SECURITY_BLOCK_FILE = "audit/security_block.txt"

# Every agent a model override may target. security_agent is deliberately
# absent from model resolution — it is mechanical (bandit/safety, no LLM).
KNOWN_AGENTS = ("spec_writer", "spec_auditor", "qa_engineer", "coder",
                "code_auditor", "security_agent", "devops_agent", "docs_agent")


def normalize_model_overrides(overrides: Optional[dict]) -> dict:
    """
    Normalise per-run model-override keys ('devops' → 'devops_agent', any
    case) and reject unknown agents up front — a typo must fail before any
    paid LLM call, not silently route to the role default.
    """
    if not overrides:
        return {}
    normalized: dict[str, str] = {}
    for key, model_spec in overrides.items():
        k = str(key).strip().lower()
        if k not in KNOWN_AGENTS and f"{k}_agent" in KNOWN_AGENTS:
            k = f"{k}_agent"
        if k not in KNOWN_AGENTS:
            raise ValueError(
                f"Unknown agent {key!r} in model overrides; "
                f"expected one of {sorted(KNOWN_AGENTS)}"
            )
        if k == "security_agent":
            raise ValueError(
                "security_agent runs mechanical scanners (bandit/safety) and "
                "takes no model override"
            )
        normalized[k] = model_spec
    return normalized


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
class AgentState(TypedDict):
    messages:        Annotated[list, operator.add]
    next_agent:      str
    project_dir:     str    # set once at startup, read by agents to save files
    model_overrides: dict   # per-run agent → 'provider/model' overrides (Phase 6)


def _llm_for(agent: str, state: AgentState):
    """
    Resolve the chat model for *agent*: per-run override > config.yaml >
    role default. Default roles return the module-level opus/sonnet handles
    so test/benchmark patching keeps working. Returns (llm, model_spec).
    """
    settings = get_settings()
    overrides = state.get("model_overrides") or {}
    spec = overrides.get(agent) or settings.agent_model(agent)
    if spec == settings.opus_spec:
        return opus, spec
    if spec == settings.sonnet_spec:
        return sonnet, spec
    return get_model(spec), spec


def _knowledge_block(agent: str, query: str, project_dir: str) -> str:
    """
    Phase 7: per-agent budgeted retrieval from the knowledge base.
    Returns a prompt block ('' when RAG is unavailable) and records the
    retrieved sources to audit/retrieval/<agent>.md. Never raises.
    """
    try:
        import rag
        text, chunks = rag.retrieve_for_agent(
            agent, query, project_namespace=Path(project_dir).name
        )
    except Exception:   # noqa: BLE001 — RAG is strictly best-effort
        return ""
    if not text:
        return ""
    sources = "\n".join(
        f"- `{c.source}` ({c.namespace}, score {c.score:.3f})" for c in chunks
    )
    _save(project_dir, f"audit/retrieval/{agent}.md",
          f"# Retrieved context — {agent}\n\n{sources}\n\n---\n\n{text}\n")
    emit({"node": agent, "status": "retrieval", "chunks": len(chunks)})
    return f"\n\nRelevant retrieved knowledge (use when applicable):\n{text}"


# ---------------------------------------------------------------------------
# Agent nodes
# ---------------------------------------------------------------------------
def spec_writer(state: AgentState) -> dict:
    requirement  = _first_human(state["messages"])
    prior_audit  = _last_tagged(state["messages"], "[SPEC_AUDIT]")
    repo_context = _last_tagged(state["messages"], "[REPO_CONTEXT]")

    user_msg = requirement
    if repo_context:
        user_msg += f"\n\nExisting codebase context:\n{repo_context}"
    if prior_audit:
        user_msg += f"\n\nPrevious review feedback — address all points:\n{prior_audit}"
    user_msg += _knowledge_block("spec_writer", requirement, state["project_dir"])

    existing_note = (
        " You are modifying an existing codebase. "
        "Spec must describe only the delta — what changes, not a full rewrite."
    ) if repo_context else ""

    llm, spec_model = _llm_for("spec_writer", state)
    response = invoke_agent("spec_writer", llm, spec_model, [
        system_message(
            "You are a senior software architect."
            + existing_note +
            " Write a concise but complete technical specification covering: "
            "overview, components, data flow, security considerations, and acceptance criteria. "
            "Be specific and actionable. Use Markdown."
        ),
        HumanMessage(content=user_msg),
    ])

    clean = _strip_tag(f"[SPEC]\n{response.content}", "[SPEC]")
    _save(state["project_dir"], "spec.md", clean)

    return {
        "messages":   [AIMessage(content=f"[SPEC]\n{response.content}")],
        "next_agent": "spec_auditor",
    }


def spec_auditor(state: AgentState) -> dict:
    spec = _last_tagged(state["messages"], "[SPEC]")
    requirement = _first_human(state["messages"])
    knowledge = _knowledge_block(
        "spec_auditor", f"prior approved specifications similar to: {requirement}",
        state["project_dir"],
    )
    llm, spec_model = _llm_for("spec_auditor", state)
    response = invoke_agent("spec_auditor", llm, spec_model, [
        system_message(
            "You are a principal architect conducting a spec review. "
            "Evaluate completeness, clarity, security coverage, and feasibility. "
            "Begin your response with exactly 'APPROVED:' or 'REJECTED:' "
            "followed by your reasoning. If rejected, list specific gaps that must be addressed. "
            "End with a final line reading exactly 'VERDICT: APPROVED' or 'VERDICT: REJECTED'."
        ),
        HumanMessage(content=spec + knowledge),
    ])

    approved = parse_verdict(response.content)
    verdict  = "qa_engineer" if approved else "spec_writer"
    clean    = _strip_tag(f"[SPEC_AUDIT]\n{response.content}", "[SPEC_AUDIT]")
    _save(state["project_dir"], "audit/spec_review.md", clean)

    return {
        "messages":   [AIMessage(content=f"[SPEC_AUDIT]\n{response.content}")],
        "next_agent": verdict,
    }


def qa_engineer(state: AgentState) -> dict:
    spec         = _last_tagged(state["messages"], "[SPEC]")
    repo_context = _last_tagged(state["messages"], "[REPO_CONTEXT]")
    requirement  = _first_human(state["messages"])

    user_msg = spec
    convention_note = ""
    if repo_context:
        user_msg += f"\n\nExisting codebase context (follow its test conventions exactly):\n{repo_context}"
        convention_note = (
            " Follow the existing test conventions described in the repo context exactly — "
            "same framework, fixture style, and file structure."
        )
    user_msg += _knowledge_block(
        "qa_engineer", f"test patterns for: {requirement}", state["project_dir"]
    )

    llm, spec_model = _llm_for("qa_engineer", state)
    response = invoke_agent("qa_engineer", llm, spec_model, [
        system_message(
            "You are a senior QA engineer. "
            "Write comprehensive pytest unit and integration tests based on this specification. "
            "Cover happy paths, edge cases, and security scenarios. "
            "Use mocks where appropriate. Output only the test code."
            + convention_note
        ),
        HumanMessage(content=user_msg),
    ])

    _save(state["project_dir"], "tests/test_main.py", _extract_code(response.content))

    return {
        "messages":   [AIMessage(content=f"[TESTS]\n{response.content}")],
        "next_agent": "coder",
    }


def coder(state: AgentState) -> dict:
    spec         = _last_tagged(state["messages"], "[SPEC]")
    tests        = _last_tagged(state["messages"], "[TESTS]")
    prior_audit  = _last_tagged(state["messages"], "[CODE_AUDIT]")
    test_results = _last_tagged(state["messages"], "[TEST_RESULTS]")
    repo_context = _last_tagged(state["messages"], "[REPO_CONTEXT]")
    requirement  = _first_human(state["messages"])

    prompt = f"Specification:\n{spec}\n\nTest suite to pass:\n{tests}"
    if repo_context:
        prompt += f"\n\nExisting codebase context — match this style precisely:\n{repo_context}"
    if prior_audit:
        prompt += f"\n\nCode review feedback — fix all issues:\n{prior_audit}"
    if test_results:
        prompt += f"\n\nActual pytest output — fix these failures:\n{test_results}"
    if not prior_audit and not test_results:
        # First pass only — loop iterations already carry targeted feedback
        # and extra chunks would just dilute it (RFC-001 OPT-2).
        prompt += _knowledge_block(
            "coder", f"implementation patterns for: {requirement}", state["project_dir"]
        )

    style_note = (
        " Produce output that is idiomatic in the existing codebase's style. "
        "Match imports, naming conventions, and patterns shown in the repo context."
    ) if repo_context else ""

    llm, spec_model = _llm_for("coder", state)
    response = invoke_agent("coder", llm, spec_model, [
        system_message(
            "You are a senior software engineer. "
            "Write clean, well-structured implementation code that passes all provided tests "
            "and satisfies the specification. Output only the implementation code."
            + style_note
        ),
        HumanMessage(content=prompt),
    ])

    _save(state["project_dir"], "src/main.py", _extract_code(response.content))

    return {
        "messages":   [AIMessage(content=f"[CODE]\n{response.content}")],
        "next_agent": "test_runner",
    }


def test_runner(state: AgentState) -> dict:
    project_dir = state["project_dir"]
    tests_path  = Path(project_dir) / "tests" / "test_main.py"

    if not tests_path.exists():
        output = "ERROR: tests/test_main.py not found"
        _save(project_dir, "audit/test_results.txt", f"FAILED\n\n{output}")
        return {
            "messages":   [AIMessage(content=f"[TEST_RESULTS]\nFAILED\n\n{output}")],
            "next_agent": "code_auditor",
        }

    timeout = int(get_settings().get("pipeline", "test_timeout_s", default=120))
    # .resolve() is load-bearing: a relative PYTHONPATH entry would be
    # absolutised by the child interpreter against ITS cwd (project_dir),
    # yielding a doubled projects/<run>/projects/<run>/src path.
    env = {**os.environ, "PYTHONPATH": str((Path(project_dir) / "src").resolve())}
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_main.py", "-v", "--tb=short"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        stderr = result.stderr.strip()
        output = result.stdout + (f"\n{stderr}" if stderr else "")
        passed = result.returncode == 0
    except subprocess.TimeoutExpired:
        output = f"ERROR: pytest timed out after {timeout}s"
        passed = False

    status = "PASSED" if passed else "FAILED"
    _save(project_dir, "audit/test_results.txt", f"{status}\n\n{output}")

    return {
        "messages":   [AIMessage(content=f"[TEST_RESULTS]\n{status}\n\n{output}")],
        "next_agent": "code_auditor",
    }


def code_auditor(state: AgentState) -> dict:
    tests        = _last_tagged(state["messages"], "[TESTS]")
    code         = _last_tagged(state["messages"], "[CODE]")
    test_results = _last_tagged(state["messages"], "[TEST_RESULTS]")

    iteration = sum(
        1 for m in state["messages"]
        if isinstance(m, AIMessage) and "[TEST_RESULTS]" in m.content
    )

    if iteration >= MAX_ITERATIONS:
        summary = (
            f"Hard stop after {MAX_ITERATIONS} iterations. "
            f"Final pytest output:\n{test_results}"
        )
        _save(state["project_dir"], "audit/code_review.md", summary)
        return {
            "messages":   [AIMessage(content=f"[CODE_AUDIT]\nAPPROVED: {summary}")],
            "next_agent": "FINISH",
        }

    knowledge = ""
    if iteration <= 1:
        # First review only — loop iterations carry targeted failures and
        # extra chunks would dilute them (RFC-001 OPT-2, mirrors the coder).
        knowledge = _knowledge_block(
            "code_auditor",
            f"code review checklist for: {_first_human(state['messages'])}",
            state["project_dir"],
        )

    llm, spec_model = _llm_for("code_auditor", state)
    response = invoke_agent("code_auditor", llm, spec_model, [
        system_message(
            "You are a staff engineer conducting a code review. "
            "You have the actual pytest results below. "
            "If ALL tests passed and code quality is acceptable, begin with 'APPROVED:'. "
            "If tests failed or there are critical issues, begin with 'REJECTED:' and list "
            "the specific test failures and concrete fixes the coder must make. "
            "End with a final line reading exactly 'VERDICT: APPROVED' or 'VERDICT: REJECTED'."
        ),
        HumanMessage(content=(
            f"Tests:\n{tests}\n\n"
            f"Implementation:\n{code}\n\n"
            f"Pytest output:\n{test_results}"
            + knowledge
        )),
    ])

    verdict = "FINISH" if parse_verdict(response.content) else "coder"
    clean   = _strip_tag(f"[CODE_AUDIT]\n{response.content}", "[CODE_AUDIT]")
    _save(state["project_dir"], "audit/code_review.md", clean)

    return {
        "messages":   [AIMessage(content=f"[CODE_AUDIT]\n{response.content}")],
        "next_agent": verdict,
    }


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------
def _instrumented(name: str, fn: Callable) -> Callable:
    """Emit a 'started' event before the node body runs (live avatar states)."""
    def node(state: AgentState):
        emit({"node": name, "status": "started"})
        return fn(state)
    node.__name__ = name
    return node


def _resolve_specialists(agents: Optional[Sequence[str]] = None) -> tuple[str, ...]:
    """
    Normalise a user-supplied specialist selection ('security' or
    'security_agent') against the canonical order; None → config default.
    A bare string ('security,docs' — a plausible YAML typo) is split rather
    than iterated character-by-character, and unknown names are surfaced as a
    warning event so a typo can never silently disable the security gate.
    """
    from specialists import SPECIALIST_ORDER
    if agents is None:
        agents = get_settings().get("pipeline", "specialists", default=[]) or []
    if isinstance(agents, str):
        agents = [a for a in re.split(r"[,\s]+", agents) if a]
    cleaned = (str(a).strip().lower() for a in agents)
    requested = {a if a.endswith("_agent") else f"{a}_agent" for a in cleaned if a}
    unknown = requested - set(SPECIALIST_ORDER)
    if unknown:
        emit({"node": "pipeline", "status": "warning",
              "warning": f"unknown specialist(s) ignored: {sorted(unknown)}"})
    return tuple(name for name in SPECIALIST_ORDER if name in requested)


def _build_graph(entry: str = "spec_writer",
                 specialists: Optional[Sequence[str]] = None):
    """
    Compile the state machine. *entry* is 'spec_writer' (normal) or
    'qa_engineer' (spec-cache hit skips the spec loop). *specialists* is the
    ordered Phase-4 chain appended after code_auditor approval.
    """
    import specialists as sp

    chain = _resolve_specialists(specialists)

    wf = StateGraph(AgentState)

    if entry == "spec_writer":
        wf.add_node("spec_writer",  _instrumented("spec_writer",  spec_writer))
        wf.add_node("spec_auditor", _instrumented("spec_auditor", spec_auditor))
        wf.add_edge("spec_writer", "spec_auditor")
        wf.add_conditional_edges(
            "spec_auditor",
            lambda s: s["next_agent"],
            {"spec_writer": "spec_writer", "qa_engineer": "qa_engineer"},
        )

    wf.add_node("qa_engineer",  _instrumented("qa_engineer",  qa_engineer))
    wf.add_node("coder",        _instrumented("coder",        coder))
    wf.add_node("test_runner",  _instrumented("test_runner",  test_runner))
    wf.add_node("code_auditor", _instrumented("code_auditor", code_auditor))

    wf.set_entry_point(entry)
    wf.add_edge("qa_engineer", "coder")
    wf.add_edge("coder", "test_runner")
    wf.add_edge("test_runner", "code_auditor")

    for name in chain:
        wf.add_node(name, _instrumented(name, sp.NODES[name]))

    finish_target = chain[0] if chain else END
    wf.add_conditional_edges(
        "code_auditor",
        lambda s: s["next_agent"],
        {"coder": "coder", "FINISH": finish_target},
    )
    for current, nxt in zip(chain, chain[1:]):
        wf.add_edge(current, nxt)
    if chain:
        wf.add_edge(chain[-1], END)

    return wf.compile()


_graph = _build_graph()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def run_pipeline(
    requirement: str,
    repo_path: Optional[str] = None,
    on_event: Optional[Callable[[dict], None]] = None,
    *,
    agents: Optional[Sequence[str]] = None,
    model_overrides: Optional[dict[str, str]] = None,
    use_spec_cache: Optional[bool] = None,
) -> Path:
    """
    Run the full TDD pipeline for *requirement*.

    repo_path:       optional local path or GitHub URL of a codebase to modify.
    agents:          which specialist agents to run after approval
                     (e.g. ["security", "docs"]); None → config default.
    model_overrides: per-agent model specs, e.g. {"coder": "ollama/codestral"}.
    use_spec_cache:  reuse an approved spec for an identical requirement
                     (RFC-001 OPT-5); None → config default. Repo runs never cache.

    Saves artifacts to projects/<timestamp>-<slug>/, calls on_event({node, ...})
    as agents start/finish, and returns the project directory Path.
    """
    settings = get_settings()

    # Fail fast — a malformed spec (config.yaml or override) must surface
    # before the project dir exists and before any paid LLM call.
    model_overrides = normalize_model_overrides(model_overrides)
    effective_specs = {**settings.agent_models(), **model_overrides}
    for agent_name, model_spec in effective_specs.items():
        try:
            parse_spec(model_spec)
        except ModelRegistryError as exc:
            raise ValueError(
                f"Invalid model spec for agent {agent_name!r}: {exc}"
            ) from exc

    slug        = re.sub(r"[^a-z0-9]+", "-", requirement.lower())[:40].strip("-")
    ts          = datetime.now().strftime("%Y%m%d-%H%M%S")
    project_dir = _unique_project_dir(Path("projects") / f"{ts}-{slug}")

    _save(str(project_dir), "requirement.txt", requirement)

    tracker    = CostTracker(project_dir=str(project_dir), settings=settings)
    sink_token = EVENT_SINK.set(on_event)
    cost_token = COST_TRACKER.set(tracker)

    try:
        initial_messages: list = [HumanMessage(content=requirement)]

        # --- Repo context (optional) -------------------------------------
        local_repo_path: Optional[str] = None
        temp_dir: Optional[str] = None

        if repo_path:
            local_repo_path, temp_dir = clone_if_url(repo_path)
            summary = summarize_repo(local_repo_path, sonnet)
            _save(str(project_dir), "audit/repo_context.md", summary)
            initial_messages.append(AIMessage(content=f"[REPO_CONTEXT]\n{summary}"))
            emit({"node": "repo_reader", "status": "done",
                  "files": ["audit/repo_context.md"]})

        # --- Spec cache (RFC-001 OPT-5) -----------------------------------
        cache_enabled = settings.get("spec_cache", "enabled", default=True) \
            if use_spec_cache is None else bool(use_spec_cache)
        cache_dir  = settings.get("spec_cache", "dir", default=".spec_cache")
        cached_spec: Optional[str] = None
        if cache_enabled and not repo_path:
            cached_spec = load_cached_spec(requirement, cache_dir)
        if cached_spec:
            initial_messages.append(AIMessage(content=f"[SPEC]\n{cached_spec}"))
            _save(str(project_dir), "spec.md", cached_spec)
            emit({"node": "spec_cache", "status": "hit",
                  "files": ["spec.md"],
                  "detail": "reused approved spec from a previous run"})

        # --- Graph selection ----------------------------------------------
        selected = _resolve_specialists(agents)
        default_chain = _resolve_specialists(None)
        if cached_spec is None and selected == default_chain:
            graph = _graph
        else:
            graph = _build_graph(
                entry="qa_engineer" if cached_spec else "spec_writer",
                specialists=selected,
            )

        initial_state: AgentState = {
            "messages":        initial_messages,
            "next_agent":      "spec_writer" if cached_spec is None else "qa_engineer",
            "project_dir":     str(project_dir),
            "model_overrides": dict(model_overrides or {}),
        }

        for event in graph.stream(initial_state):
            for node_name, node_output in event.items():
                files = [str(f.relative_to(project_dir))
                         for f in project_dir.rglob("*") if f.is_file()]
                # static/app.js drives its verdict animations off exactly this
                # payload: {"node", "files", "status": "done", "next"}.
                payload = {"node": node_name, "files": files, "status": "done"}
                if isinstance(node_output, dict) and node_output.get("next_agent"):
                    payload["next"] = node_output["next_agent"]
                emit(payload)

        # --- Persist approved spec for future identical runs --------------
        if cache_enabled and not repo_path and cached_spec is None:
            _maybe_cache_spec(project_dir, requirement, cache_dir)

        # --- Diff computation (when modifying existing repo) ---------------
        if local_repo_path:
            try:
                _compute_diffs(project_dir, local_repo_path)
            except Exception as exc:   # noqa: BLE001 — diffs are audit artifacts,
                # never worth aborting an otherwise successful run over.
                emit({"node": "pipeline", "status": "warning",
                      "warning": f"diff computation failed: {exc}"})

        # --- Cleanup cloned temp dir ---------------------------------------
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)

        # --- Project memory (Phase 7) --------------------------------------
        _maybe_index_project(project_dir)

        # --- GitHub integration (optional, may be blocked by security) -----
        block_reason = _security_block_reason(project_dir)
        if block_reason:
            emit({"node": "github_publisher", "status": "skipped", "files": [],
                  "skipped": "security_block", "detail": block_reason})
        else:
            try:
                pr_url = publish_pr(project_dir, slug, ts)
            except Exception as exc:
                pr_url = None
                emit({"node": "github_publisher", "status": "error",
                      "files": [], "error": str(exc)})
            if pr_url:
                files = [str(f.relative_to(project_dir))
                         for f in project_dir.rglob("*") if f.is_file()]
                emit({"node": "github_publisher", "status": "done",
                      "files": files, "pr_url": pr_url})

        emit({"node": "pipeline", "status": "completed",
              "files": [], "cost_usd": tracker.total_usd})

        return project_dir

    finally:
        EVENT_SINK.reset(sink_token)
        COST_TRACKER.reset(cost_token)


def _unique_project_dir(base: Path) -> Path:
    """
    Create and return an ABSOLUTE, collision-proof project directory.
    Absolute because state["project_dir"] crosses a process boundary
    (test_runner's pytest subprocess); collision-proof because two concurrent
    jobs with the same requirement in the same second must never share a
    directory (mkdir(exist_ok=False) is the atomic arbiter).
    """
    base = base.resolve()
    candidate, n = base, 2
    while True:
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            candidate = base.with_name(f"{base.name}-{n}")
            n += 1


def _security_block_reason(project_dir: Path) -> Optional[str]:
    block_file = project_dir / SECURITY_BLOCK_FILE
    if block_file.exists():
        try:
            return block_file.read_text(encoding="utf-8").strip() or "security block"
        except OSError:
            return "security block"
    return None


def _maybe_cache_spec(project_dir: Path, requirement: str, cache_dir: str) -> None:
    """Cache the spec only when the auditor actually approved it."""
    spec_file   = project_dir / "spec.md"
    review_file = project_dir / "audit" / "spec_review.md"
    if not (spec_file.exists() and review_file.exists()):
        return
    try:
        if parse_verdict(review_file.read_text(encoding="utf-8")):
            save_spec(requirement, spec_file.read_text(encoding="utf-8"), cache_dir)
    except OSError:
        pass


def _maybe_index_project(project_dir: Path) -> None:
    """Index passing projects into the knowledge base (project memory)."""
    results = project_dir / "audit" / "test_results.txt"
    try:
        if not results.exists():
            return
        if not results.read_text(encoding="utf-8").startswith("PASSED"):
            return
        import rag
        rag.index_project(project_dir)
    except Exception:   # noqa: BLE001 — memory is best-effort
        pass


def _compute_diffs(project_dir: Path, repo_path: str) -> None:
    """
    Compare generated src/ files against originals in the input repo.
    Saves unified diffs to audit/diffs/<filename>.diff.
    """
    src_dir   = project_dir / "src"
    diffs_dir = project_dir / "audit" / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)

    for gen_file in src_dir.rglob("*.py"):
        rel      = gen_file.relative_to(src_dir)
        original = Path(repo_path) / rel

        if not original.exists():
            candidates = [c for c in Path(repo_path).rglob(gen_file.name)
                          if c.is_file()]
            original   = candidates[0] if candidates else None

        if original and original.is_file():
            try:
                # errors="replace" (mirrors repo_reader._safe_read): one
                # non-UTF-8 original must not abort the audit trail.
                original_text = original.read_text(encoding="utf-8",
                                                   errors="replace")
            except OSError:
                continue
            diff_lines = list(difflib.unified_diff(
                original_text.splitlines(keepends=True),
                gen_file.read_text(encoding="utf-8").splitlines(keepends=True),
                fromfile=str(original.relative_to(repo_path)),
                tofile=str(rel),
            ))
            if diff_lines:
                (diffs_dir / f"{gen_file.name}.diff").write_text(
                    "".join(diff_lines), encoding="utf-8"
                )
