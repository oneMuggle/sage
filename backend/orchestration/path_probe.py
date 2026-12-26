"""确定性路径前置探测（M10，2026-12-26）。

会话 f62999e2 复盘：整条侦察-规划链被 scout 的一条绝对路径碰壁（
``path_outside_workspace``）污染，planner 把「目标仓库完全不可读」写成硬前提。
本可以在 LLM 侦察之前用确定性探测（无 LLM/无网络）判定目标路径可读性。

参考：hermes ``kanban_worker_preflight``（派发前确定性预检）、ZCode
``world.run``（编译期确定性检查）。

:func:`probe_message_paths` 对用户消息点名的绝对路径 + 当前会话工作区做
exists / is_dir / readable / 目录样例 / git_repo 探测，返回可注入 planner
context 的结构化摘要（fail-open）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["probe_path", "probe_message_paths"]

_ENTRY_SAMPLE_SIZE = 8


def probe_path(path: str) -> Dict[str, Any]:
    """单路径确定性探测（永不抛异常）。"""
    entry: Dict[str, Any] = {
        "path": str(path),
        "exists": False,
        "is_dir": False,
        "readable": False,
    }
    try:
        p = Path(str(path)).expanduser()
        entry["exists"] = p.exists()
        entry["is_dir"] = p.is_dir()
        if entry["is_dir"]:
            names = sorted(child.name for child in p.iterdir())
            entry["entries_sample"] = names[:_ENTRY_SAMPLE_SIZE]
            entry["entry_count"] = len(names)
            entry["readable"] = True
            entry["git_repo"] = (p / ".git").exists()
    except OSError as exc:
        entry["error"] = str(exc)
    return entry


def probe_message_paths(
    message: Any, workspace_root: Optional[str] = None
) -> Dict[str, Any]:
    """探测消息点名路径 + 会话工作区；返回 ``{"paths": [...], "summary": str}``。"""
    from backend.office.workspace_binding_guard import extract_mentioned_paths

    candidates: List[str] = extract_mentioned_paths(message)
    if workspace_root:
        try:
            ws = str(Path(workspace_root).expanduser().resolve())
            if ws not in candidates and Path(ws).is_dir():
                candidates.insert(0, ws)
        except OSError:
            pass
    entries = [probe_path(p) for p in candidates[:5]]
    parts = []
    for item in entries:
        state = "可读目录" if item.get("readable") else (
            "目录不可读" if item.get("is_dir") else "不存在"
        )
        git = "，git 仓库" if item.get("git_repo") else ""
        count = (
            f"，顶层 {item.get('entry_count')} 项"
            if item.get("entry_count") is not None
            else ""
        )
        parts.append(f"{item['path']}: {state}{count}{git}")
    return {"paths": entries, "summary": "；".join(parts)}
