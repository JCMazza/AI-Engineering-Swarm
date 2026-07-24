"""
Per-run token/cost accounting (ROADMAP Phase 5, RFC-001 §6).

Each pipeline run owns one CostTracker. Agents record the usage attached to
every LLM response; the tracker prices it from the config table and persists
audit/costs.json incrementally so the web UI can show live and historical
cost per project without any network calls.
"""
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from config import Settings, get_settings

COSTS_FILE = "audit/costs.json"


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0

    @property
    def empty(self) -> bool:
        return not (self.input_tokens or self.output_tokens or self.cache_read_tokens)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def extract_usage(response: Any) -> Usage:
    """
    Pull token usage from a LangChain chat response, tolerating every shape:
    - response.usage_metadata (LangChain standard)
    - response.response_metadata["usage"] (Anthropic/Vertex raw)
    - mocks / plain AIMessages with neither → zero usage.
    """
    meta = getattr(response, "usage_metadata", None)
    if isinstance(meta, dict) and meta:
        details = meta.get("input_token_details") or {}
        return Usage(
            input_tokens=_as_int(meta.get("input_tokens")),
            output_tokens=_as_int(meta.get("output_tokens")),
            cache_read_tokens=_as_int(details.get("cache_read") if isinstance(details, dict) else 0),
        )

    raw = getattr(response, "response_metadata", None)
    if isinstance(raw, dict):
        usage = raw.get("usage")
        if isinstance(usage, dict) and usage:
            # Anthropic's raw shape reports cache reads SEPARATELY from
            # input_tokens; normalise to the usage_metadata invariant where
            # input_tokens is the cache-inclusive total (what _price assumes).
            cache_read = _as_int(usage.get("cache_read_input_tokens"))
            return Usage(
                input_tokens=_as_int(usage.get("input_tokens")) + cache_read,
                output_tokens=_as_int(usage.get("output_tokens")),
                cache_read_tokens=cache_read,
            )
    return Usage()


@dataclass
class CostEntry:
    agent: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cost_usd: Optional[float]

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cost_usd": self.cost_usd,
        }


@dataclass
class CostTracker:
    project_dir: Optional[str] = None
    settings: Settings = field(default_factory=get_settings)
    entries: list[CostEntry] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, agent: str, model_spec: str, usage: Usage) -> Optional[CostEntry]:
        """Price and store one LLM call's usage. No-op for empty usage."""
        if usage.empty:
            return None
        model_name = model_spec.split("/", 1)[-1]
        entry = CostEntry(
            agent=agent,
            model=model_spec,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cost_usd=self._price(model_name, usage),
        )
        with self._lock:
            self.entries.append(entry)
            if self.project_dir:
                try:
                    self._persist()
                except OSError:
                    # Never abort a run over the cost file: it is rewritten in
                    # full on every record(), so a missed write self-heals.
                    pass
        return entry

    def _price(self, model_name: str, usage: Usage) -> Optional[float]:
        pair = self.settings.price_for(model_name)
        if pair is None:
            return None
        price_in, price_out = pair
        cache_mult = self.settings.get("cost", "cache_read_multiplier", default=0.1)
        billable_in = usage.input_tokens - usage.cache_read_tokens
        if billable_in < 0:
            billable_in = 0
        cost = (
            billable_in * price_in
            + usage.cache_read_tokens * price_in * cache_mult
            + usage.output_tokens * price_out
        ) / 1_000_000
        return round(cost, 6)

    @property
    def total_usd(self) -> float:
        return round(sum(e.cost_usd for e in self.entries if e.cost_usd), 6)

    @property
    def total_tokens(self) -> tuple[int, int]:
        return (
            sum(e.input_tokens for e in self.entries),
            sum(e.output_tokens for e in self.entries),
        )

    def over_budget(self) -> bool:
        cap = self.settings.get("cost", "max_cost_per_run")
        return cap is not None and self.total_usd > float(cap)

    def summary(self) -> dict:
        tokens_in, tokens_out = self.total_tokens
        return {
            "total_usd": self.total_usd,
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "entries": [e.to_dict() for e in self.entries],
        }

    def _persist(self) -> None:
        path = Path(self.project_dir) / COSTS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        # Unique temp name per writer thread so two trackers pointed at the
        # same directory can never race on the rename source.
        tmp = path.with_name(f".costs-{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(self.summary(), indent=2), encoding="utf-8")
        try:
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise


def load_costs(project_dir: Path) -> Optional[dict]:
    """Read a persisted audit/costs.json; None when absent or unreadable."""
    path = Path(project_dir) / COSTS_FILE
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
