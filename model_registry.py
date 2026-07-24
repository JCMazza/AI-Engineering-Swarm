"""
Multi-provider model registry (ROADMAP Phase 6).

get_model("provider/model-name") returns a LangChain-compatible chat model.
Provider SDKs are imported lazily so only the providers you actually use need
to be installed; a missing package raises ProviderNotInstalledError with the
pip hint. Instances are cached per spec so repeated lookups are free.

LazyChatModel defers construction until first use, which keeps module imports
(and therefore the test suite and server startup) credential-free.
"""
import os
import threading
from typing import Any, Callable, Optional

from config import get_settings


class ModelRegistryError(Exception):
    """Base class for registry failures."""


class UnknownProviderError(ModelRegistryError):
    pass


class ProviderNotInstalledError(ModelRegistryError):
    pass


def parse_spec(spec: str) -> tuple[str, str]:
    """Split 'provider/model-name' → (provider, model-name)."""
    if "/" not in spec:
        raise UnknownProviderError(
            f"Model spec {spec!r} must look like 'provider/model-name' "
            f"(e.g. 'vertex/claude-sonnet-4-6', 'ollama/codestral')"
        )
    provider, name = spec.split("/", 1)
    provider = provider.strip().lower()
    name = name.strip()
    if not provider or not name:
        raise UnknownProviderError(f"Malformed model spec: {spec!r}")
    return provider, name


def _import_or_raise(module: str, attr: str, pip_name: str):
    try:
        mod = __import__(module, fromlist=[attr])
        return getattr(mod, attr)
    except ImportError as exc:
        raise ProviderNotInstalledError(
            f"Provider package {module!r} is not installed. "
            f"Install it with: pip install {pip_name}"
        ) from exc


# ---------------------------------------------------------------------------
# Provider builders — each returns an instantiated chat model.
# ---------------------------------------------------------------------------

def _build_vertex(name: str) -> Any:
    cls = _import_or_raise(
        "langchain_google_vertexai.model_garden", "ChatAnthropicVertex",
        "langchain-google-vertexai",
    )
    s = get_settings()
    return cls(model_name=name, project=s.vertex_project, location=s.vertex_location)


def _build_gemini(name: str) -> Any:
    cls = _import_or_raise(
        "langchain_google_vertexai", "ChatVertexAI", "langchain-google-vertexai"
    )
    s = get_settings()
    return cls(model_name=name, project=s.vertex_project, location=s.vertex_location)


def _build_ollama(name: str) -> Any:
    cls = _import_or_raise("langchain_ollama", "ChatOllama", "langchain-ollama")
    base_url = get_settings().get("providers", "ollama", "base_url")
    return cls(model=name, base_url=base_url)


def _build_openai(name: str) -> Any:
    cls = _import_or_raise("langchain_openai", "ChatOpenAI", "langchain-openai")
    return cls(model=name)


def _build_groq(name: str) -> Any:
    cls = _import_or_raise("langchain_groq", "ChatGroq", "langchain-groq")
    return cls(model=name)


def _build_anthropic(name: str) -> Any:
    cls = _import_or_raise("langchain_anthropic", "ChatAnthropic", "langchain-anthropic")
    return cls(model=name)


def _build_bedrock(name: str) -> Any:
    cls = _import_or_raise("langchain_aws", "ChatBedrockConverse", "langchain-aws")
    return cls(model=name)


def _build_together(name: str) -> Any:
    cls = _import_or_raise("langchain_together", "ChatTogether", "langchain-together")
    return cls(model=name)


_BUILDERS: dict[str, Callable[[str], Any]] = {
    "vertex":    _build_vertex,
    "gemini":    _build_gemini,
    "ollama":    _build_ollama,
    "openai":    _build_openai,
    "groq":      _build_groq,
    "anthropic": _build_anthropic,
    "bedrock":   _build_bedrock,
    "together":  _build_together,
}

_cache: dict[str, Any] = {}
_cache_lock = threading.Lock()


def get_model(spec: str) -> Any:
    """Return (and cache) a chat model for 'provider/model-name'."""
    provider, name = parse_spec(spec)
    builder = _BUILDERS.get(provider)
    if builder is None:
        raise UnknownProviderError(
            f"Unknown provider {provider!r}. Supported: {', '.join(sorted(_BUILDERS))}"
        )
    key = f"{provider}/{name}"
    with _cache_lock:
        if key not in _cache:
            _cache[key] = builder(name)
        return _cache[key]


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Lazy proxy — construction deferred to first attribute access.
# ---------------------------------------------------------------------------

class LazyChatModel:
    """
    Wraps a factory; the real model is built on first use. Keeps module import
    free of credentials/network. Delegates every attribute (invoke, stream,
    bind, ...) to the resolved instance.
    """

    def __init__(self, factory: Callable[[], Any], label: str = "lazy-model"):
        self._factory = factory
        self._label = label
        self._target: Optional[Any] = None
        self._lock = threading.Lock()

    def _resolve(self) -> Any:
        if self._target is None:
            with self._lock:
                if self._target is None:
                    self._target = self._factory()
        return self._target

    def __getattr__(self, item: str) -> Any:
        return getattr(self._resolve(), item)

    def __repr__(self) -> str:
        state = "resolved" if self._target is not None else "unresolved"
        return f"<LazyChatModel {self._label} ({state})>"


# ---------------------------------------------------------------------------
# Health checks (Phase 6: graceful degradation)
# ---------------------------------------------------------------------------

def provider_health(provider: str) -> dict[str, Any]:
    """
    Best-effort, fast, non-fatal check of a provider's readiness.
    Returns {"provider", "ok", "detail"} — never raises.
    """
    provider = provider.lower()
    s = get_settings()

    if provider == "ollama":
        base_url = s.get("providers", "ollama", "base_url")
        try:
            import requests
            resp = requests.get(f"{base_url}/api/tags", timeout=2)
            ok = resp.status_code == 200
            detail = f"{base_url} " + ("reachable" if ok else f"HTTP {resp.status_code}")
        except Exception as exc:                       # noqa: BLE001 — health check must not raise
            ok, detail = False, f"{base_url} unreachable: {type(exc).__name__}"
        return {"provider": provider, "ok": ok, "detail": detail}

    if provider in ("vertex", "gemini"):
        adc = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        default_adc = os.path.expanduser(
            "~/AppData/Roaming/gcloud/application_default_credentials.json"
        ) if os.name == "nt" else os.path.expanduser(
            "~/.config/gcloud/application_default_credentials.json"
        )
        ok = bool(adc) or os.path.exists(default_adc)
        detail = "ADC found" if ok else "no Application Default Credentials detected"
        return {"provider": provider, "ok": ok, "detail": detail}

    if provider == "bedrock":
        ok = bool(os.getenv("AWS_ACCESS_KEY_ID") or os.getenv("AWS_PROFILE"))
        return {"provider": provider, "ok": ok,
                "detail": "AWS credentials present" if ok else "no AWS credentials in env"}

    key_env = s.get("providers", provider, "api_key_env")
    if key_env:
        ok = bool(os.getenv(key_env))
        return {"provider": provider, "ok": ok,
                "detail": f"{key_env} " + ("set" if ok else "not set")}

    return {"provider": provider, "ok": False, "detail": "unknown provider"}


def health_report(specs: list[str]) -> list[dict[str, Any]]:
    """Health for the distinct providers appearing in *specs*."""
    seen: dict[str, dict] = {}
    for spec in specs:
        try:
            provider, _ = parse_spec(spec)
        except ModelRegistryError:
            continue
        if provider not in seen:
            seen[provider] = provider_health(provider)
    return list(seen.values())
