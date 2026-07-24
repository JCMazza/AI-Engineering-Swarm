"""Unit tests for spec_cache.py (RFC-001 OPT-5)."""
import json

from spec_cache import CACHE_VERSION, cache_key, load_cached_spec, save_spec


class TestCacheKey:
    def test_deterministic(self):
        assert cache_key("Build an API") == cache_key("Build an API")

    def test_whitespace_normalised(self):
        assert cache_key("  Build an API \n") == cache_key("Build an API")

    def test_distinct_requirements_distinct_keys(self):
        assert cache_key("Build A") != cache_key("Build B")


class TestRoundtrip:
    def test_save_then_load(self, tmp_path):
        save_spec("Build an API", "# Spec\ndetails", tmp_path)
        assert load_cached_spec("Build an API", tmp_path) == "# Spec\ndetails"

    def test_miss_returns_none(self, tmp_path):
        assert load_cached_spec("never seen", tmp_path) is None

    def test_corrupt_file_returns_none(self, tmp_path):
        path = save_spec("req", "spec", tmp_path)
        path.write_text("{broken", encoding="utf-8")
        assert load_cached_spec("req", tmp_path) is None

    def test_version_mismatch_invalidates(self, tmp_path):
        path = save_spec("req", "spec", tmp_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["version"] = CACHE_VERSION + 1
        path.write_text(json.dumps(data), encoding="utf-8")
        assert load_cached_spec("req", tmp_path) is None

    def test_blank_spec_is_a_miss(self, tmp_path):
        save_spec("req", "   ", tmp_path)
        assert load_cached_spec("req", tmp_path) is None

    def test_cache_dir_created_on_demand(self, tmp_path):
        nested = tmp_path / "deep" / "cache"
        save_spec("req", "spec", nested)
        assert load_cached_spec("req", nested) == "spec"
