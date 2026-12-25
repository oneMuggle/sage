# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""会话历史 → LLM 请求消息（对标增强第二轮 L1，docs/plans/2026-09-06-parity-round2）。

此前 legacy ``/chat/stream`` producer 每次只组装 ``[system, attachments?, user]``
交给 ``run_loop``，持久化历史完全不进 LLM 请求 —— 用户第二条消息起 agent
"失忆"，自动压缩只惠及存储/UI，不省每轮 token（legacy_routes._maybe_auto_compact_session
的"已知限制"注释）。本模块补上缺失的一环：

- ``db_rows_to_history``: 把 MessageRepository 的行转成 OpenAI 兼容请求消息
  （仅 user/assistant，剥离 reasoning_content / 空 / tool 行）；
- ``truncate_history``: 按 token 预算从最旧开始丢，保序保最近；
- ``build_request_messages``: producer 一次性组装
  ``[system, attachments?, *history, 省略说明?, trailing_system?, user]``。

对数据库保持纯净：所有函数只接收行对象 / dict，不触碰 SQLite；LLM 调用
为零（历史复用已落盘内容，不二次摘要）——压缩仍由 M4 自动压缩负责。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.chat.compaction import estimate_messages_tokens
from backend.chat.context_budget_model import (
    DEFAULT_COMPACT_THRESHOLD_TOKENS,
    resolve_history_budget,
)
from backend.chat.tool_pairing import find_balanced_cut
from backend.chat.tool_trace_replay import (
    compute_step_ages,
    replay_cap_for_age,
    replay_tool_aging_enabled,
    replay_tool_step,
    replay_tool_steps_enabled,
    resolve_replay_tool_result_chars,
)

logger = logging.getLogger(__name__)

#: 进入请求的历史角色白名单 —— legacy 流式路径只落盘 user / assistant /
#: 压缩续接（assistant）三类行；tool 角色行不存在（工具结果内嵌在
#: assistant 步骤行的 ``tool_calls`` JSON 里）防御性跳过。
#: 带 ``tool_calls`` 的 assistant 行：跨轮工具轨迹回放（2026-12-25）——
#: 展开为 assistant(tool_calls) + tool 消息序列（``tool_trace_replay``）；
#: ``SAGE_REPLAY_TOOL_STEPS=0`` 时回退旧行为（整行跳过）。
_HISTORY_ROLES = ("user", "assistant")

# 历史预算公式统一由 ``backend.chat.context_budget_model`` 提供（P1-5）。

#: 截断发生时注入的说明（透明原则：让模型知道开头不完整）。
#: P1-7：**放在尾部易变区**（历史之后），不拼进头部 system —— 省略条数每轮
#: 不同，拼进头部会让头部 system 逐字节变化 → prompt cache 前缀整段失效
#: （长会话必然触发截断，等于缓存长期不可用）。尾部变化不影响前缀命中。
_TRUNCATION_NOTICE = (
    "[上下文说明] 本次请求为符合长度限制省略了最早的 {omitted} 条历史消息，"
    "只保留最近的对话。若需要更早的细节，请询问用户或使用 memory_search 工具。"
)


def history_token_budget(
    effective_window: Optional[int] = None,
    reserve: int = 16384,
) -> int:
    """Task 5: catalog-based history budget.

    Budget = max(0, effective_window - reserve).
    Falls back to env override or compact_threshold * 3 when no window given.

    Args:
        effective_window: catalog-resolved context window; None = use legacy fallback.
        reserve: tokens reserved for system/tools/output (default 16384).
    """
    if effective_window is not None and effective_window > 0:
        return resolve_history_budget(effective_window, reserve_tokens=reserve)

    # Legacy fallback: 仅无窗口时读阈值（保持原 DB 读取时机）
    try:
        from backend.chat.compaction import get_compact_threshold

        threshold = get_compact_threshold()
    except Exception:  # noqa: BLE001 — 阈值读取失败时用硬下限
        threshold = DEFAULT_COMPACT_THRESHOLD_TOKENS
    return resolve_history_budget(
        None, reserve_tokens=reserve, explicit_compact_threshold=threshold
    )


def db_rows_to_history(rows: Sequence[Any]) -> List[Dict[str, Any]]:
    """把 MessageRepository 行（DbMessage）转成请求用的 OpenAI 兼容消息列表。

    规则：
    - 段感知切片（context-isolation）：找到最后一个 ``subtype='topic_separator'`` 行，
      只保留它之后的行（包括分隔符之后的 user/assistant 消息）；
    - 只保留 ``user`` / ``assistant`` 行（未知角色跳过）；
    - ``compacted_at`` 非空的展示历史跳过（2026-11-05 非破坏性压缩：
      压缩前原文保留在会话页面，但不进入 LLM 上下文）；
    - 带非空 ``tool_calls`` 的 assistant 步骤行（2026-12-25 跨轮工具轨迹
      回放）：展开为 assistant(tool_calls) + tool 结果消息序列（与 run 内
      消息形态一致，见 ``tool_trace_replay``）；未配对调用丢弃；无配对
      时退化为纯文本（content 非空）或跳过；单结果按轮龄降级上限
      （age 0 用基础上限，age 1 折半，age ≥ 2 取 1/5；``SAGE_REPLAY_TOOL_AGING=0``
      关闭）；``SAGE_REPLAY_TOOL_STEPS=0`` 回退旧行为（整行跳过）；
    - ``reasoning_content`` 一律剥离（多数 OpenAI 兼容上游不接受该入参，
      DeepSeek reasoner 会直接报错）；
    - 空 / 纯空白 content 跳过。
    """
    # 段感知：找到最后一个未闭合切片 topic_separator,只保留之后的行
    # 与 session_repo.get_active_segment 使用相同逻辑(双保险:即使上游忘了切片,
    # 在请求边界仍能保持语义正确)
    last_sep_idx = -1
    for i in range(len(rows) - 1, -1, -1):
        if getattr(rows[i], "subtype", None) == "topic_separator":
            last_sep_idx = i
            break
    rows = rows[last_sep_idx + 1:]

    # 过滤遍（规则不变）：收集 (role, content, tool_calls) 投影序列
    filtered: List[Tuple[str, Optional[str], Any]] = []
    for row in rows:
        # 防御性:即使未先切片,也不允许 separator 进入请求
        if getattr(row, "subtype", None) == "topic_separator":
            continue
        # 2026-11-05: 压缩前缀仅用于会话页面展示,不进 LLM 上下文
        if getattr(row, "compacted_at", None) is not None:
            continue
        role = (getattr(row, "role", None) or "").strip()
        if role not in _HISTORY_ROLES:
            continue
        tool_calls = getattr(row, "tool_calls", None)
        content = getattr(row, "content", None)
        if tool_calls:
            filtered.append((role, content, tool_calls))
            continue
        if content is None or not str(content).strip():
            continue
        filtered.append((role, str(content), None))

    # 按龄降级：步骤行的轮龄 = 其后 user 消息条数（与 events_to_history
    # 用同一纯函数，两边序列等价 → parity）
    step_ages = compute_step_ages(
        [(role, tool_calls is not None) for role, _c, tool_calls in filtered]
    )

    history: List[Dict[str, Any]] = []
    # 跨轮工具轨迹回放开关（默认开；SAGE_REPLAY_TOOL_STEPS=0 回滚旧行为）
    replay_enabled = replay_tool_steps_enabled()
    replay_cap = resolve_replay_tool_result_chars() if replay_enabled else 0
    # 按龄降级开关（关闭时所有轮龄都用基础上限，标记也不走降级措辞）
    replay_aging = replay_tool_aging_enabled()
    # 回放状态：步序号（合成 id 防碰撞）+ 已见 call id（重复 id 去重，
    # 与 events_to_history 以同序状态推进保持 parity）
    replay_step_seq = 0
    replay_seen_ids: set = set()
    # 连续重复 user 消息去重：与 events_to_history 保持语义一致，
    # 避免 LLM 看到的"最后一个 user 消息"不是用户实际发送的最新消息。
    last_user_content: Optional[str] = None
    for role, content, tool_calls in filtered:
        if tool_calls is not None:
            # 2026-12-25: 跨轮工具轨迹回放 —— 步骤行展开为
            # assistant(tool_calls) + tool 结果消息；按轮龄降级上限。
            if replay_enabled:
                age = (
                    step_ages[replay_step_seq]
                    if replay_step_seq < len(step_ages)
                    else 0
                )
                expanded = replay_tool_step(
                    content,
                    tool_calls,
                    max_result_chars=replay_cap_for_age(replay_cap, age),
                    step_index=replay_step_seq,
                    seen_ids=replay_seen_ids,
                    aged=age > 0 and replay_aging,
                )
                replay_step_seq += 1
                if expanded:
                    history.extend(expanded)
                    last_user_content = None
            continue
        content_str = content or ""
        # user 消息去重：连续相同内容只保留最后一条
        if role == "user":
            if content_str == last_user_content:
                continue  # 跳过重复
            last_user_content = content_str
        else:
            # assistant 消息打断连续性
            last_user_content = None
        history.append({"role": role, "content": content_str})
    return history


def truncate_history(
    messages: Sequence[Dict[str, str]],
    budget_tokens: Optional[int] = None,
) -> Tuple[List[Dict[str, str]], int]:
    """按 token 预算截断历史：保留最近、丢弃最旧。

    从最新一条向前累积估算 token，超出预算即停；前面的整段丢弃。
    截断后调用 ``find_balanced_cut`` 将切割点向前（更旧方向）回退到
    tool pairing 平衡位置——保证不拆分 assistant(tool_calls) ↔ tool 配对。
    干净历史（无 tool 往返）find_balanced_cut 直接返回原切割点，行为等价。

    Returns:
        ``(kept, omitted_count)``；全部放得下时 ``omitted_count == 0``。
    """
    if budget_tokens is None:
        budget_tokens = history_token_budget()
    if budget_tokens <= 0 or not messages:
        return list(messages), 0

    kept_reversed: List[Dict[str, str]] = []
    used = 0
    for msg in reversed(messages):
        cost = estimate_messages_tokens([msg])
        if kept_reversed and used + cost > budget_tokens:
            break
        kept_reversed.append(msg)
        used += cost
    kept_reversed.reverse()
    omitted = len(messages) - len(kept_reversed)
    # 调整切割点到 tool pairing 平衡位置：find_balanced_cut 返回 <= omitted
    # 的最近平衡点（可能需要多保留几条以凑齐完整的 tool 序列）
    balanced_cut = find_balanced_cut(list(messages), omitted)
    if balanced_cut < omitted:
        kept_reversed = list(messages[balanced_cut:])
        omitted = balanced_cut
    return kept_reversed, omitted


def build_request_messages(
    system_content: str,
    user_text: str,
    history_rows: Sequence[Any],
    attachment_block: Optional[str] = None,
    budget_tokens: Optional[int] = None,
    trailing_system: Optional[str] = None,
    turn_limit: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """组装 producer 的完整请求消息（L1 主入口，纯函数）。

    顺序：``[system, attachments?, *history, 省略说明?, trailing_system?, user]``。
    附件块属于本轮请求的即时上下文，放在历史之后、当前消息之前（与既有实现一致）。

    P1-7：历史省略说明（条数每轮不同）作为**独立 system 消息放在尾部**，
    不拼进头部 system —— 头部保持跨轮逐字节稳定，prompt cache 前缀才能命中。

    L4' (round4 批次 C) prompt 前缀稳定化：环境上下文 / 记忆等**每轮都会
    变化**的内容经 ``trailing_system`` 传入，作为独立 system 消息插在历史
    之后、末条 user 之前——OpenAI 系 / DeepSeek 的前缀缓存按逐字节前缀
    命中，头部 system + 追加式历史保持跨请求稳定即可吃到缓存；易变块若
    混进头部 system，任何 git 状态/时间变化都会让整轮缓存失效。

    Args:
        turn_limit: 滑动窗口的 user 轮数上限（1 轮 = 1 user + 1 assistant）。
            来自 settings ``context_turn_limit``。``None``/0/负数 → 不限。
            在 ``truncate_history`` 之后再按轮数从最旧砍，``omitted`` 累加。

    Returns:
        ``(messages, omitted_count)``。任何失败都不抛错 —— 历史注入是
        best-effort 增强，绝不能阻断聊天。
    """
    return _assemble_request_messages(
        system_content,
        user_text,
        db_rows_to_history(history_rows),
        attachment_block=attachment_block,
        budget_tokens=budget_tokens,
        trailing_system=trailing_system,
        turn_limit=turn_limit,
    )


def build_request_messages_from_events(
    system_content: str,
    user_text: str,
    events: Sequence[Any],
    attachment_block: Optional[str] = None,
    budget_tokens: Optional[int] = None,
    trailing_system: Optional[str] = None,
    turn_limit: Optional[int] = None,
    surface_fold: bool = True,
) -> Tuple[List[Dict[str, Any]], int]:
    """从事件日志投影组装请求消息（DSH 对标 R2，SE2 读取切换入口）。

    与 :func:`build_request_messages` 装配语义逐字节一致，唯一差异是
    历史来源：``events_to_history(events, surface_fold=...)`` 事件投影
    （parity 契约由 SE1/v8 测试守门）取代 ``db_rows_to_history`` 表投影。
    """
    from backend.chat.event_projection import events_to_history

    return _assemble_request_messages(
        system_content,
        user_text,
        events_to_history(events, surface_fold=surface_fold),
        attachment_block=attachment_block,
        budget_tokens=budget_tokens,
        trailing_system=trailing_system,
        turn_limit=turn_limit,
    )


def _assemble_request_messages(
    system_content: str,
    user_text: str,
    projected_history: Sequence[Dict[str, str]],
    attachment_block: Optional[str] = None,
    budget_tokens: Optional[int] = None,
    trailing_system: Optional[str] = None,
    turn_limit: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """装配内核（L1 / L4' / 方案 B 全在此）：已投影历史 → 完整请求消息。"""
    kept, omitted = truncate_history(list(projected_history), budget_tokens)
    # 方案 B：滑动窗口（按 user 轮数）。
    # 在 token 截断后再砍,缺的轮数加到 running omitted 上,统一反映在 system 提示里。
    if turn_limit and turn_limit > 0:
        kept, turn_omitted = apply_turn_limit(kept, turn_limit)
        omitted += turn_omitted

    messages: List[Dict[str, Any]] = []
    messages.append({"role": "system", "content": system_content})
    if attachment_block:
        messages.append(
            {
                "role": "system",
                "content": (
                    "The user has referenced the following attached documents. "
                    "Treat them as primary context for the user's request.\n\n"
                    f"{attachment_block}"
                ),
            }
        )
    messages.extend(kept)
    if omitted > 0:
        # 省略说明放**尾部**（历史之后）：头部 system 保持跨轮逐字节稳定，
        # 省略条数的变化只落在尾部易变区，不破坏 prompt cache 前缀。
        messages.append(
            {
                "role": "system",
                "content": _TRUNCATION_NOTICE.format(omitted=omitted),
            }
        )
    if trailing_system and str(trailing_system).strip():
        messages.append({"role": "system", "content": str(trailing_system)})
    messages.append({"role": "user", "content": user_text})
    return messages, omitted


def apply_turn_limit(
    messages: Sequence[Dict[str, str]],
    turn_limit: Optional[int] = None,
) -> Tuple[List[Dict[str, str]], int]:
    """按 user 轮数从最旧开始丢，保留最近 ``turn_limit`` 轮。

    一轮 = 1 user + 1 assistant。``turn_limit=None`` 或 ``<=0`` → 原样返回。

    Returns:
        ``(kept, omitted_count)``。
    """
    if not turn_limit or turn_limit <= 0:
        return list(messages), 0
    # 从尾部向前扫描，找到第 turn_limit 个 user 时停止。
    # 它的位置即分界点；分界点之前（含）全丢，之后保留。
    user_count = 0
    cutoff = 0
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            user_count += 1
            if user_count == turn_limit:
                cutoff = i
                break
    kept = messages[cutoff:]
    omitted = len(messages) - len(kept)
    return kept, omitted


__all__ = [
    "apply_turn_limit",
    "build_request_messages",
    "build_request_messages_from_events",
    "db_rows_to_history",
    "history_token_budget",
    "truncate_history",
]
