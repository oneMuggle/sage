"""注入上下文统一预算 (backend/chat/context_budget.py)。

此前各注入块各管各的：项目资料按字符上限裁剪、记忆固定取 10 条、技能清单
按条数省略……总量不受控。小窗口模型上，注入块会挤占历史，甚至让单轮请求
直接超窗。

这里把头部 system 与尾部动态块（dynamic_context_parts）视为一个整体预算：

- 预算 = 有效窗口 × ``BUDGET_RATIO``（下限 ``MIN_BUDGET_TOKENS``）。窗口未知时不处理。
- **只在超预算时生效**：按 ``TRIM_ORDER`` 从低优先级开始，对块做尾部截断，
  并附上截断说明，而不是整块丢弃。每块至少保留 ``KEEP_TOKENS``（标题 + 开头）。
- 基础系统提示词、环境信息、用户显式添加的附件**永不截断**。
- 块识别复用 ``context_sources`` 的标记切分（与 ContextMeter 来源明细同口径），
  截断后的效果会直接反映在来源明细里。
- 任何异常原样返回输入，绝不阻断聊天。

UX-IA Round 2 · 批次 B（2026-09-30）。保持 Python 3.8 兼容（win7 LTS）。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.chat.context_budget_model import (
    INJECT_BUDGET_RATIO as BUDGET_RATIO,
    MIN_INJECT_BUDGET_TOKENS as MIN_BUDGET_TOKENS,
    resolve_inject_budget,
)
from backend.chat.context_sources import SOURCE_MARKERS, TRIM_NOTE_FMT, _find_blocks
from backend.chat.token_estimator import estimate_tokens

logger = logging.getLogger(__name__)

# 注入预算比例/下限与公式统一由 ``backend.chat.context_budget_model`` 提供
# （P1-5），上方的 re-export 保持既有引用不变。
#: 截断时每块至少保留的 token（标题 + 开头部分）
KEEP_TOKENS = 200
#: 截断目标的安全余量：截断说明本身占 token，且分段估算与整体估算有取整误差
_MARGIN_TOKENS = 32
#: 截断顺序：越靠前越先被截（优先级越低）。未列出的来源永不截断。
#:
#: P1-7：``skill_notice``（技能偏差公告）**刻意不在表内** —— 它是带闭合
#: 标签的结构块（``<skill-availability-update>…</skill-availability-update>``），
#: 截到一半会丢掉闭合标签，模型看到半截公告比看不到更糟；公告本身有独立
#: 硬上限（``NOTICE_MAX_CHARS``），不需要再被预算裁剪。
#: P2-D：``instructions_notice``（项目指令更新公告）同理 —— 自带 2400 字符
#: 硬上限且带闭合标签，不参与预算截断。
TRIM_ORDER: Tuple[str, ...] = (
    "project_materials",
    "memory",
    "skills",
    "skills_activated",
    "project_overview",
    "project_constraints",
    "sage_md",
)
#: 这些来源由多条独立条目组成，给出本轮输入时按相关度保留条目，而不是只保留开头
RELEVANCE_KEYS: Tuple[str, ...] = ("project_materials", "memory")

_CLOSE_BY_KEY: Dict[str, Optional[str]] = {key: close for key, _, close in SOURCE_MARKERS}


def budget_for_window(window: Optional[int]) -> Optional[int]:
    return resolve_inject_budget(window)


def _truncate_block(block: str, key: str, target_tokens: int) -> Tuple[str, int]:
    """把块截到约 target_tokens，返回 (新文本, 实际减少的 token)。"""
    before = estimate_tokens(block)
    if before <= target_tokens:
        return block, 0
    close = _CLOSE_BY_KEY.get(key)
    body = block
    if close and body.rstrip().endswith(close):
        body = body.rstrip()[: -len(close)]
    lo, hi = 0, len(body)
    while lo < hi:  # 最长前缀使 estimate_tokens(prefix) <= target
        mid = (lo + hi + 1) // 2
        if estimate_tokens(body[:mid]) <= target_tokens:
            lo = mid
        else:
            hi = mid - 1
    cut = body[:lo].rstrip()
    dropped = before - estimate_tokens(cut)
    note = "\n" + TRIM_NOTE_FMT.format(n=max(0, dropped))
    new_block = cut + note + ("\n" + close if close and close in block else "")
    return new_block, max(0, before - estimate_tokens(new_block))


def _bigrams(text: str) -> set:
    """字符二元组集合（中英文通用、无需分词 / embedding 的轻量相关度特征）。"""
    s = re.sub(r"\s+", "", (text or "").lower())
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _split_entries(body: str) -> Tuple[List[str], str]:
    """按空行切条目；只有一段时退化为按行切。返回 (条目列表, 连接符)。"""
    parts = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(parts) >= 2:
        return parts, "\n\n"
    return [p for p in body.split("\n") if p.strip()], "\n"


def _truncate_by_relevance(block: str, target_tokens: int, query: str) -> Tuple[str, int]:
    """按与本轮输入的相关度保留条目（保持原顺序），其余丢弃。

    条目不足 2 条、或没有任何条目与输入相关时返回 (block, 0)，由调用方回退到尾部截断。
    """
    before = estimate_tokens(block)
    q = _bigrams(query)
    if before <= target_tokens or not q:
        return block, 0
    header, _, body = block.partition("\n")
    entries, joiner = _split_entries(body)
    if len(entries) < 2:
        return block, 0
    scores = [len(_bigrams(e) & q) for e in entries]
    if max(scores) <= 0:
        return block, 0
    room = target_tokens - estimate_tokens(header) - _MARGIN_TOKENS
    order = sorted(range(len(entries)), key=lambda i: (-scores[i], i))
    keep: List[int] = []
    used = 0
    for i in order:
        cost = estimate_tokens(entries[i]) + 1
        if used + cost > room:
            continue
        keep.append(i)
        used += cost
    if not keep:
        return block, 0
    kept = joiner.join(entries[i] for i in sorted(keep))
    dropped = before - estimate_tokens(header + "\n" + kept)
    new_block = header + "\n" + kept + "\n" + TRIM_NOTE_FMT.format(n=max(0, dropped))
    if block.endswith("\n") and not new_block.endswith("\n"):
        new_block += "\n"
    return new_block, max(0, before - estimate_tokens(new_block))


def apply_context_budget(
    system_content: str,
    dynamic_parts: List[str],
    window: Optional[int],
    query: Optional[str] = None,
) -> Tuple[str, List[str], Optional[Dict[str, Any]]]:
    """超预算时按优先级截断注入块。

    ``query`` 为本轮用户输入：给出时，资料 / 记忆按相关度保留条目。
    返回 (新 system_content, 新 dynamic_parts, report)。未超预算或不处理时
    report 为 None；超预算时 report = {budget, before, after, trimmed: {key: tokens}}。
    """
    try:
        budget = budget_for_window(window)
        if budget is None:
            return system_content, dynamic_parts, None
        texts: List[str] = [system_content or ""] + [str(p or "") for p in dynamic_parts]
        before = sum(estimate_tokens(t) for t in texts)
        over = before - budget
        if over <= 0:
            return system_content, dynamic_parts, None

        # 收集可截断块，元素依次为优先级、文本序号、起止位置与来源 key
        candidates: List[Tuple[int, int, int, int, str]] = []
        for ti, text in enumerate(texts):
            for start, end, key in _find_blocks(text):
                if key in TRIM_ORDER:
                    candidates.append((TRIM_ORDER.index(key), ti, start, end, key))
        candidates.sort(key=lambda c: (c[0], c[1], c[2]))

        replacements: Dict[int, List[Tuple[int, int, str]]] = {}
        trimmed: Dict[str, int] = {}
        for _, ti, start, end, key in candidates:
            if over <= 0:
                break
            block = texts[ti][start:end]
            tokens = estimate_tokens(block)
            target = max(KEEP_TOKENS, tokens - over - _MARGIN_TOKENS)
            saved = 0
            if query and key in RELEVANCE_KEYS:
                new_block, saved = _truncate_by_relevance(block, target, query)
            if saved <= 0:
                new_block, saved = _truncate_block(block, key, target)
            if saved <= 0:
                continue
            replacements.setdefault(ti, []).append((start, end, new_block))
            trimmed[key] = trimmed.get(key, 0) + saved
            over -= saved

        if not trimmed:
            return system_content, dynamic_parts, None
        for ti, reps in replacements.items():
            text = texts[ti]
            for start, end, new_block in sorted(reps, key=lambda r: r[0], reverse=True):
                text = text[:start] + new_block + text[end:]
            texts[ti] = text
        after = sum(estimate_tokens(t) for t in texts)
        report = {"budget": budget, "before": before, "after": after, "trimmed": trimmed}
        logger.info("context budget applied: %s", report)
        return texts[0], texts[1:], report
    except Exception as err:  # noqa: BLE001 — 预算是增强逻辑，失败原样放行
        logger.warning("context budget skipped: %s", err)
        return system_content, dynamic_parts, None


__all__ = [
    "BUDGET_RATIO",
    "KEEP_TOKENS",
    "MIN_BUDGET_TOKENS",
    "RELEVANCE_KEYS",
    "TRIM_ORDER",
    "apply_context_budget",
    "budget_for_window",
]
