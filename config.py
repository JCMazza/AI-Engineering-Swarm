"""
Central configuration for ai-swarm.

Precedence (lowest → highest):
  1. Built-in defaults (DEFAULTS below)
  2. config.yaml at the repo root (or the path in AI_SWARM_CONFIG)
  3. Environment variables (VERTEX_*, GITHUB_*, AI_SWARM_*, MAX_COST_PER_RUN)

Everything that used to be a hardcoded constant lives here. Callers use
get_settings() which returns a cached, immutable-by-convention Settings view;
tests call reload_settings() after monkeypatching env/config.
"""
import copy
import os
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

ARCHITECT_AGENTS = ("spec_writer", "spec_auditor")
ENGINEERING_AGENTS = ("qa_engineer", "coder", "code_auditor")
SPECIALIST_AGENTS = ("security_agent", "devops_agent", "docs_agent")

DEFAULTS: dict[str, Any] = {
    "providers": {
        "vertex": {
            "project":  "prj-d-meta-playground-a917",
            "location": "global",
            "opus_model":   "claude-opus-4-8",
            "sonnet_model": "claude-sonnet-4-6",
            "haiku_model":  "claude-haiku-4-5",
        },
        "ollama":   {"base_url": "http://localhost:11434"},
        "openai":   {"api_key_env": "OPENAI_API_KEY"},
        "groq":     {"api_key_env": "GROQ_API_KEY"},
        "together": {"api_key_env": "TOGETHER_API_KEY"},
        "anthropic": {"api_key_env": "ANTHROPIC_API_KEY"},
    },
    # Per-agent model assignment. None → derived from provider defaults
    # (architects → vertex opus, engineers/devops → vertex sonnet, docs → haiku).
    "agents": {
        "spec_writer":    None,
        "spec_auditor":   None,
        "qa_engineer":    None,
        "coder":          None,
        "code_auditor":   None,
        "devops_agent":   None,
        "docs_agent":     None,
    },
    # RFC-001 OPT-4 — per-agent output caps.
    "max_tokens": {
        "spec_writer":  3000,
        "spec_auditor": 1500,
        "qa_engineer":  4000,
        "coder":        4000,
        "code_auditor": 1000,
        "devops_agent": 3000,
        "docs_agent":   2500,
    },
    "pipeline": {
        "max_iterations":   5,
        "test_timeout_s":   120,
        # Specialist agents appended after code_auditor approval, in order.
        "specialists":      ["security_agent", "devops_agent", "docs_agent"],
    },
    "retry": {
        "attempts":     4,
        "base_delay_s": 1.0,
        "multiplier":   2.0,
        "max_delay_s":  30.0,
    },
    "cost": {
        # USD per 1M tokens (input, output). Keys match by substring against
        # the model name, longest match wins.
        "prices": {
            "claude-opus-4-8":   [5.0, 25.0],
            "claude-sonnet-4-6": [3.0, 15.0],
            "claude-haiku-4-5":  [1.0,  5.0],
        },
        "cache_read_multiplier": 0.1,   # cached input tokens billed at 10%
        "prompt_caching": True,          # RFC-001 OPT-1 (best effort)
        "max_cost_per_run": None,        # USD; warn event when exceeded
    },
    "spec_cache": {                      # RFC-001 OPT-5
        "enabled": True,
        "dir": ".spec_cache",
    },
    "security": {
        # bandit severities that block PR publishing.
        "block_on_severities": ["HIGH"],
        "scan_timeout_s": 120,
    },
    "rag": {                             # Phase 7
        "enabled": True,                 # used only when deps + embeddings available
        "persist_dir": ".chroma",
        "embedding": "ollama/nomic-embed-text",
        "chunk": {"code_size": 1000, "code_overlap": 100,
                  "prose_size": 1600, "prose_overlap": 200},
        # Per-agent retrieval budgets (number of chunks) — RFC-001 OPT-8.
        "budgets": {
            "spec_writer":  {"global": 5, "past_projects": 3},
            "spec_auditor": {"past_projects": 3},
            "qa_engineer":  {"global": 4, "past_projects": 2},
            "coder":        {"global": 6, "past_projects": 4},
            "code_auditor": {"global": 2},
        },
    },
    "server": {
        "db_path": "jobs.db",
        "max_concurrent_jobs": 2,
        "api_key": None,                 # set via AI_SWARM_API_KEY
        "poll_interval_s": 0.5,          # SSE change-detection interval
    },
    "github": {
        "base_branch": "main",
    },
    "ui": {
        # Suggestions shown in the web UI per-agent model dropdowns.
        "model_suggestions": [
            "vertex/claude-opus-4-8",
            "vertex/claude-sonnet-4-6",
            "vertex/claude-haiku-4-5",
            "ollama/codestral",
            "ollama/qwen2.5-coder:7b",
            "groq/llama-3.3-70b-versatile",
            "openai/gpt-4o",
            "openai/gpt-4o-mini",
        ],
    },
}

_ENV_PATHS: list[tuple[str, tuple[str, ...], Optional[type]]] = [
    ("VERTEX_PROJECT",           ("providers", "vertex", "project"),        None),
    ("VERTEX_LOCATION",          ("providers", "vertex", "location"),       None),
    ("VERTEX_OPUS_MODEL",        ("providers", "vertex", "opus_model"),     None),
    ("VERTEX_SONNET_MODEL",      ("providers", "vertex", "sonnet_model"),   None),
    ("VERTEX_HAIKU_MODEL",       ("providers", "vertex", "haiku_model"),    None),
    ("OLLAMA_BASE_URL",          ("providers", "ollama", "base_url"),       None),
    ("GITHUB_BASE_BRANCH",       ("github", "base_branch"),                 None),
    ("MAX_COST_PER_RUN",         ("cost", "max_cost_per_run"),              float),
    ("AI_SWARM_API_KEY",         ("server", "api_key"),                     None),
    ("AI_SWARM_MAX_CONCURRENCY", ("server", "max_concurrent_jobs"),         int),
    ("AI_SWARM_DB_PATH",         ("server", "db_path"),                     None),
    ("AI_SWARM_SPEC_CACHE",      ("spec_cache", "enabled"),                 bool),
    ("AI_SWARM_RAG",             ("rag", "enabled"),                        bool),
]

_TRUTHY = {"1", "true", "yes", "on"}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge *override* into a copy of *base* (override wins)."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _set_path(data: dict, path: tuple[str, ...], value: Any) -> None:
    node = data
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def _coerce(raw: str, kind: Optional[type]) -> Any:
    if kind is bool:
        return raw.strip().lower() in _TRUTHY
    if kind is not None:
        return kind(raw)
    return raw


def _load_yaml_file(path: Path) -> dict:
    try:
        import yaml
    except ImportError:
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


# ---------------------------------------------------------------------------
# Settings view
# ---------------------------------------------------------------------------

class Settings:
    """Typed accessor over the merged configuration dict."""

    def __init__(self, data: dict):
        self._data = data

    # -- generic access ----------------------------------------------------
    def get(self, *path: str, default: Any = None) -> Any:
        node: Any = self._data
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def raw(self) -> dict:
        return copy.deepcopy(self._data)

    # -- providers ---------------------------------------------------------
    @property
    def vertex_project(self) -> str:
        return self.get("providers", "vertex", "project")

    @property
    def vertex_location(self) -> str:
        return self.get("providers", "vertex", "location")

    @property
    def opus_model(self) -> str:
        return self.get("providers", "vertex", "opus_model")

    @property
    def sonnet_model(self) -> str:
        return self.get("providers", "vertex", "sonnet_model")

    @property
    def haiku_model(self) -> str:
        return self.get("providers", "vertex", "haiku_model")

    @property
    def opus_spec(self) -> str:
        return f"vertex/{self.opus_model}"

    @property
    def sonnet_spec(self) -> str:
        return f"vertex/{self.sonnet_model}"

    # -- agents ------------------------------------------------------------
    def agent_model(self, agent: str) -> str:
        """Model spec ('provider/name') for *agent*, honouring config.yaml."""
        configured = self.get("agents", agent)
        if configured:
            return configured
        if agent in ARCHITECT_AGENTS:
            return self.opus_spec
        if agent == "docs_agent":
            return f"vertex/{self.haiku_model}"
        return self.sonnet_spec

    def agent_models(self) -> dict[str, str]:
        agents = list(ARCHITECT_AGENTS) + list(ENGINEERING_AGENTS) + \
                 ["devops_agent", "docs_agent"]
        return {a: self.agent_model(a) for a in agents}

    def max_tokens_for(self, agent: str) -> Optional[int]:
        return self.get("max_tokens", agent)

    # -- cost ---------------------------------------------------------------
    def price_for(self, model_name: str) -> Optional[tuple[float, float]]:
        """(input, output) USD per 1M tokens. Longest substring match wins."""
        prices: dict = self.get("cost", "prices", default={}) or {}
        best_key = ""
        for key in prices:
            if key in model_name and len(key) > len(best_key):
                best_key = key
        if not best_key:
            return None
        pair = prices[best_key]
        return float(pair[0]), float(pair[1])


_CACHED: Optional[Settings] = None


def load_settings() -> Settings:
    """Build a Settings object from defaults + config.yaml + env vars."""
    data = copy.deepcopy(DEFAULTS)

    config_path = Path(os.getenv("AI_SWARM_CONFIG", "config.yaml"))
    if config_path.exists():
        data = _deep_merge(data, _load_yaml_file(config_path))

    for env_name, path, kind in _ENV_PATHS:
        raw = os.getenv(env_name)
        if raw is not None and raw != "":
            try:
                value = _coerce(raw, kind)
            except (TypeError, ValueError):
                raise ValueError(
                    f"Invalid value for environment variable {env_name}: {raw!r} "
                    f"(expected {kind.__name__ if kind else 'string'})"
                ) from None
            _set_path(data, path, value)

    return Settings(data)


def get_settings() -> Settings:
    global _CACHED
    if _CACHED is None:
        _CACHED = load_settings()
    return _CACHED


def reload_settings() -> Settings:
    """Force re-read (tests use this after monkeypatching env)."""
    global _CACHED
    _CACHED = None
    return get_settings()
