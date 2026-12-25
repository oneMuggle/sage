# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""会话事件日志 → LLM 请求历史投影（DSH 对标 R1，SE1）。

对标 deepseek-harness 的 "Model-visible ⟺ logged"：模型可见历史是
事件日志的**投影**，而非对可变存储的反复重建。投影与
``history_context.db_rows_to_history`` 逐条对齐 —— parity 测试守门。

v8：投影消费 P2-C 写入的 ``surface_op`` —— 压缩续接事件按 **surface
位置** 折叠（续接摘要位于被遮蔽前缀的位置，与 messages 表
``created_at = first_kept - 1ms`` 的 DB 契约一致）。任何不完整/异常
事件流（旧会话无 op、续接缺失、shadowed 不一致、重新生成删端点、
seq 缺失/重复）自动回退到追加序（改造前行为），绝不抛错。

对数据库保持纯净：只接收 :class:`~backend.data.session_event_repo.SessionEvent`
对象 / dict，不触碰 SQLite；LLM 调用为零。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.chat.surface_ops import ordered_appended_events
from backend.chat.tool_trace_replay import (
    compute_step_ages,
    replay_cap_for_age,
    replay_tool_aging_enabled,
    replay_tool_step,
    replay_tool_steps_enabled,
    resolve_replay_tool_result_chars,
)
from backend.data.session_event_repo import (
    EVENT_COMPACTION_PERFORMED,
    EVENT_MESSAGE_APPENDED,
    EVENT_MESSAGE_DELETED,
)

logger = logging.getLogger(__name__)

#: 进入请求的历史角色白名单 —— 与 history_context._HISTORY_ROLES 保持一致。
_HISTORY_ROLES = ("user", "assistant")


def _event_payload(event: Any) -> Dict[str, Any]:
    """统一读取 SessionEvent 对象 / dict 的 payload（dict 形态）。"""
    payload = (
        event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)
    )
    return payload if isinstance(payload, dict) else {}


def _event_type(event: Any) -> str:
    if isinstance(event, dict):
        return str(event.get("type") or "")
    return str(getattr(event, "type", None) or "")


def _event_seq(event: Any) -> Optional[int]:
    raw = event.get("seq") if isinstance(event, dict) else getattr(event, "seq", None)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _event_surface_op(event: Any) -> Optional[Dict[str, Any]]:
    """读取事件行的 surface_op（dict / 非空 JSON 字符串 / None）。"""
    raw = (
        event.get("surface_op")
        if isinstance(event, dict)
        else getattr(event, "surface_op", None)
    )
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None
    return None


def _assert_surface_complete(events: Sequence[Any]) -> None:
    """完整性守卫：任一条非空删除的压缩都必须有可折叠的 replace op。

    旧会话（P2-C 之前）的压缩没有 op —— 折叠结果会与追加序等价但整体
    不可信（续接在错误位置），因此**整个会话**回退追加序：all-or-nothing，
    不产生"局部重排"的混合视图。校验失败一律抛 ``ValueError``，由
    :func:`_surface_ordered_appended` 捕获并回退。
    """
    appended_by_id: Dict[str, Any] = {}
    seq_to_id: Dict[int, str] = {}
    for event in events:
        if _event_type(event) != EVENT_MESSAGE_APPENDED:
            continue
        payload = _event_payload(event)
        mid = payload.get("id")
        if mid is None:
            continue
        appended_by_id[str(mid)] = event
        seq = _event_seq(event)
        if seq is not None:
            seq_to_id[seq] = str(mid)

    for event in events:
        if _event_type(event) != EVENT_COMPACTION_PERFORMED:
            continue
        payload = _event_payload(event)
        deleted = payload.get("deleted_ids")
        if not isinstance(deleted, (list, tuple)) or not deleted:  # noqa: UP038 — py38 isinstance
            continue
        continuation = appended_by_id.get(str(payload.get("continuation_id")))
        if continuation is None:
            raise ValueError("压缩续接事件缺失")
        op = _event_surface_op(continuation)
        if not op or str(op.get("op") or "") != "replace":
            raise ValueError("压缩续接缺少 replace op")
        shadowed = op.get("shadowed_seqs")
        if not isinstance(shadowed, (list, tuple)):  # noqa: UP038 — py38 isinstance
            raise ValueError("replace op 缺少 shadowed_seqs")
        try:
            shadowed_ids = {seq_to_id[int(item)] for item in shadowed}
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"shadowed_seqs 无法映射回消息 id: {exc}")
        if shadowed_ids != {str(item) for item in deleted}:
            raise ValueError("replace op 与 deleted_ids 不一致")


def _surface_ordered_appended(
    events: Sequence[Any], surface_fold: bool
) -> List[Any]:
    """按所选顺序返回 ``message.appended`` 事件（surface 折叠或追加序）。

    折叠仅在 ``surface_fold=True`` 且完整性守卫通过时启用；任何异常
    （守卫失败 / fold 端点缺失 / seq 重复）都回退追加序并记 warning ——
    投影永不因坏事件阻断聊天。
    """
    appended = [event for event in events if _event_type(event) == EVENT_MESSAGE_APPENDED]
    if not surface_fold:
        return appended
    try:
        _assert_surface_complete(events)
        ordered, _used_fold = ordered_appended_events(events)
        return ordered
    except Exception as exc:  # noqa: BLE001 — 回退追加序，绝不阻断聊天
        logger.warning("surface fold 失败，回退事件追加序: %s", exc)
        return appended


def events_to_history(
    events: Sequence[Any], *, surface_fold: bool = True
) -> List[Dict[str, Any]]:
    """把 session_events 投影成请求用 OpenAI 兼容消息列表。

    语义与 ``history_context.db_rows_to_history`` 逐条对齐（parity 契约，
    含压缩后的会话）：

    - **surface 折叠**（v8）：压缩续接事件携带 ``op="replace"`` 的
      ``surface_op`` 时，历史按 surface 顺序输出（续接摘要位于被遮蔽
      前缀的位置，与 messages 表排序契约一致）；事件流不可完整折叠时
      自动回退追加序。``surface_fold=False`` 强制旧追加序（回滚开关）。
    - **删除/压缩折叠**：``message.deleted`` 事件宣告的 id 与
      ``compaction.performed`` 携带的 ``deleted_ids`` 都不进投影 ——
      事件日志保持完整（append-only），投影只呈现"当前视图"，
      与 messages 表现状一致；
    - 段感知切片：在**所选顺序**上找最后一条未排除、未压缩的
      ``subtype='topic_separator'`` 的 ``message.appended`` 事件，之后
      才入投影（与 get_active_segment / db_rows_to_history 同逻辑）；
    - 只认 ``message.appended`` 事件产生历史消息，其余类型仅参与折叠；
    - 只保留 ``user`` / ``assistant`` 角色；
    - ``tool_calls`` 非空的 assistant 事件（2026-12-25 跨轮工具轨迹回放）：
      展开为 assistant(tool_calls) + tool 结果消息序列（与
      ``db_rows_to_history`` / run 内消息形态逐条对齐）；未配对调用丢弃；
      无配对时退化为纯文本（content 非空）或跳过；单结果按轮龄降级上限
      （``SAGE_REPLAY_TOOL_AGING=0`` 关闭）；``SAGE_REPLAY_TOOL_STEPS=0``
      回退旧行为（整行跳过）；
    - 空 / 纯空白 content 跳过。
    """
    # 第一遍：收集压缩/删除事件宣告排除的消息 id（session 级永久排除 ——
    # append-only 日志里 id 不会复用，集合语义安全）
    excluded_ids = set()
    for event in events:
        event_type = _event_type(event)
        payload = _event_payload(event)
        if event_type == EVENT_COMPACTION_PERFORMED:
            deleted = payload.get("deleted_ids")
            if isinstance(deleted, (list, tuple)):  # noqa: UP038 — py38 isinstance
                excluded_ids.update(str(x) for x in deleted)
        elif event_type == EVENT_MESSAGE_DELETED:
            if payload.get("id") is not None:
                excluded_ids.add(str(payload["id"]))

    ordered = _surface_ordered_appended(events, surface_fold)

    # 当前视图：排除删除/压缩折叠的消息与 fork 等复制路径的已压缩行
    visible: List[Any] = []
    for event in ordered:
        payload = _event_payload(event)
        if str(payload.get("id")) in excluded_ids:
            continue
        # 2026-11-05: fork 等复制路径的事件 payload 携带 compacted_at ——
        # 压缩前缀仅用于展示，不进入模型上下文（与 db_rows_to_history 对齐）
        if payload.get("compacted_at") is not None:
            continue
        visible.append(event)

    # 段感知：在所选顺序上找到最后一个 topic_separator，只保留之后的行。
    # 已被删除/压缩排除的 separator 已被上面的可见性过滤剔除
    # （retreat_segment 撤销分段后，投影必须回到未切段视图）。
    last_sep_idx = -1
    for i in range(len(visible) - 1, -1, -1):
        if _event_payload(visible[i]).get("subtype") == "topic_separator":
            last_sep_idx = i
            break
    visible = visible[last_sep_idx + 1:]

    # 过滤遍（规则不变）：收集 (role, content, tool_calls) 投影序列
    filtered: List[Tuple[str, Optional[str], Any]] = []
    for event in visible:
        payload = _event_payload(event)
        # 防御性：即使未先切片，也不允许 separator 进入请求
        if payload.get("subtype") == "topic_separator":
            continue
        role = str(payload.get("role") or "").strip()
        if role not in _HISTORY_ROLES:
            continue
        tool_calls = payload.get("tool_calls")
        content = payload.get("content")
        if tool_calls:
            filtered.append((role, content, tool_calls))
            continue
        if content is None or not str(content).strip():
            continue
        filtered.append((role, str(content), None))

    # 按龄降级：步骤行的轮龄 = 其后 user 消息条数（与 db_rows_to_history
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
    # 与 db_rows_to_history 以同序状态推进保持 parity）
    replay_step_seq = 0
    replay_seen_ids: set = set()
    # 连续重复 user 消息去重：用户可能因网络问题或误操作重复发送相同内容，
    # 投影时只保留最后一次（避免 LLM 看到的"最后一个 user 消息"不是最新的）。
    # assistant 消息打断连续性 —— 同一轮对话内的重复才算"连续"。
    last_user_content: Optional[str] = None
    for role, content, tool_calls in filtered:
        if tool_calls is not None:
            # 2026-12-25: 跨轮工具轨迹回放 —— 步骤事件展开为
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


__all__ = ["events_to_history"]
