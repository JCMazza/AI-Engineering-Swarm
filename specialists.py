"""
Phase 4 specialist agents, appended after code_auditor approval:

  security_agent — runs bandit (+ safety when a requirements.txt exists) on the
                   generated code, appends findings to the code audit, and
                   writes audit/security_block.txt when a blocking severity is
                   found (run_pipeline then skips PR publishing). Deliberately
                   non-LLM: a blocking gate needs mechanical severity parsing,
                   not model opinion.
  devops_agent   — reads the spec for infra hints and emits Dockerfile,
                   docker-compose.yml and a GitHub Actions CI workflow.
  docs_agent     — generates README.md from the spec + final code (cheap model).

The chain is configurable per run (pipeline.run_pipeline(agents=[...])) or via
config.yaml pipeline.specialists. Tests patch the module-level devops_llm /
docs_llm handles exactly like pipeline.opus / pipeline.sonnet.
"""
import json
import subprocess
import sys
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from agent_utils import (
    _extract_code,
    _first_human,
    _last_tagged,
    _save,
    extract_named_files,
    invoke_agent,
    system_message,
)
from config import get_settings
from model_registry import LazyChatModel, get_model

SPECIALIST_ORDER = ("security_agent", "devops_agent", "docs_agent")

SECURITY_REPORT_FILE = "audit/security_report.md"
SECURITY_BLOCK_FILE  = "audit/security_block.txt"

DEVOPS_ALLOWED_FILES = {
    "Dockerfile",
    "docker-compose.yml",
    ".github/workflows/ci.yml",
}

# Lazy handles — patch these in tests, exactly like pipeline.opus / sonnet.
devops_llm = LazyChatModel(
    lambda: get_model(get_settings().agent_model("devops_agent")), label="devops"
)
docs_llm = LazyChatModel(
    lambda: get_model(get_settings().agent_model("docs_agent")), label="docs"
)


def _llm_for(agent: str, state: dict, default_handle):
    """Per-run override > config; default keeps the patchable module handle."""
    overrides = state.get("model_overrides") or {}
    spec = overrides.get(agent) or get_settings().agent_model(agent)
    if overrides.get(agent):
        return get_model(spec), spec
    return default_handle, spec


# ---------------------------------------------------------------------------
# security_agent (mechanical — no LLM)
# ---------------------------------------------------------------------------

def _run_tool(cmd: list[str], cwd: str, timeout: int) -> tuple[bool, str, str]:
    """Run a scanner; returns (ran, stdout, note). Never raises."""
    try:
        result = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return False, "", f"`{cmd[-1]}` timed out after {timeout}s — skipped"
    except OSError as exc:
        return False, "", f"could not launch {' '.join(cmd[:3])}: {exc}"
    stderr = (result.stderr or "").strip()
    if "No module named" in stderr:
        tool = cmd[2] if len(cmd) > 2 else cmd[0]
        return False, "", f"{tool} is not installed — skipped (pip install {tool})"
    return True, result.stdout or "", ""


def _parse_bandit(stdout: str) -> list[dict]:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return []
    findings = []
    for item in data.get("results", []):
        findings.append({
            "tool":       "bandit",
            "severity":   str(item.get("issue_severity", "UNKNOWN")).upper(),
            "confidence": str(item.get("issue_confidence", "UNKNOWN")).upper(),
            "location":   f"{item.get('filename', '?')}:{item.get('line_number', '?')}",
            "text":       item.get("issue_text", ""),
            "id":         item.get("test_id", ""),
        })
    return findings


def _parse_safety(stdout: str) -> list[dict]:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return []
    raw = data.get("vulnerabilities", data) if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return []
    findings = []
    for item in raw:
        if isinstance(item, dict):
            findings.append({
                "tool":     "safety",
                "severity": str(item.get("severity", "UNKNOWN") or "UNKNOWN").upper(),
                "location": item.get("package_name", item.get("package", "?")),
                "text":     item.get("advisory", item.get("vulnerability_id", "")),
                "id":       str(item.get("vulnerability_id", "")),
            })
    return findings


def security_agent(state: dict) -> dict:
    settings    = get_settings()
    project_dir = state["project_dir"]
    timeout     = int(settings.get("security", "scan_timeout_s", default=120))
    block_on    = {s.upper() for s in
                   settings.get("security", "block_on_severities", default=["HIGH"])}

    findings: list[dict] = []
    notes:    list[str]  = []

    ran, stdout, note = _run_tool(
        [sys.executable, "-m", "bandit", "-r", "src", "-f", "json"],
        cwd=project_dir, timeout=timeout,
    )
    if ran:
        findings.extend(_parse_bandit(stdout))
    else:
        notes.append(note)

    if (Path(project_dir) / "requirements.txt").exists():
        ran, stdout, note = _run_tool(
            [sys.executable, "-m", "safety", "check",
             "--file", "requirements.txt", "--json"],
            cwd=project_dir, timeout=timeout,
        )
        if ran:
            findings.extend(_parse_safety(stdout))
        elif note:
            notes.append(note)

    blocking = [f for f in findings if f["severity"] in block_on]
    status   = "BLOCKED" if blocking else "CLEAN"

    lines = [f"# Security scan — {status}", ""]
    if findings:
        lines += ["| Tool | Severity | Location | Finding |",
                  "|---|---|---|---|"]
        lines += [
            f"| {f['tool']} | {f['severity']} | `{f['location']}` "
            f"| {f['text']} ({f['id']}) |"
            for f in findings
        ]
    else:
        lines.append("No findings.")
    if notes:
        lines += ["", "## Notes", *[f"- {n}" for n in notes]]
    report = "\n".join(lines) + "\n"
    _save(project_dir, SECURITY_REPORT_FILE, report)

    # Append to the code audit trail (roadmap: findings join the code review).
    review = Path(project_dir) / "audit" / "code_review.md"
    if review.exists():
        with review.open("a", encoding="utf-8") as fh:
            fh.write(f"\n\n---\n\n{report}")

    if blocking:
        reason = (
            f"{len(blocking)} blocking finding(s) at severity "
            f"{sorted({f['severity'] for f in blocking})} — PR publishing blocked."
        )
        _save(project_dir, SECURITY_BLOCK_FILE, reason)

    summary = (
        f"{status}: {len(findings)} finding(s), {len(blocking)} blocking."
        + (f" Notes: {'; '.join(notes)}" if notes else "")
    )
    return {
        "messages":   [AIMessage(content=f"[SECURITY]\n{summary}\n\n{report}")],
        "next_agent": "FINISH",
    }


# ---------------------------------------------------------------------------
# devops_agent
# ---------------------------------------------------------------------------

def devops_agent(state: dict) -> dict:
    spec = _last_tagged(state["messages"], "[SPEC]")
    code = _last_tagged(state["messages"], "[CODE]")

    llm, model_spec = _llm_for("devops_agent", state, devops_llm)
    response = invoke_agent("devops_agent", llm, model_spec, [
        system_message(
            "You are a senior DevOps engineer. From the specification and the "
            "implementation below, infer infrastructure needs (database, external "
            "services, ports, scaling expectations) and produce deployment artifacts. "
            "Output exactly three files, each introduced by a line 'FILE: <path>' "
            "followed by a fenced code block, using these paths verbatim: "
            "'Dockerfile', 'docker-compose.yml', '.github/workflows/ci.yml'. "
            "Keep images slim, pin versions, run tests in CI."
        ),
        HumanMessage(content=f"Specification:\n{spec}\n\nImplementation:\n{code}"),
    ])

    files = extract_named_files(response.content, allowed=DEVOPS_ALLOWED_FILES)
    if not files:
        # Degraded output — salvage a lone fenced block as the Dockerfile.
        fallback = _extract_code(response.content)
        if fallback.strip() and fallback != response.content:
            files = {"Dockerfile": fallback}

    for rel_path, content in files.items():
        _save(state["project_dir"], rel_path, content)

    written = ", ".join(sorted(files)) if files else "none (unparseable output)"
    return {
        "messages":   [AIMessage(content=f"[DEVOPS]\nGenerated: {written}\n\n{response.content}")],
        "next_agent": "FINISH",
    }


# ---------------------------------------------------------------------------
# docs_agent
# ---------------------------------------------------------------------------

def docs_agent(state: dict) -> dict:
    requirement = _first_human(state["messages"])
    spec = _last_tagged(state["messages"], "[SPEC]")
    code = _last_tagged(state["messages"], "[CODE]")

    llm, model_spec = _llm_for("docs_agent", state, docs_llm)
    response = invoke_agent("docs_agent", llm, model_spec, [
        system_message(
            "You are a technical writer. Produce a complete, accurate README.md "
            "for the project below: what it does, quickstart (install/run/test), "
            "API or usage examples drawn from the actual code, and configuration. "
            "Output only the Markdown document — no commentary."
        ),
        HumanMessage(content=(
            f"Original requirement:\n{requirement}\n\n"
            f"Specification:\n{spec}\n\nImplementation:\n{code}"
        )),
    ])

    readme = response.content
    if readme.lstrip().startswith("```"):
        readme = _extract_code(readme)
    _save(state["project_dir"], "README.md", readme)

    return {
        "messages":   [AIMessage(content=f"[DOCS]\nREADME.md generated.")],
        "next_agent": "FINISH",
    }


NODES = {
    "security_agent": security_agent,
    "devops_agent":   devops_agent,
    "docs_agent":     docs_agent,
}
