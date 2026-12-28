"""上下文分类明细估算 + provider 实报校准 (backend/chat/context_breakdown.py)。

ContextMeter 此前只显示 `上一轮 prompt_tokens / 窗口` 一个总数——provider
不返回 prompt 构成拆分,明细只能在**请求装配完成后、发送前**对最终
payload（messages + tools）按类别估算,响应回来后按实报 ``prompt_tokens``
比例校准（各块估算和缩放到实报总数,最大余数法保证逐类相加恰等于总数）。

类别口径（按转换后的请求消息体识别,天然覆盖 run_loop 每次迭代的实时构成,
含工具往返）:

- ``tools``            工具 schema 定义（OpenAI function 格式整包序列化）
- ``system``           头部 system 消息（扣除技能清单块）
- ``skills``           头部 system 内的 ``<available-skills>`` 块
- ``dynamic_context``  非头部的 system 消息（环境/记忆/附件/项目上下文等
                       经 trailing_system / attachment_block 注入的易变块）
- ``history_user``     历史 user 消息（最后一条 user 之前的全部）
- ``history_assistant``历史 assistant 消息（含 tool_calls 参数——旧估算器
                       漏算的部分）
- ``history_tool``     tool 角色消息（工具结果）
- ``current_input``    最后一条 user 消息（本轮输入;agent 循环后续迭代
                       中它仍是"本轮"的锚点）

估算口径复用 ``backend.chat.token_estimator.estimate_tokens``（校准后的
中英混合估算：中文 0.7 tok/字、其余 3.5 字符≈1 token）,与压缩/截断同一
口径;多模态图片部分按固定常数计。校准
后 ``categories`` 之和恰等于 provider 实报 prompt_tokens,残差体现在各类
放大系数上而非独立桶。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from backend.chat.token_estimator import (
    estimate_media_part_tokens,
    estimate_tokens,
)

#: 技能清单块标记（与 backend.chat.env_context.build_skills_block 对齐）
_SKILLS_OPEN = "<available-skills>"
_SKILLS_CLOSE = "</available-skills>"
#: 技能清单条目行："- /name：description" 或仅名字的 "- /name"（清单被预算截断
#: 时有条目只留名字；比 context_sources._SKILL_ITEM_RE 更宽，后者只认带描述的）
_SKILL_LINE_RE = re.compile(r"^- /(?P<name>[^\s:：]+)(?:[:：]|$)")

#: 类别内条目明细上限（ZCode context-composition：top-N 名字+大小，不给正文）
MAX_CATEGORY_ITEMS = 20
#: 单条条目名最大长度（超长截断，防止把大段文本带进快照）
MAX_ITEM_NAME_CHARS = 200

#: 每条消息的角色/分隔符等结构开销（启发式常数,校准吸收误差）
_MSG_OVERHEAD_TOKENS = 4

#: 单张多模态图片的估算 token 回退值（P2-F：优先按维度计价，
#: 见 token_estimator.estimate_media_part_tokens；无法解析尺寸时用它）

#: 明细类别的展示顺序（前端堆叠条按此序渲染）
CATEGORY_ORDER = (
    "tools",
    "system",
    "skills",
    "dynamic_context",
    "current_input",
    "history_tool",
    "history_assistant",
    "history_user",
)


def _content_tokens(content: Any) -> int:
    """消息 content 的估算 token——str 或多模态 parts 列表。

    P2-F：媒体 part（``image_url`` / ``image`` / ``input_image`` / ``video``）
    统一走 ``estimate_media_part_tokens``（维度化，失败回退 1000），与
    ``token_estimator.estimate_messages_tokens`` 同口径。
    """
    if content is None:
        return 0
    if isinstance(content, str):
        return estimate_tokens(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if not isinstance(part, dict):
                continue
            media_tokens = estimate_media_part_tokens(part)
            if media_tokens:
                total += media_tokens
                continue
            if part.get("type") == "text":
                total += estimate_tokens(str(part.get("text") or ""))
            else:
                total += estimate_tokens(json.dumps(part, ensure_ascii=False, default=str))
        return total
    return estimate_tokens(str(content))


def _split_skills(system_text: str) -> tuple:
    """从头部 system 文本中拆出技能清单块,返回 (基础部分 token, 技能部分 token)。"""
    start = system_text.find(_SKILLS_OPEN)
    if start < 0:
        return estimate_tokens(system_text), 0
    end = system_text.find(_SKILLS_CLOSE, start)
    end = len(system_text) if end < 0 else end + len(_SKILLS_CLOSE)
    skills_tokens = estimate_tokens(system_text[start:end])
    base_tokens = estimate_tokens(system_text[:start] + system_text[end:])
    return base_tokens, skills_tokens


def _msg_field(msg: Dict[str, Any], key: str) -> Any:
    if isinstance(msg, dict):
        return msg.get(key)
    return getattr(msg, key, None)


def _truncate_item_name(name: str) -> str:
    return name if len(name) <= MAX_ITEM_NAME_CHARS else name[:MAX_ITEM_NAME_CHARS]


def _sort_and_cap(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items.sort(key=lambda item: item["tokens"], reverse=True)
    return items[:MAX_CATEGORY_ITEMS]


def _tool_items(tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """逐工具 schema 序列化估算 token（「工具定义」类别的条目级构成）。"""
    items: List[Dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str((fn or {}).get("name") or "").strip()
        if not name:
            continue
        tokens = estimate_tokens(json.dumps(tool, ensure_ascii=False, default=str))
        items.append({"name": _truncate_item_name(name), "tokens": tokens})
    return _sort_and_cap(items)


def _skill_items(system_text: str) -> List[Dict[str, Any]]:
    """从头部 system 的 ``<available-skills>`` 块按条目行切出技能名 + 估算 token。"""
    start = system_text.find(_SKILLS_OPEN)
    if start < 0:
        return []
    end = system_text.find(_SKILLS_CLOSE, start)
    block = system_text[start : (end if end >= 0 else len(system_text))]
    items: List[Dict[str, Any]] = []
    current_name: Optional[str] = None
    current_lines: List[str] = []

    def _flush() -> None:
        if current_name is not None:
            items.append(
                {
                    "name": _truncate_item_name(current_name),
                    "tokens": estimate_tokens("\n".join(current_lines)),
                }
            )

    for line in block.splitlines():
        match = _SKILL_LINE_RE.match(line)
        if match:
            _flush()
            current_name = match.group("name")
            current_lines = [line]
        elif current_name is not None:
            current_lines.append(line)
    _flush()
    return _sort_and_cap(items)


def compute_category_items(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """类别的条目级构成（ZCode context-composition items 风格）：名字 + 估算 token。

    只覆盖可稳定拆名的类别：``tools``（逐工具 schema）与 ``skills``（头部
    system 的技能清单条目行）。只给名字和大小，不带正文；空类别不出键。
    """
    items: Dict[str, List[Dict[str, Any]]] = {}
    tool_items = _tool_items(tools)
    if tool_items:
        items["tools"] = tool_items
    for msg in messages or []:
        if _msg_field(msg, "role") == "system":
            skill_items = _skill_items(str(_msg_field(msg, "content") or ""))
            if skill_items:
                items["skills"] = skill_items
            break
    return items


def compute_context_breakdown(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, int]:
    """对最终请求 payload 按类别估算 token 数。

    Args:
        messages: **转换后**（``LLMClient._convert_messages`` 出口）的请求消息
            列表——role/content/tool_calls 形态。
        tools: OpenAI function 格式的工具 schema 列表。

    Returns:
        ``{类别: 估算 token}``,类别键见 ``CATEGORY_ORDER``;无内容的类别为 0。
    """
    buckets: Dict[str, int] = {key: 0 for key in CATEGORY_ORDER}

    # tools:整个 schema 序列化估算（名字+描述+参数定义都要进 prompt）
    if tools:
        buckets["tools"] += estimate_tokens(
            json.dumps(tools, ensure_ascii=False, default=str)
        )

    # 定位最后一条 user 消息 = current_input 锚点
    last_user_index = -1
    for i, msg in enumerate(messages):
        if _msg_field(msg, "role") == "user":
            last_user_index = i

    first_system_seen = False
    for i, msg in enumerate(messages):
        role = _msg_field(msg, "role")
        overhead = _MSG_OVERHEAD_TOKENS
        cost = _content_tokens(_msg_field(msg, "content")) + overhead
        # assistant 的 tool_calls 参数同样占 context（旧口径漏算）
        tool_calls = _msg_field(msg, "tool_calls")
        if tool_calls:
            cost += estimate_tokens(json.dumps(tool_calls, ensure_ascii=False, default=str))

        if role == "system":
            if not first_system_seen:
                first_system_seen = True
                base, skills = _split_skills(str(_msg_field(msg, "content") or ""))
                buckets["system"] += base
                buckets["skills"] += skills
            else:
                buckets["dynamic_context"] += cost
        elif role == "tool":
            buckets["history_tool"] += cost
        elif role == "user":
            if i == last_user_index:
                buckets["current_input"] += cost
            else:
                buckets["history_user"] += cost
        else:  # assistant 及其余角色
            buckets["history_assistant"] += cost

    return buckets


def calibrate_breakdown(
    breakdown: Dict[str, int], actual_prompt_tokens: int
) -> Dict[str, int]:
    """把各类估算按 provider 实报 prompt_tokens 等比校准（最大余数法）。

    估算总和为 0 或实报值非正时原样返回（无从校准）。返回的字典各类之和
    恰等于 ``actual_prompt_tokens``。
    """
    est_total = sum(breakdown.values())
    if est_total <= 0 or actual_prompt_tokens <= 0:
        return dict(breakdown)

    scale = actual_prompt_tokens / est_total
    floored: Dict[str, int] = {}
    remainders: List[tuple] = []
    for key, est in breakdown.items():
        exact = est * scale
        base = int(exact)
        floored[key] = base
        remainders.append((exact - base, est, key))

    allocated = sum(floored.values())
    leftover = actual_prompt_tokens - allocated
    # 余数从大到小补齐;并列时估算值大的类别优先
    for _, _, key in sorted(remainders, key=lambda r: (-r[0], -r[1])):
        if leftover <= 0:
            break
        floored[key] += 1
        leftover -= 1
    return floored


#: 输出侧预留默认值——与 ``LLMConfig.max_tokens`` 默认一致 (4096)。
DEFAULT_OUTPUT_RESERVE_TOKENS = 4096


def measure_request_reserve(
    system_content: str,
    *,
    attachment_block: Optional[str] = None,
    trailing_system: Optional[str] = None,
    user_content: Any = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    output_reserve: int = DEFAULT_OUTPUT_RESERVE_TOKENS,
) -> int:
    """实测本轮请求的**非历史**开销（token）。

    ``history_token_budget`` 的预留位不再是拍脑袋的 16384：system/附件/
    动态上下文/本轮输入/工具 schema 按实际大小估算，另加输出预算
    ``output_reserve``。调用方（legacy producer）在截断历史之前即可算出,
    因为这些部分都不依赖历史。
    """
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system_content}]
    if attachment_block:
        messages.append({"role": "system", "content": attachment_block})
    if trailing_system:
        messages.append({"role": "system", "content": trailing_system})
    if user_content:
        messages.append({"role": "user", "content": user_content})
    total = sum(compute_context_breakdown(messages, tools).values())
    return int(total) + max(0, int(output_reserve))


def build_breakdown_snapshot(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]],
    actual_prompt_tokens: Optional[int],
) -> Dict[str, Any]:
    """一步产出可落库的明细快照。

    ``actual_prompt_tokens`` 为 provider 实报值（若有）——传入时各类校准到
    实报总数;为 None/0 时保留原始估算并标记 ``calibrated: false``。
    """
    estimate = compute_context_breakdown(messages, tools)
    est_total = sum(estimate.values())
    categories = estimate
    calibrated = False
    if actual_prompt_tokens and actual_prompt_tokens > 0:
        categories = calibrate_breakdown(estimate, int(actual_prompt_tokens))
        calibrated = True
    snapshot: Dict[str, Any] = {
        "categories": categories,
        "estimated_total": est_total,
        "prompt_tokens": int(actual_prompt_tokens or 0) or None,
        "calibrated": calibrated,
    }
    scale = (float(actual_prompt_tokens) / est_total) if calibrated and est_total else 1.0
    # P4-T1: 类别内条目明细（工具/技能名+大小，按校准系数等比缩放）；增强信息，失败只省略该字段。
    try:
        items = compute_category_items(messages, tools)
        if items and scale != 1.0:
            items = {
                category: [
                    {**item, "tokens": int(round(item["tokens"] * scale))}
                    for item in entries
                ]
                for category, entries in items.items()
            }
        if items:
            snapshot["items"] = items
    except Exception:  # noqa: BLE001 — 条目明细失败不影响分类快照
        logging.getLogger(__name__).debug("context items breakdown skipped", exc_info=True)
    # UX-IA Round 2: 本轮注入上下文的来源明细（SAGE.md / 项目 / 记忆 / 附件…）。
    # 增强信息，失败只省略该字段，不影响分类明细。
    try:
        from backend.chat.context_sources import compute_context_sources

        snapshot["sources"] = compute_context_sources(messages, scale)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug("context_sources breakdown skipped", exc_info=True)
    return snapshot


__all__ = [
    "CATEGORY_ORDER",
    "DEFAULT_OUTPUT_RESERVE_TOKENS",
    "MAX_CATEGORY_ITEMS",
    "MAX_ITEM_NAME_CHARS",
    "build_breakdown_snapshot",
    "calibrate_breakdown",
    "compute_category_items",
    "compute_context_breakdown",
    "measure_request_reserve",
]
