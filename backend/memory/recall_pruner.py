"""recall_pruner: 召回内容的确定性裁剪器。

episodic/semantic 搜索返回的完整 content 直接注入 system prompt 时，
单条长记忆可能吃掉 500+ token，挤占其他记忆的上下文预算。

prune_for_context() 在注入前对内容做 head/middle/tail 确定性裁剪，
保证每条记忆占用的 token 数在可控范围内，同时保留关键限定语
（版本号、否定表述、范围限定通常在末尾）。

设计要点（对标 deepseek-harness tool-result pruner）：
- head 40%：保留开头上下文/背景
- tail 30%：保留结尾结论/限定语（关键限定语常在此处）
- middle 30%：从中间段落按信息密度选句（含专有名词/数字/否定词优先）
- Unicode 感知：按字符数计（非字节），多语言公平
- 不足 budget 时原样返回（零损失）
"""

from __future__ import annotations

import re
from typing import List, Tuple

# 句子分割正则：中文句号/问号/叹号 + 英文句号（后接空格或结尾）
_SENTENCE_RE = re.compile(r"(?<=[。！？.])\s*")

# 信息密度加分词：出现这些模式时句子优先级更高
_DENSITY_PATTERNS = [
    re.compile(r"\d"),                       # 数字（版本号、统计量）
    re.compile(r"[不没无禁止勿]"),           # 否定词（限定语）
    re.compile(r"v?\d+\.\d+"),              # 版本号（v0.4.9 等）
    re.compile(r"(?:版本|要求|必须|不能|不应)"), # 约束词
    re.compile(r"[A-Z]{2,}"),               # 大写字母串（缩写/专有名词）
]


def prune_for_context(content: str, budget_chars: int) -> str:
    """裁剪长记忆内容，使其不超过 budget_chars。

    策略：
    - len(content) <= budget_chars → 原样返回（零损失）
    - 否则：head 40% + middle 30%（关键句）+ tail 30%
    - 中间部分按信息密度选句，超过 budget 的句子丢弃

    Args:
        content: 原始记忆内容
        budget_chars: 字符数预算（非字节，Unicode 公平）

    Returns:
        裁剪后的内容；超预算时在 head/middle/tail 之间插入裁剪标记。
        保证返回长度 <= budget_chars（裁剪器契约）。
    """
    if not content or budget_chars <= 0:
        return ""
    if len(content) <= budget_chars:
        return content
    # 最低 budget：至少 40 字符，否则无法保留任何有意义内容
    budget_chars = max(budget_chars, 40)

    head_budget = budget_chars * 40 // 100
    tail_budget = budget_chars * 30 // 100
    # 裁剪标记 "\n[…已裁剪 N 字符…]\n" 的长度预留 —— 不预留会让
    # 标记本身把结果顶出预算，裁剪器就失去意义了。
    marker_budget = 26
    middle_budget = budget_chars - head_budget - tail_budget - marker_budget

    head = content[:head_budget]
    tail = content[-tail_budget:] if tail_budget > 0 else ""

    if middle_budget > 0:
        # 中间段落：head 与 tail 之间的部分
        middle_source = (
            content[head_budget:-tail_budget] if tail_budget > 0 else content[head_budget:]
        )
        middle = _extract_key_sentences(middle_source, middle_budget)
    else:
        middle = ""

    trimmed = len(content) - len(head) - len(middle) - len(tail)
    if trimmed <= 0:
        # 裁剪后反而更长（极少见，middle 选取导致），直接截断
        return content[:budget_chars]

    parts = [head]
    if middle:
        parts.append(f"\n[…已裁剪 {trimmed} 字符…]\n{middle}")
    else:
        parts.append(f"\n[…已裁剪 {trimmed} 字符…]")
    if tail:
        parts.append(f"\n…\n{tail}")
    result = "".join(parts)
    if len(result) > budget_chars:
        # 兜底硬上限 —— 预算极小时（如 40 字符）标记会挤掉 tail
        result = result[:budget_chars]
    return result


def _extract_key_sentences(text: str, budget: int) -> str:
    """从文本中提取信息密度最高的句子，不超过 budget 字符。

    信息密度评分：每个 _DENSITY_PATTERNS 命中 +1 分，按分数降序选句。
    选句时按原文顺序重组（不破坏阅读顺序），超过 budget 后停止。

    Args:
        text: 中间段落原文
        budget: 字符数预算

    Returns:
        选出的句子按原文顺序拼接；budget 用尽或无句子时返回空串。
        保证返回长度 <= budget。
    """
    if not text or budget <= 0:
        return ""

    sentences = [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]
    if not sentences:
        return ""

    # 评分：(分数, 原始索引, 句子)
    scored: List[Tuple[int, int, str]] = [
        (_score_sentence(s), i, s) for i, s in enumerate(sentences)
    ]
    # 按分数降序选句，同分按原始索引升序（稳定排序，保持原文顺序偏好）
    scored.sort(key=lambda x: (-x[0], x[1]))

    selected_indices = set()
    used = 0
    for _score, idx, sentence in scored:
        # 加 1 代表句子之间的分隔符长度（保守估计）
        cost = len(sentence) + 1
        if used + cost > budget:
            break
        selected_indices.add(idx)
        used += cost

    if not selected_indices:
        # 没有句子能整句装下 —— 取最高分句的前 budget 个字符
        # （截断而非整句塞入，否则会撑破预算）
        return scored[0][2][:budget]

    # 按原始索引顺序重组
    ordered = sorted(selected_indices)
    result = "\n".join(sentences[i] for i in ordered)
    return result[:budget]


def _score_sentence(sentence: str) -> int:
    """单句信息密度评分：每命中一个 _DENSITY_PATTERNS 加 1 分。"""
    return sum(1 for pat in _DENSITY_PATTERNS if pat.search(sentence))


# ------------------------------------------------------------------
# 便捷函数：批量裁剪（用于 recall 结果集）
# ------------------------------------------------------------------

def prune_recall_results(
    results: list,
    budget_per_item: int = 200,
    content_key: str = "content",
) -> list:
    """批量裁剪召回结果集中的 content 字段。

    用于 manager.py 的 recall() 返回前处理：每条记忆独立裁剪，
    总 token 预算 = budget_per_item * len(results)。

    Args:
        results: 召回结果列表（dict 或对象，需有 content_key 字段）
        budget_per_item: 每条记忆的字符数预算（默认 200 字符 ≈ 80 token）
        content_key: 内容字段名（默认 "content"）

    Returns:
        新列表（不修改原列表），每条记录的 content 字段已裁剪。
    """
    pruned = []
    for item in results:
        if not isinstance(item, dict):
            pruned.append(item)
            continue
        new_item = dict(item)
        raw = str(new_item.get(content_key) or "")
        new_item[content_key] = prune_for_context(raw, budget_per_item)
        pruned.append(new_item)
    return pruned
