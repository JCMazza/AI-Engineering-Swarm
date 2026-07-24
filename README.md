# AI Software Factory (`ai-swarm`)

A multi-agent pipeline that turns a plain-English requirement into a spec-reviewed,
test-driven, security-scanned, documented code project — and optionally opens a GitHub
pull request for it.

Nine specialised agents collaborate through a
[LangGraph](https://langchain-ai.github.io/langgraph/) state machine. A dedicated node
**actually runs pytest** against the generated code, so the write → test → review loop
converges on passing tests instead of guessing at success. Every agent can run on a
different model from a different provider (Vertex AI Claude by default; Ollama, Groq,
OpenAI, Gemini, Bedrock, Together and the Anthropic API are one config line away).

```
spec_writer → spec_auditor ─APPROVED→ qa_engineer → coder → test_runner → code_auditor
                   │                                            ▲                │
                   └─REJECTED→ spec_writer                      └───REJECTED────┘
                                                                                 │APPROVED
                                              security_agent → devops_agent → docs_agent → done
```

The specialist chain after approval is configurable per run: `security_agent` runs
bandit/safety and **blocks PR publishing** on high-severity findings, `devops_agent`
emits Dockerfile / docker-compose / CI workflow, `docs_agent` writes the README.

Each run is saved as a self-contained project under `projects/<timestamp>-<slug>/`
(spec, tests, source, audit trail, per-agent costs, and a PR link when GitHub is
configured).

## Requirements

- Python 3.10+
- Google Cloud project with Vertex AI Model Garden access to the Claude models, and
  [Application Default Credentials](https://cloud.google.com/docs/authentication/provide-credentials-adc)
  (`gcloud auth application-default login`) — unless you point every agent at another provider
- (Optional) A GitHub token to auto-open PRs
- (Optional) `pip install -r requirements-optional.txt` for RAG (ChromaDB), the security
  scanners (bandit/safety), and extra model providers

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Authenticate to Google Cloud (Vertex AI)
gcloud auth application-default login

# Confirm the pipeline can reach the models in your project
python probe_models.py --project YOUR_PROJECT --location auto
```

Then run it either from the command line or the web UI.

### CLI

```bash
# Build something new
python main.py "Build a REST API for inventory management with JWT auth"

# Modify an existing codebase (local path or GitHub URL)
python main.py "Add rate limiting to the login endpoint" --repo https://github.com/owner/repo

# Route agents to different models / providers (repeatable)
python main.py "Build a CLI tool" --model coder=ollama/codestral --model qa_engineer=groq/llama-3.3-70b-versatile

# Choose which specialists run after code approval (or 'none')
python main.py "Build a scraper" --agents security,docs

# Ignore the cached spec from a previous identical run
python main.py "Build a REST API" --no-cache
```

### Web UI — the pixel-art swarm floor

```bash
uvicorn server:app --reload --port 8000
# open http://localhost:8000
```

The single-page UI (no build step, no CDN) renders every agent as a pixel-art avatar on
a factory floor: avatars animate while their agent works, flash red on rejections, and
the conveyor lights up as work moves down the pipeline. Alongside the floor you get a
live terminal log (streamed over SSE), a running cost ticker, per-agent model dropdowns,
specialist checkboxes, a searchable project browser with test/security/cost badges and
a diff-colouring file viewer, and a Knowledge tab for feeding docs into the RAG store.

### Knowledge base (RAG)

```bash
pip install -r requirements-optional.txt   # chromadb + splitters
ollama pull nomic-embed-text               # local embeddings

python ingest.py --url https://docs.stripe.com/api        # docs for the agents to use
python ingest.py --pdf ./architecture.pdf --dir ./mycode  # PDFs and codebases too
```

Each agent retrieves a budgeted number of relevant chunks before its prompt is built
(what was retrieved is saved to `audit/retrieval/`). Projects whose tests pass are
auto-indexed, so the factory learns from its own past runs.

## Configuration

Three layers, highest wins: built-in defaults ← `config.yaml` ← environment variables.
Copy [`config.yaml.example`](config.yaml.example) to `config.yaml` for the full annotated
schema (per-agent models, token caps, retry/backoff, prices, budgets, specialists, RAG).

Common environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `VERTEX_PROJECT` | `prj-d-meta-playground-a917` | GCP project for Vertex AI Model Garden |
| `VERTEX_LOCATION` | `global` | Vertex AI region |
| `VERTEX_OPUS_MODEL` | `claude-opus-4-8` | Architect-role model (spec writer/auditor) |
| `VERTEX_SONNET_MODEL` | `claude-sonnet-4-6` | Engineering-role model (QA/coder/reviewer/devops) |
| `VERTEX_HAIKU_MODEL` | `claude-haiku-4-5` | Docs-agent model |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama server for `ollama/*` models + embeddings |
| `MAX_COST_PER_RUN` | — | USD; emits a live warning event when a run exceeds it |
| `AI_SWARM_API_KEY` | — | Enables API-key auth on all `/api` routes (`X-API-Key`) |
| `AI_SWARM_MAX_CONCURRENCY` | `2` | Concurrent pipeline jobs; extra jobs queue |
| `AI_SWARM_DB_PATH` | `jobs.db` | SQLite job store (jobs survive server restarts) |
| `AI_SWARM_SPEC_CACHE` | `1` | Reuse approved specs for identical requirements |
| `AI_SWARM_RAG` | `1` | Enable retrieval when chromadb + embeddings are available |
| `GITHUB_TOKEN` | — | PAT with `contents` + `pull_requests` write (enables PRs) |
| `GITHUB_REPO` | — | Target repository as `owner/repo` |
| `GITHUB_BASE_BRANCH` | `main` | Branch that generated PRs target |

GitHub publishing is skipped silently unless both `GITHUB_TOKEN` and `GITHUB_REPO` are
set — and is skipped *loudly* when the security agent found blocking issues.

## What a run produces

```
projects/<timestamp>-<slug>/
├── requirement.txt          # the original request
├── spec.md                  # architect's specification
├── tests/test_main.py       # generated pytest suite
├── src/main.py              # generated implementation
├── Dockerfile               # (devops_agent) + docker-compose.yml + .github/workflows/ci.yml
├── README.md                # (docs_agent)
├── audit/
│   ├── spec_review.md       # spec auditor's verdict
│   ├── test_results.txt     # real pytest output (PASSED/FAILED + log)
│   ├── code_review.md       # code auditor's verdict (+ security findings)
│   ├── security_report.md   # (security_agent) bandit/safety findings
│   ├── costs.json           # tokens + USD per agent call
│   ├── retrieval/           # (RAG) chunks each agent retrieved
│   ├── repo_context.md      # (repo mode) analysed conventions of the input repo
│   └── diffs/               # (repo mode) unified diffs vs the original files
└── pr_url.txt               # (GitHub mode) link to the opened PR
```

## Deployment

A Cloud Run-ready [`Dockerfile`](Dockerfile) is included:

```bash
gcloud run deploy ai-swarm --source . --region us-central1 \
  --set-env-vars VERTEX_PROJECT=your-project
```

## Testing

The repository's own test suite mocks every LLM, subprocess, and network call, so it
needs no credentials, no optional packages, and makes no real API or git calls:

```bash
pytest tests/ -v
```

Note the two different `test_*` conventions: `tests/` tests this repository's code,
while `tests/test_main.py` *inside each generated project* is the suite the pipeline
wrote for its own output.

## Roadmap

[`ROADMAP.md`](ROADMAP.md) — Phases 1–7 (TDD loop, GitHub, repo input, specialists,
hardening, multi-LLM, RAG) are complete. The cost design lives in
[`docs/RFC-001-cost-optimization.md`](docs/RFC-001-cost-optimization.md); remaining ideas
are in the roadmap backlog.
