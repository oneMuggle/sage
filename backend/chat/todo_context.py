"""会话 todo 清单的模型可见注入（P2-K）。

round5 对标（hermes ``format_for_injection`` / minimax todoReminder）：

- :func:`build_todo_context`：请求装配时把会话清单的 **pending/in_progress**
  项作为尾部 system 块注入。尾部块每轮重建、不参与头部前缀缓存；LLM 压缩
  后清单依然可见（无需改压缩链路）。
- :func:`build_todo_gate_reminder`：``run_loop`` 收尾闸门的一次性提醒 ——
  本 run 调用过 ``todo_write`` 且清单仍有未完成项时，模型给出最终答案后
  注入一条 system 提醒并继续一轮（绝不硬阻断、每 run 至多一次）。

两层均 fail-open：读 store 失败等同于无清单；开关默认开启
（``SAGE_TODO_CONTEXT=0`` / ``SAGE_TODO_GATE=0`` 关闭）。
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

#: 注入块条数上限（超出部分以"另有 N 项"概括，块保持轻量）。
MAX_INJECTED_ITEMS = 20

#: 注入块总字符上限（含首尾标记）。
MAX_BLOCK_CHARS = 1200

#: 收尾闸门提醒的条数上限。
MAX_GATE_ITEMS = 10

#: 进入注入的"未完成"状态集合（与 todo_tool 的枚举对齐）。
OPEN_TODO_STATUSES = ("pending", "in_progress")

_HINT_TEXT = "收尾前请完成上述项，或在回复中说明哪些项不再需要。"


def _env_enabled(name: str) -> bool:
    """环境开关（默认开；0/false/off/no 关闭）。"""
    return os.environ.get(name, "1").strip().lower() not in ("0", "false", "off", "no")


def open_todo_items(todos: Optional[Iterable[Any]]) -> List[Dict[str, Any]]:
    """过滤 pending/in_progress 条目（忽略畸形项与已完成项）。"""
    if not todos:
        return []
    items: List[Dict[str, Any]] = []
    for item in todos:
        if not isinstance(item, dict):
            continue
        if item.get("status") not in OPEN_TODO_STATUSES:
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        items.append(item)
    return items


def _blocked_suffix(
    item: Dict[str, Any], all_todos: Optional[List[Dict[str, Any]]]
) -> str:
    """P2（2026-12-18）：未满足 depends_on 依赖 → 阻塞标注后缀（缺省空串）。"""
    if not all_todos:
        return ""
    try:
        from backend.tools.todo_tool import unmet_dependencies

        unmet = unmet_dependencies(item, all_todos)
    except Exception:  # noqa: BLE001 — 注入是增强，失败按无依赖处理
        return ""
    if not unmet:
        return ""
    shown = "、".join(unmet[:3])
    more = "…" if len(unmet) > 3 else ""
    return f"（被阻塞：等待「{shown}」{more}完成）"


def _render_items(
    items: List[Dict[str, Any]],
    limit: int,
    all_todos: Optional[List[Dict[str, Any]]] = None,
) -> str:
    lines: List[str] = []
    for item in items[:limit]:
        line = "- [ ] " + str(item.get("content") or "").strip()
        if item.get("status") == "in_progress":
            line += "（进行中）"
        line += _blocked_suffix(item, all_todos)
        lines.append(line)
    return "\n".join(lines)


def build_todo_block(todos: Optional[Iterable[Any]]) -> Optional[str]:
    """pending/in_progress 清单 → 尾部 system 块；无未完成项返回 None。"""
    raw_todos = [t for t in todos if isinstance(t, dict)] if todos else []
    items = open_todo_items(raw_todos)
    if not items:
        return None
    shown = items[:MAX_INJECTED_ITEMS]
    body = _render_items(shown, MAX_INJECTED_ITEMS, raw_todos)
    if len(items) > len(shown):
        body += f"\n（另有 {len(items) - len(shown)} 项未列出）"
    block = (
        "<current-todos>\n"
        f"本会话任务清单（todo_write）仍有 {len(items)} 项未完成：\n"
        f"{body}\n"
        f"{_HINT_TEXT}\n"
        "</current-todos>"
    )
    if len(block) > MAX_BLOCK_CHARS:
        suffix = "…</current-todos>"
        block = block[: MAX_BLOCK_CHARS - len(suffix)] + suffix
    return block


def _load_session_todos(session_id: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """按会话读取 todo 清单（读失败/无上下文 → None，等同无清单）。"""
    if not session_id:
        return None
    try:
        from backend.tools.todo_state import get_todo_store

        stored = get_todo_store().get(session_id)
    except Exception:  # noqa: BLE001 — 注入是增强，任何异常等同无清单
        logger.debug("todo 清单读取失败（按无清单处理）", exc_info=True)
        return None
    return stored if isinstance(stored, list) else None


<<<<<<< HEAD
def build_todo_context(session_id: Optional[str]) -> Optional[str]:
    """请求装配用尾部块（``SAGE_TODO_CONTEXT=0`` 关闭）。"""
    if not _env_enabled("SAGE_TODO_CONTEXT"):
        return None
    return build_todo_block(_load_session_todos(session_id))
=======
#: 已完成摘要最多列出的条目数（2026-12-25 第二轮 M7）
MAX_COMPLETED_ITEMS = 8
#: 单条已完成内容的截断长度
_MAX_COMPLETED_ITEM_CHARS = 60


def build_completed_block(todos: Optional[Iterable[Any]]) -> Optional[str]:
    """已完成 todo 摘要块（2026-12-25 M7）；无完成项 → None。

    「继续」回合此前看不到任何完成信息（current-todos 只注 pending/in_progress），
    模型会重造计划甚至重复已完成步骤；本块给出已完成清单一行摘要。
    """
    raw_todos = [t for t in todos if isinstance(t, dict)] if todos else []
    completed = [
        " ".join(str(t.get("content") or "").split())[: _MAX_COMPLETED_ITEM_CHARS]
        for t in raw_todos
        if t.get("status") == "completed" and str(t.get("content") or "").strip()
    ]
    if not completed:
        return None
    shown = completed[-MAX_COMPLETED_ITEMS:]
    listed = "；".join(shown)
    note = f"本会话已完成 {len(completed)} 项待办"
    note += (
        f"（按完成顺序，列最近 {len(shown)} 项）"
        if len(completed) > len(shown)
        else "（按完成顺序）"
    )
    block = (
        "<completed-todos>\n"
        f"{note}：{listed}\n"
        "如用户说「继续」，从最后完成项之后接着做，并先复核已完成产出。\n"
        "</completed-todos>"
    )
    if len(block) > MAX_BLOCK_CHARS:
        suffix = "…</completed-todos>"
        block = block[: MAX_BLOCK_CHARS - len(suffix)] + suffix
    return block


def build_todo_context(session_id: Optional[str]) -> Optional[str]:
    """请求装配用尾部块（``SAGE_TODO_CONTEXT=0`` 关闭）。

    2026-12-25 M7: 未完成清单（``<current-todos>``）+ 已完成摘要
    （``<completed-todos>``）合并输出；两者皆无 → None。
    """
    if not _env_enabled("SAGE_TODO_CONTEXT"):
        return None
    todos = _load_session_todos(session_id)
    parts = [
        part
        for part in (build_todo_block(todos), build_completed_block(todos))
        if part
    ]
    return "\n".join(parts) if parts else None
>>>>>>> origin/main


def build_todo_gate_reminder(session_id: Optional[str]) -> Optional[str]:
    """收尾闸门提醒（``SAGE_TODO_GATE=0`` 关闭；无未完成项返回 None）。"""
    if not _env_enabled("SAGE_TODO_GATE"):
        return None
    stored = _load_session_todos(session_id)
    items = open_todo_items(stored)
    if not items:
        return None
    body = _render_items(items, MAX_GATE_ITEMS, stored or [])
    extra = (
        f"\n（另有 {len(items) - MAX_GATE_ITEMS} 项未列出）"
        if len(items) > MAX_GATE_ITEMS
        else ""
    )
    return (
        "完成声明检查：会话任务清单仍有未完成项：\n"
        f"{body}{extra}\n"
        "若任务确已完成，请在最终回复中说明这些项的处理方式；"
        "否则请继续完成它们后再收尾。"
    )


__all__ = [
    "build_todo_block",
    "build_todo_context",
    "build_todo_gate_reminder",
    "open_todo_items",
]
