"""Focus topic 提取（M3，上下文管理 v6 优化）。

从用户当前 query 中提取关键词，作为压缩时的 ``focus_topic`` 传给
``backend.chat.compaction``，让摘要 LLM 优先保留与该主题相关的信息。

对标 ``hermes-agent`` 的 ``focus_topic`` 参数：``compress()`` 接受一个主题
字符串，摘要时优先保留相关内容。

实现选择
--------
用 **TF 关键词提取**（中英混合），不调用 LLM：

- 零额外延迟、零额外成本 —— 压缩路径上每多一次 LLM 调用都是用户可感知的等待；
- 中文按 2-gram 切分（无分词器依赖），英文按单词切分；
- 停用词表过滤高频虚词，避免 "帮我看一下这个 bug" 提取出 "帮我/一下/这个"。

提取失败（query 为空 / 全是停用词）时返回 ``None``，调用方跳过 focus 指令，
行为与 v5 完全一致。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import List, Optional, Set

#: 英文停用词（小写匹配）
_STOPWORDS_EN: Set[str] = {
    "a", "about", "all", "also", "am", "an", "and", "any", "are", "as", "at",
    "be", "been", "but", "by", "can", "did", "do", "does", "for", "from",
    "get", "had", "has", "have", "he", "her", "him", "his", "how", "i", "if",
    "in", "into", "is", "it", "its", "just", "let", "me", "my", "no", "not",
    "of", "on", "or", "our", "out", "she", "so", "some", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "to", "up",
    "us", "very", "was", "we", "were", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your",
}

#: 中文停用词（按 2-gram 粒度过滤）
_STOPWORDS_ZH: Set[str] = {
    "这个", "那个", "帮我", "一下", "我们", "你们", "他们", "它们", "可以",
    "应该", "需要", "怎么", "什么", "为什么", "哪里", "现在", "然后", "但是",
    "因为", "所以", "如果", "已经", "还是", "或者", "以及", "对于", "关于",
    "请把", "帮我看", "看下", "看看", "怎么样", "如何",
}

#: 提取的最大关键词数
MAX_FOCUS_KEYWORDS = 3

#: 关键词最小长度（英文单词；中文 2-gram 恒为 2）
_MIN_WORD_LEN = 2

#: 英文单词（含字母数字与下划线）
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")

#: 中文字符串连续段
_CJK_RUN_RE = re.compile(r"[一-鿿]+")


def _is_numeric(token: str) -> bool:
    """纯数字 token 不是有意义的主题词。"""
    return token.isdigit()


def _tokenize(text: str) -> List[str]:
    """中英混合分词。

    中文按 2-gram 切分（无需分词器依赖），英文按单词切分并转小写。
    """
    tokens: List[str] = []
    for match in _WORD_RE.finditer(text):
        word = match.group(0).lower()
        if len(word) >= _MIN_WORD_LEN:
            tokens.append(word)

    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
            continue
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


def extract_focus_topic(
    query: Optional[str],
    max_keywords: int = MAX_FOCUS_KEYWORDS,
) -> Optional[str]:
    """从用户 query 中提取焦点主题。

    Args:
        query: 用户当前输入。可为 ``None`` 或空串。
        max_keywords: 最多返回的关键词数。

    Returns:
        形如 ``"压缩 / 缓存 / 阈值"`` 的主题串；无可用关键词时返回 ``None``。
    """
    if not query or not query.strip():
        return None

    filtered = [
        token
        for token in _tokenize(query)
        if token not in _STOPWORDS_EN
        and token not in _STOPWORDS_ZH
        and not _is_numeric(token)
    ]
    if not filtered:
        return None

    counts = Counter(filtered)
    # Counter.most_common 保证同频时按首次出现顺序，输出稳定
    keywords = [word for word, _count in counts.most_common(max_keywords)]
    if not keywords:
        return None
    return " / ".join(keywords)


__all__ = [
    "MAX_FOCUS_KEYWORDS",
    "extract_focus_topic",
]
