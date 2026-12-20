"""项目注册表仓储（项目模块 P1, 2026-09-13）。

"项目" = 用户在侧边栏显式登记的工作目录。设计对标主流 AI 工具的项目
概念（Cursor 的 Recent Workspaces、Claude Code 的项目 → 会话归属）：

- 项目行独立于会话存在：登记过的目录即使还没有任何会话绑定也保留；
- 会话与目录的归属关系**不**落在 projects 表，复用
  ``session_workspace_bindings`` 的活跃绑定（revoked_at IS NULL 且
  workspace_path 与项目路径相等）——绑定已在 fork/变更面板/检查点等
  链路上验证过，避免第二份归属数据漂移；
- 路径统一经 ``validate_workspace`` 规范化为绝对路径后再入库，因此
  重复登记同一目录是幂等的（刷新 last_opened_at 而非新增行）。
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend.data.database import get_database
from backend.data.session_repo import Session, SessionRepository
from backend.office.errors import OfficePathError
from backend.office.session_workspace import bind_session_workspace
from backend.office.storage import validate_workspace

logger = logging.getLogger(__name__)

#: 侧边栏项目清单默认上限。超出的最旧项目仍在库里，只是不再下发。
DEFAULT_LIST_LIMIT = 50

#: 单个项目下会话列表上限（项目行展开/前端"最近会话"预取共用）。
PROJECT_SESSIONS_LIMIT = 20


class ProjectNotFoundError(LookupError):
    """项目 id 不在注册表中。"""


class ProjectPathMissingError(Exception):
    """项目目录在磁盘上已不存在（被移动/删除），打开被拒绝。"""


@dataclass
class Project:
    """projects 表一行。"""

    id: str
    path: Optional[str]
    name: str
    created_at: int
    last_opened_at: int
    allowed_paths: List[str] = field(default_factory=list)
    # M3 (2026-09-15): 项目概览元数据——description 短描述、instructions
    # 项目指令（注入 system prompt）。旧行兼容（NULL 允许）。
    description: Optional[str] = None
    instructions: Optional[str] = None
    # Project type classification (2026-09-24): 项目类型、阶段、VCS 模式。
    # project_type: "coding" | "research" | "business" | "personal" | None
    # vcs_mode: "git" | "builtin" | "svn" (默认 "builtin")
    # detected_type: 自动检测结果（不覆盖用户选择）
    # project_stage: 按类型有不同枚举值
    project_type: Optional[str] = None
    project_stage: Optional[str] = None
    vcs_mode: str = "builtin"
    detected_type: Optional[str] = None
    # 2026-10-29: 两级分类子类型 + AI 初始化状态 JSON。
    project_sub_type: Optional[str] = None
    bootstrap_state: Optional[str] = None
    # 2026-10-31: 项目规程状态 JSON（当前阶段、阶段历史、豁免项、忽略建议）。
    playbook_state: Optional[str] = None
    # 2026-11-05: 项目嵌套（P2 of 2026-11-05 设计）。parent_id 是派生缓存
    # （真相源是文件系统路径），由 workspace_scanner 扫描时计算并写入。
    # discovery_source 标记子项目被发现的方式：'manual' | 'template' | 'context_file'。
    parent_id: Optional[str] = None
    discovery_source: Optional[str] = None
    # 2026-11-07: 生命周期状态（"active" | "archived"）。
    status: str = "active"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "created_at": self.created_at,
            "last_opened_at": self.last_opened_at,
            "allowed_paths": self.allowed_paths,
            "description": self.description,
            "instructions": self.instructions,
            "project_type": self.project_type,
            "project_stage": self.project_stage,
            "vcs_mode": self.vcs_mode,
            "detected_type": self.detected_type,
            "project_sub_type": self.project_sub_type,
            "bootstrap_state": self.bootstrap_state,
            "playbook_state": self.playbook_state,
            "parent_id": self.parent_id,
            "discovery_source": self.discovery_source,
            "status": self.status,
        }


def _row_to_project(row) -> Project:  # noqa: ANN001 — sqlite3.Row
    # allowed_paths 存为 JSON 字符串，反序列化为 List[str]。旧行 NULL/缺失 → 空列表。
    raw_paths = row["allowed_paths"] if "allowed_paths" in row.keys() else None  # noqa: SIM118 — sqlite3.Row 的 in 检查值而非键
    try:
        allowed_paths = json.loads(raw_paths) if raw_paths else []
    except (json.JSONDecodeError, TypeError):
        allowed_paths = []
    return Project(
        id=row["id"],
        path=row["path"],
        name=row["name"],
        created_at=row["created_at"],
        last_opened_at=row["last_opened_at"],
        allowed_paths=allowed_paths,
        # M3: 新列可能不存在（旧 schema）或为 NULL（旧行）
        description=row["description"] if "description" in row.keys() else None,  # noqa: SIM118,
        instructions=row["instructions"] if "instructions" in row.keys() else None,  # noqa: SIM118
        # Project type classification (2026-09-24): 新列可能不存在（旧 schema）
        project_type=row["project_type"] if "project_type" in row.keys() else None,  # noqa: SIM118
        project_stage=row["project_stage"] if "project_stage" in row.keys() else None,  # noqa: SIM118
        vcs_mode=row["vcs_mode"] if "vcs_mode" in row.keys() and row["vcs_mode"] else "builtin",  # noqa: SIM118
        detected_type=row["detected_type"] if "detected_type" in row.keys() else None,  # noqa: SIM118
        project_sub_type=row["project_sub_type"] if "project_sub_type" in row.keys() else None,  # noqa: SIM118
        bootstrap_state=row["bootstrap_state"] if "bootstrap_state" in row.keys() else None,  # noqa: SIM118
        playbook_state=row["playbook_state"] if "playbook_state" in row.keys() else None,  # noqa: SIM118
        parent_id=row["parent_id"] if "parent_id" in row.keys() else None,  # noqa: SIM118
        discovery_source=row["discovery_source"] if "discovery_source" in row.keys() else None,  # noqa: SIM118
        status=row["status"] if "status" in row.keys() and row["status"] else "active",  # noqa: SIM118
    )


def _now_ms(now_ms: Optional[int]) -> int:
    return int(time.time() * 1000) if now_ms is None else now_ms


class ProjectRepository:
    """projects 表 CRUD + 会话归属聚合查询。"""

    def __init__(self):
        self.db = get_database()

    def register(
        self,
        path: Optional[str],
        now_ms: Optional[int] = None,
        allowed_paths: Optional[List[str]] = None,
        project_type: Optional[str] = None,
        detected_type: Optional[str] = None,
        name: Optional[str] = None,
    ) -> Project:
        """登记（或重新打开）一个项目目录，返回规范化后的项目行。

        Args:
            path: 项目目录路径
            now_ms: 时间戳（毫秒），默认当前时间
            allowed_paths: 额外允许访问的路径规则列表，默认空列表
            project_type: 项目类型（"coding"/"research"/"business"/"personal"），
                None 表示未指定（保留已有值或使用默认）
            detected_type: 自动检测的项目类型，None 表示未检测

        Raises:
            OfficePathError: 目录不存在 / 不是目录 / 含 ``..`` 段。
        """
        ts = _now_ms(now_ms)
        conn = self.db.get_connection()
        cursor = conn.cursor()

        # allowed_paths 存为 JSON 字符串
        allowed_paths_json = json.dumps(allowed_paths or [])

        if path is None:
            display_name = (name or "").strip()
            if not display_name:
                raise ValueError("Project name is required when path is not set")
            project_id = str(uuid.uuid4())
            cursor.execute(
                """
                INSERT INTO projects
                    (id, path, name, created_at, last_opened_at, allowed_paths,
                     project_type, vcs_mode, detected_type)
                VALUES (?, NULL, ?, ?, ?, ?, ?, 'builtin', NULL)
                """,
                (
                    project_id,
                    display_name,
                    ts,
                    ts,
                    allowed_paths_json,
                    project_type or "personal",
                ),
            )
            conn.commit()
            row = cursor.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
            assert row is not None
            return _row_to_project(row)

        canonical = validate_workspace(Path(path))
        canonical_str = str(canonical)
        display_name = (name or "").strip() or canonical.name

        # 推断 vcs_mode: 如果 project_type 是 "coding" 且存在 .git，用 "git"
        vcs_mode = "git" if (
            project_type == "coding" and (canonical / ".git").exists()
        ) else "builtin"

        cursor.execute(
            """
            INSERT INTO projects
                (id, path, name, created_at, last_opened_at, allowed_paths,
                 project_type, vcs_mode, detected_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                last_opened_at = excluded.last_opened_at,
                project_type = COALESCE(excluded.project_type, projects.project_type),
                detected_type = COALESCE(excluded.detected_type, projects.detected_type)
            """,
            (
                str(uuid.uuid4()), canonical_str, display_name, ts, ts,
                allowed_paths_json, project_type, vcs_mode, detected_type,
            ),
        )
        conn.commit()

        row = cursor.execute(
            "SELECT * FROM projects WHERE path = ?", (canonical_str,)
        ).fetchone()
        assert row is not None  # 刚写入
        if name and row["name"] != display_name:
            cursor.execute(
                "UPDATE projects SET name = ? WHERE id = ?",
                (display_name, row["id"]),
            )
            conn.commit()
            row = cursor.execute(
                "SELECT * FROM projects WHERE id = ?", (row["id"],)
            ).fetchone()
            assert row is not None
        return _row_to_project(row)

    def get(self, project_id: str) -> Optional[Project]:
        conn = self.db.get_connection()
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return None if row is None else _row_to_project(row)

    def list(
        self,
        limit: int = DEFAULT_LIST_LIMIT,
        offset: int = 0,
        status: Optional[str] = None,
    ) -> List[Project]:
        """项目清单。

        ``status`` 为 None 时保持旧行为（全量），路由层用显式 ``active`` /
        ``archived`` 过滤归档，避免归档项目混进侧栏 active 清单。
        """
        conn = self.db.get_connection()
        where = ""
        params: List[object] = []
        if status is not None:
            where = "WHERE status = ?"
            params.append(status)
        rows = conn.execute(
            f"""
            SELECT * FROM projects
            {where}
            ORDER BY last_opened_at DESC, created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        return [_row_to_project(row) for row in rows]

    def count(self, status: Optional[str] = None) -> int:
        """项目总数（与 ``list(status=...)`` 同一筛选口径）。"""
        conn = self.db.get_connection()
        if status is None:
            row = conn.execute("SELECT COUNT(*) AS total FROM projects").fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM projects WHERE status = ?",
                (status,),
            ).fetchone()
        return int(row["total"]) if row is not None else 0

    def touch(self, project_id: str, now_ms: Optional[int] = None) -> bool:
        """刷新最近打开时间（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET last_opened_at = ? WHERE id = ?",
            (_now_ms(now_ms), project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def remove(self, project_id: str) -> bool:
        """硬删除项目注册行。

        磁盘文件与会话/绑定保留；项目域配置（规则、资料、里程碑、规程）由
        ``ON DELETE CASCADE`` 一并删除。只想隐藏时使用 ``update_status(archived)``。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()
        return cursor.rowcount > 0

    def session_stats(self) -> Dict[str, Tuple[int, Optional[str]]]:
        """按项目聚合未归档会话：project_id → (会话数, 最近会话 id)。

        项目归属只读 ``sessions.project_id``（2026-12-19 起显式关系），
        不再从 workspace 绑定路径推导。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT s.project_id AS project_id,
                   COUNT(s.id) AS session_count,
                   (
                       SELECT s2.id
                       FROM sessions s2
                       WHERE s2.project_id = s.project_id AND s2.is_archived = 0
                       ORDER BY s2.updated_at DESC, s2.id DESC
                       LIMIT 1
                   ) AS last_session_id
            FROM sessions s
            WHERE s.project_id IS NOT NULL AND s.is_archived = 0
            GROUP BY s.project_id
            """
        ).fetchall()
        return {
            row["project_id"]: (
                int(row["session_count"]),
                row["last_session_id"] if row["last_session_id"] is not None else None,
            )
            for row in rows
        }

    def sessions_for_project(
        self,
        project_id: str,
        limit: int = PROJECT_SESSIONS_LIMIT,
        offset: int = 0,
        query: Optional[str] = None,
    ) -> List[Session]:
        """列出显式归属某项目的未归档会话（最近更新优先）。

        ``query`` 只匹配标题，供项目工作台会话列表搜索；不改变无参调用的
        既有行为（limit=20、offset=0、无搜索）。
        """
        conn = self.db.get_connection()
        where_query = ""
        search_params: List[object] = []
        if query:
            where_query = " AND s.title LIKE ?"
            search_params.append(f"%{query}%")
        rows = conn.execute(
            f"""
            SELECT s.* FROM sessions s
            WHERE s.project_id = ? AND s.is_archived = 0
            {where_query}
            ORDER BY s.updated_at DESC, s.id DESC
            LIMIT ? OFFSET ?
            """,
            (project_id, *search_params, limit, offset),
        ).fetchall()
        return [Session.from_row(row) for row in rows]

    def count_sessions_for_project(
        self,
        project_id: str,
        query: Optional[str] = None,
    ) -> int:
        """项目未归档会话总数（与 ``sessions_for_project`` 同一筛选口径）。"""
        conn = self.db.get_connection()
        where_query = ""
        search_params: List[object] = []
        if query:
            where_query = " AND s.title LIKE ?"
            search_params.append(f"%{query}%")
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS total FROM sessions s
            WHERE s.project_id = ? AND s.is_archived = 0
            {where_query}
            """,
            (project_id, *search_params),
        ).fetchone()
        return int(row["total"]) if row is not None else 0

    def search(self, query: str, limit: int = 10) -> List[Project]:
        """按名称/路径模糊搜索项目（P7 全局搜索接入，最近打开优先）。

        与 SessionRepository.search 同约定：LIKE 不转义 ``%``/``_``。
        """
        conn = self.db.get_connection()
        pattern = f"%{query}%"
        rows = conn.execute(
            """
            SELECT * FROM projects
            WHERE name LIKE ? OR path LIKE ?
            ORDER BY last_opened_at DESC, id DESC
            LIMIT ?
            """,
            (pattern, pattern, limit),
        ).fetchall()
        return [_row_to_project(row) for row in rows]

    def update_description(self, project_id: str, description: Optional[str]) -> bool:
        """更新项目描述（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET description = ? WHERE id = ?",
            (description, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_name(self, project_id: str, name: str) -> bool:
        """更新项目显示名（不触碰磁盘目录名，不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET name = ? WHERE id = ?",
            (name, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_instructions(self, project_id: str, instructions: Optional[str]) -> bool:
        """更新项目指令（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET instructions = ? WHERE id = ?",
            (instructions, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_allowed_paths(self, project_id: str, allowed_paths: List[str]) -> bool:
        """更新项目的额外允许访问路径规则列表。

        Args:
            project_id: 项目 ID
            allowed_paths: 新的路径规则列表（如 ["~/Documents/**", "/tmp/*"]）

        Returns:
            True 如果更新成功，False 如果项目不存在
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        allowed_paths_json = json.dumps(allowed_paths)
        cursor.execute(
            "UPDATE projects SET allowed_paths = ? WHERE id = ?",
            (allowed_paths_json, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_project_type(
        self, project_id: str, project_type: Optional[str]
    ) -> bool:
        """更新项目类型（不存在返回 False）。

        Args:
            project_id: 项目 ID
            project_type: "coding" | "research" | "business" | "personal" | None
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET project_type = ? WHERE id = ?",
            (project_type, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_project_stage(
        self, project_id: str, project_stage: Optional[str]
    ) -> bool:
        """更新项目阶段（不存在返回 False）。

        Args:
            project_id: 项目 ID
            project_stage: 按项目类型有不同枚举值
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET project_stage = ? WHERE id = ?",
            (project_stage, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_status(self, project_id: str, status: str) -> bool:
        """更新项目生命周期状态（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET status = ? WHERE id = ?",
            (status, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_vcs_mode(self, project_id: str, vcs_mode: str) -> bool:
        """更新项目版本控制模式 ("git" | "builtin")。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET vcs_mode = ? WHERE id = ?",
            (vcs_mode, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_project_sub_type(
        self, project_id: str, project_sub_type: Optional[str]
    ) -> bool:
        """更新项目子类型（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET project_sub_type = ? WHERE id = ?",
            (project_sub_type, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_bootstrap_state(self, project_id: str, state_json: str) -> bool:
        """更新项目 AI 初始化状态 JSON（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET bootstrap_state = ? WHERE id = ?",
            (state_json, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_playbook_state(self, project_id: str, state_json: Optional[str]) -> bool:
        """更新项目规程状态 JSON（不存在返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET playbook_state = ? WHERE id = ?",
            (state_json, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def update_nesting(
        self,
        project_id: str,
        parent_id: Optional[str],
        discovery_source: Optional[str],
    ) -> bool:
        """更新项目嵌套关系（parent_id + discovery_source）。

        由 workspace_scanner 在扫描时调用，写入派生的父子关系和发现来源。
        不存在返回 False。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET parent_id = ?, discovery_source = ? WHERE id = ?",
            (parent_id, discovery_source, project_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def get_project_for_workspace(self, workspace_path: str) -> Optional[Project]:
        """按 workspace path 查找项目（用于上下文注入时定位 project_id）。"""
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM projects WHERE path = ?", (workspace_path,)
        ).fetchone()
        return None if row is None else _row_to_project(row)


def _openable_project(project_id: str, now_ms: Optional[int]) -> Project:
    """取项目、校验目录仍在磁盘上并刷新 last_opened_at（open / create_session 共用）。"""
    repo = ProjectRepository()
    project = repo.get(project_id)
    if project is None:
        raise ProjectNotFoundError(f"Project '{project_id}' is not registered")

    if project.path is not None:
        try:
            validate_workspace(Path(project.path))
        except OfficePathError as exc:
            raise ProjectPathMissingError(
                f"Project directory is missing on disk: {project.path}"
            ) from exc

    repo.touch(project_id, now_ms)
    return project


def _new_bound_session(project: Project, now_ms: Optional[int]) -> Session:
    """新建会话（标题取项目名，会话列表里即可辨识归属）并绑定到项目目录。"""
    session = SessionRepository().create(title=project.name, project_id=project.id)
    if project.path is not None:
        bind_session_workspace(
            get_database().get_connection(), session.id, project.path, now_ms=now_ms
        )
    return session


def open_project(
    project_id: str, now_ms: Optional[int] = None
) -> Tuple[Project, Session, bool]:
    """打开项目：返回 ``(项目, 会话, 是否新建了会话)``。

    语义对标主流工具"点击最近项目"：目录仍在磁盘上 → 刷新 last_opened_at，
    优先复用该项目最近活跃会话；一个都没有 → 新建会话并绑定到项目目录
    （标题取项目名，会话列表里即可辨识归属）。目录已消失 → 抛
    ``ProjectPathMissingError``，由路由层映射 410，让前端提示移除或重选。
    """
    project = _openable_project(project_id, now_ms)

    existing = ProjectRepository().sessions_for_project(project.id, limit=1)
    if existing:
        return project, existing[0], False

    session = _new_bound_session(project, now_ms)
    logger.info("project open: 新建会话 %s 绑定项目 %s", session.id, project.path)
    return project, session, True


def create_project_session(
    project_id: str, now_ms: Optional[int] = None
) -> Tuple[Project, Session]:
    """在项目下显式新建一个会话并绑定项目目录：返回 ``(项目, 新会话)``。

    与 ``open_project`` 的区别：open 优先**复用**最近活跃会话（点击最近项目），
    这里**总是新建**（侧栏项目行的「+」按钮）。同样先校验目录仍在磁盘上：目录已消失 →
    ``ProjectPathMissingError``，不静默重建绑定。
    """
    project = _openable_project(project_id, now_ms)
    session = _new_bound_session(project, now_ms)
    logger.info("project create_session: 新建会话 %s 绑定项目 %s", session.id, project.path)
    return project, session


def register_quietly(path: str, now_ms: Optional[int] = None) -> Optional[Project]:
    """容错登记：失败记日志返回 None，绝不抛（供跨域写侧联动使用）。

    P6 桥接用——wiki open/create 成功后顺手把目录同步进侧栏项目清单；
    注册表写入失败不应影响 wiki 主流程。
    """
    try:
        return ProjectRepository().register(path, now_ms=now_ms)
    except Exception as exc:  # noqa: BLE001 — 跨域联动失败只降级
        logger.info("project register_quietly skipped for %s: %s", path, exc)
        return None


__all__ = [
    "DEFAULT_LIST_LIMIT",
    "PROJECT_SESSIONS_LIMIT",
    "Project",
    "ProjectNotFoundError",
    "ProjectPathMissingError",
    "ProjectRepository",
    "create_project_session",
    "open_project",
    "register_quietly",
]
