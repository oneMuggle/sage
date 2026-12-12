# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""Surface 账本（P2-C）：append/replace 折叠与压缩 replace op 构建。

deepseek-harness 的 surface shadowing（v8 方向）第一步（观测版）：

- 压缩续接的 ``message.appended`` 事件携带
  ``surface_op = {op: "replace", start_seq, end_seq, shadowed_seqs,
  shadowed_token_count}``，按"当前 surface 位置"记录被遮蔽的节点；
- 本模块提供确定性 ``fold_surface``（append 追加 / replace 按位置拼接）、
  ``active_message_ids`` 与 ``build_replace_op``；
- 现有投影（``event_projection``）暂不消费 ``surface_op``，行为完全不变。

replace 端点用 surface **位置**解析，不假设 seq 数值单调——首次 replace 后，
被插入的续接节点 seq 更大但可能占据更靠前的位置，后续 replace 的
start_seq 可以大于 end_seq（与 DSH 语义一致）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.chat.token_estimator import estimate_tokens

EVENT_MESSAGE_APPENDED = "message.appended"
#: v8 补丁：归档/删除事件 —— fold 时把对应节点从 surface 剔除（重新生成 /
#: 回答版本切换会物理删除旧行并写该事件；死节点若留在 surface 上会让后续
#: 压缩前缀"不连续"，`build_replace_op` 返回 None → 投影回退追加序）。
EVENT_MESSAGE_DELETED = "message.deleted"


def _event_type(event: Any) -> str:
    if isinstance(event, dict):
        return str(event.get("type") or "")
    return str(getattr(event, "type", None) or "")


def _event_seq(event: Any) -> int:
    raw = event.get("seq") if isinstance(event, dict) else getattr(event, "seq", None)
    return int(raw or 0)


def _event_payload(event: Any) -> Dict[str, Any]:
    payload = (
        event.get("payload")
        if isinstance(event, dict)
        else getattr(event, "payload", None)
    )
    return payload if isinstance(payload, dict) else {}


def _event_surface_op(event: Any) -> Optional[Dict[str, Any]]:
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


@dataclass(frozen=True)
class SurfaceFold:
    """一次 fold 的结果（全部按 surface 顺序）。"""

    nodes: Tuple[int, ...] = ()
    shadowed: Tuple[int, ...] = ()
    replacements: Tuple[Dict[str, Any], ...] = ()


def fold_surface(events: Sequence[Any]) -> SurfaceFold:
    """把事件日志折叠成当前 surface。

    - ``message.appended``：``surface_op`` 缺省/``append`` 追加节点，
      ``replace`` 按位置把 [start,end] 区间拼成单节点（校验 shadowed 覆盖）；
    - ``message.deleted``：按 payload.id 把对应节点从 surface 剔除（已被
      replace 遮蔽的节点 → no-op）。
    - ``compaction.performed.deleted_ids`` **不**参与剔除：它们由紧随其后
      的 replace 遮蔽，提前删除会让 replace 端点缺失。

    端点缺失或覆盖不一致抛 ``ValueError``。
    """
    nodes: List[int] = []
    shadowed: List[int] = []
    replacements: List[Dict[str, Any]] = []
    id_to_seq: Dict[str, int] = {}
    for event in events:
        event_type = _event_type(event)
        if event_type == EVENT_MESSAGE_DELETED:
            mid = _event_payload(event).get("id")
            if mid is None:
                continue
            removed = id_to_seq.pop(str(mid), None)
            if removed is not None and removed in nodes:
                nodes.remove(removed)
            continue
        if event_type != EVENT_MESSAGE_APPENDED:
            continue
        seq = _event_seq(event)
        op = _event_surface_op(event)
        kind = str(op.get("op") or "") if isinstance(op, dict) else ""
        if kind == "replace":
            start = int(op.get("start_seq") or 0)
            end = int(op.get("end_seq") or 0)
            if start not in nodes or end not in nodes:
                raise ValueError("surface replace 端点不在当前 surface")
            start_idx = nodes.index(start)
            end_idx = nodes.index(end)
            if start_idx > end_idx:
                raise ValueError("surface replace 起点位于终点之后")
            covered = nodes[start_idx : end_idx + 1]
            declared = op.get("shadowed_seqs")
            if declared is not None:
                declared_tuple = tuple(int(item) for item in declared)
                if declared_tuple != tuple(covered):
                    raise ValueError(
                        "surface replace shadowed_seqs 与 surface 不一致"
                    )
            shadowed.extend(covered)
            nodes[start_idx : end_idx + 1] = [seq]
            replacements.append(dict(op))
        else:
            nodes.append(seq)
        mid = _event_payload(event).get("id")
        if mid is not None:
            id_to_seq[str(mid)] = seq
    return SurfaceFold(
        nodes=tuple(nodes),
        shadowed=tuple(shadowed),
        replacements=tuple(replacements),
    )


def _id_by_seq(events: Sequence[Any]) -> Dict[int, str]:
    mapping: Dict[int, str] = {}
    for event in events:
        if _event_type(event) != EVENT_MESSAGE_APPENDED:
            continue
        mid = _event_payload(event).get("id")
        if mid is not None:
            mapping[_event_seq(event)] = str(mid)
    return mapping


def ordered_appended_events(events: Sequence[Any]) -> Tuple[List[Any], bool]:
    """按 surface 顺序返回 ``message.appended`` 事件对象。

    v8 投影消费入口：``event_projection.events_to_history`` 用它决定
    历史渲染顺序（续接摘要位于被遮蔽前缀的位置，与 messages 表
    ``created_at = first_kept - 1ms`` 的 DB 契约一致）。

    Returns:
        ``(ordered_events, used_fold)``：
        - 快路径：没有任何 appended 事件携带 ``op == "replace"`` 的
          ``surface_op`` → 原样返回 appended 事件（输入顺序 = seq 升序），
          ``used_fold=False``。老会话 / 无压缩会话因此行为完全不变。
        - 慢路径：``fold_surface`` 折叠后按 surface 顺序取回事件对象，
          ``used_fold=True``。

    慢路径要求 appended 事件 seq 为正且唯一（重复/缺失无法映射回事件，
    回退由调用方负责）；``fold_surface`` 的端点/覆盖校验异常同样上抛。
    """
    appended = [e for e in events if _event_type(e) == EVENT_MESSAGE_APPENDED]
    has_replace = False
    for event in appended:
        op = _event_surface_op(event)
        if isinstance(op, dict) and str(op.get("op") or "") == "replace":
            has_replace = True
            break
    if not has_replace:
        return appended, False
    by_seq: Dict[int, Any] = {}
    for event in appended:
        seq = _event_seq(event)
        if seq <= 0:
            raise ValueError("surface fold 需要有效事件 seq")
        if seq in by_seq:
            raise ValueError("surface fold 事件 seq 重复")
        by_seq[seq] = event
    fold = fold_surface(events)
    missing = [seq for seq in fold.nodes if seq not in by_seq]
    if missing:
        raise ValueError("surface fold 节点缺少对应事件")
    return [by_seq[seq] for seq in fold.nodes], True


def active_message_ids(events: Sequence[Any]) -> List[str]:
    """fold 后的活跃消息 id 序列（surface 顺序）。"""
    fold = fold_surface(events)
    mapping = _id_by_seq(events)
    return [mapping.get(seq, "") for seq in fold.nodes]


def build_replace_op(
    events: Sequence[Any], deleted_ids: Optional[Sequence[Any]]
) -> Optional[Dict[str, Any]]:
    """为一次压缩构建 ``surface_op: replace``；不可安全表达时返回 None。

    条件：deleted_ids 全部仍在当前 surface 中，且在 surface 上连续（压缩
    遮蔽的是一段前缀）。任一不满足（旧压缩已遮蔽/中间夹着未删除节点）
    都返回 None——调用方只省略字段，绝不改变现有折叠行为。
    """
    deleted = {str(item) for item in (deleted_ids or [])}
    if not deleted:
        return None
    try:
        fold = fold_surface(events)
    except ValueError:
        return None
    mapping = _id_by_seq(events)
    positions: List[int] = []
    for index, seq in enumerate(fold.nodes):
        mid = mapping.get(seq)
        if mid is not None and mid in deleted:
            positions.append(index)
    if len(positions) != len(deleted):
        return None
    start_idx = positions[0]
    end_idx = positions[-1]
    if end_idx - start_idx + 1 != len(positions):
        return None
    covered = list(fold.nodes[start_idx : end_idx + 1])
    covered_set = set(covered)
    token_count = 0
    for event in events:
        if _event_type(event) != EVENT_MESSAGE_APPENDED:
            continue
        if _event_seq(event) not in covered_set:
            continue
        payload = _event_payload(event)
        token_count += estimate_tokens(
            str(payload.get("role") or "") + str(payload.get("content") or "")
        )
    return {
        "op": "replace",
        "start_seq": covered[0],
        "end_seq": covered[-1],
        "shadowed_seqs": covered,
        "shadowed_token_count": token_count,
    }


__all__ = [
    "EVENT_MESSAGE_APPENDED",
    "EVENT_MESSAGE_DELETED",
    "SurfaceFold",
    "active_message_ids",
    "build_replace_op",
    "fold_surface",
    "ordered_appended_events",
]
