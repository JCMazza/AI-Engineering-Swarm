# AI Software Factory — Roadmap

**Project:** `ai-swarm`  
**Stack:** LangGraph · multi-provider models (Vertex AI default) · FastAPI  
**Status:** Phases 1–7 complete — specialist chain, hardened server, multi-LLM registry, RAG, pixel-art swarm UI.

### Phase Overview

| Phase | Theme | Priority |
|---|---|---|
| 1 | Real TDD loop (pytest execution) | ✅ Done |
| 2 | GitHub integration | ✅ Done |
| 3 | Existing codebase input | ✅ Done |
| 4 | Specialist agent expansion | ✅ Done |
| 5 | Production hardening | ✅ Done |
| 6 | Multi-LLM support (local + cloud) | ✅ Done |
| 7 | RAG + intelligent context management | ✅ Done |

---

## Current State (Done)

- [x] 5-agent TDD pipeline: `spec_writer → spec_auditor → qa_engineer → coder → code_auditor`
- [x] Dual feedback loops (spec loop + code loop) driven by LLM verdicts
- [x] Vertex AI MaaS integration (Opus 4.8 for architecture, Sonnet 4.6 for engineering)
- [x] File output to `projects/<timestamp>-<slug>/` (spec, tests, src, audit)
- [x] CLI entry point (`python main.py "requirement"`)
- [x] FastAPI web UI with job tracking and file browser
- [x] **Phase 1** — Real TDD loop with pytest execution (see below)
- [x] **Phase 2** — GitHub integration: git push + PR creation with spec + test results (see below)
- [x] **Phase 3** — Existing codebase input: `--repo` flag, repo summariser, style-aware agents, diff viewer (see below)

---

## Phase 1 — Real TDD Loop  ✅ *complete*

**Goal:** Replace LLM-opinion code review with actual test execution. The loop ends only when pytest passes.

### Tasks
- [x] Add `test_runner` agent after `coder` that executes `pytest` in a subprocess
- [x] Feed real stdout/stderr (pass count, failure messages, tracebacks) back into `code_auditor` prompt
- [x] `code_auditor` routes to `coder` with the actual failure output, not a vibe check
- [x] Cap iterations at `MAX_ITERATIONS=5` with a hard stop + summary on timeout
- [x] Save `audit/test_results.txt` per run (full pytest output)
- [x] Show test pass/fail badge in web UI per project

### Implementation notes
- Graph is now `coder → test_runner → code_auditor`; `test_runner` runs `pytest -v --tb=short` with `PYTHONPATH=src/`
- Iteration count derived from number of `[TEST_RESULTS]` messages in state (no new state field needed)
- Hard stop emits `APPROVED:` so the graph exits cleanly; `code_review.md` records the timeout reason
- Web UI badge reads first line of `audit/test_results.txt` (`PASSED`/`FAILED`)

### Success Criteria
Generated code passes its own test suite without human intervention on straightforward requirements.

---

## Phase 2 — GitHub Integration  ✅ *complete*

**Goal:** Output lands in a real repo as a pull request reviewable by humans.

### Tasks
- [x] Add `GITHUB_TOKEN` + `GITHUB_REPO` env config
- [x] Post-pipeline step: `git init`, create branch `ai/<timestamp>-<slug>`, commit all generated files
- [x] Open a PR via GitHub API with spec as PR description and test results as comment
- [x] Link PR URL in web UI project view and CLI output
- [ ] Optional: push to an existing repo and let agents read its structure first (see Phase 3)

### Implementation notes
- New `github.py` module with `publish_pr(project_dir, slug, ts)` — returns URL or `None` if env vars absent
- Called from `run_pipeline()` after the graph finishes; errors are caught and surfaced via `on_event` without crashing the pipeline
- Git runs as `ai-swarm-bot` with `GIT_TERMINAL_PROMPT=0`; token embedded in remote URL (never stored)
- PR body = `spec.md`; pytest output posted as a follow-up comment on the PR
- PR URL persisted to `pr_url.txt` for web UI and CLI to read without a network call
- Web UI: purple `↗ PR` badge in project list (click opens tab without triggering project select); `↗ View PR` link in active job panel on completion
- Env vars: `GITHUB_TOKEN`, `GITHUB_REPO` (owner/repo), `GITHUB_BASE_BRANCH` (default: `main`)

### Success Criteria
Running the pipeline on a requirement results in a reviewable GitHub PR with no manual git commands.

---

## Phase 3 — Existing Codebase Input  ✅ *complete*

**Goal:** Point the factory at an existing project to add features, fix bugs, or refactor — not just greenfield.

### Tasks
- [x] CLI flag `--repo /path/to/repo` (or GitHub URL)
- [x] Add `repo_reader` pre-agent: walks the repo, summarises structure (file tree, key files, patterns)
- [x] Inject repo summary into `spec_writer` and `coder` system prompts
- [x] `coder` outputs full modified files; diffs computed server-side via `difflib`
- [x] `qa_engineer` reads existing test conventions and follows them
- [x] File browser in web UI shows diff view with coloured lines for `.diff` files

### Implementation notes
- New `repo_reader.py`: `clone_if_url(repo_input)` handles local paths + GitHub URLs (`git clone --depth 1`); `summarize_repo(path, llm)` walks the repo, reads up to 20 000 chars of key files, calls Sonnet for a structured summary
- Repo context injected as `AIMessage("[REPO_CONTEXT]\n...")` at position 0 of `initial_state["messages"]`; all agents read it via `_last_tagged`
- `spec_writer` shifts to "delta spec" mode; `qa_engineer` follows existing test conventions; `coder` matches code style — all conditional on `[REPO_CONTEXT]` being present, so greenfield runs are unchanged
- Diffs computed post-graph in `_compute_diffs()`: matches generated `src/*.py` to originals by relative path then by filename, saves unified diffs to `audit/diffs/<name>.diff`
- Cloned temp dirs cleaned up with `shutil.rmtree` after diffs are computed
- Web UI diff viewer: lines starting with `+` → green, `-` → red, `@@` → blue; HTML-escaped before injection
- `main.py` switched from `sys.argv` slicing to `argparse`

### Success Criteria
"Add rate limiting to this FastAPI app" produces a PR that fits the existing code style.

---

## Phase 4 — Specialist Agent Expansion  ✅ *complete*

**Goal:** Extend the pipeline beyond code into deployment, security, and documentation.

### Agents Added (`specialists.py`)
| Agent | Model | Output |
|---|---|---|
| `devops_agent` | Sonnet (configurable) | `Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml` |
| `security_agent` | none — mechanical | Runs `bandit` + `safety`, appends findings to code audit |
| `docs_agent` | Haiku (configurable) | `README.md` from spec + final code |

### Tasks
- [x] Make agent chain configurable — web UI checkboxes, `--agents` CLI flag, `pipeline.specialists` in config.yaml
- [x] `security_agent` runs after `code_auditor` approves; blocks PR publishing on high-severity findings (`audit/security_block.txt`; severities configurable via `security.block_on_severities`)
- [x] `devops_agent` reads spec for infra hints (DB type, external services, scale expectations)
- [x] `docs_agent` generates README from spec + final code (cheap, run last)

### Implementation notes
- Chain appended after `code_auditor` approval in canonical order security → devops → docs; each node reads `[SPEC]`/`[CODE]` tags and emits `[SECURITY]`/`[DEVOPS]`/`[DOCS]`
- `security_agent` is deliberately **not** an LLM (roadmap listed Sonnet): a blocking gate needs mechanical severity parsing of bandit/safety JSON, not model opinion. Scanners missing → noted and skipped, never fatal
- `devops_agent` output parsed via `FILE: <path>` + fenced-block protocol with an allow-list (path-traversal safe)

### Success Criteria
A single requirement produces a deployable, documented, security-scanned PR.

---

## Phase 5 — Production Hardening  ✅ *complete*

**Goal:** Make the factory reliable enough for team use, not just demos.

### Tasks
- [x] Replace in-memory job store with SQLite (`jobs.db`) — survives server restarts (`job_store.py`; interrupted jobs surfaced as errors on reload)
- [x] Add job queue with concurrency limit (semaphore-bounded; `AI_SWARM_MAX_CONCURRENCY`, default 2 — jobs stay `queued` until a slot frees)
- [x] SSE (Server-Sent Events) — `GET /api/jobs/{id}/stream` pushes job snapshots on change; web UI falls back to polling
- [x] Cost tracking: tokens + $ per agent per run (`cost_tracker.py` → `audit/costs.json`), live cost ticker in UI, total $ in project list, `MAX_COST_PER_RUN` warning
- [x] Auth: `AI_SWARM_API_KEY` → `X-API-Key` header (or `?api_key=` for SSE) on all `/api` routes
- [x] Project search and filter in web UI (`GET /api/projects?q=`)
- [x] Apply cost optimisations from `docs/RFC-001-cost-optimization.md` (OPT-1 prompt caching, OPT-2 context pruning, OPT-3 verdict-line parsing, OPT-4 per-agent max_tokens, OPT-5 spec cache)
- [x] Deploy to Cloud Run (`Dockerfile` + `.dockerignore`; honours `$PORT`, non-root user)

### Success Criteria
Multiple teammates can submit jobs concurrently. Past projects are searchable. Cost per run is visible and < $0.15 on average.

---

---

## Phase 8 — Pixel-Art Swarm Awakens 🎨

**Theme:** Visual polish + sprite personality — the swarm stops being a progress bar and becomes a living office.

**Goal:** Turn static idle agents into expressive, interactive characters. Animated sprites, parallax backgrounds, and decorative details make the experience delightful rather than functional.

### Features
- [x] Animated sprite interactions: wave, celebrate, dance on events (agent starts, spec approved, tests pass)
- [x] More expressive idle animations: breathing, blinking, stretching (per-agent quirks)
- [x] Parallax scrolling background with pixel-art office tiles (depth illusion)
- [x] Decorative elements: conveyor belt rails with moving cargo, blinking warning lights, status LEDs
- [x] Polish effects: screen flicker on errors, glow pulses when agents are active, screen shake on failures
- [x] Agent interactions: cargo/data packets moving along belt between agents (visual feedback of message passing)
- [x] Victory animation: full-screen celebration (confetti, fireworks, dancing) on successful completion
- [x] Themed backgrounds per phase (spec phase = whiteboard, testing phase = lab, deployment phase = factory)

### Implementation Notes

**Sprite enhancements** (`static/swarm.js`):
- Existing sprite system extended with animation frames per action (wave: 4 frames, celebrate: 6 frames, dance: 8 frames)
- Event-driven triggers: `emit(node='spec_writer', status='started')` → animate breathing; `status='done'` → animate wave
- Frame timer and loop logic (already exists for idle, reuse for new animations)

**Parallax layer**:
- Background canvas layer beneath sprites
- Horizontal offset by viewport scroll × parallax factor (0.3 for mid-ground tiles)
- Seamless tile texture (64×64 pixel-art office floor, crate, desk patterns)

**Decorative details**:
- Belt rails: SVG path from `spec_writer` through `code_auditor` to specialists, stateless SVG
- Warning lights: `<circle>` elements that pulse (opacity animation) when errors occur
- Cargo visualization: small colored boxes that move along the path at 0.5s per agent link (LLM state messages = cargo)
- Victory sequence: full-canvas overlay with confetti particles (canvas animation), agent sprites do celebratory frames, screen fades out over 2s

**Themed backgrounds**:
- Parse active phase from job state; CSS class `bg-spec`, `bg-test`, `bg-deploy` swaps tile texture
- Bake phase progress into background color wash (slight tint toward blue → green → purple)

### Success Criteria
- Swarm UI feels alive: agents are characters with personality, not generic bars
- Error states are visually distinctive (flicker, warning lights)
- Victory animation is memorable (someone watching the screen smiles at completion)

### Dependencies
None — builds on Phase 7 sprite system.

---

## Phase 9 — Agent Memory & Template Library 🧠

**Theme:** Agents learn from past runs. Approved specs and code patterns become reusable templates.

**Goal:** Stop reinventing every architecture. Store embeddings of approved specs and past implementations so the factory recognizes patterns and proposes starting templates.

### Features
- [x] Auto-index completed projects: every run with `APPROVED` verdicts gets indexed (`[project_name, spec.md, src/**, tests/**]` → embedding vectors in `past_projects` namespace)
- [x] Template search UI: when user submits requirement, search `past_projects` for similar specs + show top 3 as "past solutions" cards
- [x] Template proposal: if similarity > 0.75, pre-fill spec with prior approved spec (user can accept/edit)
- [x] Pattern library: UI tab to browse indexed past projects, filter by language/domain/test coverage %
- [x] Embedding-based code suggestions: `coder` retrieves similar implementations before generating code (augment prompt with top 3 past implementations)
- [x] Spec variation detection: `spec_auditor` flags if new requirement is "really just Feature X with a different name" (compare against embeddings, suggest merge)
- [x] Trend analysis: show most common agent path taken (which specialists were needed), phase durations
- [x] Export templates: one-click download of past spec as markdown for seeding new requirements

### Implementation Notes

**Auto-indexing**:
- In `run_pipeline()` post-completion: if final verdict is `APPROVED` and not a `--repo` mode run, call `rag.upsert_project(project_dir, namespace='past_projects')`
- Chunking: `spec.md` as one doc, each `src/*.py` + `tests/*.py` as separate chunks (code chunks linked back to project)
- Metadata: `{project_slug, created_at, model_overrides, phase_durations, test_coverage}` stored as chunk metadata

**Template search**:
- New `/api/templates?q=<requirement>` endpoint: calls `rag.retriever.get_relevant_documents(q)` on `past_projects` namespace
- Returns top 5 with similarity scores; UI shows as cards with spec preview, test count, phase times
- "Accept as draft" button → pre-fills spec_writer initial message with accepted spec

**Spec variation detection**:
- `spec_auditor` prompt augmented: "Here are 3 similar approved specs from past runs [retrieved]. Is this a genuine new requirement or a variation? Flag similarities."
- If variation detected, `spec_auditor` verdict: `APPROVED:` but with a comment tag `<!-- similar to project/X, consider merging -->`

**Pattern library UI**:
- New "Templates" tab in web UI
- Table: project name, domain, test coverage %, created, phase durations (avg spec time, test loops)
- Filter by: language, test coverage, created within N days, phase count
- Click row → show full spec, file list, option to "Use as template"

**Trend analysis**:
- Post-run: compute `{total_cost, spec_time, code_loops, test_time, final_phase_count, agents_used}` from `cost_tracker` and event stream
- Endpoint: `GET /api/stats/trends` returns time-series (last 50 runs): cost per phase, specialist frequency, phase duration by agent
- Graph (Recharts): line chart of cost/time, bar chart of specialist selection frequency

### Success Criteria
- Submitting "Build CRUD API" shows 2+ similar past templates
- Spec variation detection prevents duplicate work ("this is FastAPI with FastAPI+SQLAlchemy, merge into one requirement")
- Phase durations trend downward (agents are faster on repeated tasks, cost goes down)

### Dependencies
- Requires Phase 7 (RAG) for vector store and retrieval
- Requires Phase 8 complete to avoid confusing template browser with swarm UI

---

## Phase 10 — Chat & Collaborative Reasoning 💬

**Theme:** Real-time interaction between user, agents, and agent-to-agent reasoning visible in conversation.

**Goal:** End the wait. User can ask clarifying questions during runs. Agent reasoning is visible as a chat thread, not hidden in the LLM state.

### Features
- [x] User ↔ Agent chat: during/after run, user can ask "why did you choose FastAPI?" and get explanation from the relevant agent
- [x] Agent ↔ Agent chat: `spec_writer` → `qa_engineer` → `coder` reasoning visible as message thread (not just tags in state)
- [x] Chat history as queryable transcript: past runs indexed by decision (e.g., search "why did we use SQLAlchemy")
- [x] Backend message storage: SQLite table `messages(id, run_id, agent, timestamp, role, content, tagged_block, metadata)`
- [x] Live chat UI: side panel shows streaming agent message, user can interrupt with follow-up questions
- [x] Agent-to-agent context passing: agents read prior agent responses in conversation format (not just the latest `[TAG]` message)
- [x] Decision audit trail: every architectural choice (framework, pattern, design) logged with agent reasoning
- [x] Chat-driven resubmission: user can chat-refine the spec mid-run without restart (update spec from chat, re-run `coder`)

### Implementation Notes

**Message storage schema** (`message_store.py`):
```python
CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    run_id TEXT,
    timestamp REAL,
    agent TEXT,
    role TEXT,  -- 'user' | 'assistant' | 'system'
    content TEXT,
    tagged_block TEXT,  -- [SPEC] | [CODE] | etc., NULL for chat
    metadata JSON  -- {event_type, cost_usd, input/output_tokens}
)
```

**Chat UI** (`static/chat.js`):
- Right-side collapsible panel (40% width when open) showing live message stream
- User input box at bottom with send button
- Markdown rendering for agent responses
- Timestamp + agent name per message
- "Pin decision" button to bookmark architectural choices

**Agent-to-agent chat format**:
- Instead of returning only new `AIMessage("[CODE]\n...")`, agents also emit a `ChatMessage(role='assistant', content=<reasoning>)` to the message store
- `coder` reads recent messages to understand prior context (not just `[SPEC]` tag)
- Prompt: "Here is the spec discussion so far: <messages>. Now generate code."

**Live query API** (`POST /api/runs/{run_id}/chat`):
- User sends `{message: "why FastAPI?"}` → agent reads run history, generates contextual reply
- Uses the same LLM as the active agent; kept to Haiku for speed (cheap, fast Q&A)
- Response streamed via SSE

**Decision audit trail**:
- `coder` prompt includes: "Document your architectural decisions. Start each with `DECISION:` followed by what you chose and why."
- Post-processing: extract all `DECISION:` lines from agent responses, index in `decisions` table
- Decision search endpoint: `GET /api/runs/{run_id}/decisions?filter=framework|database|auth`

**Chat-driven resubmission**:
- User chat: "use async handlers instead of sync"
- System: detect spec modification intent, pause code loop, re-inject updated spec into `coder` prompt
- `coder` re-runs with updated spec, test_runner validates

### Success Criteria
- User can ask "why did you choose X?" and get a helpful explanation within 3 seconds
- Past decision chains are searchable ("show me all runs that chose SQLAlchemy")
- Agent-to-agent reasoning is visible as a conversation thread, not hidden in state tags

### Dependencies
- Requires Phase 7 (RAG) for message embeddings and semantic search
- Chat backend can launch independently of Phase 9

---

## Phase 11 — Office Life & Character Movement 🏢

**Theme:** Agents are office workers. They walk to desks, animate while working, react with emotion.

**Goal:** Humanize the swarm with 8-directional walking sprites, office environment, and character reactions that match what they're doing.

### Features
- [x] Walking sprites: 8-direction movement frames per agent (north, NE, east, SE, south, SW, west, NW)
- [x] Office layout: procedural or hand-drawn pixel-art office (desks, workstations, whiteboard, filing cabinets, coffee machine)
- [x] Agent pathfinding: during pipeline execution, agents walk from entry point → their desk → next agent's desk (A* pathfinding)
- [x] Idle at desk animations: sitting, typing, thinking (per-agent idle pose), head resting on hand when blocked
- [x] Reaction animations: celebrate (desk dance), confused (head scratch, question mark), thumbs up on approval
- [x] Environmental transitions: phase changes animate camera pan to different office sections (spec desk area → testing lab → deployment floor)
- [x] NPC office workers: background characters (non-agents) work independently, adding life to the scene
- [x] Interactive office: clicking on an agent at their desk opens their chat (Phase 10 integration)

### Implementation Notes

**Sprite sheet structure**:
- Each agent gets a 256×512px sprite sheet with:
  - Row 0-3: walking N/NE/E/SE (4 frames each = 16 cells)
  - Row 4-7: walking S/SW/W/NW (4 frames each = 16 cells)
  - Row 8: idle variants (8 frames: breathing, blinking, stretching, sitting)
  - Row 9: reactions (celebrate, confused, thumbs up, sleeping)
- Existing sheet logic extended to index into rows by action

**Office layout**:
- Single 1600×1200px background image (or procedural canvas layer)
- Desk locations: `{spec_writer: (100, 300), qa_engineer: (400, 300), coder: (700, 300), ...}` in config
- Walkable path graph: nodes at desks + hallway intersections, edges with Manhattan distance weights for A*

**Agent movement**:
- Event `status: 'started'` on an agent → start walking from current desk to that agent's desk
- Event `status: 'done'` → play reaction animation, return to desk, sit
- Movement interpolated over 1.5s; walking frames synced to distance (faster = more frame flips per second)
- Trigger next agent movement on `done` event (pipeline flow visualized as office movement)

**Phase transitions**:
- Phase change event from pipeline → office layout swaps
  - Spec phase: whiteboard wall, desk area
  - Testing phase: computer lab with server racks background
  - Deployment phase: factory floor with conveyor belt
- Camera pan over 1s, new agents spawn in new layout

**Interactive agent desks**:
- Desk areas are clickable zones (collision detection or click handler on canvas)
- Click agent → chat panel opens with that agent's transcript for the current run
- Hovering over desk shows agent name + current status

**NPC workers**:
- 3-5 background characters (bitmaps, no LLM control) that walk random paths, sit at desks, drink coffee
- Loop independently; purely decorative
- Add variation: different colored shirts, different sprites (recolor existing agent sprite)

### Success Criteria
- Office feels populated and alive; agents are characters, not abstractions
- Phase changes are memorable (camera pans, office swaps layout)
- Clicking an agent opens their chat context naturally (clicking at desk = talking to that person)

### Dependencies
- Requires Phase 8 (Pixel-Art Swarm Awakens) for sprite system
- Requires Phase 10 (Chat) for click-to-chat interaction
- Can work in parallel with Phase 9

---

## Phase 12 — Enterprise Intelligence Suite 📊

**Theme:** Metrics, comparison, batch operations, and AI-powered insights for team use.

**Goal:** Turn the factory from a one-off generator into a strategic tool that teams can measure, optimize, and repeat.

### Features
- [x] Job comparison: side-by-side diffs of two runs (same requirement, different models/settings) to see quality/cost tradeoffs
- [x] Live token counter: token-by-token streaming display (input tokens, output tokens, cost per agent live-updated)
- [x] Batch mode: submit 5 requirements at once, queue management UI with concurrent execution progress
- [x] Evaluation harness: auto-score runs on metrics (test coverage %, spec completeness, cycle time, cost per feature)
- [x] Evaluation feedback loop: if new run scores lower than similar past run, suggest why (model, agents, seed differences) and propose retry
- [x] Model cost/speed suggestions: "Swapping spec_writer to Haiku saves $0.02, may reduce quality by 5%. Consider for non-critical runs."
- [x] VS Code extension (native): submit requirement from editor, receive PR link, see inline comments
- [x] Knowledge base full-text search: search ingested documentation, past projects, and decision audit trail from single search box
- [x] Replay mode: step through past run with timeline scrubbing (rewind to any event, see what was the state)
- [x] Metrics dashboard: trends (cost per phase, avg cycle time, pass rate, specialist usage by domain)
- [x] Slack notifications: post PR link + cost summary + evaluation score to Slack channel on completion
- [x] Export run as markdown: one-click download of full spec, code, tests, decisions, costs as pretty PDF/MD report

### Implementation Notes

**Job comparison** (`/api/runs/{run_id_1}/compare/{run_id_2}`):
- Returns paired diffs: spec differences, code differences, test coverage delta, cost delta, phase durations
- Web UI: two-column layout, line-by-line diff highlighting
- Query params: `ignore_formatting=true` to compare logic not style

**Live token counter** (`static/tokens.js`):
- Subscribe to SSE events, track cumulative `input_tokens` + `output_tokens` per agent
- Live ticker in header: "2,450 tokens / $0.003" updates in real-time
- Breakdown by agent on click: bar chart of token distribution

**Batch mode**:
- New form: textarea with one requirement per line
- Submit → creates 5 jobs with sequential IDs
- Queue UI shows all 5, running/queued status, ETA based on average job time
- Concurrent limit applies: if `MAX_CONCURRENCY=2`, jobs run 2 at a time
- Completion webhook: all done → emit `batch_completed` event with summary stats

**Evaluation harness** (`eval.py`):
```python
def evaluate_run(project_dir, baseline_run=None):
    metrics = {
        'test_coverage': extract_coverage_from_pytest(),  # % of lines covered
        'spec_completeness': len(spec.md) / baseline_len,  # compared to prior runs
        'cycle_time': sum(phase_durations),
        'cost_usd': read_costs_json(),
        'tests_passed': bool('PASSED' in test_results.txt),
        'security_issues': len(parsed_bandit_findings),
    }
    score = weighted_sum(metrics)  # weighted toward quality > speed > cost
    if baseline_run:
        delta = score - baseline_run['score']
        suggestion = explain_delta(metrics, baseline_metrics)
    return {score, metrics, suggestion}
```

**Model suggestions**:
- After run, if agent used Opus (expensive), suggest cheaper alternative with estimated quality impact
- Logic: `if cost > $0.12 and agent != spec_writer: suggest groq/sonnet-equivalent`
- Suggestion shown in UI: "💡 Swapping qa_engineer to Groq saves $0.02 (5% quality penalty). Try it?"
- One-click "Retry with suggestion" button re-runs with new model

**VS Code extension**:
- Native extension (TypeScript): command palette `ai-swarm: Submit requirement`
- Pops input box → sends to configured server + watches for completion
- On completion, auto-opens PR in browser; if `--open-pr-inline` flag, shows as inline comment in editor
- Config: `ai_swarm.server_url`, `ai_swarm.api_key`

**Full-text search** (`/api/search?q=<query>`):
- Search across: spec.md files, decision audit trail, ingested docs, code comments
- Returns top 10: file path, matching line, run_id, highlighted context
- Filter by: run date range, agent, language, domain

**Replay mode** (`/api/runs/{run_id}/replay`):
- Returns timeline of all events with start/end timestamps
- UI: slider scrubs through time, canvas shows state at each event (agents in position, status, phase)
- Click event → show event details (full message, cost, tokens)
- Useful for debugging: "why did the coder take 45s on that phase?"

**Metrics dashboard** (`/dashboard`):
- Time-series charts:
  - Cost per phase (bar chart, colored by phase, last 30 runs)
  - Cycle time by agent (line chart, trend)
  - Pass rate % by month
  - Specialist usage frequency (pie chart: how often each specialist ran)
  - Cost per feature (x-axis: feature category; y-axis: avg $; derived from spec)
- Drill-down: click bar → list matching runs

**Slack integration** (`slack.py`):
- On run completion, if `SLACK_WEBHOOK` env var set, POST:
  ```
  ✅ Requirement: "Build CRUD API"
  📊 Score: 92/100 | Tests: 43 passing | Coverage: 87%
  💰 Cost: $0.11 | ⏱️ 2m 34s
  🔗 PR: https://github.com/owner/repo/pull/123
  📈 Compared to similar past runs: 12% faster, 5% lower cost
  ```
- Include buttons: "View Details", "Compare to Baseline"

**Export as markdown/PDF**:
- Endpoint `GET /api/runs/{run_id}/export?format=pdf|md`
- PDF includes:
  - Cover page with requirement, creation date, evaluation score
  - Spec (markdown rendered as styled HTML)
  - Code (syntax-highlighted)
  - Tests (with coverage report)
  - Decision audit trail
  - Cost breakdown
  - Metrics (pass rate, quality score, timeline)
- Use `weasyprint` for PDF rendering (optional dependency, degrades gracefully to markdown)

### Success Criteria
- Teams run in batch: 5 requirements submitted → 5 PRs queued in 30s, completion updates posted to Slack
- Model optimization easy: UI shows cost/quality tradeoff, one-click retry with cheaper model
- Evaluation scores drive quality improvements: dashboard trends show cost down 20% month-over-month while pass rate stays above 95%
- VS Code flow works: write requirement → submit from editor → see PR link inline (full loop < 5 min)

### Dependencies
- Requires Phase 7 (RAG) for knowledge base search
- Requires Phase 9 (Agent Memory) for evaluation baseline comparisons and template suggestions
- Requires Phase 10 (Chat) for decision audit trail integration
- VS Code extension can develop in parallel

---

## Implementation Schedule

| Phase | Duration | Team | Parallel Tracks |
|---|---|---|---|
| **Phase 8** Pixel-Art Swarm Awakens | 2 weeks | Frontend (1) | None — unblocks P11 |
| **Phase 9** Agent Memory & Templates | 2 weeks | Backend (1) + Infra (0.5) | P8 FE work progressing |
| **Phase 10** Chat & Collaboration | 3 weeks | Backend (1.5) + Frontend (1) | Parallel: P9 backend, P8 FE polish |
| **Phase 11** Office Life & Movement | 2 weeks | Frontend (1) + Animation (0.5) | P10 chat integration can start after core UI |
| **Phase 12** Enterprise Intelligence | 4 weeks | Backend (1) + FE (1) + Infra (0.5) | Longest phase, parallelizable subtasks: comparison (FE), batch/eval (BE), VS Code (TS), export (BE) |

**Total:** ~13 weeks for full suite. Can ship subsets: P8 alone = delightful visuals; P8+P9 = smarter factory; P8+P10 = interactive; P8-11 = fully alive office; P8-12 = enterprise-grade.

---

## Success Metrics (All Phases)

- **User delight:** Swarm UI watching becomes part of the demo (agents are characters)
- **Intelligence:** Template suggestions reduce spec writing time by 20% on recurring patterns
- **Collaboration:** Chat system enables real-time feedback loop; no more "run again with different model"
- **Metrics-driven:** Dashboard trends show cost/quality/speed improvements month-over-month
- **Enterprise-ready:** Teams can batch-submit requirements, compare runs, export reports, integrate with CI/Slack
- **Adoption:** 90% of team runs use batch mode or comparison feature within 1 month of Phase 12 launch

---

## Backlog / Future Ideas

- **Managed Agents:** Use Anthropic Managed Agents for overnight long-horizon tasks with persistent sessions and file mounts
- **Multi-language:** Add language detection + per-language code conventions (TypeScript, Go, Java)
- **Streaming web UI (Phase 6 legacy note):** Token-by-token streaming now in Phase 12 (Live token counter)

---

## Phase 6 — Multi-LLM Support

**Goal:** Any agent can run on any model from any provider — local, cheap, or cloud. No more being locked into Vertex AI for everything.

### Why This Matters
- Vertex AI Opus 4.8 costs ~$0.06 per spec_writer call. A local Llama 3.1 70B running on Ollama costs $0.
- Different agents have different intelligence requirements. Routing each agent to the cheapest model that does the job is the single biggest cost lever.
- Local models keep sensitive codebases off the internet entirely.

### Architecture: Provider Abstraction Layer

Replace hardcoded `ChatAnthropicVertex` with a `ModelRegistry` that returns any LangChain-compatible chat model by name.

```python
# config.yaml — assign any model to any agent
agents:
  spec_writer:   vertex/claude-opus-4-8       # needs best reasoning
  spec_auditor:  vertex/claude-opus-4-8       # architecture critique needs Opus
  qa_engineer:   groq/llama-3.1-70b          # fast + cheap, good at tests
  coder:         ollama/codestral             # local, free, code-specialist
  code_auditor:  vertex/claude-sonnet-4-6    # balanced
```

```python
# model_registry.py
def get_model(spec: str) -> BaseChatModel:
    provider, name = spec.split("/", 1)
    match provider:
        case "vertex":    return ChatAnthropicVertex(model_name=name, ...)
        case "ollama":    return ChatOllama(model=name, base_url=OLLAMA_URL)
        case "openai":    return ChatOpenAI(model=name, api_key=OPENAI_KEY)
        case "groq":      return ChatGroq(model=name, api_key=GROQ_KEY)
        case "gemini":    return ChatVertexAI(model_name=name, ...)
        case "bedrock":   return BedrockChat(model_id=name, ...)
        case "together":  return ChatTogether(model=name, ...)
```

Since all providers are already in LangChain, swapping is a one-line config change per agent.

### Supported Providers + Use Cases

| Provider | Good For | Notes |
|---|---|---|
| **Vertex AI Anthropic** (current) | Spec writing, architecture | Best reasoning, highest cost |
| **Ollama (local)** | Coding, tests | Free, private, needs GPU. Models: `codestral`, `llama3.1:70b`, `deepseek-coder`, `qwen` |
| **Groq** | Fast engineering agents | ~10× faster than Vertex, cheap, Llama/Mixtral |
| **OpenAI** | Alternative to Anthropic | GPT-4o for arch, GPT-4o-mini for eng |
| **Google Gemini (Vertex)** | Long context tasks | Gemini 1.5 Pro has 1M context window |
| **AWS Bedrock** | Enterprise / AWS shops | Same Anthropic models, different billing |
| **Together AI** | Open-source models in cloud | Llama, Mistral, DeepSeek without local GPU |
| **Anthropic Direct API** | When not on Vertex | Simpler auth, same models |

### Tasks

- [x] Create `config.yaml` schema for per-agent model assignment (`config.yaml.example`; precedence defaults < yaml < env)
- [x] Build `model_registry.py` with provider dispatch (vertex, gemini, ollama, openai, groq, anthropic, bedrock, together — SDKs imported lazily, instances cached, `LazyChatModel` keeps imports credential-free)
- [x] Add Ollama support + health check (`GET /api/tags`)
- [x] Add Groq support (fastest for Sonnet-tier tasks)
- [x] Add OpenAI support as Anthropic alternative
- [x] Add `--model coder=ollama/codestral` CLI override flag (repeatable, per agent)
- [x] Web UI: model selector per agent in the job submission form (suggestions from `ui.model_suggestions`)
- [ ] Benchmark quality vs cost for each agent × model combination (separate spike — see `docs/superpowers/`; gated on explicit start + real spend)
- [x] Add provider health check with graceful degradation (`/api/config` reports per-provider status; UI shows health dots)

### Recommended Starting Config (cost-optimised)

```yaml
agents:
  spec_writer:   vertex/claude-opus-4-8      # keep — quality matters here
  spec_auditor:  vertex/claude-opus-4-8      # keep — architecture critique
  qa_engineer:   groq/llama-3.3-70b-versatile  # ~20× cheaper, fast
  coder:         ollama/codestral              # free if GPU available
  code_auditor:  groq/llama-3.3-70b-versatile  # cheap verdict generation
```

Estimated cost with this config: **~$0.07/run** vs $0.25 today.

### Success Criteria
Switch any agent to Ollama/Groq/OpenAI via config change with no code change. Output quality tracked in benchmark results file.

---

## Phase 7 — RAG + Intelligent Context Management  ✅ *complete*

**Goal:** Agents retrieve only what they need, when they need it. Stop re-sending entire documents on every call. Support ingesting PDFs, URLs, and existing codebases as knowledge sources.

### The Problem Today
Every pipeline run re-sends the full spec, full tests, and full code to each agent. This:
- Wastes tokens (and money) on context the agent doesn't use
- Hits context window limits on large projects
- Makes it impossible to reference documentation, external APIs, or past project patterns

### Architecture

```
Knowledge Base (ChromaDB, local)
       │
       ├── Project files  (spec.md, src/**, tests/**)
       ├── Documents      (PDFs, markdown, text)
       ├── URLs           (fetched + chunked at ingest time)
       └── Past projects  (embeddings of previous runs)
                │
    Retrieval at agent level:
    each agent queries for top-K chunks relevant to its task
    before constructing its prompt
```

### Components

**Ingestion pipeline (`ingest.py`)**
```
URL / PDF / file / directory
        ↓
    Loader (LangChain: WebBaseLoader, PyPDFLoader, DirectoryLoader)
        ↓
    Chunker (code-aware: by function/class; prose: 512-token sliding window)
        ↓
    Embedder (local: nomic-embed-text via Ollama; cloud: text-embedding-3-small)
        ↓
    ChromaDB (local, persisted to .chroma/)
```

**Retrieval at agent level**
```python
# Instead of passing full spec to coder:
relevant_chunks = retriever.get_relevant_documents(
    f"implementation of {requirement} based on these tests"
)
context = "\n\n".join(c.page_content for c in relevant_chunks[:5])
```

**Code-aware chunking** (critical — naive chunking breaks functions mid-body)
```python
from langchain.text_splitter import Language, RecursiveCharacterTextSplitter
splitter = RecursiveCharacterTextSplitter.from_language(
    language=Language.PYTHON, chunk_size=1000, chunk_overlap=100
)
```

### Tasks

- [x] Add `ChromaDB` + Ollama embeddings as vector store (`rag.py`; chromadb + embedder optional — everything degrades gracefully when absent)
- [x] Build `ingest.py` CLI: `python ingest.py --url https://docs.myapi.com --pdf ./spec.pdf --dir ./codebase --text ... --namespace ...`
- [x] Web UI: "Knowledge Base" tab with URL/text ingest + per-namespace stats (`POST /api/knowledge`, `GET /api/knowledge/stats`)
- [x] Code-aware chunking for Python/JS/TS/Go/Java/Rust/Ruby via `langchain_text_splitters` (stdlib sliding-window fallback when not installed)
- [x] Per-project knowledge namespace in ChromaDB (`ns_<namespace>`, cosine space, deterministic upsert ids for dedupe)
- [x] Global knowledge namespace for shared docs (API specs, style guides)
- [x] Agent-level retrieval: each agent queries the KB before constructing its prompt (LangChain loaders/splitters used per the note below)
- [x] Project memory: completed projects with passing tests auto-indexed into `past_projects`
- [x] `spec_writer` gets relevant prior specs + docs; `coder` gets relevant past implementations
- [x] Context window budget per agent (`rag.budgets` config — chunks per namespace per agent)
- [x] Show retrieved sources in web UI (retrievals saved to `audit/retrieval/<agent>.md`; live `retrieval` events per agent)

### Ingestion Sources

| Source Type | Loader | Use Case |
|---|---|---|
| URL | `WebBaseLoader` + `RecursiveUrlLoader` | API docs, framework docs, design docs |
| PDF | `PyPDFLoader` | Architecture decision records, RFCs, vendor docs |
| OpenAPI / Swagger | Custom parser | Auto-generate API client tests from spec |
| Existing codebase | `DirectoryLoader` + code splitter | Feed your current project for feature additions |
| GitHub repo | `GithubFileLoader` | Public repos as reference implementations |
| Confluence / Notion | `ConfluenceLoader` / `NotionDBLoader` | Internal wikis and specs |
| Past projects | Auto-indexed on pipeline completion | Learn from previous runs |

### Context Budget Per Agent

| Agent | Max retrieved chunks | Why |
|---|---|---|
| spec_writer | 5 (docs/URLs) + 3 (past specs) | Reference material for architecture |
| spec_auditor | 3 (past specs) | Pattern comparison only |
| qa_engineer | 4 (API docs) + 2 (past tests) | Test patterns from docs |
| coder | 6 (docs) + 4 (past code) | Most context-hungry agent |
| code_auditor | 2 (style guides) | Light touch |

### Additional note
- If Langchain offers some api or tools within their framework to easily build rag then lets use this instead of creating a rag system from scratch.

### Success Criteria
- `python ingest.py --url https://stripe.com/docs/api` → Stripe API concepts available to all agents
- Running "Build Stripe payment integration" produces code that correctly uses Stripe's actual API surface, not hallucinated methods
- Re-running the same requirement costs 30% less (retrieved context replaces re-sent full docs)

---

## Tech Debt

- [x] `pipeline.py` instantiates models at module import time — now `LazyChatModel` proxies; imports are credential-free
- [x] `AgentState.project_dir` passed through every node return — nodes now return only `messages`/`next_agent`
- [x] Web UI HTML inline in `server.py` — extracted to `static/` (no build step, no CDN deps)
- [x] No retry logic on 429/503 — `invoke_with_retry` exponential backoff + jitter, config-tunable, emits retry events
- [x] Model hardcoded per agent — `config.yaml` + `model_registry.py` (Phase 6)
- [x] No embedding model configured — local Ollama `nomic-embed-text` by default, configurable via `rag.embedding`
