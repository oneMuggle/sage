"""自动记忆抽取的写入准入纯函数（P1/P2）。

从 ``backend/application/services/chat_service.py`` 抽出，供运行时写入路径
与离线评测基准（``research_pipeline.benchmark`` 第 9 类 memory_governance）
共用同一套规则，避免评测复制业务逻辑。
"""
from __future__ import annotations

from typing import Any, Dict, List

#: 单轮最多写入的抽取事实数（防一次提取灌爆库）。
MAX_FACTS_PER_TURN = 8


def normalize_fact_text(text: str) -> str:
    """规范化事实文本：小写 + 仅保留字母数字（去空白/标点）。"""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def dedupe_facts(facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """批内去重：只合并规范化后**完全相同**的文本。

    不按相似度阈值合并 —— 「项目在 /a/sage-v1」与「/a/sage-v2」这类
    仅差版本号/路径的长事实相似度可 >0.95，按相似度会误删关键差异。
    跨轮/跨会话的去重由写入冲突消解（conflict resolver）负责。
    """
    kept: List[Dict[str, Any]] = []
    seen: set = set()
    for fact in facts or []:
        norm = normalize_fact_text(str(fact.get("content") or ""))
        if not norm or norm in seen:
            continue
        seen.add(norm)
        kept.append(fact)
    return kept


__all__ = ["MAX_FACTS_PER_TURN", "dedupe_facts", "normalize_fact_text"]
