"""验证器注册表 + 语言/环境路由。

核心目标：让流水线根据网络环境与文献语种自动挑选合适的验证器。
配置可选（缺失时回退到内置默认）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from .base import CitationVerifier
from .environment import NetworkEnvironment, detect_environment
from .local_cache import (
    CachingVerifier,
    LocalCacheStore,
)

_logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_NAME = "citation_verification.yaml"
_CJK_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿]")


@dataclass(frozen=True)
class VerifierSpec:
    """单个验证器声明。

    ``languages`` 为空表示不限语种（例如 DOI 核验）；否则只对指定语种的
    paper 生效。
    """

    name: str
    type: str
    priority: int = 0
    enabled: bool = True
    languages: Tuple[str, ...] = ()


_BUILTIN_SPECS: Tuple[VerifierSpec, ...] = (
    VerifierSpec(name="crossref", type="crossref", priority=10),
    VerifierSpec(name="openalex", type="openalex", priority=20),
    VerifierSpec(name="semantic_scholar", type="semantic_scholar", priority=30),
)


def _factory_for(spec_type: str) -> Optional[Any]:
    """按 type 构造验证器；返回 None 表示未知 type。

    在函数内 import ``backend.literature.verify``，避免与 registry 相互导入。
    """
    if spec_type == "adapter":
        return None  # adapter 不参与 consensus 链路
    try:
        from backend.literature import verify as _verify  # 懒加载
    except ImportError:
        return None
    table = {
        "crossref": getattr(_verify, "CrossrefLookup", None),
        "openalex": getattr(_verify, "OpenAlexLookup", None),
        "semantic_scholar": getattr(_verify, "SemanticScholarLookup", None),
    }
    cls = table.get(spec_type)
    if cls is None:
        return None
    try:
        return cls()
    except Exception:  # noqa: BLE001 - 构造失败回退到跳过
        _logger.warning("verifier factory %s failed", spec_type, exc_info=True)
        return None


def default_config_path() -> Path:
    """仓库根的 ``config/citation_verification.yaml``。

    找不到时调用方回退到内置默认。
    """
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "config" / _DEFAULT_CONFIG_NAME


def load_specs(path: Optional[Path] = None) -> List[VerifierSpec]:
    """读取配置；若文件不存在或解析失败，回退到内置默认。"""
    target = Path(path) if path is not None else default_config_path()
    if not target.is_file():
        return list(_BUILTIN_SPECS)
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, OSError) as exc:
        _logger.warning("citation verification config invalid: %s", exc)
        return list(_BUILTIN_SPECS)
    if not isinstance(raw, dict):
        return list(_BUILTIN_SPECS)
    verifiers = raw.get("verifiers")
    if not isinstance(verifiers, list):
        return list(_BUILTIN_SPECS)
    specs: List[VerifierSpec] = []
    for index, item in enumerate(verifiers):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        spec_type = str(item.get("type", name)).strip()
        if not name or not spec_type:
            continue
        languages_raw = item.get("languages", [])
        languages: Tuple[str, ...]
        if isinstance(languages_raw, list):
            languages = tuple(str(lang).strip() for lang in languages_raw if str(lang).strip())
        else:
            languages = ()
        specs.append(
            VerifierSpec(
                name=name,
                type=spec_type,
                priority=int(item.get("priority", index * 10)),
                enabled=bool(item.get("enabled", True)),
                languages=languages,
            )
        )
    return specs or list(_BUILTIN_SPECS)


def detect_language(paper: Any) -> str:
    """返回 paper 的语种代号（``"zh"``/``"en"``）。

    优先级：``paper.language`` 字段 > 标题中 CJK 字符比例 > 默认 ``"en"``。
    """
    language = (getattr(paper, "language", None) or "").strip().lower()
    if language.startswith("zh"):
        return "zh"
    if language.startswith("en"):
        return "en"
    title = getattr(paper, "title", "") or ""
    if title and len(_CJK_RE.findall(title)) / max(len(title), 1) > 0.1:
        return "zh"
    return "en"


@dataclass
class VerifierRegistry:
    """按配置 + 环境构造可用的验证器列表。

    ``cache_store`` 在构造时创建一次，所有 CachingVerifier 共享（同一份
    SQLite 连接）。
    """

    specs: Sequence[VerifierSpec] = field(default_factory=lambda: _BUILTIN_SPECS)
    cache_store: Optional[LocalCacheStore] = None
    cache_path: Optional[Path] = None

    def _get_store(self) -> LocalCacheStore:
        if self.cache_store is None:
            self.cache_store = LocalCacheStore(path=self.cache_path)
        return self.cache_store

    def build_for(
        self,
        environment: NetworkEnvironment,
        language: Optional[str] = None,
    ) -> List[CitationVerifier]:
        """返回该环境/语种下按优先级排序的验证器列表。

        每个验证器都被 ``CachingVerifier`` 包装：
        - ``EXTERNAL`` 环境下允许网络；
        - 其他环境下 ``network_ok=False``（只读缓存，避免超时）。
        """
        store = self._get_store()
        network_ok = environment == NetworkEnvironment.EXTERNAL
        verifiers: List[CitationVerifier] = []
        for spec in sorted(self.specs, key=lambda item: item.priority):
            if not spec.enabled:
                continue
            if spec.languages and language and language not in spec.languages:
                continue
            inner = _factory_for(spec.type)
            if inner is None:
                continue
            verifiers.append(
                CachingVerifier(inner=inner, store=store, network_ok=network_ok)
            )
        return verifiers


@dataclass
class CitationVerificationRouter:
    """为单篇 paper 选出匹配的验证器集合。"""

    registry: Optional[VerifierRegistry] = None
    environment: Optional[NetworkEnvironment] = None
    cache_path: Optional[Path] = None

    def _resolve_registry(self) -> VerifierRegistry:
        if self.registry is not None:
            return self.registry
        return VerifierRegistry(specs=load_specs(), cache_path=self.cache_path)

    def verifiers_for(self, paper: Any) -> List[CitationVerifier]:
        """返回当前环境 + paper 语种下的验证器列表。"""
        env = self.environment or detect_environment()
        language = detect_language(paper)
        registry = self._resolve_registry()
        return registry.build_for(env, language=language)


def build_lookups(
    environment: Optional[NetworkEnvironment] = None,
    config_path: Optional[Path] = None,
    cache_path: Optional[Path] = None,
) -> List[CitationVerifier]:
    """便捷入口：根据环境/配置构造 consensus 链路的 lookup 列表。

    设计目标：可无脑传给 ``verify_run_metadata(run, lookups, ...)``。
    失败时（例如依赖不可用）回退到 ``default_lookups()``，确保不击穿
    现有调用方。
    """
    try:
        registry = VerifierRegistry(specs=load_specs(config_path), cache_path=cache_path)
        lookups = registry.build_for(environment or detect_environment())
        if lookups:
            return lookups
    except Exception:  # noqa: BLE001 - 兜底不能击穿流水线
        _logger.warning("citation verifier registry failed; falling back", exc_info=True)
    from backend.literature.verify import default_lookups

    return list(default_lookups())


__all__ = [
    "CitationVerificationRouter",
    "VerifierRegistry",
    "VerifierSpec",
    "build_lookups",
    "default_config_path",
    "detect_language",
    "load_specs",
]
