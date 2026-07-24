# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`ai-swarm` (the "AI Software Factory") is a multi-agent pipeline that turns a natural-language
requirement into a spec-reviewed, test-driven, security-scanned, documented code project,
optionally opening a GitHub PR. It orchestrates LLMs (Vertex AI Claude by default, seven other
providers via config) through a LangGraph state machine. Each run produces a self-contained
project directory under `projects/<timestamp>-<slug>/`.

## Commands

Dependencies live in `requirements.txt` (no packaging setup). Optional features (RAG, security
scanners, extra providers) are in `requirements-optional.txt` and degrade gracefully when absent.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Run the pipeline:

```bash
# CLI: greenfield / repo mode / model overrides / specialist selection / cache bypass
python main.py "Build a REST API for inventory management with JWT auth"
python main.py "Add rate limiting" --repo https://github.com/owner/repo
python main.py "Build X" --model coder=ollama/codestral --agents security,docs --no-cache

# Web UI: FastAPI + pixel-art swarm view (static/, no build step), SSE live updates
uvicorn server:app --reload --port 8000

# Feed the RAG knowledge base (needs requirements-optional.txt + an embedder)
python ingest.py --url https://docs.stripe.com/api --namespace global
```

Test (the suite mocks every LLM/subprocess/network call — no credentials, no optional deps needed):

```bash
pytest tests/ -v                  # full suite
pytest tests/test_project.py -v   # original pipeline/server/CLI tests
pytest tests/test_project.py::TestCodeAuditor::test_max_iterations_hard_stop  # single test
```

## Configuration

Three layers, highest wins: `config.py` DEFAULTS ← `config.yaml` (or `$AI_SWARM_CONFIG`) ← env
vars. `config.yaml.example` documents the full schema. Code reads settings via
`config.get_settings()` (cached; tests use `reload_settings()` after env changes — see
`tests/conftest.py`, which isolates config/db/spec-cache per test automatically).

Key env vars: `VERTEX_PROJECT/LOCATION/OPUS_MODEL/SONNET_MODEL/HAIKU_MODEL`, `OLLAMA_BASE_URL`,
`MAX_COST_PER_RUN`, `AI_SWARM_API_KEY` (enables `/api` auth), `AI_SWARM_MAX_CONCURRENCY`,
`AI_SWARM_DB_PATH`, `AI_SWARM_SPEC_CACHE`, `AI_SWARM_RAG`, `GITHUB_TOKEN` + `GITHUB_REPO`
(+`GITHUB_BASE_BRANCH`). GitHub publishing is skipped unless both GitHub vars are set, and is
skipped deliberately when `audit/security_block.txt` exists.

## Architecture

### Module map

| Module | Role |
|---|---|
| `pipeline.py` | LangGraph state machine + core agent nodes + `run_pipeline()` |
| `specialists.py` | Phase-4 chain: `security_agent` (bandit/safety, **non-LLM**, can block PRs), `devops_agent`, `docs_agent` |
| `agent_utils.py` | Shared node infrastructure: event sink + cost tracker (ContextVars), `invoke_agent()` (max_tokens → retry/backoff → usage → cost), verdict parsing, `FILE:` block extraction with path-safety |
| `config.py` | Layered settings (defaults/yaml/env), per-agent model + max_tokens + price lookups |
| `model_registry.py` | `get_model("provider/name")` for 8 providers (lazy SDK imports, cached), `LazyChatModel`, provider health checks |
| `cost_tracker.py` | Usage extraction from any response shape, pricing, `audit/costs.json` |
| `spec_cache.py` | RFC-001 OPT-5: sha256-keyed reuse of approved specs (`.spec_cache/`) |
| `rag.py` / `ingest.py` | Phase-7 knowledge base: ChromaDB (lazy), Ollama embeddings, code-aware chunking, per-agent retrieval budgets, project memory |
| `job_store.py` | SQLite mirror of the in-memory job dict (survives restarts) |
| `server.py` | FastAPI: jobs (queued via semaphore), SSE stream, auth middleware, project browse/search, `/api/config`, knowledge endpoints |
| `static/` | Single-page pixel-art swarm UI (vanilla JS, canvas sprites, no CDN) |
| `main.py` | CLI front-end |
| `repo_reader.py` / `github.py` | Repo-mode input summarising / PR publishing (unchanged side-modules) |

### The graph

```
spec_writer → spec_auditor ─APPROVED→ qa_engineer → coder → test_runner → code_auditor ─APPROVED→ [specialists…] → END
                   │                                            ▲                │
                   └─REJECTED→ spec_writer                      └────REJECTED────┘
```

- Routing verdicts come from `parse_verdict()`: a trailing `VERDICT: APPROVED|REJECTED` line wins,
  first-word `APPROVED:`/`REJECTED:` is the fallback (RFC-001 OPT-3).
- `pipeline.MAX_ITERATIONS` caps the coder↔auditor loop; on the cap `code_auditor` force-approves.
- The specialist chain (config `pipeline.specialists` or `run_pipeline(agents=[...])`) is appended
  after approval in canonical order security → devops → docs.
- On a spec-cache hit, `run_pipeline` injects the cached `[SPEC]` and builds a graph with entry
  `qa_engineer` (the two Opus calls are skipped).
- `test_runner` is the only non-LLM core node: it really runs pytest inside the project dir and
  feeds actual output back as `[TEST_RESULTS]` — this is why the loop converges.

### Tagged-message protocol

Agents communicate only by appending `AIMessage`s tagged `[SPEC]`, `[SPEC_AUDIT]`, `[TESTS]`,
`[CODE]`, `[TEST_RESULTS]`, `[CODE_AUDIT]`, `[REPO_CONTEXT]`, `[SECURITY]`, `[DEVOPS]`, `[DOCS]`
and reading them via `_last_tagged()`. The original requirement is read with `_first_human()`
(repo context is *appended*, never index 0). Wire new nodes by producing/consuming tags.

### Model resolution (Phase 6)

`config.agent_model(agent)` resolves per-agent specs (`provider/model`); role defaults are
architects→opus, docs_agent→haiku, rest→sonnet. Per-run `model_overrides` (CLI `--model`,
API field) beat config. **Patch-seam invariant:** `pipeline.opus`, `pipeline.sonnet`,
`specialists.devops_llm`, `specialists.docs_llm` are module-level `LazyChatModel` handles;
`_llm_for()` returns these module globals whenever the resolved spec equals the default, so
`@patch("pipeline.opus")`-style tests (and the benchmark harness) keep working. Never bypass them
for default-spec agents, and keep module import credential-free (models resolve on first use).
Note for full-run consumers: the default graph appends the specialist chain, so patching only
`opus`/`sonnet` covers a full run **only with `run_pipeline(agents=[])`** (the 6-node core);
otherwise also patch `specialists.devops_llm`/`docs_llm` and stub `specialists._run_tool` —
see `tests/test_pipeline_integration.py::TestRealGraphWiring` for the canonical setup.

### Events + run-scoped state

Nodes emit UI/CLI events through `agent_utils.emit()` (ContextVar sink, set per run in
`run_pipeline`, thread-isolated). Event shape: `{node, status: started|done|usage|retrieval|
retrying|hit|completed, files, next, detail, input_tokens/output_tokens/cost_usd, warning,
pr_url, error, skipped}`. The static UI animates the swarm off exactly these events (SSE);
`main.py` renders them in the terminal. `CostTracker` hangs off a second ContextVar and persists
`audit/costs.json` incrementally.

## Gotchas

- **`tests/` tests this repo; `tests/test_main.py` is what the pipeline generates** inside each
  project directory. Do not confuse the two.
- `tests/conftest.py` auto-isolates every test: per-test `AI_SWARM_DB_PATH`, spec cache disabled,
  `AI_SWARM_CONFIG` pointed at a nonexistent file, and the settings cache reset. Tests that need
  custom settings set env + `config.reload_settings()` or assign `config._CACHED`.
- The `projects/` output dir, `jobs.db`, `.spec_cache/` and `.chroma/` are created relative to the
  CWD — run from the repo root. All are gitignored.
- Optional deps must stay optional: `rag.py`, the scanners, and non-default providers import their
  SDKs lazily and report unavailability instead of raising at import. The whole test suite must
  pass with only `requirements.txt` installed.
- `security_agent` is intentionally mechanical (no LLM): it parses bandit/safety JSON and writes
  `audit/security_block.txt` to block publishing. Don't "upgrade" it to model opinion.
- `server.py` keeps the in-memory `jobs` dict as the hot store; SQLite is a mirror. `list_projects`
  must keep calling `Path("projects")` by name (tests patch `server.Path`), and job threads spawn
  via `threading.Thread` (tests patch `server.threading.Thread`).
- `docs/superpowers/` describes a benchmark-harness spike that is **gated on an explicit start
  instruction and real budget** — don't implement it as a side effect of other work.
