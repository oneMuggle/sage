"""research_project ↔ research_writing 桥接。

解决两个模块此前完全未接线的问题：调研产物无法自动流入写作会话，
写作结果也无法回流到项目阶段机。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Optional

from backend.literature.run_store import is_valid_run_id
from backend.research_project.store import ResearchProjectRepository


def resolve_passport_dir(
    project: Any, workspace_path: str
) -> Optional[str]:
    """在 ``<workspace_path>/.sage/`` 下定位最近导出的护照目录。

    搜索 ``**/passport``（要求含 manifest.json），按 mtime 倒序取最新。
    找不到返回 None，由调用方给出明确错误而非让用户手工拼路径。

    注意：这是 legacy 回退路径（多项目共用 workspace 时可能绑错）；
    新路径应使用显式绑定 ``bind_passport`` / ``get_bound_passport``。
    """
    root = Path(workspace_path).expanduser().resolve() / ".sage"
    if not root.is_dir():
        return None
    candidates = [
        path
        for path in root.rglob("passport")
        if path.is_dir() and (path / "manifest.json").is_file()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return str(candidates[0])


def resolve_run_passport_dir(
    workspace_path: str, run_id: str
) -> Optional[str]:
    """把 literature run 的护照目录解析出来（``export/passport``）。

    ``run_id`` 必须合法且不越出 ``.sage/literature_runs``；护照未生成返回 None。
    """
    if not is_valid_run_id(run_id or ""):
        return None
    run_root = Path(workspace_path).expanduser().resolve() / ".sage" / "literature_runs"
    run_dir = (run_root / run_id).resolve()
    try:
        run_dir.relative_to(run_root.resolve())
    except ValueError:
        return None
    passport = run_dir / "export" / "passport"
    if not (passport / "manifest.json").is_file():
        return None
    return str(passport)


def bind_writing_session(
    repo: ResearchProjectRepository,
    project_id: uuid.UUID,
    writing_session_id: str,
) -> None:
    """把写作会话绑定到项目。同一项目可绑定多个会话（后者覆盖前者作为当前）。"""
    repo.bind_writing_session(project_id, writing_session_id)


def get_bound_writing_session(
    repo: ResearchProjectRepository, project_id: uuid.UUID
) -> Optional[str]:
    """返回项目当前绑定的写作会话 ID；未绑定返回 None。"""
    return repo.get_bound_writing_session(project_id)
