"""Unit tests for config.py — precedence, coercion, agent/model/price lookups."""
import textwrap

import pytest

import config
from config import Settings


class TestDefaults:
    def test_defaults_load_without_yaml_or_env(self):
        s = config.reload_settings()
        assert s.vertex_project == "prj-d-meta-playground-a917"
        assert s.opus_spec == f"vertex/{s.opus_model}"
        assert s.sonnet_spec == f"vertex/{s.sonnet_model}"

    def test_get_returns_default_for_missing_path(self):
        s = config.reload_settings()
        assert s.get("nope", "nothing", default="fallback") == "fallback"
        assert s.get("providers", "vertex", "nope") is None

    def test_raw_returns_deep_copy(self):
        s = config.reload_settings()
        raw = s.raw()
        raw["providers"]["vertex"]["project"] = "mutated"
        assert s.vertex_project != "mutated"


class TestYamlLayer:
    def test_yaml_overrides_defaults_and_preserves_siblings(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text(textwrap.dedent("""
            providers:
              vertex:
                project: yaml-project
            pipeline:
              max_iterations: 9
        """), encoding="utf-8")
        monkeypatch.setenv("AI_SWARM_CONFIG", str(cfg))
        s = config.reload_settings()
        assert s.vertex_project == "yaml-project"
        assert s.get("pipeline", "max_iterations") == 9
        # Deep merge: untouched sibling keys survive.
        assert s.get("providers", "vertex", "location") == "global"
        assert s.get("pipeline", "test_timeout_s") == 120

    def test_malformed_yaml_is_ignored(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text("providers: [unclosed", encoding="utf-8")
        monkeypatch.setenv("AI_SWARM_CONFIG", str(cfg))
        s = config.reload_settings()
        assert s.vertex_project == "prj-d-meta-playground-a917"

    def test_non_dict_yaml_is_ignored(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text("- just\n- a\n- list\n", encoding="utf-8")
        monkeypatch.setenv("AI_SWARM_CONFIG", str(cfg))
        s = config.reload_settings()
        assert s.vertex_project == "prj-d-meta-playground-a917"


class TestEnvLayer:
    def test_env_overrides_yaml(self, monkeypatch, tmp_path):
        cfg = tmp_path / "config.yaml"
        cfg.write_text("providers:\n  vertex:\n    project: yaml-project\n",
                       encoding="utf-8")
        monkeypatch.setenv("AI_SWARM_CONFIG", str(cfg))
        monkeypatch.setenv("VERTEX_PROJECT", "env-project")
        s = config.reload_settings()
        assert s.vertex_project == "env-project"

    def test_bool_coercion(self, monkeypatch):
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "true")
        assert config.reload_settings().get("spec_cache", "enabled") is True
        monkeypatch.setenv("AI_SWARM_SPEC_CACHE", "0")
        assert config.reload_settings().get("spec_cache", "enabled") is False

    def test_float_and_int_coercion(self, monkeypatch):
        monkeypatch.setenv("MAX_COST_PER_RUN", "2.5")
        monkeypatch.setenv("AI_SWARM_MAX_CONCURRENCY", "7")
        s = config.reload_settings()
        assert s.get("cost", "max_cost_per_run") == 2.5
        assert s.get("server", "max_concurrent_jobs") == 7

    def test_empty_env_var_is_ignored(self, monkeypatch):
        monkeypatch.setenv("VERTEX_PROJECT", "")
        s = config.reload_settings()
        assert s.vertex_project == "prj-d-meta-playground-a917"

    def test_malformed_numeric_env_names_the_variable(self, monkeypatch):
        monkeypatch.setenv("MAX_COST_PER_RUN", "$5")
        with pytest.raises(ValueError, match="MAX_COST_PER_RUN"):
            config.reload_settings()


class TestAgentModels:
    def test_role_defaults(self):
        s = config.reload_settings()
        assert s.agent_model("spec_writer") == s.opus_spec
        assert s.agent_model("spec_auditor") == s.opus_spec
        assert s.agent_model("coder") == s.sonnet_spec
        assert s.agent_model("qa_engineer") == s.sonnet_spec
        assert s.agent_model("code_auditor") == s.sonnet_spec
        assert s.agent_model("devops_agent") == s.sonnet_spec
        assert s.agent_model("docs_agent") == f"vertex/{s.haiku_model}"

    def test_configured_assignment_wins(self):
        s = Settings({"agents": {"coder": "ollama/codestral"},
                      "providers": config.DEFAULTS["providers"]})
        assert s.agent_model("coder") == "ollama/codestral"

    def test_agent_models_covers_all_llm_agents(self):
        models = config.reload_settings().agent_models()
        for agent in ("spec_writer", "spec_auditor", "qa_engineer", "coder",
                      "code_auditor", "devops_agent", "docs_agent"):
            assert agent in models
            assert "/" in models[agent]

    def test_max_tokens_for(self):
        s = config.reload_settings()
        assert s.max_tokens_for("coder") == 4000
        assert s.max_tokens_for("unknown_agent") is None


class TestPricing:
    def test_longest_substring_match_wins(self):
        s = Settings({"cost": {"prices": {
            "claude": [1.0, 2.0],
            "claude-sonnet-4-6": [3.0, 15.0],
        }}})
        assert s.price_for("claude-sonnet-4-6@001") == (3.0, 15.0)
        assert s.price_for("claude-mystery") == (1.0, 2.0)

    def test_unknown_model_returns_none(self):
        s = config.reload_settings()
        assert s.price_for("gpt-4o") is None


class TestCaching:
    def test_get_settings_is_cached(self):
        a = config.get_settings()
        assert config.get_settings() is a

    def test_reload_returns_fresh_instance(self):
        a = config.get_settings()
        b = config.reload_settings()
        assert b is not a
        assert config.get_settings() is b
