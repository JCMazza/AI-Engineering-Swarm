"""Unit tests for cost_tracker.py — usage extraction, pricing, persistence."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

import config
from cost_tracker import CostTracker, Usage, extract_usage, load_costs

from tests.conftest import settings_with


class TestExtractUsage:
    def test_from_usage_metadata(self):
        msg = AIMessage(
            content="x",
            usage_metadata={
                "input_tokens": 1200,
                "output_tokens": 300,
                "total_tokens": 1500,
                "input_token_details": {"cache_read": 400},
            },
        )
        usage = extract_usage(msg)
        assert usage == Usage(input_tokens=1200, output_tokens=300,
                              cache_read_tokens=400)

    def test_from_response_metadata_anthropic_shape(self):
        # Anthropic's raw shape reports cache reads SEPARATELY from
        # input_tokens; extract_usage normalises to the cache-inclusive total.
        msg = AIMessage(
            content="x",
            response_metadata={"usage": {
                "input_tokens": 100, "output_tokens": 50,
                "cache_read_input_tokens": 20,
            }},
        )
        usage = extract_usage(msg)
        assert usage == Usage(120, 50, 20)

    def test_raw_shape_cache_heavy_call_bills_fresh_tokens_fully(self):
        # Regression: cache_read > input must not zero out fresh-input billing.
        import config
        msg = AIMessage(
            content="x",
            response_metadata={"usage": {
                "input_tokens": 100, "output_tokens": 0,
                "cache_read_input_tokens": 3000,
            }},
        )
        tracker = CostTracker(settings=config.reload_settings())
        entry = tracker.record("coder", "vertex/claude-sonnet-4-6",
                               extract_usage(msg))
        # 100 fresh at $3/M + 3000 cached at 10%.
        assert entry.cost_usd == pytest.approx((100 * 3 + 3000 * 3 * 0.1) / 1e6)

    def test_plain_message_yields_zero(self):
        assert extract_usage(AIMessage(content="mock")).empty is True

    def test_object_without_metadata_attributes(self):
        assert extract_usage(SimpleNamespace()).empty is True

    def test_garbage_values_coerced_to_zero(self):
        msg = AIMessage(
            content="x",
            response_metadata={"usage": {"input_tokens": "NaNsense",
                                         "output_tokens": None}},
        )
        assert extract_usage(msg).empty is True


class TestPricing:
    def test_prices_known_model(self):
        tracker = CostTracker(settings=config.reload_settings())
        entry = tracker.record("coder", "vertex/claude-sonnet-4-6",
                               Usage(input_tokens=1000, output_tokens=100))
        # 1000 * $3/M + 100 * $15/M
        assert entry.cost_usd == pytest.approx(0.0045)

    def test_cache_read_discount(self):
        tracker = CostTracker(settings=config.reload_settings())
        entry = tracker.record(
            "coder", "vertex/claude-sonnet-4-6",
            Usage(input_tokens=1000, output_tokens=0, cache_read_tokens=500),
        )
        # 500 full-price + 500 at 10%
        assert entry.cost_usd == pytest.approx((500 * 3 + 500 * 3 * 0.1) / 1e6)

    def test_unknown_model_costs_none_but_tokens_counted(self):
        tracker = CostTracker(settings=config.reload_settings())
        entry = tracker.record("coder", "ollama/codestral",
                               Usage(input_tokens=10, output_tokens=5))
        assert entry.cost_usd is None
        assert tracker.total_usd == 0
        assert tracker.total_tokens == (10, 5)

    def test_empty_usage_is_a_noop(self):
        tracker = CostTracker()
        assert tracker.record("coder", "vertex/x", Usage()) is None
        assert tracker.entries == []

    def test_total_accumulates(self):
        tracker = CostTracker(settings=config.reload_settings())
        tracker.record("spec_writer", "vertex/claude-opus-4-8",
                       Usage(input_tokens=1000, output_tokens=100))
        tracker.record("coder", "vertex/claude-sonnet-4-6",
                       Usage(input_tokens=1000, output_tokens=100))
        # opus: 5+25*0.1=0.0075 ; sonnet: 0.0045
        assert tracker.total_usd == pytest.approx(0.0075 + 0.0045)


class TestBudget:
    def test_over_budget(self):
        settings = settings_with(cost={"max_cost_per_run": 0.001})
        tracker = CostTracker(settings=settings)
        tracker.record("coder", "vertex/claude-sonnet-4-6",
                       Usage(input_tokens=1_000_000, output_tokens=0))
        assert tracker.over_budget() is True

    def test_no_cap_means_never_over(self):
        tracker = CostTracker(settings=config.reload_settings())
        tracker.record("coder", "vertex/claude-sonnet-4-6",
                       Usage(input_tokens=1_000_000, output_tokens=0))
        assert tracker.over_budget() is False


class TestPersistence:
    def test_persists_and_reloads(self, tmp_path):
        tracker = CostTracker(project_dir=str(tmp_path),
                              settings=config.reload_settings())
        tracker.record("coder", "vertex/claude-sonnet-4-6",
                       Usage(input_tokens=1000, output_tokens=100))

        loaded = load_costs(tmp_path)
        assert loaded is not None
        assert loaded["total_usd"] == tracker.total_usd
        assert loaded["entries"][0]["agent"] == "coder"

    def test_load_costs_missing_returns_none(self, tmp_path):
        assert load_costs(tmp_path) is None

    def test_load_costs_corrupt_returns_none(self, tmp_path):
        costs = tmp_path / "audit" / "costs.json"
        costs.parent.mkdir(parents=True)
        costs.write_text("{not json", encoding="utf-8")
        assert load_costs(tmp_path) is None

    def test_persist_failure_never_kills_the_run(self, tmp_path, monkeypatch):
        # A locked costs.json (AV/OneDrive/concurrent reader on Windows) must
        # not abort the pipeline; the entry is still recorded in memory.
        tracker = CostTracker(project_dir=str(tmp_path),
                              settings=config.reload_settings())
        monkeypatch.setattr(
            CostTracker, "_persist",
            lambda self: (_ for _ in ()).throw(PermissionError("file locked")),
        )
        entry = tracker.record("coder", "vertex/claude-sonnet-4-6",
                               Usage(input_tokens=10, output_tokens=5))
        assert entry is not None
        assert len(tracker.entries) == 1
