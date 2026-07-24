# RFC-001: Cost Optimisation for the AI Software Factory

**Status:** Draft  
**Author:** AI Software Factory Team  
**Created:** 2026-06-15  
**Relates to:** ROADMAP Phase 5

---

## Summary

A single pipeline run currently costs approximately **$0.25–$0.60** depending on how many feedback loops fire. This RFC identifies six concrete optimisations that, applied together, are estimated to cut average cost to **$0.08–$0.15** per run — a ~60% reduction — with no loss of output quality.

---

## 1. Problem Statement

### Current token flow

| Agent | Model | Approx Input Tokens | Approx Output Tokens | Cost (input) | Cost (output) | Subtotal |
|---|---|---|---|---|---|---|
| spec_writer | Opus 4.8 | 1,500 | 2,000 | $0.008 | $0.050 | **$0.058** |
| spec_auditor | Opus 4.8 | 3,800 | 800 | $0.019 | $0.020 | **$0.039** |
| qa_engineer | Sonnet 4.6 | 3,000 | 2,500 | $0.009 | $0.038 | **$0.047** |
| coder | Sonnet 4.6 | 6,000 | 3,000 | $0.018 | $0.045 | **$0.063** |
| code_auditor | Sonnet 4.6 | 9,500 | 600 | $0.029 | $0.009 | **$0.038** |
| **Total (clean run)** | | | | | | **~$0.25** |

_Pricing: Opus 4.8 $5/$25 per 1M tokens · Sonnet 4.6 $3/$15 per 1M tokens (Vertex AI MaaS rates)_

When the spec loop fires once and the code loop fires once (realistic for complex requirements), cost roughly doubles to **~$0.45–$0.60**.

### Root causes of waste

1. **System prompts re-sent on every call** — identical system prompt bytes are billed at full rate every invocation.
2. **Full message history passed to late-stage agents** — `coder` receives the entire message chain including the spec, spec audit, and tests. Most of it is noise for its task.
3. **Opus used for routing decisions** — `spec_auditor` and `code_auditor` spend expensive Opus tokens on a binary APPROVED/REJECTED decision. The reasoning is useful, but the routing itself doesn't need the most capable model.
4. **No output length constraints** — agents can and do produce very long outputs. `qa_engineer` often generates exhaustive tests when a targeted subset would suffice.
5. **Repeated context for looping agents** — when `coder` loops, it re-reads the full spec and full test suite even though nothing changed. Only the audit feedback is new.

---

## 2. Proposed Optimisations

### OPT-1 — Prompt Caching on System Prompts

**Mechanism:** Vertex AI / Anthropic API supports `cache_control: {type: "ephemeral"}` on content blocks. Cached prefixes are served at ~10% of normal input cost with a 5-minute TTL (or 1-hour with explicit TTL).

**What to cache:** All five agent system prompts are static across every run. Mark them with `cache_control`.

**Implementation:**
```python
# In each agent, replace:
SystemMessage(content="You are a senior software architect...")

# With (using raw Anthropic SDK alongside LangChain, or via extra_body):
SystemMessage(content="You are a senior software architect...",
              additional_kwargs={"cache_control": {"type": "ephemeral"}})
```

Alternatively, bypass `ChatAnthropicVertex` for the system prompt and construct the `messages.create()` call directly using the `anthropic` SDK with `AnthropicVertex`, which gives full control over cache headers.

**Estimated saving:** System prompts average ~400 tokens each. Across 5 agents × repeated runs:
- First call: full price (cache write, 1.25× cost)
- Subsequent calls within 5 min: 10% of input cost
- For a dev workflow with 5+ runs/hour: **~35% reduction in input token cost**

**Effort:** Medium. Requires switching agents to use `AnthropicVertex` directly rather than through LangChain wrapper, or patching `extra_body`.

---

### OPT-2 — Context Pruning (Pass Only What Each Agent Needs)

**Mechanism:** Instead of passing the full `messages` list to every agent, extract only the relevant content for each agent's task.

**Current behaviour:** `coder` receives `[HumanMessage(requirement), AIMessage(spec), AIMessage(spec_audit), AIMessage(tests)]` — roughly 6,000 tokens.

**Optimised behaviour:**

| Agent | Current input | Optimised input | Token saving |
|---|---|---|---|
| spec_auditor | spec (2K) + history | spec only (2K) | 0 (already lean) |
| qa_engineer | spec + audit (4K) | spec only (2K) | **~50%** |
| coder (first run) | spec + audit + tests (6K) | spec + tests (5K) | **~15%** |
| coder (loop) | everything (8K) | tests + audit delta (3K) | **~60%** |
| code_auditor | everything (9.5K) | tests + code (7K) | **~25%** |

**Implementation:** `_last_tagged()` already does this for content retrieval. The optimisation is to **not** pass `state["messages"]` to the LLM — only pass the specifically extracted strings.

```python
# Already done in agents — just ensure the LLM call only receives:
[SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=extracted_content)]
# NOT the full messages list
```

This is mostly already implemented but `coder` currently includes prior audit even on first run (empty string check needed).

**Estimated saving:** ~25–40% reduction in input tokens for `coder` and `code_auditor`. **$0.02–0.04 per run.**

**Effort:** Low. Mostly already done; needs audit for any stray history passing.

---

### OPT-3 — Model Routing: Haiku for Routing Decisions

**Mechanism:** The binary APPROVED/REJECTED verdict does not require Opus 4.8. Separate the *reasoning* (Opus) from the *routing* (Haiku).

**Proposed pattern:**
```
spec_auditor (Opus 4.8) → full reasoning, written to audit/spec_review.md
                        ↓
verdict_router (Haiku 4.5) → reads only the last line of the audit,
                              returns "approve" or "reject"
                            ↓
                    route to qa_engineer or spec_writer
```

Or simpler: have Opus output a structured verdict at the end:
```
...reasoning...

VERDICT: APPROVED
```
Then parse the last line without a second LLM call — free routing.

**Implementation (zero cost option):**
```python
# Parse verdict from last line instead of first word
lines = [l.strip() for l in response.content.strip().splitlines() if l.strip()]
last_line = lines[-1].upper()
verdict = "qa_engineer" if "APPROVED" in last_line else "spec_writer"
```

This avoids ambiguity where Opus begins with "APPROVED with caveats..." which could be misread as approved when it means conditional.

**Estimated saving:** No extra LLM call means no extra cost. More reliable routing as a side effect.

**Effort:** Very low. Two-line change per auditor.

---

### OPT-4 — Output Length Control via `max_tokens`

**Mechanism:** Each agent currently runs without an explicit output cap. Set `max_tokens` per agent appropriate to its expected output, preventing runaway verbose responses.

**Recommended limits:**

| Agent | Recommended `max_tokens` | Rationale |
|---|---|---|
| spec_writer | 3,000 | Spec should be concise; 3K is ~2,500 words |
| spec_auditor | 1,500 | Review + verdict; doesn't need to be exhaustive |
| qa_engineer | 4,000 | Tests can be long; cap prevents over-generation |
| coder | 4,000 | Implementation; most modules fit in 3K tokens |
| code_auditor | 1,000 | Short, actionable feedback is better anyway |

**Implementation:**
```python
opus = ChatAnthropicVertex(
    model_name=OPUS_ID, project=PROJECT, location=LOCATION,
    max_tokens=3000,  # override per-agent at invoke time
)

# Or per-call:
response = opus.invoke([...], config={"max_tokens": 1500})
```

**Estimated saving:** Output tokens are 5× the cost of input on Opus. Reducing average output from 2,000 to 1,500 tokens on spec-related agents saves ~$0.01 per run, but the real saving is preventing edge-case bloat (8K+ outputs on complex specs).

**Effort:** Very low. Config change per agent.

---

### OPT-5 — Spec Caching Across Runs (Same Requirement)

**Mechanism:** If the same requirement (or a hash-equivalent) has been run before and produced an approved spec, skip the spec loop entirely and reuse the cached spec.

**When this matters:** Development iteration — running the pipeline multiple times on the same requirement while tweaking coder/auditor prompts. Currently pays full Opus spec cost every time.

**Implementation:**
```python
import hashlib, json
from pathlib import Path

def _spec_cache_key(requirement: str) -> str:
    return hashlib.sha256(requirement.encode()).hexdigest()[:16]

def _load_cached_spec(requirement: str) -> str | None:
    cache_file = Path(".spec_cache") / f"{_spec_cache_key(requirement)}.json"
    if cache_file.exists():
        data = json.loads(cache_file.read_text())
        return data.get("spec")
    return None

def _save_spec_cache(requirement: str, spec: str) -> None:
    cache_dir = Path(".spec_cache")
    cache_dir.mkdir(exist_ok=True)
    cache_file = cache_dir / f"{_spec_cache_key(requirement)}.json"
    cache_file.write_text(json.dumps({"spec": spec}))
```

Add `--no-cache` CLI flag to bypass when intentionally re-speccing.

**Estimated saving:** Skips two Opus 4.8 calls (~$0.10) on re-runs of the same requirement.

**Effort:** Low. ~30 lines of code.

---

### OPT-6 — Batches API for Non-Interactive Runs

**Mechanism:** The Anthropic Batches API processes requests at **50% of standard price** with up to 24-hour processing time. For CI/batch scenarios where latency doesn't matter, this halves model costs.

**When to use:**
- Nightly batch processing of a backlog of requirements
- Running the pipeline on 10+ requirements in sequence
- Generating docs/tests for an existing codebase offline

**When NOT to use:**
- Interactive web UI submissions where the user is waiting

**Implementation sketch:**
```python
# pipeline_batch.py
from anthropic import AnthropicVertex
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request

def submit_batch(requirements: list[str]) -> str:
    client = AnthropicVertex(project=PROJECT, region=LOCATION)
    requests = [
        Request(
            custom_id=f"spec-{i}",
            params=MessageCreateParamsNonStreaming(
                model=OPUS_ID,
                max_tokens=3000,
                messages=[{"role": "user", "content": req}],
            )
        )
        for i, req in enumerate(requirements)
    ]
    batch = client.messages.batches.create(requests=requests)
    return batch.id  # poll later
```

**Estimated saving:** 50% on all model costs for batched runs.

**Effort:** Medium. Requires restructuring the pipeline into discrete batch-submittable steps.

---

### OPT-7 — Multi-LLM Routing: Use Cheap/Local Models for Engineering Agents

**Mechanism:** The five agents have very different intelligence requirements. `spec_writer` and `spec_auditor` need deep architectural reasoning — Opus 4.8 earns its price there. The engineering agents (`qa_engineer`, `coder`, `code_auditor`) are doing code generation and structured output, which smaller, cheaper, or local models handle well.

**Proposed routing:**

| Agent | Current | Optimised | Per-call saving |
|---|---|---|---|
| spec_writer | Opus 4.8 ($0.058) | **Keep Opus** | — |
| spec_auditor | Opus 4.8 ($0.039) | **Keep Opus** | — |
| qa_engineer | Sonnet 4.6 ($0.047) | Groq Llama 3.3 70B (~$0.003) | **$0.044** |
| coder | Sonnet 4.6 ($0.063) | Ollama Codestral (free) or Groq (~$0.004) | **$0.059** |
| code_auditor | Sonnet 4.6 ($0.038) | Groq Llama 3.3 70B (~$0.002) | **$0.036** |

**Why Groq / Ollama for engineering agents?**
- Groq runs Llama 3.3 70B at ~500 tokens/sec — faster than Sonnet 4.6 on Vertex
- Groq pricing: $0.59/$0.79 per 1M tokens (vs Sonnet $3/$15) — ~10× cheaper
- Ollama (local): zero marginal cost after hardware. `codestral` and `deepseek-coder` are strong at code generation
- Code generation is well-studied — open-weight models at 70B+ are competitive with Sonnet 4.6 on coding benchmarks

**Quality risk:** Engineering agents (especially `coder`) occasionally produce subtler bugs on smaller models. Mitigated by keeping real pytest execution (Phase 1 roadmap) — actual test failures catch issues regardless of model.

**Implementation:**
```python
# config.yaml
agents:
  spec_writer:   vertex/claude-opus-4-8
  spec_auditor:  vertex/claude-opus-4-8
  qa_engineer:   groq/llama-3.3-70b-versatile
  coder:         ollama/codestral          # or groq if no local GPU
  code_auditor:  groq/llama-3.3-70b-versatile
```

**Estimated saving:** ~$0.14/run on engineering agents alone. Combined with OPT 1–4, brings clean run cost to ~$0.08.

**Effort:** Medium. Requires Phase 6 multi-LLM abstraction layer first.

---

### OPT-8 — RAG: Replace Full-Document Injection With Retrieval

**Mechanism:** Currently `coder` receives the full spec (~2K tokens) + full test suite (~2K tokens) on every call. With a vector store, agents retrieve only the chunks relevant to their immediate task — typically 3–6 chunks (~600–1,200 tokens) instead of the full document.

**Token reduction example — `coder` on a 3,000-token spec:**

| | Current | With RAG |
|---|---|---|
| Input to `coder` | 6,000 tokens (spec + tests + history) | ~2,000 tokens (retrieved chunks + task) |
| Cost (Sonnet 4.6) | $0.018 | $0.006 |
| Saving | — | **67% input reduction** |

**Beyond cost — RAG enables things that full injection can't:**

1. **Large codebase input**: A 50K-token codebase can't fit in a prompt. RAG indexes the whole thing; agents retrieve the relevant 2K tokens.
2. **External documentation**: Feed `https://stripe.com/docs/api` once; every future payment-related run retrieves the real API surface. No more hallucinated method names.
3. **Past project memory**: Index every completed project. `spec_writer` on "Build payment service" automatically retrieves the approved spec from the previous auth service run and uses it as a structural reference.
4. **URL + PDF knowledge**: A single `python ingest.py --pdf ./our-api-design-guide.pdf` means all future specs follow your actual design standards.

**Retrieval budget per agent (controls cost + quality):**

```python
RETRIEVAL_BUDGET = {
    "spec_writer":  {"docs": 5, "past_specs": 3},    # ~1,600 tokens
    "spec_auditor": {"past_specs": 3},                # ~600 tokens
    "qa_engineer":  {"api_docs": 4, "past_tests": 2}, # ~1,200 tokens
    "coder":        {"spec_chunks": 6, "past_code": 4, "api_docs": 3}, # ~2,600 tokens
    "code_auditor": {"style_guides": 2},              # ~400 tokens
}
```

**Embedding cost:**
- Local (Ollama `nomic-embed-text`): free
- Cloud (OpenAI `text-embedding-3-small`): $0.02/1M tokens — negligible
- ChromaDB: local, no infrastructure needed

**Estimated saving:** 40–60% input token reduction on `coder` and `code_auditor`. Larger projects save more. On a 10K-token codebase input: saves ~$0.04/run just on coder input tokens.

**Effort:** High (Phase 7). Requires ChromaDB setup, chunking strategy, and per-agent retrieval integration.

---

## 3. Combined Impact Estimate

| Optimisation | Estimated Saving | Effort |
|---|---|---|
| OPT-1: Prompt caching | 30–35% of input cost | Medium |
| OPT-2: Context pruning | 25–40% of input cost | Low |
| OPT-3: Routing fix | 0 cost, better reliability | Very low |
| OPT-4: Output length caps | 10–20% of output cost | Very low |
| OPT-5: Spec caching | ~$0.10 saved on re-runs | Low |
| OPT-6: Batches API | 50% on batch workloads | Medium |
| OPT-7: Multi-LLM routing | ~$0.14/run on eng agents | Medium (needs Phase 6) |
| OPT-8: RAG context retrieval | 40–60% input on large inputs | High (needs Phase 7) |

**Applied together:**

| Scenario | Before | After OPT 1–5 | After OPT 1–8 |
|---|---|---|---|
| Clean run | ~$0.25 | ~$0.10 | **~$0.04** |
| With feedback loops | ~$0.50 | ~$0.18 | **~$0.07** |
| 10 re-runs same requirement | ~$2.50 | ~$0.50 | **~$0.15** |
| Large codebase (50K tokens) | would fail (context limit) | would fail | **~$0.06** (RAG) |
| Full Ollama local (no cloud for eng) | ~$0.25 | ~$0.10 | **~$0.02** (just Opus calls) |

---

## 4. Implementation Order

**Quick wins — do now (no new dependencies):**
1. **OPT-3** (routing fix) — 30 min, zero risk, immediate reliability improvement
2. **OPT-4** (output caps) — 1 hour, straightforward config
3. **OPT-2** (context pruning audit) — 2 hours, review all agent calls
4. **OPT-5** (spec caching) — 2 hours, useful immediately for dev iteration

**Requires SDK change:**
5. **OPT-1** (prompt caching) — 1 day, switch to direct `AnthropicVertex` SDK calls

**Requires new infrastructure:**
6. **OPT-7** (multi-LLM routing) — 2–3 days, after ROADMAP Phase 6 `model_registry.py`
7. **OPT-8** (RAG) — 1 week, after ROADMAP Phase 7 ChromaDB + ingestion pipeline

**For batch workloads only:**
8. **OPT-6** (Batches API) — 2 days, separate `pipeline_batch.py` variant

---

## 5. What NOT to Optimise

- **Don't downgrade spec agents to Sonnet.** The spec quality difference between Opus and Sonnet is significant for architecture tasks. The feedback loop savings (fewer rejections) offset the higher per-call cost.
- **Don't compress the spec before passing to coder.** Lossy summarisation causes the coder to miss acceptance criteria, which increases code loop iterations — more expensive than passing the full spec.
- **Don't cache model responses end-to-end.** Different requirements produce similar-looking responses that look cacheable but aren't — hallucination risk.

---

## 6. Measuring Success

Add a `cost_tracker.py` module that logs per-run token usage:

```python
# Attach to each agent response
usage = response.response_metadata.get("usage", {})
log_cost(
    run_id=project_dir.name,
    agent=agent_name,
    input_tokens=usage.get("input_tokens", 0),
    output_tokens=usage.get("output_tokens", 0),
    cached_tokens=usage.get("cache_read_input_tokens", 0),
)
```

Display cost per project in the web UI project list. Set a cost alert threshold via env var `MAX_COST_PER_RUN=0.50`.
