"""会话工作区绑定守卫（M6，2026-12-26）。

会话 f62999e2 实测：会话绑定在 `/home/fz/Sage`（上一次的校对稿工作区），
用户在消息里点名 `/home/fz/project/sage` —— 侦察(scout)/子代理/项目记忆
全部落在错误工区（且绑定工区在 projects 表无记录 → allowed_paths=[]）。

修复：消息里显式出现的**已存在目录**绝对路径与当前绑定不一致（且不互为
包含关系）时，确定性自动重绑（可审计、返回描述供日志/事件），并在结果
里带 `project_registered` 标记（是否在 projects 表有对应项目行）。
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "extract_mentioned_paths",
    "pick_rebind_target",
    "sync_session_workspace_with_message",
]

_PATH_STOP = "[^\\s\"'<>|，。；：、（）【】《》]"
_POSIX_PATH_RE = re.compile(f"(?<![\\w/])(/{_PATH_STOP}+)")
_WIN_PATH_RE = re.compile(f"[A-Za-z]:\\\\{_PATH_STOP}+")
_TRAILING_CHARS = ".,;:!?）》】」\"'"


def extract_mentioned_paths(message: Any) -> List[str]:
    """从消息文本提取**存在且为目录**的绝对路径（去重保序、resolve 规范化）。"""
    if not isinstance(message, str) or not message.strip():
        return []
    raw: List[str] = [
        m.rstrip(_TRAILING_CHARS) for m in _POSIX_PATH_RE.findall(message)
    ]
    raw.extend(
        m.rstrip(_TRAILING_CHARS) for m in _WIN_PATH_RE.findall(message)
    )
    out: List[str] = []
    seen = set()
    for candidate in raw:
        if not candidate:
            continue
        try:
            path = Path(candidate).expanduser()
            if not path.is_absolute() or not path.exists() or not path.is_dir():
                continue
            resolved = str(path.resolve())
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def _is_related(a: str, b: str) -> bool:
    """a 与 b 互为包含关系（相等 / 父子）→ 不算失配。"""
    return (
        a == b
        or a.startswith(b + "/")
        or b.startswith(a + "/")
    )


def pick_rebind_target(
    message: Any, current_workspace: Optional[str]
) -> Optional[str]:
    """从消息里挑一个应重绑的目标目录；无需重绑返回 None。"""
    paths = extract_mentioned_paths(message)
    if not paths:
        return None
    current: Optional[str] = None
    if current_workspace:
        try:
            current = str(Path(current_workspace).expanduser().resolve())
        except OSError:
            current = str(current_workspace)
    for mentioned in paths:
        if current is None:
            return mentioned
        if not _is_related(mentioned, current):
            return mentioned
    return None


def _project_registered(conn: sqlite3.Connection, workspace_path: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM projects WHERE path = ?", (workspace_path,)
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def sync_session_workspace_with_message(
    conn: sqlite3.Connection,
    session_id: Optional[str],
    message: Any,
) -> Optional[Dict[str, Any]]:
    """消息点名路径与当前绑定失配时自动重绑；返回描述 dict（未动 None）。"""
    if not session_id:
        return None
    try:
        from backend.office.session_workspace import (
            bind_session_workspace,
            get_workspace_binding,
        )

        binding = get_workspace_binding(conn, session_id)
        current = binding.workspace_path if binding is not None else None
        target = pick_rebind_target(message, current)
        if not target or target == current:
            return None
        new_binding = bind_session_workspace(conn, session_id, target)
        registered = _project_registered(conn, new_binding.workspace_path)
        if not registered:
            logger.warning(
                "workspace_binding_guard: 重绑目标未登记为 project: %s",
                new_binding.workspace_path,
            )
        return {
            "rebound": True,
            "from": current,
            "to": new_binding.workspace_path,
            "generation": new_binding.generation,
            "project_registered": registered,
        }
    except Exception as exc:  # noqa: BLE001 — 守卫增强绝不阻塞聊天
        logger.debug("workspace_binding_guard 失败: %s", exc)
        return None
