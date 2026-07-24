# Phases 8–12: Interactive Factory & Advanced Analytics

**Overview:** From static artifact generator to interactive collaboration platform. Phases 8–12 add real-time chat, office-life animations, AI-powered insights, and enterprise tooling.

---

## Critical UX Fixes (Cross-Phase Priority)

These foundational features apply across all phases and should be implemented first:

### 1. **Job Interruption Control** — Boss/Admin Capability
Allow the user (factory "boss") to manually stop any running job at any time.

**Features:**
- [ ] Red "STOP" button on active job panel (always visible during run)
- [ ] Graceful shutdown: stop current agent, preserve state, don't corrupt partial results
- [ ] Backend: `POST /api/jobs/{job_id}/stop` endpoint that:
  - Cancels the LangGraph execution context
  - Saves partial results to `audit/interruption.txt` (which agent, which phase, why)
  - Emits `status: 'interrupted'` event to UI
  - Returns job state for user review
- [ ] UI shows "Job interrupted by user at: [phase]" with option to resume or discard
- [ ] History: past interruptions logged for review

**Why:** Prevents runaway costs, lets you stop a wrong-headed run mid-execution without losing context.

---

### 2. **Agent Summary & Reasoning on All Decisions** — Transparency
Every agent decision (approval, rejection, choice) must emit a human-readable summary tied to the chat system.

**Features:**
- [ ] **Approval summaries:** When agent emits `APPROVED:`, it must also include a 1-2 sentence summary of why
- [ ] **Rejection summaries:** When agent emits `REJECTED:`, it must include clear reason + what to fix
  - Example: `REJECTED: Test failure in FastAPI route handler. Missing await in async function at line 42. Fix: add await keyword.`
  - Example (spec auditor): `REJECTED: Requirement is ambiguous about authentication scope. Clarify: should rate limiting apply per-user or per-IP?`
- [ ] **Choice explanations:** When agent makes an architectural choice, log it with reasoning
  - Example: `DECISION: Using FastAPI over Django because: lightweight, async native, better for microservices use case`
- [ ] **Chat integration:** All summaries become queryable chat history
  - User can later ask: "Why did spec_auditor reject the first spec?" → pulls rejection reason from archive
- [ ] **Backend:** Extend agent prompts to include: "Always end your response with a SUMMARY: line explaining your decision in 1-2 sentences."

**Why:** Users and future AI reviewers understand *why* decisions were made. Rejections become actionable instead of opaque. Enables learning and pattern recognition.

---

### 3. **Chat vs. Prompt Intent Detection** — Smart Mode Dispatch
The system must distinguish between casual chat questions and actual build requests to prevent accidental job submissions.

**Features:**
- [ ] **Intent classifier** on user input:
  - Questions (ends with `?`): route to chat system, don't trigger build
    - "Why did the coder choose FastAPI?" → Query chat history, answer from agent reasoning
    - "What's the current test coverage?" → Query metrics, answer with stats
  - Commands (with intent keywords): trigger builds
    - "Build a REST API for inventory management" → Submit as requirement
    - "Add rate limiting to [repo URL]" → Repo mode
  - Other: ask user to clarify
    - "The code looks good but..." → Unclear, ask: "Do you want to modify the spec and rebuild, or ask about a specific decision?"

- [ ] **UI design:**
  - **Chat panel** (right side): for questions about past runs
  - **Build form** (left side): for new requirements
  - Clear visual separation; no accidental submissions
  - When user types in chat, submit button says "Ask" not "Build"
  - When user types in build form, submit button says "Build"

- [ ] **Backend:** `POST /api/chat` (for questions) vs `POST /api/jobs` (for requirements)
  - Chat queries never spin up the pipeline
  - Chat can reference past runs but doesn't trigger new ones
  - Jobs require explicit "Build" button on a filled form

- [ ] **Examples in UI:**
  - Show badges: "Questions" section with example prompts
  - "Build" section with example requirements
  - Tooltip on form: "Questions? Click the chat panel. Ready to build? Fill the form above."

**Why:** Prevents accidentally triggering a $0.10+ build when you just wanted to ask why the coder chose a database. Separates concerns cleanly: chat = curiosity/review, build = action.

---

## Implementation Order

1. **Intent detection** (Phase 10 foundation) — done first so chat vs. build are never confused
2. **Agent summaries** (cross-phase, start immediately) — extend all agent prompts, enable chat history
3. **Job interruption** (cross-phase, Phase 5 enhancement) — add stop button, graceful shutdown

These three unblock healthy use of all later phases.

---

## Phase 8 — Pixel-Art Swarm Awakens 🎨

**Theme:** Visual polish + sprite personality — the swarm stops being a progress bar and becomes a living office.

**Goal:** Turn static idle agents into expressive, interactive characters. Animated sprites, parallax backgrounds, and decorative details make the experience delightful rather than functional.

### Features
- [ ] Animated sprite interactions: wave, celebrate, dance on events (agent starts, spec approved, tests pass)
- [ ] More expressive idle animations: breathing, blinking, stretching (per-agent quirks)
- [ ] Parallax scrolling background with pixel-art office tiles (depth illusion)
- [ ] Decorative elements: conveyor belt rails with moving cargo, blinking warning lights, status LEDs
- [ ] Polish effects: screen flicker on errors, glow pulses when agents are active, screen shake on failures
- [ ] Agent interactions: cargo/data packets moving along belt between agents (visual feedback of message passing)
- [ ] Victory animation: full-screen celebration (confetti, fireworks, dancing) on successful completion
- [ ] Themed backgrounds per phase (spec phase = whiteboard, testing phase = lab, deployment phase = factory)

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

**Success Criteria**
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
- [ ] Auto-index completed projects: every run with `APPROVED` verdicts gets indexed (`[project_name, spec.md, src/**, tests/**]` → embedding vectors in `past_projects` namespace)
- [ ] Template search UI: when user submits requirement, search `past_projects` for similar specs + show top 3 as "past solutions" cards
- [ ] Template proposal: if similarity > 0.75, pre-fill spec with prior approved spec (user can accept/edit)
- [ ] Pattern library: UI tab to browse indexed past projects, filter by language/domain/test coverage %
- [ ] Embedding-based code suggestions: `coder` retrieves similar implementations before generating code (augment prompt with top 3 past implementations)
- [ ] Spec variation detection: `spec_auditor` flags if new requirement is "really just Feature X with a different name" (compare against embeddings, suggest merge)
- [ ] Trend analysis: show most common agent path taken (which specialists were needed), phase durations
- [ ] Export templates: one-click download of past spec as markdown for seeding new requirements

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

**Success Criteria**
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
- [ ] User ↔ Agent chat: during/after run, user can ask "why did you choose FastAPI?" and get explanation from the relevant agent
- [ ] Agent ↔ Agent chat: `spec_writer` → `qa_engineer` → `coder` reasoning visible as message thread (not just tags in state)
- [ ] Chat history as queryable transcript: past runs indexed by decision (e.g., search "why did we use SQLAlchemy")
- [ ] Backend message storage: SQLite table `messages(id, run_id, agent, timestamp, role, content, tagged_block, metadata)`
- [ ] Live chat UI: side panel shows streaming agent message, user can interrupt with follow-up questions
- [ ] Agent-to-agent context passing: agents read prior agent responses in conversation format (not just the latest `[TAG]` message)
- [ ] Decision audit trail: every architectural choice (framework, pattern, design) logged with agent reasoning
- [ ] Chat-driven resubmission: user can chat-refine the spec mid-run without restart (update spec from chat, re-run `coder`)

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

**Success Criteria**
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
- [ ] Walking sprites: 8-direction movement frames per agent (north, NE, east, SE, south, SW, west, NW)
- [ ] Office layout: procedural or hand-drawn pixel-art office (desks, workstations, whiteboard, filing cabinets, coffee machine)
- [ ] Agent pathfinding: during pipeline execution, agents walk from entry point → their desk → next agent's desk (A* pathfinding)
- [ ] Idle at desk animations: sitting, typing, thinking (per-agent idle pose), head resting on hand when blocked
- [ ] Reaction animations: celebrate (desk dance), confused (head scratch, question mark), thumbs up on approval
- [ ] Environmental transitions: phase changes animate camera pan to different office sections (spec desk area → testing lab → deployment floor)
- [ ] NPC office workers: background characters (non-agents) work independently, adding life to the scene
- [ ] Interactive office: clicking on an agent at their desk opens their chat (Phase 10 integration)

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

**Success Criteria**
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
- [ ] Job comparison: side-by-side diffs of two runs (same requirement, different models/settings) to see quality/cost tradeoffs
- [ ] Live token counter: token-by-token streaming display (input tokens, output tokens, cost per agent live-updated)
- [ ] Batch mode: submit 5 requirements at once, queue management UI with concurrent execution progress
- [ ] Evaluation harness: auto-score runs on metrics (test coverage %, spec completeness, cycle time, cost per feature)
- [ ] Evaluation feedback loop: if new run scores lower than similar past run, suggest why (model, agents, seed differences) and propose retry
- [ ] Model cost/speed suggestions: "Swapping spec_writer to Haiku saves $0.02, may reduce quality by 5%. Consider for non-critical runs."
- [ ] VS Code extension (native): submit requirement from editor, receive PR link, see inline comments
- [ ] Knowledge base full-text search: search ingested documentation, past projects, and decision audit trail from single search box
- [ ] Replay mode: step through past run with timeline scrubbing (rewind to any event, see what was the state)
- [ ] Metrics dashboard: trends (cost per phase, avg cycle time, pass rate, specialist usage by domain)
- [ ] Slack notifications: post PR link + cost summary + evaluation score to Slack channel on completion
- [ ] Export run as markdown: one-click download of full spec, code, tests, decisions, costs as pretty PDF/MD report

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

**Success Criteria**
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

