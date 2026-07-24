"""Unit tests for model_registry.py — spec parsing, caching, laziness, health."""
from unittest.mock import MagicMock

import pytest

import model_registry
from model_registry import (
    LazyChatModel,
    ModelRegistryError,
    ProviderNotInstalledError,
    UnknownProviderError,
    clear_cache,
    get_model,
    health_report,
    parse_spec,
    provider_health,
)


@pytest.fixture(autouse=True)
def _clean_model_cache():
    clear_cache()
    yield
    clear_cache()


class TestParseSpec:
    def test_valid_spec(self):
        assert parse_spec("vertex/claude-sonnet-4-6") == ("vertex", "claude-sonnet-4-6")

    def test_provider_lowercased_and_stripped(self):
        assert parse_spec(" Ollama /codestral") == ("ollama", "codestral")

    def test_model_name_may_contain_slashes(self):
        provider, name = parse_spec("together/meta-llama/Llama-3-70b")
        assert provider == "together"
        assert name == "meta-llama/Llama-3-70b"

    @pytest.mark.parametrize("bad", ["no-slash", "/model", "provider/", "/"])
    def test_malformed_specs_raise(self, bad):
        with pytest.raises(UnknownProviderError):
            parse_spec(bad)

    def test_error_is_a_model_registry_error(self):
        with pytest.raises(ModelRegistryError):
            parse_spec("nope")


class TestGetModel:
    def test_unknown_provider_raises_with_supported_list(self):
        with pytest.raises(UnknownProviderError) as exc:
            get_model("fakeprovider/some-model")
        assert "vertex" in str(exc.value)

    def test_builder_called_once_then_cached(self, monkeypatch):
        calls = []

        def fake_builder(name):
            calls.append(name)
            return MagicMock(name=f"model-{name}")

        monkeypatch.setitem(model_registry._BUILDERS, "fake", fake_builder)
        a = get_model("fake/model-x")
        b = get_model("fake/model-x")
        assert a is b
        assert calls == ["model-x"]

    def test_distinct_specs_get_distinct_instances(self, monkeypatch):
        monkeypatch.setitem(model_registry._BUILDERS, "fake",
                            lambda name: MagicMock())
        assert get_model("fake/a") is not get_model("fake/b")

    def test_missing_provider_package_raises_with_pip_hint(self):
        with pytest.raises(ProviderNotInstalledError) as exc:
            model_registry._import_or_raise(
                "definitely_not_a_module_xyz", "Thing", "pip-package-name"
            )
        assert "pip install pip-package-name" in str(exc.value)


class TestLazyChatModel:
    def test_factory_not_called_until_first_use(self):
        factory = MagicMock(return_value=MagicMock())
        lazy = LazyChatModel(factory, label="test")
        assert factory.call_count == 0
        lazy.invoke  # attribute access triggers resolution
        assert factory.call_count == 1

    def test_factory_called_exactly_once(self):
        target = MagicMock()
        factory = MagicMock(return_value=target)
        lazy = LazyChatModel(factory)
        lazy.invoke("x")
        lazy.bind(tools=[])
        assert factory.call_count == 1
        target.invoke.assert_called_once_with("x")

    def test_repr_shows_resolution_state(self):
        lazy = LazyChatModel(lambda: MagicMock(), label="opus")
        assert "unresolved" in repr(lazy)
        lazy._resolve()
        assert "resolved" in repr(lazy)


class TestProviderHealth:
    def test_ollama_reachable(self, monkeypatch):
        import requests
        resp = MagicMock(status_code=200)
        monkeypatch.setattr(requests, "get", MagicMock(return_value=resp))
        report = provider_health("ollama")
        assert report["ok"] is True
        assert "reachable" in report["detail"]

    def test_ollama_unreachable(self, monkeypatch):
        import requests
        monkeypatch.setattr(
            requests, "get", MagicMock(side_effect=ConnectionError("refused"))
        )
        report = provider_health("ollama")
        assert report["ok"] is False

    def test_api_key_provider_set_and_unset(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        assert provider_health("openai")["ok"] is True
        monkeypatch.delenv("OPENAI_API_KEY")
        assert provider_health("openai")["ok"] is False

    def test_vertex_with_explicit_credentials(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/creds.json")
        assert provider_health("vertex")["ok"] is True

    def test_unknown_provider_not_ok(self):
        report = provider_health("mystery")
        assert report["ok"] is False

    def test_never_raises(self, monkeypatch):
        import requests
        monkeypatch.setattr(
            requests, "get", MagicMock(side_effect=RuntimeError("boom"))
        )
        assert provider_health("ollama")["ok"] is False


class TestHealthReport:
    def test_dedupes_providers_and_skips_bad_specs(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        report = health_report([
            "openai/gpt-4o", "openai/gpt-4o-mini", "not-a-spec",
        ])
        assert [r["provider"] for r in report] == ["openai"]
        assert report[0]["ok"] is True
