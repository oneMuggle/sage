"""适配器引用验证器：为无法程序化核验的站点生成人工检查 URL。

CNKI 等 Vue SPA 站点无法通过 HTTP API 验证元数据，但适配器可以构造
搜索 URL 供用户手动检查。这些验证器**不参与 consensus**——它们的
``lookup`` 返回值不含 ``title``/``year``/``authors``，因此
``metadata_matches`` 不会计数。

设计目标：作为 ``verify_run_metadata`` 的后处理步骤，将 URL 注入
verdict 的 ``checks`` 列表。
"""

from __future__ import annotations

import logging
<<<<<<< HEAD
from typing import Any, Dict, List, Optional, Sequence, Set
=======
from typing import Any, Dict, List, Optional, Sequence
>>>>>>> origin/main

_logger = logging.getLogger(__name__)


class AdapterCitationVerifier:
    """包装站点适配器，生成人工检查 URL。

    ``lookup`` 返回 ``{"manual_check_url": "...", "source": "<name>"}``，
    不含 ``title``/``year``/``authors``，因此不参与 consensus 计数。
    """

    def __init__(self, adapter_name: str) -> None:
        self.name = f"adapter:{adapter_name}"
        self._adapter_name = adapter_name
        self._adapter: Any = None

    def _get_adapter(self) -> Any:
        if self._adapter is None:
            try:
                from backend.skills.builtin.academic_adapters import get_site_adapter

                self._adapter = get_site_adapter(self._adapter_name)
            except (ImportError, ValueError):
                _logger.debug("adapter %s unavailable", self._adapter_name)
                return None
        return self._adapter

    def lookup(self, paper: Any) -> Optional[Dict[str, Any]]:
        adapter = self._get_adapter()
        if adapter is None:
            return None
        title = (getattr(paper, "title", "") or "").strip()
        if not title:
            return None
        try:
            url = adapter.build_search_url(title)
        except Exception:  # noqa: BLE001 - URL 构造失败不应击穿流水线
            _logger.warning(
                "adapter %s build_search_url failed",
                self._adapter_name,
                exc_info=True,
            )
            return None
        return {"manual_check_url": url, "source": self._adapter_name}


def build_adapter_verifiers(
    source_sites: Sequence[str],
) -> List[AdapterCitationVerifier]:
    """为指定的站点列表构造适配器验证器。

    重复或空字符串会被静默跳过（构造时不检查可用性，运行时检查）。
    """
<<<<<<< HEAD
    seen: Set[str] = set()
=======
    seen: set[str] = set()
>>>>>>> origin/main
    verifiers: List[AdapterCitationVerifier] = []
    for raw_site in source_sites:
        site = raw_site.strip()
        if not site or site in seen:
            continue
        seen.add(site)
        verifiers.append(AdapterCitationVerifier(site))
    return verifiers


def enrich_verdicts_with_adapter_urls(
    papers: Sequence[Any],
    verdicts: Sequence[Any],
    adapter_verifiers: Sequence[AdapterCitationVerifier],
) -> None:
    """后处理：将适配器 URL 注入 verdict 的 checks 列表。

    就地修改 verdicts，不返回新对象。跳过没有匹配 paper 的 verdict。
    """
    paper_by_key = {getattr(p, "paper_key", ""): p for p in papers}
    for verdict in verdicts:
        paper_key = getattr(verdict, "paper_key", "")
        paper = paper_by_key.get(paper_key)
        if paper is None:
            continue
        for verifier in adapter_verifiers:
            result = verifier.lookup(paper)
            if result is None:
                continue
            verdict.checks.append(
                {
                    "lookup": verifier.name,
                    "ok": None,
                    "manual_check_url": result.get("manual_check_url"),
                    "source": result.get("source"),
                }
            )


__all__ = [
    "AdapterCitationVerifier",
    "build_adapter_verifiers",
    "enrich_verdicts_with_adapter_urls",
]
