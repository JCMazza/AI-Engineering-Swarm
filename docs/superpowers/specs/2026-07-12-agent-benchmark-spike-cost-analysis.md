# ABOUTME: Full cost analysis for the agent-benchmark spike execution plan (all phases, all arms).
# ABOUTME: Companion to 2026-07-12-agent-benchmark-spike-design.md; pricing verified 2026-07-12, re-verify at first spend (Task 15).

# Agent Benchmark Spike — Cost Analysis

## 1. Pricing basis (verified 2026-07-12)

| Model / channel | Input $/MTok | Output $/MTok | Notes |
|---|---|---|---|
| Claude Opus 4.8 (Vertex) | $5.00 | $25.00 | Anthropic list price; Vertex serves current-gen models at parity through GCP billing — **verify on the GCP pricing page before first spend** |
| Claude Sonnet 4.6 (Vertex) | $3.00 | $15.00 | Same parity assumption |
| DeepSeek V4 Flash (HF router / direct) | $0.14 | $0.28 | DeepSeek retired V3.2/R1 in Apr 2026; R1-style reasoning = V4 thinking mode |
| DeepSeek V4 Pro (HF router / direct) | $1.74 | $3.48 | HF Inference Providers bill at provider-passthrough rates — **verify chosen provider's rate at Task 15** |
| Claude Code (Opus 4.8) | flat-fee | flat-fee | Subscription; marginal $ = 0, cost = quota consumption |
| Ollama local (qwen 7b, deepseek 16b-lite) | — | — | Electricity + wall-clock only |

Two structural notes that shape the numbers:
- **The swarm sets no `cache_control`** (LangChain `ChatAnthropicVertex`, no caching wired — RFC-001 lists it as future work), so every node call pays full input rates. The benchmark measures the system as-is; the ~90% cache-read discount is an available future optimization, not part of this analysis.
- **`claude -p --output-format json` reports `total_cost_usd`** (API-equivalent cost). The harness records it per run, so the report can state the subscription's consumed API-equivalent value honestly despite the flat fee.

## 2. Unit economics per run

### SwarmArm (the only real dollar spend in the core matrix)

Token model per clean run (6 nodes, prompts are tag-scoped, not full-history):
Opus (spec_writer + spec_auditor) ≈ 4k in / 2k out → $0.07; Sonnet (qa_engineer + coder + code_auditor) ≈ 12k in / 3.5k out → $0.09. **≈ $0.16 clean.**
With coder⇄auditor loops to the cap (5 iterations, ~9k in / 2k out Sonnet each) add ≈ $0.30–0.45. **≈ $0.50–0.65 loops-to-cap.**
Cross-check: the repo's own RFC-001 estimates $0.25 clean / $0.50 with loops — same order, so we take **$0.35 expected, $0.80 conservative-worst per run**.

### Other arms

| Arm | Marginal $/run | Real cost per run |
|---|---|---|
| claude-code | $0 (flat fee) | quota: one Opus 4.8 agentic run, ~200–600k tokens incl. cache reads, ~2–8 min wall-clock |
| local-loop qwen2.5-coder:7b | $0 | ~10–25 min wall-clock on M1; ~35W draw |
| local-loop deepseek-coder-v2:16b-lite | $0 | ~15–30 min; ~10GB RAM at Q4 — swap risk on 16GB, substitution rule → HF router if unusable |
| opencode + qwen7b / pi + qwen7b | $0 | same as local-loop plus tool overhead |
| HF-router DeepSeek V4 Pro (escalation) | ≈ $0.15 | 5 iterations ≈ 60k in / 10k out; V4 Flash variant ≈ $0.01 |

## 3. Matrix totals

| Phase / block | Runs | Expected $ | Worst-case $ | Enforced ceiling |
|---|---|---|---|---|
| B smoke (1 run/arm; 1 swarm run metered) | 6 | ~$0.35 | ~$0.80 | per-run 400k-token ceiling |
| C core variant | 18 (3 swarm metered) | ~$1.05 | ~$2.40 | SpendGuard cumulative |
| C multifile | 6 (3 swarm) | ~$1.05 | ~$2.40 | " |
| C seeded | 6 (3 swarm) | ~$1.05 | ~$2.40 | " |
| C optional HF escalation | ≤3 | ~$0.45 | ~$2 | SpendGuard (same pool) |
| **Metered total** | | **≈ $4–5** | **≈ $10** | **$25 hard cap (SpendGuard)** |

Sensitivity: the estimate is linear in swarm loop-rate. If every swarm run went to the iteration cap (unlikely; that outcome is itself a headline finding), the metered total is still ≈ $8–10, well inside the cap. The cap would only bind under a pathology like the unbounded spec_writer⇄spec_auditor loop, which is exactly what the per-run token ceiling and 30-min timeout exist to kill.

## 4. Non-dollar costs

| Cost | Quantity | Assessment |
|---|---|---|
| Claude Code subscription quota | ~9–12 Opus runs (incl. smoke) + harness-dev sessions on Sonnet subagents | The 9 benchmark runs consume a noticeable slice of a day's Opus allowance; schedule S3/S4 blocks so they do not collide with other Opus work. Harness records API-equivalent $ per run for the report |
| Wall-clock (local arms) | ~12–15 local runs × 10–30 min ≈ 3–6 h | Fits the working-session constraint because the matrix is resumable cell-by-cell; runs are serialized (RAM), sessions S3/S4 |
| Electricity | ~5 h × ~35W ≈ 0.2 kWh | ≈ $0.05 — negligible, reported for completeness |
| Disk / downloads | qwen2.5-coder:7b ≈ 4.7GB + deepseek 16b-lite Q4 ≈ 10GB | one-time, free; needs ≥15GB free disk |
| Engineer time (dominant cost) | S1–S5 ≈ 10–16 attended hours (harness TDD ~2 sessions, runs ~2, report ~1) + this design session | At any senior rate this is 2 orders of magnitude above the metered spend. **The cost lever for this spike is session count, not tokens** — which is why the harness is resumable and the subagents are pinned to Sonnet |
| agy-review checkpoints | 2 phase reviews | $0 (Antigravity quota; model-fallback chain) |

## 5. Where each number is enforced

| Control | Value | Enforcement point |
|---|---|---|
| Total metered spend | $25 | `SpendGuard` (Task 8) — accumulates per model id across Vertex AND HF router, raises `SpendCapExceeded` |
| Per-run tokens | 400k | `TokenMeter.check_ceiling` via injected swarm wrappers / client usage fields |
| Per-run wall-clock | 30 min | runner watchdog → DNF `timeout` |
| Iterations | 5 pytest executions | counting wrapper in every workdir |
| Spend gating | explicit user go | `costed` pytest marker + ask-first steps (Tasks 15, S3/S4) |
| Price drift | — | prices live in `matrix.yaml` per-arm config; Task 15 re-verifies Vertex parity + HF provider rate before first spend |

## 6. Bottom line

Expected out-of-pocket for the full plan: **≈ $4–5, conservatively ≤ $10, hard-capped at $25.** The DeepSeek escalation tier is nearly free at 2026 V4 pricing (≈ $0.5 for three runs). The material budget items are subscription quota (9–12 Opus runs) and 10–16 engineer-hours; both are managed by the session structure rather than by dollar caps.
