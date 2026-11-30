"""引用核验验证器单元测试。

覆盖：
- ``citation_cache_key_for``：DOI / arXiv / 标题+年份优先级
- ``LocalCacheStore``：put/get/TTL
- ``CachingVerifier``：缓存命中 / network_ok=False 离线路径
- ``detect_environment``：环境变量覆盖
- ``load_specs`` / ``detect_language`` / ``VerifierRegistry.build_for``
- ``build_lookups``：回退到 ``default_lookups()``
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

pytestmark = pytest.mark.unit


def _paper(**overrides: Any) -> Any:
    """生成 paper 对象（duck-type 满足 citation_cache_key_for）。"""
    from backend.literature.models import PaperRecord

    defaults = {
        "paper_key": "doi:10.1/demo",
        "title": "示例论文",
        "authors": ("张三",),
        "year": "2024",
        "doi": "10.1/demo",
    }
    defaults.update(overrides)
    return PaperRecord(**defaults)


class _FakeInner:
    """可注入 CachingVerifier 的假 lookup。"""

    def __init__(self, name: str, result: Optional[Dict[str, Any]] = None):
        self.name = name
        self.result = result
        self.calls = 0

    def lookup(self, paper: Any) -> Optional[Dict[str, Any]]:
        self.calls += 1
        return self.result


class TestCitationCacheKey:
    def test_doi_takes_priority(self):
        from backend.literature.verifiers import citation_cache_key_for

        paper = _paper(doi="10.1/demo", title="其他标题", year="1999")
        assert citation_cache_key_for(paper) == "doi:10.1/demo"

    def test_doi_strips_url_prefix(self):
        from backend.literature.verifiers import citation_cache_key_for

        paper = _paper(doi="https://doi.org/10.1/demo", paper_key="x")
        assert citation_cache_key_for(paper) == "doi:10.1/demo"

    def test_arxiv_from_paper_key(self):
        from backend.literature.verifiers import citation_cache_key_for

        paper = _paper(paper_key="arxiv:2301.12345", doi="")
        assert citation_cache_key_for(paper) == "arxiv:2301.12345"

    def test_title_year_fallback(self):
        from backend.literature.verifiers import citation_cache_key_for

        paper = _paper(paper_key="plain", title="Deep Learning Survey", year="2023", doi="")
        key = citation_cache_key_for(paper)
        assert key.startswith("title:")
        assert "2023" in key

    def test_chinese_title_normalised(self):
        from backend.literature.verifiers import citation_cache_key_for

        paper = _paper(paper_key="plain", title="深度学习 综述", year="2024", doi="")
        key = citation_cache_key_for(paper)
        assert key.startswith("title:")
        assert "2024" in key


class TestLocalCacheStore:
    def test_put_and_get(self, tmp_path: Path):
        from backend.literature.verifiers import LocalCacheStore

        store = LocalCacheStore(path=tmp_path / "cache.db")
        store.put("k1", "src", {"title": "paper"})
        assert store.get("k1") == {"title": "paper"}

    def test_ttl_expired_returns_none(self, tmp_path: Path):
        from backend.literature.verifiers import LocalCacheStore

        store = LocalCacheStore(path=tmp_path / "cache.db", ttl_s=1)
        store.put("k1", "src", {"title": "paper"})
        time.sleep(1.1)
        assert store.get("k1") is None

    def test_missing_key_returns_none(self, tmp_path: Path):
        from backend.literature.verifiers import LocalCacheStore

        store = LocalCacheStore(path=tmp_path / "cache.db")
        assert store.get("nonexistent") is None


class TestCachingVerifier:
    def test_cache_hit_does_not_call_inner(self, tmp_path: Path):
        from backend.literature.verifiers import CachingVerifier, LocalCacheStore

        store = LocalCacheStore(path=tmp_path / "cache.db")
        inner = _FakeInner("fake", {"title": "cached"})
        wrapper = CachingVerifier(inner=inner, store=store)
        paper = _paper()
        assert wrapper.lookup(paper) == {"title": "cached"}
        assert wrapper.lookup(paper) == {"title": "cached"}
        assert inner.calls == 1

    def test_network_off_returns_none_on_miss(self, tmp_path: Path):
        from backend.literature.verifiers import CachingVerifier, LocalCacheStore

        store = LocalCacheStore(path=tmp_path / "cache.db")
        inner = _FakeInner("fake", {"title": "data"})
        wrapper = CachingVerifier(inner=inner, store=store, network_ok=False)
        assert wrapper.lookup(_paper()) is None
        assert inner.calls == 0

    def test_inner_exception_returns_none(self, tmp_path: Path):
        from backend.literature.verifiers import CachingVerifier, LocalCacheStore

        class _Boom:
            name = "boom"

            def lookup(self, paper: Any) -> Optional[Dict[str, Any]]:
                raise RuntimeError("network")

        store = LocalCacheStore(path=tmp_path / "cache.db")
        wrapper = CachingVerifier(inner=_Boom(), store=store)
        assert wrapper.lookup(_paper()) is None


class TestDetectEnvironment:
    def test_env_var_override(self, monkeypatch: pytest.MonkeyPatch):
        from backend.literature.verifiers import (
            NetworkEnvironment,
            detect_environment,
            reset_environment_cache,
        )

        monkeypatch.setenv("SAGE_LITERATURE_NETWORK", "offline")
        reset_environment_cache()
        assert detect_environment(use_cache=False) == NetworkEnvironment.OFFLINE

    def test_env_var_external(self, monkeypatch: pytest.MonkeyPatch):
        from backend.literature.verifiers import (
            NetworkEnvironment,
            detect_environment,
            reset_environment_cache,
        )

        monkeypatch.setenv("SAGE_LITERATURE_NETWORK", "external")
        reset_environment_cache()
        assert detect_environment(use_cache=False) == NetworkEnvironment.EXTERNAL

    def test_probe_failure_is_offline(self):
        import os

        from backend.literature.verifiers import (
            NetworkEnvironment,
            detect_environment,
            reset_environment_cache,
        )

        old = os.environ.pop("SAGE_LITERATURE_NETWORK", None)
        try:
            reset_environment_cache()
            result = detect_environment(probe=lambda: False, use_cache=False)
            assert result == NetworkEnvironment.OFFLINE
        finally:
            if old is not None:
                os.environ["SAGE_LITERATURE_NETWORK"] = old


class TestDetectLanguage:
    def test_language_field_zh(self):
        from backend.literature.verifiers import detect_language

        assert detect_language(_paper(language="zh-CN")) == "zh"

    def test_language_field_en(self):
        from backend.literature.verifiers import detect_language

        assert detect_language(_paper(language="en-US")) == "en"

    def test_cjk_title_ratio(self):
        from backend.literature.verifiers import detect_language

        paper = _paper(title="深度学习的综述研究", language="")
        assert detect_language(paper) == "zh"

    def test_default_is_en(self):
        from backend.literature.verifiers import detect_language

        paper = _paper(title="A Deep Learning Survey", language="")
        assert detect_language(paper) == "en"


class TestVerifierRegistry:
    def test_build_for_external_returns_three(self, tmp_path: Path):
        from backend.literature.verifiers import (
            NetworkEnvironment,
            VerifierRegistry,
        )

        registry = VerifierRegistry(cache_path=tmp_path / "cache.db")
        verifiers = registry.build_for(NetworkEnvironment.EXTERNAL)
        assert len(verifiers) == 3
        names = [v.name for v in verifiers]
        assert "crossref" in names
        assert "openalex" in names

    def test_build_for_offline_wraps_network_off(self, tmp_path: Path):
        from backend.literature.verifiers import (
            NetworkEnvironment,
            VerifierRegistry,
        )

        registry = VerifierRegistry(cache_path=tmp_path / "cache.db")
        verifiers = registry.build_for(NetworkEnvironment.OFFLINE)
        assert all(not v.network_ok for v in verifiers)

    def test_language_filter_excludes(self, tmp_path: Path):
        from backend.literature.verifiers import (
            NetworkEnvironment,
            VerifierRegistry,
            VerifierSpec,
        )

        specs = (
            VerifierSpec(name="crossref", type="crossref", priority=10),
            VerifierSpec(
                name="semantic_scholar",
                type="semantic_scholar",
                priority=30,
                languages=("en",),
            ),
        )
        registry = VerifierRegistry(specs=specs, cache_path=tmp_path / "cache.db")
        zh_verifiers = registry.build_for(NetworkEnvironment.EXTERNAL, language="zh")
        names = [v.name for v in zh_verifiers]
        assert "crossref" in names
        assert "semantic_scholar" not in names


class TestBuildLookups:
    def test_returns_nonempty_list(self):
        from backend.literature.verifiers import NetworkEnvironment, build_lookups

        lookups = build_lookups(environment=NetworkEnvironment.EXTERNAL)
        assert len(lookups) >= 1

    def test_fallback_on_bad_config(self, tmp_path: Path):
        from backend.literature.verifiers import NetworkEnvironment, build_lookups

        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text("::invalid::yaml::", encoding="utf-8")
        lookups = build_lookups(
            environment=NetworkEnvironment.EXTERNAL,
            config_path=bad_yaml,
        )
        assert len(lookups) >= 1


class TestLoadSpecs:
    def test_missing_file_returns_builtin(self):
        from backend.literature.verifiers import load_specs

        specs = load_specs(Path("/nonexistent/path.yaml"))
        names = [s.name for s in specs]
        assert "crossref" in names

    def test_valid_yaml_parsed(self, tmp_path: Path):
        from backend.literature.verifiers import load_specs

        cfg = tmp_path / "cfg.yaml"
        cfg.write_text(
            json.dumps(
                {
                    "verifiers": [
                        {"name": "custom", "type": "crossref", "priority": 5},
                    ]
                }
            ),
            encoding="utf-8",
        )
        specs = load_specs(cfg)
        assert len(specs) == 1
        assert specs[0].name == "custom"
        assert specs[0].priority == 5


class TestAdapterCitationVerifier:
    def test_lookup_returns_manual_check_url(self):
        from backend.literature.verifiers import AdapterCitationVerifier

        verifier = AdapterCitationVerifier("cnki")
        paper = _paper(title="深度学习综述")
        result = verifier.lookup(paper)
        assert result is not None
        assert "manual_check_url" in result
        assert result["source"] == "cnki"
        assert "深度学习综述" in result["manual_check_url"] or "kw=" in result["manual_check_url"]

    def test_lookup_empty_title_returns_none(self):
        from backend.literature.verifiers import AdapterCitationVerifier

        verifier = AdapterCitationVerifier("cnki")
        paper = _paper(title="")
        assert verifier.lookup(paper) is None

    def test_lookup_unknown_adapter_returns_none(self):
        from backend.literature.verifiers import AdapterCitationVerifier

        verifier = AdapterCitationVerifier("nonexistent_site_xyz")
        paper = _paper(title="test")
        assert verifier.lookup(paper) is None

    def test_name_includes_adapter_prefix(self):
        from backend.literature.verifiers import AdapterCitationVerifier

        verifier = AdapterCitationVerifier("cnki")
        assert verifier.name == "adapter:cnki"


class TestBuildAdapterVerifiers:
    def test_deduplicates_and_strips(self):
        from backend.literature.verifiers import build_adapter_verifiers

        verifiers = build_adapter_verifiers(["cnki", "  cnki  ", "", "cnki"])
        assert len(verifiers) == 1
        assert verifiers[0].name == "adapter:cnki"

    def test_multiple_sites(self):
        from backend.literature.verifiers import build_adapter_verifiers

        verifiers = build_adapter_verifiers(["cnki", "google_scholar"])
        assert len(verifiers) == 2


class TestEnrichVerdicts:
    def test_enrichment_adds_url_to_checks(self):
        from backend.literature.verifiers import (
            AdapterCitationVerifier,
            enrich_verdicts_with_adapter_urls,
        )
        from backend.literature.verify import PaperMetadataVerdict

        paper = _paper(title="深度学习综述", paper_key="p1")
        verdict = PaperMetadataVerdict(paper_key="p1", status="skipped")
        verifier = AdapterCitationVerifier("cnki")
        enrich_verdicts_with_adapter_urls([paper], [verdict], [verifier])
        assert len(verdict.checks) == 1
        assert verdict.checks[0]["lookup"] == "adapter:cnki"
        assert verdict.checks[0]["ok"] is None
        assert "manual_check_url" in verdict.checks[0]

    def test_enrichment_skips_missing_paper(self):
        from backend.literature.verifiers import (
            AdapterCitationVerifier,
            enrich_verdicts_with_adapter_urls,
        )
        from backend.literature.verify import PaperMetadataVerdict

        verdict = PaperMetadataVerdict(paper_key="missing", status="skipped")
        verifier = AdapterCitationVerifier("cnki")
        enrich_verdicts_with_adapter_urls([], [verdict], [verifier])
        assert len(verdict.checks) == 0
