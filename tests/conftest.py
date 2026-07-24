"""
Shared test isolation.

Every test gets:
- a per-test SQLite path (AI_SWARM_DB_PATH) so server tests never write jobs.db
  into the repo root
- the spec cache and RAG disabled so runs stay deterministic unless a test
  opts back in
- AI_SWARM_CONFIG pointed at a nonexistent file so a developer's local
  config.yaml can never influence results
- a fresh config.Settings cache before and after, so env monkeypatching in one
  test can never leak into another.
"""
import os
from pathlib import Path

# --- Collection-time isolation --------------------------------------------
# This must run BEFORE pytest imports any test module: collection-time
# `import server` / `from pipeline import ...` bake settings into module
# constants (MAX_ITERATIONS, the server semaphore size), so a developer's
# config.yaml or shell env would otherwise leak into the suite despite the
# per-test fixture below.
os.environ["AI_SWARM_CONFIG"] = str(
    Path(__file__).resolve().parent / "no-such-config.yaml"
)
for _var in ("AI_SWARM_MAX_CONCURRENCY", "AI_SWARM_API_KEY", "AI_SWARM_DB_PATH",
             "AI_SWARM_SPEC_CACHE", "AI_SWARM_RAG", "MAX_COST_PER_RUN",
             "VERTEX_PROJECT", "VERTEX_LOCATION", "VERTEX_OPUS_MODEL",
             "VERTEX_SONNET_MODEL", "VERTEX_HAIKU_MODEL", "OLLAMA_BASE_URL",
             "GITHUB_TOKEN", "GITHUB_REPO", "GITHUB_BASE_BRANCH"):
    os.environ.pop(_var, None)

import pytest

import config

config._CACHED = None


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_SWARM_DB_PATH", str(tmp_path / "jobs-test.db"))
    monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "0")
    monkeypatch.setenv("AI_SWARM_RAG", "0")   # no embedder probes; rag tests opt back in
    monkeypatch.setenv("AI_SWARM_CONFIG", str(tmp_path / "no-config.yaml"))
    monkeypatch.delenv("AI_SWARM_API_KEY", raising=False)
    monkeypatch.delenv("MAX_COST_PER_RUN", raising=False)
    config._CACHED = None
    yield
    config._CACHED = None


@pytest.fixture
def event_capture():
    """Capture agent_utils.emit() events for the duration of a test."""
    from agent_utils import EVENT_SINK
    events: list[dict] = []
    token = EVENT_SINK.set(events.append)
    yield events
    EVENT_SINK.reset(token)


def settings_with(**section_overrides):
    """Build a Settings from DEFAULTS with per-section dict overrides merged in."""
    import copy
    data = copy.deepcopy(config.DEFAULTS)
    for section, override in section_overrides.items():
        data[section] = config._deep_merge(data.get(section, {}), override)
    return config.Settings(data)
