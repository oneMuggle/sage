"""确定性压缩底座（P1 / P1-10）。

对标 openclaw ``compaction-floor.ts`` / hermes ``_build_static_fallback_summary``
与 ``_build_anchor_index``：从被压缩段提取不依赖模型的关键信息 —— 最近
用户消息原文、类别化锚点账本（错误行 / PR 编号 / commit SHA / 路径 /
链接，每类限量 + 词频优先 + 省略如实标注）、技能调用账本、最近 assistant
回复。成功摘要后可作为附录提升保真；摘要失败时直接充当降级摘要正文。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from backend.chat.compaction_support import (
    MessageLike,
    append_file_operations,
    extract_skill_invocations,
    msg_content,
    msg_role,
)
from backend.chat.credential_redaction import redact_secrets

_FLOOR_OPEN = "<compaction-floor>"
_FLOOR_CLOSE = "</compaction-floor>"
_CONTINUATION_PREFIX = "[上下文已压缩]"

#: 类别化锚点表：(标签, 正则, 每类上限)。
#: 顺序即跨类去重的优先级；「链接」必须在「路径」的收录里胜出 ——
#: URL/spill locator 内部的路径片段由区间包含判断剔除（见 ``_anchor_lines``）。
_ANCHOR_CATEGORIES: Tuple[Tuple[str, re.Pattern[str], int], ...] = (
    (
        "错误",
        re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):[^\n]{0,120}"),
        6,
    ),
    ("编号", re.compile(r"#[0-9]{2,6}\b"), 12),
    # 7–64 位十六进制段（含 64 位 SHA-256）；两侧排除十六进制字符，
    # 避免从更长的 hex 串中间截取子串。纯字母单词 / 纯数字由
    # ``_reject_anchor`` 过滤。
    ("提交", re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{7,64}(?![0-9a-fA-F])"), 8),
    ("路径", re.compile(r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"), 15),
    ("链接", re.compile(r"(?:https?|spill)://[^\s)>\]\"'}]+"), 8),
)

#: 「提交」/「路径」类下标（收录过滤用，顺序与上表一致）
_COMMIT_CATEGORY_INDEX = 2
_PATH_CATEGORY_INDEX = 3

#: 「编号」类下标（审计用）
_NUMBER_CATEGORY_INDEX = 1

#: 「链接」类在 ``_ANCHOR_CATEGORIES`` 中的下标（路径区间剔除用）
_LINK_CATEGORY_INDEX = len(_ANCHOR_CATEGORIES) - 1

#: 摘要审计使用的锚点类别（编号/提交/路径/链接；错误行与技能账本不参与
#: ——错误长句逐字要求过严，容易误报）
_AUDIT_CATEGORY_INDICES: Tuple[int, ...] = (
    _NUMBER_CATEGORY_INDEX,
    _COMMIT_CATEGORY_INDEX,
    _PATH_CATEGORY_INDEX,
    _LINK_CATEGORY_INDEX,
)
#: 审计每类最多条数 / 总条数上限 / 单条字符上限
_AUDIT_CATEGORY_CAP = 4
_AUDIT_TOKEN_MAX_CHARS = 120

#: 技能调用账本的字符预算（与锚点预算分开计）
_SKILL_LEDGER_BUDGET_CHARS = 240
#: 降级摘要携带旧摘要正文的字符上限（P0）
_PREVIOUS_SUMMARY_BUDGET_CHARS = 4000
#: 技能账本小节标题（如实标注含失败尝试：账本只从 tool_calls 确定性
#: 收割，不配对执行结果）
_SKILL_LEDGER_HEADING = (
    "## 本段历史调用过的技能（含未成功尝试；如需继续可用 skill 工具按名称重新加载）"
)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clip_plain(text: str, limit: int) -> str:
    """按字符上限裁剪纯文本（保留首部，附省略号）。"""
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def strip_compaction_floor(text: str) -> str:
    """从摘要正文中剥离 ``<compaction-floor>`` 块（P0）。

    旧 floor 是机器生成的保留信息，不是 LLM 摘要内容；增量压缩时若把它
    当素材会一层层滚雪球。无闭合标签时从开标记处截断。
    """
    open_index = text.find(_FLOOR_OPEN)
    if open_index == -1:
        return text.strip()
    close_index = text.find(_FLOOR_CLOSE, open_index + len(_FLOOR_OPEN))
    if close_index == -1:
        return text[:open_index].strip()
    return (
        text[:open_index] + text[close_index + len(_FLOOR_CLOSE) :]
    ).strip()


def _recent_user_lines(
    messages: Sequence[MessageLike], max_users: int, budget: int
) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "user":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 400)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= max_users:
            break
    return list(reversed(lines))


def _reject_anchor(index: int, token: str) -> bool:
    """类别收录过滤：剔除"正则形状对、语义是噪声"的 token。

    - 「提交」：须同时含数字与 a–f 字母 —— 纯数字（时间戳）与纯字母
      单词（acceded / effaced）都不是 commit SHA；
    - 「路径」：末段须含扩展名 —— 排除 TCP/IP、either/or、1/2、
      2026/12/08 这类斜杠短语（无扩展名的目录路径随同舍弃，属可接受
      的精度取舍）。
    """
    if index == _COMMIT_CATEGORY_INDEX:
        has_digit = any(ch.isdigit() for ch in token)
        has_letter = any("a" <= ch <= "f" for ch in token)
        return not (has_digit and has_letter)
    if index == _PATH_CATEGORY_INDEX:
        return "." not in token.rsplit("/", 1)[-1]
    return False


def _anchor_stats(
    messages: Sequence[MessageLike],
) -> List[Dict[str, List[int]]]:
    """各类别锚点的出现统计：``{token: [count, last_seen_ordinal]}``。

    链接区间优先：URL/spill locator 内部的片段归「链接」，不以其他类别
    重复列出（各类 token 形状互斥，不存在同 token 跨类）。
    """
    stats: List[Dict[str, List[int]]] = [{} for _ in _ANCHOR_CATEGORIES]
    link_pattern = _ANCHOR_CATEGORIES[_LINK_CATEGORY_INDEX][1]
    ordinal = 0
    for msg in messages:
        content = msg_content(msg)
        if not content:
            continue
        # 链接区间：其内部的片段归「链接」，不以其他类别重复列出
        link_spans = [match.span() for match in link_pattern.finditer(content)]
        for index, (_label, pattern, _cap) in enumerate(_ANCHOR_CATEGORIES):
            for match in pattern.finditer(content):
                if index != _LINK_CATEGORY_INDEX and any(
                    match.start() >= start and match.end() <= end
                    for start, end in link_spans
                ):
                    continue
                ordinal += 1
                token = match.group(0).strip().rstrip(".,;:)}]")
                if not token or _reject_anchor(index, token):
                    continue
                entry = stats[index].get(token)
                if entry is None:
                    stats[index][token] = [1, ordinal]
                else:
                    entry[0] += 1
                    entry[1] = ordinal
    return stats


def _anchor_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    """类别化锚点账本：每类限量 + 词频优先 + 省略如实标注。

    对标 hermes ``_build_anchor_index``：摘要模型会把 SHA、编号、错误串
    这类"针尖事实"改写丢失，而这些恰恰是后续操作要逐字引用的。统计口径：
    每类内按 ``(-count, -last_seen)`` 排序（反复引用者优先，近期出现
    决胜）；渲染重复次数 ``(xN)``；被每类上限或总预算截断的条目**如实
    标注条数**，不让模型把"未列出"误读为"不存在"（与 P1-7 偏差公告同理）。

    跨类去重由"链接区间优先"承担：URL/spill locator 内部的片段归「链接」，
    收录时按区间包含剔除（各类 token 形状互斥，不存在同 token 跨类）。
    """
    stats = _anchor_stats(messages)

    lines: List[str] = []
    used = 0
    for index, (label, _pattern, cap) in enumerate(_ANCHOR_CATEGORIES):
        ranked = sorted(
            stats[index].items(), key=lambda item: (-item[1][0], -item[1][1])
        )
        emitted = 0
        omitted = 0
        for token, (count, _last) in ranked:
            if emitted >= cap:
                omitted += 1
                continue
            display = token if count <= 1 else f"{token} (x{count})"
            line = f"- {label}: {display}"
            # 预算按段落实际字节计：行首（非首行）还占一个换行符
            cost = len(line) + (1 if lines else 0)
            if used + cost > budget:
                omitted += 1
                continue
            lines.append(line)
            used += cost
            emitted += 1
        if omitted:
            # 省略标注是契约的一部分（不让"未列出"被误读为"不存在"），
            # 超出预算也照样保留 —— 每类仅 ~25 字符，代价可忽略。
            note = f"- {label}:（另有 {omitted} 条同类锚点未列出）"
            lines.append(note)
            used += len(note) + (1 if len(lines) > 1 else 0)
    return lines


def anchor_tokens_for_audit(
    messages: Sequence[MessageLike], limit: int = 10
) -> List[str]:
    """审计用关键标识符（编号/提交/路径/链接；不含错误长句与技能账本）。

    类内按 ``(-count, -last_seen)`` 排序；每类最多 4 条、总条数不超过
    ``limit``、单条 ≤120 字符。摘要审计要求这些 token 在 LLM 摘要中逐字
    出现（对标 openclaw ``compaction-safeguard-quality`` 的标识符覆盖）。
    """
    stats = _anchor_stats(messages)
    tokens: List[str] = []
    for index in _AUDIT_CATEGORY_INDICES:
        ranked = sorted(
            stats[index].items(), key=lambda item: (-item[1][0], -item[1][1])
        )
        for token, _entry in ranked[:_AUDIT_CATEGORY_CAP]:
            if len(token) > _AUDIT_TOKEN_MAX_CHARS or token in tokens:
                continue
            tokens.append(token)
            if len(tokens) >= limit:
                return tokens
    return tokens


def _skill_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    """技能调用账本（ghost-skill 保留侧）：被压缩段用过的技能名。

    截断被预算截掉的名字同样如实标注条数（标题暗示"本段用过什么"，
    静默缺失会被模型误读为"没调用过"）。
    """
    names = extract_skill_invocations(messages)
    lines: List[str] = []
    used = 0
    omitted = 0
    for index, name in enumerate(names):
        line = "- " + name
        cost = len(line) + (1 if lines else 0)
        if used + cost > budget:
            omitted = len(names) - index
            break
        lines.append(line)
        used += cost
    if omitted:
        lines.append(f"- （另有 {omitted} 个技能调用未列出）")
    return lines


def _recent_assistant_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "assistant":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 200)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= 2:
            break
    return list(reversed(lines))


def build_compaction_floor(
    messages: Sequence[MessageLike],
    *,
    user_budget_chars: int = 1200,
    max_users: int = 3,
    identifier_budget_chars: int = 600,
    assistant_budget_chars: int = 400,
) -> str:
    """返回 ``<compaction-floor>`` 块；无内容时返回空串。"""
    sections: List[str] = []
    users = _recent_user_lines(messages, max_users, user_budget_chars)
    if users:
        sections.append("## 最近用户请求（逐字）\n" + "\n".join(users))
    anchors = _anchor_lines(messages, identifier_budget_chars)
    if anchors:
        sections.append(
            "## 关键锚点（确定性提取，逐字引用）\n" + "\n".join(anchors)
        )
    skills = _skill_lines(messages, _SKILL_LEDGER_BUDGET_CHARS)
    if skills:
        sections.append(_SKILL_LEDGER_HEADING + "\n" + "\n".join(skills))
    assistant = _recent_assistant_lines(messages, assistant_budget_chars)
    if assistant:
        sections.append("## 最近回复\n" + "\n".join(assistant))
    if not sections:
        return ""
    return redact_secrets(
        _FLOOR_OPEN + "\n" + "\n".join(sections) + "\n" + _FLOOR_CLOSE
    )


def floor_summary_content(
    messages: Sequence[MessageLike],
    previous_summary: Optional[str] = None,
) -> str:
    """降级摘要正文：续接前缀 + 旧摘要（可选）+ floor + 文件操作清单。

    P0: LLM 摘要失败时不再丢弃旧摘要正文——多代压缩失败会逐层丢历史
    prose；把上一份摘要（已剥 floor/文件操作）以独立小节携带回来。
    """
    body = "[上下文已压缩（摘要模型不可用，以下为确定性保留信息）]"
    if previous_summary and previous_summary.strip():
        body += (
            "\n\n## 上次摘要\n"
            + _clip_plain(previous_summary, _PREVIOUS_SUMMARY_BUDGET_CHARS)
        )
    floor = build_compaction_floor(messages)
    if floor:
        body = body + "\n\n" + floor
    body = append_file_operations(body, messages)
    return redact_secrets(body)


__all__ = [
    "anchor_tokens_for_audit",
    "build_compaction_floor",
    "floor_summary_content",
    "strip_compaction_floor",
]
