# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""跨轮工具轨迹回放（上下文管理 · 工具步骤投影）。

背景
----
producer 在 STEP_DONE 时把一次 ReAct 迭代的 assistant 工具调用整行落盘
（``messages.tool_calls`` JSON：``[{id, name, args, result}]``；
``session_events.message.appended`` 同 payload 双写）。但历史投影
（``history_context.db_rows_to_history`` / ``event_projection.events_to_history``）
此前把带 ``tool_calls`` 的行整体跳过 —— run 内上下文完整，跨轮只剩纯文本
回复（中途失败则完全失忆）。本模块把步骤行展开为 OpenAI 兼容消息序列，
供两条投影共用（parity 契约）：

    [assistant(content, tool_calls=[{id, type, function: {name, arguments}}]),
     tool(tool_call_id=id, content=result), ...]

对标 /home/fz/project/agent 全部参考实现（DSH / opencode / ZCode / hermes /
pi / minimax / claw-code / openclaw）：工具轨迹全量持久化并跨轮回放，增长
交给压缩/裁剪层治理。

开关与上限
----------
- ``SAGE_REPLAY_TOOL_STEPS``：总开关，默认开启；``0/false/off/no`` 回滚旧
  行为（带 tool_calls 的行跳过）。
- ``SAGE_REPLAY_TOOL_RESULT_CHARS``：单个结果字符上限，默认 2000（超出保留
  头部 75% + 尾部 25% + 截断标记）；``<=0`` 不截断；正值下限 100。
- ``SAGE_REPLAY_TOOL_AGING``：按龄降级开关，默认开启；关闭后所有轮龄都用
  基础上限。轮龄 = 该步骤行之后的 user 消息条数（age 0 为最近一轮）：
  age 1 折半、age ≥ 2 取 1/5（下限 100 字），老结果截断用独立标记
  ``早期工具结果已降级``。

失败语义
--------
对数据库保持纯净、永不抛错（历史注入是 best-effort 增强）：
- JSON 解析失败 / 形状非法按"无可用工具调用"处理；
- 无 result 的调用（未配对）从回放中丢弃（OpenAI 兼容端点要求每个
  tool_call 都有对应结果）；
- 行内没有任何配对调用时退化为纯文本消息（content 非空）或整行跳过。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

#: 总开关（默认开）。取值 0/false/off/no 关闭 → 投影恢复"跳过带 tool_calls 行"。
ENV_REPLAY_TOOL_STEPS = "SAGE_REPLAY_TOOL_STEPS"

#: 单个工具结果回放的字符上限（默认 2000）。
ENV_REPLAY_TOOL_RESULT_CHARS = "SAGE_REPLAY_TOOL_RESULT_CHARS"

#: 按龄降级开关（默认开）。关闭 → 所有轮龄都用基础上限。
ENV_REPLAY_TOOL_AGING = "SAGE_REPLAY_TOOL_AGING"

DEFAULT_REPLAY_TOOL_RESULT_CHARS = 2000

#: 正值上限的下限（env 显式给过小的正值时兜底，避免产物不可读）。
_MIN_REPLAY_TOOL_RESULT_CHARS = 100

#: 按龄降级档位除数：age 1 折半、age ≥ 2 取 1/5（不低于 _MIN_AGED_CAP）。
_AGE1_DIVISOR = 2
_AGE2_DIVISOR = 5
_MIN_AGED_CAP = 100

#: 截断时头部保留比例（尾部占 1 - ratio）。
_HEAD_RATIO = 0.75

_FALSY = ("0", "false", "off", "no")


def replay_tool_steps_enabled() -> bool:
    """跨轮工具轨迹回放总开关（默认开启，env 可关）。"""
    raw = os.environ.get(ENV_REPLAY_TOOL_STEPS)
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in _FALSY


def resolve_replay_tool_result_chars() -> int:
    """单个工具结果回放的字符上限（env > 默认）。

    返回 0 表示不截断（env 显式 ``<=0``）；正值下限
    ``_MIN_REPLAY_TOOL_RESULT_CHARS``；非法值告警并回退默认。
    """
    raw = os.environ.get(ENV_REPLAY_TOOL_RESULT_CHARS, "").strip()
    if not raw:
        return DEFAULT_REPLAY_TOOL_RESULT_CHARS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "%s=%r 不是合法整数，回退默认 %d",
            ENV_REPLAY_TOOL_RESULT_CHARS,
            raw,
            DEFAULT_REPLAY_TOOL_RESULT_CHARS,
        )
        return DEFAULT_REPLAY_TOOL_RESULT_CHARS
    if value <= 0:
        return 0
    return max(_MIN_REPLAY_TOOL_RESULT_CHARS, value)


def replay_tool_aging_enabled() -> bool:
    """按龄降级开关（默认开启，env 可关）。"""
    raw = os.environ.get(ENV_REPLAY_TOOL_AGING)
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in _FALSY


def replay_cap_for_age(base_cap: int, age: int) -> int:
    """按轮龄推导单结果字符上限（age = 该步骤行之后的 user 消息条数）。

    ``base_cap <= 0``（不截断）→ 0；``age <= 0`` 或 aging 关闭 → base_cap；
    age 1 → base_cap // 2；age ≥ 2 → base_cap // 5；降级档下限
    ``_MIN_AGED_CAP`` 且不超过 base_cap。
    """
    if base_cap <= 0:
        return 0
    if age <= 0 or not replay_tool_aging_enabled():
        return base_cap
    divisor = _AGE1_DIVISOR if age == 1 else _AGE2_DIVISOR
    return max(base_cap // divisor, min(base_cap, _MIN_AGED_CAP))


def compute_step_ages(entries: Sequence[Tuple[str, bool]]) -> List[int]:
    """计算每个 tool_step 条目的轮龄（其后 user 消息条数），按出现顺序返回。

    entries: 过滤后投影序列的 ``(role, is_tool_step)`` 列表（顺序即投影序）。
    两条投影须以等价序列调用（parity 契约）。
    """
    ages: List[int] = []
    users_after = 0
    for role, is_step in reversed(entries):
        if role == "user":
            users_after += 1
        elif is_step:
            ages.append(users_after)
    ages.reverse()
    return ages


def _parse_raw_calls(raw: Any) -> List[Dict[str, Any]]:
    """tool_calls 列 / 事件 payload → list[dict]（任何失败返回 []）。"""
    if not raw:
        return []
    data: Any = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _call_fields(
    item: Dict[str, Any], index: int, step_index: int = 0
) -> Optional[Dict[str, Any]]:
    """归一化单个调用为 ``{id, name, args, result}``；name 缺失返回 None。

    兼容两种持久化形状：
    - Sage 现行：``{id, name, args, result}``；
    - OpenAI 风格：``{id, type, function: {name, arguments}}``（+ 可选 result）。
    缺失 id 时合成确定性配对 id（带步序号防跨行碰撞；两条投影同序遍历
    同数据 → parity 成立）。
    """
    fn = item.get("function")
    if isinstance(fn, dict):
        name = fn.get("name")
        args = fn.get("arguments")
    else:
        name = item.get("name")
        args = item.get("args")
    if name is None or not str(name).strip():
        return None
    call_id = item.get("id")
    call_id_str = (
        str(call_id)
        if call_id not in (None, "")
        else f"replay-call-{step_index}-{index}"
    )
    return {
        "id": call_id_str,
        "name": str(name),
        "args": args,
        "result": item.get("result"),
    }


def _result_text(result: Any) -> Optional[str]:
    """结果归一为字符串；None 表示未配对（调用将被丢弃）。"""
    if result is None:
        return None
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        return str(result)


def _cap_result_text(text: str, max_chars: int, aged: bool = False) -> str:
    """按字符上限截断结果：头 75% + 尾 25% + 截断标记。

    含截断标记在内的总长不超过 ``max_chars``；0/负 = 不截断。
    ``aged=True``（按龄降级截断）时用独立标记措辞。
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    label = "早期工具结果已降级" if aged else "工具结果已截断"
    marker = f"\n…[{label}：原长 {len(text)} 字符]…\n"
    keep = max_chars - len(marker)
    if keep <= 0:
        return text[:max_chars]
    head_len = int(keep * _HEAD_RATIO)
    tail_len = keep - head_len
    if tail_len <= 0:
        return text[:head_len] + marker
    return text[:head_len] + marker + text[-tail_len:]


def _arguments_text(args: Any) -> str:
    """调用参数序列化为 JSON 字符串（OpenAI 兼容端点要求 arguments 为串）。"""
    if isinstance(args, str):
        return args
    try:
        return json.dumps(
            args if args is not None else {}, ensure_ascii=False, default=str
        )
    except (TypeError, ValueError, RecursionError):
        return "{}"


def _unique_call_id(call_id: str, seen_ids: Set[str]) -> str:
    """全局唯一化 call id：冲突时追加 ``~N`` 后缀。

    ``find_balanced_cut`` 按 id **集合**配对，重复 id 会让后一个块的调用
    被前一个块的结果"误判满足" → 截断可留下孤儿 tool 消息（API 400）。
    """
    if call_id not in seen_ids:
        seen_ids.add(call_id)
        return call_id
    suffix = 2
    while f"{call_id}~{suffix}" in seen_ids:
        suffix += 1
    unique = f"{call_id}~{suffix}"
    seen_ids.add(unique)
    return unique


def replay_tool_step(
    content: Optional[str],
    raw_tool_calls: Any,
    *,
    max_result_chars: Optional[int] = None,
    step_index: int = 0,
    seen_ids: Optional[Set[str]] = None,
    aged: bool = False,
) -> List[Dict[str, Any]]:
    """一条 assistant 步骤行 → OpenAI 兼容消息序列（永不抛错）。

    Args:
        step_index: 步骤行序号（缺失 id 时的合成 id 带此序号，防跨行碰撞）。
        seen_ids: 跨行共享的 call id 集合；传入时对重复 id 去重（部分
            provider 每响应复用 ``call_0`` 之类）。两条投影需以等价顺序
            传入同一状态以保持 parity。
        aged: 是否为早期轮次（按龄降级；截断标记措辞区分）。

    Returns:
        有配对调用：``[assistant(tool_calls), tool, tool, ...]``；
        无配对调用：``content`` 非空 → ``[assistant(content)]``，否则 ``[]``。
    """
    content_text = "" if content is None else str(content)
    items = _parse_raw_calls(raw_tool_calls)
    if not items:
        return (
            [{"role": "assistant", "content": content_text}]
            if content_text.strip()
            else []
        )

    if max_result_chars is None:
        max_result_chars = resolve_replay_tool_result_chars()

    paired: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        fields = _call_fields(item, idx, step_index)
        if fields is None:
            continue
        result_text = _result_text(fields.get("result"))
        if result_text is None:
            continue  # 未配对调用：丢弃
        if seen_ids is not None:
            fields["id"] = _unique_call_id(fields["id"], seen_ids)
        fields["result_text"] = result_text
        paired.append(fields)

    if not paired:
        return (
            [{"role": "assistant", "content": content_text}]
            if content_text.strip()
            else []
        )

    assistant_tool_calls: List[Dict[str, Any]] = []
    tool_messages: List[Dict[str, Any]] = []
    for fields in paired:
        assistant_tool_calls.append(
            {
                "id": fields["id"],
                "type": "function",
                "function": {
                    "name": fields["name"],
                    "arguments": _arguments_text(fields.get("args")),
                },
            }
        )
        tool_messages.append(
            {
                "role": "tool",
                "tool_call_id": fields["id"],
                "content": _cap_result_text(
                    fields["result_text"], max_result_chars, aged
                ),
            }
        )
    messages: List[Dict[str, Any]] = [
        {
            "role": "assistant",
            "content": content_text,
            "tool_calls": assistant_tool_calls,
        }
    ]
    messages.extend(tool_messages)
    return messages


__all__ = [
    "DEFAULT_REPLAY_TOOL_RESULT_CHARS",
    "ENV_REPLAY_TOOL_AGING",
    "ENV_REPLAY_TOOL_RESULT_CHARS",
    "ENV_REPLAY_TOOL_STEPS",
    "compute_step_ages",
    "replay_cap_for_age",
    "replay_tool_aging_enabled",
    "replay_tool_step",
    "replay_tool_steps_enabled",
    "resolve_replay_tool_result_chars",
]
