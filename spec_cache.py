"""
Spec caching across runs (RFC-001 OPT-5).

Re-running the same requirement (dev iteration on coder/auditor prompts)
skips the two Opus spec calls by reusing the previously approved spec.
Keyed by sha256 of the requirement; greenfield runs only — repo-mode specs
depend on repo state, so they are never cached.
"""
import hashlib
import json
from pathlib import Path
from typing import Optional

CACHE_VERSION = 1


def cache_key(requirement: str) -> str:
    return hashlib.sha256(requirement.strip().encode("utf-8")).hexdigest()[:16]


def _cache_file(requirement: str, cache_dir: str | Path) -> Path:
    return Path(cache_dir) / f"{cache_key(requirement)}.json"


def load_cached_spec(requirement: str, cache_dir: str | Path) -> Optional[str]:
    """Return the approved spec for *requirement*, or None on any miss."""
    path = _cache_file(requirement, cache_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if data.get("version") != CACHE_VERSION:
        return None
    spec = data.get("spec")
    return spec if isinstance(spec, str) and spec.strip() else None


def save_spec(requirement: str, spec: str, cache_dir: str | Path) -> Path:
    """Persist an approved spec for future runs of the same requirement."""
    path = _cache_file(requirement, cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": CACHE_VERSION,
        "requirement": requirement,
        "spec": spec,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path
