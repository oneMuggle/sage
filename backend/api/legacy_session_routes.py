"""
Legacy 会话 CRUD 路由 (S7-3, P7 — 从 legacy_routes.py 拆出)。

拆分原则 (零行为变更):
- 复用 legacy_routes 的同一个 ``router`` 对象 —— 本模块被 import 时端点
  即注册到该 router; main.py 必须在 ``include_router(legacy_router)``
  之前 import 本模块 (import 顺序即装配顺序)。
- 会话 CRUD + 会话级模型覆盖 (G5) 属纯 DB/KV 操作, 不依赖 chat
  producer/stream 机制, 可独立成模块; compact/fork 仍留在
  legacy_routes (与 LLM 装配、流注册表耦合)。
- 委托范围: 7 个端点 (POST/GET /sessions, GET/PUT /sessions/{id}/model,
  GET/PATCH/DELETE /sessions/{id})。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel

from backend.api.error_contract import error_json
from backend.api.legacy_routes import (
    SessionCreate,
    SessionUpdate,
    get_session_repo,
    router,
)
from backend.chat.compaction import (
    MIN_COMPACT_MESSAGE_COUNT,
    CompactionError,
    compact_messages,
    should_compact,
)
from backend.chat.running_work import render_running_work
from backend.chat.specialist_binding import validate_specialist_id
from backend.data.answer_version_repo import AnswerVersionError, AnswerVersionRepository
from backend.data.database import get_database, make_with_db_lock
from backend.data.participant_repo import (
    add_participants,
    list_participants,
    remove_participant,
)
from backend.data.session_repo import (
    ForkSourceNotFoundError,
    MessageRepository,
    SessionRepository,
    fork_session as fork_session_core,
)
from backend.office.session_workspace import bind_session_workspace
from backend.orchestration.llm_factory import (
    SESSION_MODEL_OVERRIDES_KEY,
    load_session_model_overrides,
)
from backend.services.default_workspace import DefaultWorkspaceResolver
from backend.services.job_registry import get_job_registry

# S7-3/L1 (P8): 本模块自持 with_db_lock 绑定 —— make_with_db_lock 会把
# wrapper.__globals__ 重绑到调用方模块, FastAPI 在该命名空间解析 body 模型
# (ForkSessionRequest 定义于本模块, 不在 legacy_routes)。
with_db_lock = make_with_db_lock(globals())

logger = logging.getLogger(__name__)

__all__ = ["SessionModelOverride"]


def _fire_session_hook(event: str, session_id: str, **extra: Any) -> None:
    """触发 session_start / session_stop 生命周期钩子 (observe-only, fail-open)。

    本模块端点是同步 ``def`` (FastAPI 在线程池中执行, 该线程无运行中的
    事件循环), 因此经 ``run_event_hooks_sync`` 桥接。钩子的任何故障都被
    吞掉 —— 生命周期通知绝不能影响会话 CRUD 本身。
    """
    try:
        from backend.data.settings_repo import SettingsRepository
        from backend.hooks.config import load_hooks
        from backend.hooks.runner import build_session_payload, run_event_hooks_sync

        hooks = load_hooks(SettingsRepository())
        if not hooks:
            return
        payload = build_session_payload(event, session_id, extra=extra or None)
        run_event_hooks_sync(hooks, event, "", payload)
    except Exception as exc:  # pragma: no cover — 防御性, fail-open
        logger.debug("session hook %s dispatch failed (fail-open): %s", event, exc)


class SessionModelOverride(BaseModel):
    model_config = {"protected_namespaces": ()}

    model: str


@router.post("/sessions", response_model=dict)
@with_db_lock
def create_session(data: SessionCreate, repo: SessionRepository = Depends(get_session_repo)):
    """创建新会话并绑定默认工作区。

    工作区解析顺序（详见 backend/services/default_workspace.py）：
    project_path → session_binding → user_preference → detected_root → scratch → None。
    解析失败（连 scratch 都不可用）时响应里 ``workspace_binding`` 为 null，
    前端据此渲染"选择文件夹"引导，不会阻塞会话创建。

    2026-11-04: 当 ``skip_workspace_binding=True`` 时跳过工作区解析链，不绑定任何
    工作区。用于前端用户明确选择"不绑定项目"的场景，语义对齐主流 AI 应用
    (Cursor / Cline / Windsurf) 的"显式选择 > 自动推断"原则。
    """
    # M0 (2026-11-03): 会话级专家绑定。校验失败整体拒绝，不写半截数据。
    try:
        bound_specialist = validate_specialist_id(data.specialist_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # 2026-11-07 M2 群聊：participant_ids 非空（或显式 group）→ group 会话
    participant_ids = [
        pid for pid in (data.participant_ids or []) if isinstance(pid, str) and pid
    ]
    is_group = bool(participant_ids) or data.conversation_type == "group"
    session = repo.create(
        title=data.title,
        parent_id=data.parent_id,
        specialist_id=bound_specialist,
        conversation_type="group" if is_group else "dm",
    )
    if participant_ids:
        from backend.data.agent_repo import AgentRepository

        agent_repo = AgentRepository()
        valid_ids = [pid for pid in participant_ids if agent_repo.get(pid) is not None]
        conn = get_database().get_connection()
        add_participants(
            conn,
            session.id,
            valid_ids,
            host_agent_id=bound_specialist if bound_specialist != "primary" else None,
        )

    workspace_binding: Optional[Dict[str, Any]] = None
    try:
        resolver = DefaultWorkspaceResolver()
        if data.skip_workspace_binding:
            resolution = resolver.resolve_to_default()
        else:
            resolution = resolver.resolve_default_workspace(
                detected_root=data.detected_root
            )
        if resolution is not None:
            conn = get_database().get_connection()
            bind_session_workspace(conn, session.id, resolution.path)
            workspace_binding = {
                "path": resolution.path,
                "source": resolution.source.value,
                "is_fallback": resolution.is_fallback,
            }
    except Exception as exc:  # noqa: BLE001 — 工作区解析失败不能阻塞会话创建
        logger.warning(
            "create_session: workspace resolution/bind failed (fail-open)",
            extra={"session_id": session.id, "reason": str(exc)},
        )

    # Phase 2: session_start 生命周期钩子 (observe-only, fail-open)
    _fire_session_hook("session_start", session.id, title=session.title)

    result = session.to_dict()
    result["workspace_binding"] = workspace_binding
    return result


@router.get("/sessions", response_model=List[dict])
@with_db_lock
def list_sessions(
    limit: int = 100,
    offset: int = 0,
    archived: Optional[bool] = None,
    repo: SessionRepository = Depends(get_session_repo),
):
    """获取会话列表。

    ``archived=true`` 时只返回已归档会话（侧栏归档视图）；缺省只返回未归档，
    与既有调用方行为一致。
    """
    sessions = repo.list(limit=limit, offset=offset, archived=archived)
    result = [s.to_dict() for s in sessions]
    # P0-4 (UI 优化方案 2026-09-13): 批量附加 last_message_preview(每个会话最后一条
    # user/assistant 消息截断 40 字符),空会话 → None。
    previews = _batch_last_message_previews([s.id for s in sessions])
    for item in result:
        item["last_message_preview"] = previews.get(item["id"])
    return result


def _batch_last_message_previews(session_ids: List[str]) -> Dict[str, str]:
    """批量取每个会话的最后一条 user/assistant 消息预览(截断 40 字符)。"""
    if not session_ids:
        return {}
    conn = get_database().get_connection()
    cursor = conn.cursor()
    placeholders = ",".join("?" for _ in session_ids)
    cursor.execute(
        f"""
        SELECT m.session_id, SUBSTR(m.content, 1, 40) AS preview
        FROM messages m
        INNER JOIN (
            SELECT session_id, MAX(created_at) AS max_created
            FROM messages
            WHERE role IN ('user', 'assistant')
              AND session_id IN ({placeholders})
            GROUP BY session_id
        ) latest ON m.session_id = latest.session_id
                AND m.created_at = latest.max_created
        WHERE m.role IN ('user', 'assistant')
          AND m.session_id IN ({placeholders})
        """,
        list(session_ids) + list(session_ids),
    )
    return {row["session_id"]: row["preview"] for row in cursor.fetchall()}


@router.get("/sessions/{session_id}/model")
def get_session_model(session_id: str):
    """读取某会话的模型覆盖；未设置返回 {"model": null}。"""
    override = load_session_model_overrides().get(session_id)
    return {"session_id": session_id, "model": override}


@router.put("/sessions/{session_id}/model")
def set_session_model(session_id: str, payload: SessionModelOverride):
    """设置/清除（model 传空串）某会话的模型覆盖。

    设置后该会话的 chat 固定用此模型（端点仍取全局选择）；传空串清除
    覆盖，回到全局选择。非法值整体拒绝，绝不部分写入。
    """
    model = payload.model.strip() if isinstance(payload.model, str) else ""
    overrides = load_session_model_overrides()
    if model:
        overrides[session_id] = model
    else:
        overrides.pop(session_id, None)
    try:
        from backend.data.settings_repo import SettingsRepository

        SettingsRepository().set(
            SESSION_MODEL_OVERRIDES_KEY,
            json.dumps(overrides, ensure_ascii=False),
            value_type="json",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"写入会话模型覆盖失败: {exc}")
    return {"session_id": session_id, "model": model or None}


@router.get("/sessions/{session_id}", response_model=dict)
@with_db_lock
def get_session(session_id: str, repo: SessionRepository = Depends(get_session_repo)):
    """获取单个会话"""
    session = repo.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session.to_dict()


@router.patch("/sessions/{session_id}", response_model=dict)
@with_db_lock
def update_session(
    session_id: str, data: SessionUpdate, repo: SessionRepository = Depends(get_session_repo)
):
    """更新会话"""
    update_data = {}
    if data.title is not None:
        update_data["title"] = data.title
    if data.is_pinned is not None:
        update_data["is_pinned"] = 1 if data.is_pinned else 0
    if data.is_archived is not None:
        update_data["is_archived"] = 1 if data.is_archived else 0
    fields_set = getattr(data, "model_fields_set", None) or getattr(data, "__fields_set__", set())
    if "project_id" in fields_set:
        project_id = (
            data.project_id.strip()
            if isinstance(data.project_id, str)
            else data.project_id
        )
        if project_id:
            from backend.data.project_repo import ProjectRepository

            if ProjectRepository().get(project_id) is None:
                raise HTTPException(status_code=404, detail="项目不存在")
            update_data["project_id"] = project_id
        else:
            update_data["project_id"] = None
    # M0 (2026-11-03): 切换专家绑定。空串 = 解绑回主助手；非法 id 整体拒绝。
    if data.specialist_id is not None:
        try:
            update_data["specialist_id"] = validate_specialist_id(data.specialist_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    if update_data:
        repo.update(session_id, **update_data)

    session = repo.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session.to_dict()


@router.delete("/sessions/{session_id}")
@with_db_lock
def delete_session(session_id: str, repo: SessionRepository = Depends(get_session_repo)):
    """删除会话"""
    if not repo.delete(session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    # Phase 2: session_stop 生命周期钩子 (observe-only, fail-open)
    _fire_session_hook("session_stop", session_id)
    # M2.4 owner 生命周期绑定：会话没了，其名下在飞后台作业一并中止。
    get_job_registry().on_owner_disposed(session_id)
    # J7：闲时任务同样绑定 owner，级联取消排队/本进程运行中的任务。
    try:
        from backend.services.off_peak_service import get_off_peak_service

        get_off_peak_service().cancel_session_tasks(session_id)
    except Exception:  # noqa: BLE001 — 级联失败不阻断会话删除
        logger.debug("取消会话闲时任务失败: %s", session_id, exc_info=True)
    # 后台 shell 也绑定 owner：终止该会话启动的 shell 进程组，避免孤儿。
    try:
        from backend.tools.bash_session import get_registry as _get_bash_registry

        _get_bash_registry().terminate_owner_sessions(session_id)
    except Exception:  # noqa: BLE001 — 清理失败不阻断会话删除
        logger.debug("终止会话后台 shell 失败: %s", session_id, exc_info=True)
    return {"status": "ok"}


# ==================== 归档管理（对标 ZCode taskAutoArchive + 清空归档） ====================


class SessionArchiveStaleRequest(BaseModel):
    days: int  # 归档 N 天未活跃的会话，1-365


@router.post("/sessions/archive-stale", response_model=dict)
@with_db_lock
def archive_stale_sessions(
    data: SessionArchiveStaleRequest, repo: SessionRepository = Depends(get_session_repo)
):
    """归档最后活跃时间早于 N 天前的未置顶会话（自动归档 sweep 端点）"""
    if not 1 <= data.days <= 365:
        raise HTTPException(status_code=422, detail="days 需在 1-365")
    cutoff_ms = int(time.time() - data.days * 86400) * 1000
    archived = repo.archive_stale(cutoff_ms)
    return {"archived": archived}


@router.post("/sessions/purge-archived", response_model=dict)
@with_db_lock
def purge_archived_sessions(repo: SessionRepository = Depends(get_session_repo)):
    """永久删除全部归档会话（含消息）"""
    purged = repo.purge_archived()
    return {"purged": purged}



# ==================== 会话内容操作 (L1/L2, P8 — 从 legacy_routes 拆入) ====================
#
# 手动压缩 / 分叉 / 消息删除 / 消息列表 / 跨会话搜索。
# 共享机械 (_build_compaction_llm_callable / _persist_compaction /
# _compact_in_progress / _safe_log_field) 仍属 legacy_routes —— producer 的
# 自动压缩钩子同样使用; 经模块属性访问以保持测试 monkeypatch 目标兼容。

import backend.api.legacy_routes as _legacy_routes


@router.post("/sessions/{session_id}/compact", response_model=dict)
async def compact_session(session_id: str):
    """手动压缩会话上下文（M4，对应前端 /compact slash action）。

    - 200 + ``{"ok": true, "compacted": true, "before", "after", "removed"}``
    - 200 + ``{"ok": true, "compacted": false, "reason", ...}`` — 低于压缩
      地板（消息数 < 12 或 token 未达阈值），DB 不动
    - 404 — 会话不存在
    - 409 + ``{"ok": false, "error": "compact_in_progress"}`` — 同会话压缩
      正在进行（重复触发）
    - 502 + ``{"ok": false, "error"}`` — 无 LLM 配置 / 摘要失败 / 落盘失败，
      DB 不动（落盘走单事务，失败整体回滚）
    """
    session_repo = SessionRepository()
    if session_repo.get(session_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    message_repo = MessageRepository()
    messages = message_repo.get_active_segment(session_id)
    before = len(messages)

    if not should_compact(messages):
        reason = (
            "below_message_floor"
            if before < MIN_COMPACT_MESSAGE_COUNT
            else "below_token_threshold"
        )
        return {
            "ok": True,
            "compacted": False,
            "reason": reason,
            "before": before,
            "after": before,
            "removed": 0,
        }

    if session_id in _legacy_routes._compact_in_progress:
        return error_json(
            409, "compact_in_progress", "该会话正在压缩中，请勿重复触发"
        )

    llm_complete = _legacy_routes._build_compaction_llm_callable()
    if llm_complete is None:
        return error_json(
            502, "llm_not_configured", "没有可用的 LLM 配置，无法生成压缩摘要"
        )

    _legacy_routes._compact_in_progress.add(session_id)
    try:
        try:
            new_messages, removed_count = await compact_messages(messages, llm_complete)
        except CompactionError as exc:
            logger.warning(
                "[M4] compact session=%s 失败(DB 未改动): %s", _legacy_routes._safe_log_field(session_id), exc
            )
            return error_json(502, "compaction_failed", str(exc))

        try:
            after = _legacy_routes._persist_compaction(
                session_id,
                messages,
                new_messages,
                removed_count,
                running_work_note=render_running_work(session_id),
            )
        except Exception as exc:
            # 单事务已回滚——DB 保持压缩前状态（CRITICAL-1 的核心保证）。
            logger.warning(
                "[M4] compact session=%s 落盘失败(事务已回滚, DB 未改动): %s",
                _legacy_routes._safe_log_field(session_id),
                exc,
            )
            return error_json(
                502, "persist_failed", "压缩结果落盘失败，数据库未改动"
            )
    finally:
        _legacy_routes._compact_in_progress.discard(session_id)

    logger.info(
        "[M4] compact session=%s 完成: before=%s after=%s removed=%s",
        _legacy_routes._safe_log_field(session_id),
        before,
        after,
        removed_count,
    )
    return {"ok": True, "compacted": True, "before": before, "after": after, "removed": removed_count}


class ForkSessionRequest(BaseModel):
    """POST /sessions/{session_id}/fork 请求体。"""

    at_message_id: Optional[str] = None
    title: Optional[str] = None
    # U5' (对标增强第五轮批次 A): 开区间截断——复制 at_message_id 之前的
    # 消息（不含本身）。编辑重发据此分叉出"被编辑消息之前"的前缀。
    before_message: bool = False


@router.post("/sessions/{session_id}/fork", response_model=dict)
@with_db_lock
def fork_session(session_id: str, data: ForkSessionRequest):
    """从当前会话分叉出新会话（M4）。

    复制 ``at_message_id`` 及之前的全部消息（省略时复制全部）到新会话，
    消息获得新 id 但保留顺序 / 角色 / 内容 / 时间戳。新会话写入
    ``fork_root=<源 id>`` 与 ``forked_at_message_id``。

    刻意采用**全量前缀复制**而非计划文档最初的 copy-on-write 设计：
    桌面级会话只有数百条消息，复制更简单安全（详见 docs/plans/2026-07-29_session-compact-fork-m4.md）。

    - 200 + 新会话 JSON（含 fork_root / forked_at_message_id）
    - 404 + 结构化 detail — 源会话或分叉点消息不存在
    """
    try:
        forked = fork_session_core(
            SessionRepository(),
            MessageRepository(),
            session_id,
            at_message_id=data.at_message_id,
            title=data.title,
            before_message=data.before_message,
        )
    except ForkSourceNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"type": f"{exc.kind}_not_found", "message": str(exc)},
        ) from exc
    return forked.to_dict()


@router.post("/messages/{message_id}/delete")
@with_db_lock
def delete_message(message_id: str):
    """删除单条消息（物理删除，非软删）。

    对应 Tauri command ``delete_message`` (PR-2):
    - 现有消息 → 200 + ``{"deleted": true}``
    - 不存在消息 → 404 + 结构化 detail (前端可分类处理)
    - 重复删除 → 第二次 404 (幂等性)

    注: 选 POST 而非 DELETE 是为了与项目其他 `/<resource>/<id>/delete` 路由
    (sessions/{id}/delete) 保持一致; 真正的 RESTful DELETE 在 v2 改造时再做。
    """
    from backend.data.session_repo import MessageRepository

    deleted = MessageRepository().delete(message_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={
                "type": "message_not_found",
                "message": f"message {message_id} not found",
            },
        )
    return {"deleted": True}


@router.get("/sessions/{session_id}/messages", response_model=List[dict])
@with_db_lock
def get_messages(session_id: str, limit: int = 100, offset: int = 0):
    """获取会话消息"""
    repo = MessageRepository()
    messages = repo.get_by_session(session_id, limit=limit, offset=offset)
    return [m.to_dict() for m in messages]


def _snippet_around(content: str, needle: str, window: int = 80) -> str:
    """取命中点前后 ``window`` 字符的摘录（前后越界截断，中间不省略号——
    前端按单行截断展示）。多命中取第一处。"""
    lowered = content.lower()
    idx = lowered.find(needle.lower())
    if idx < 0:
        return content[: window * 2]
    start = max(0, idx - window)
    end = min(len(content), idx + len(needle) + window)
    return content[start:end]


@router.get("/search/messages")
@with_db_lock
def search_messages(
    q: str = Query(min_length=2, max_length=200),
    session_id: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=50),
):
    """跨会话消息全文搜索（F12，round5 批次 B）。

    LIKE 子串匹配（通配符转义，转义符用 ``!`` ——反斜杠在部分驱动/书写
    环境下不是稳定的单字符 ESCAPE），仅 user/assistant 行（tool/system 无
    检索价值）；新→旧排序；取 limit+1 条探测 has_more，避免 COUNT 双查。
    """
    needle = q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    pattern = f"%{needle}%"
    conn = get_database().get_connection()
    sql = """
        SELECT m.id, m.session_id, m.role, m.content, m.created_at, s.title
        FROM messages m
        JOIN sessions s ON s.id = m.session_id
        WHERE m.role IN ('user', 'assistant') AND m.content LIKE ? ESCAPE '!'
    """
    params: List[Any] = [pattern]
    if session_id:
        sql += " AND m.session_id = ?"
        params.append(session_id)
    sql += " ORDER BY m.created_at DESC LIMIT ?"
    params.append(limit + 1)
    rows = conn.execute(sql, params).fetchall()

    has_more = len(rows) > limit
    results = [
        {
            "message_id": row["id"],
            "session_id": row["session_id"],
            "session_title": row["title"],
            "role": row["role"],
            "snippet": _snippet_around(row["content"] or "", q),
            "created_at": row["created_at"],
        }
        for row in rows[:limit]
    ]
    return {"results": results, "has_more": has_more}




# ---------------------------------------------------------------------------
# Round 4 (session lineage, 对标 hermes): 压缩归档谱系查询
# ---------------------------------------------------------------------------


@router.get("/sessions/{session_id}/lineage")
def list_session_lineage(session_id: str):
    """List compaction archives (lineage children) of a session.

    归档会话本体（is_archived=1）的消息用既有 /sessions/{id}/messages 读取。

    - 200 + ``{"session_id": ..., "archives": [...]}``
    """
    from backend.data.database import get_database
    from backend.data.session_lineage import list_archives

    archives = list_archives(get_database(), session_id)
    return {"session_id": session_id, "archives": archives}


# ---------------------------------------------------------------------------
# Task 11 (2026-09-17): context-isolation 撤销入口 — 撤回自动话题切换
# ---------------------------------------------------------------------------


@router.post("/sessions/{session_id}/segments/retreat", response_model=dict)
def retreat_session_segment(session_id: str):
    """回退最近一次自动话题切换（删除最后一个 topic_separator）。

    前端 ``TopicShiftBanner`` 在用户点击"恢复完整上下文"时调用；后端
    复用 ``MessageRepository.retreat_segment``（Task 2）直接删行。

    - 200 + ``{"ok": true}`` — 成功删除了一个 separator，merge segments
    - 200 + ``{"ok": false}`` — 无 separator 可删（用户尚未触发过话题切换）
    """
    ok = MessageRepository().retreat_segment(session_id)
    return {"ok": ok}


# ---------------------------------------------------------------------------
# 对话阅读体验第二轮 C2：回答版本切换（最后一轮原位重新生成后的 ‹ 2/3 ›）
# ---------------------------------------------------------------------------


@router.get("/sessions/{session_id}/answer-versions", response_model=dict)
@with_db_lock
def list_answer_versions(session_id: str, anchor_id: Optional[str] = None):
    """列出会话最后一轮的回答版本（含当前显示的版本），按生成时间排序。

    - 200 + ``{"anchor_id", "total", "current_index", "versions": [...]}``；
      省略 ``anchor_id`` 时取最后一条 user 消息；不是最后一轮时 ``total`` 为 0。
    """
    return AnswerVersionRepository().list_versions(session_id, anchor_id)


@router.post("/sessions/{session_id}/answer-versions/{version_id}/activate", response_model=dict)
@with_db_lock
def activate_answer_version(session_id: str, version_id: str):
    """切换到指定回答版本：当前回答先归档为版本，目标版本以新 id 恢复。

    - 200 + ``{"ok": true, "restored": n}``
    - 404 —— 版本不存在或不属于该会话；409 —— 版本所在轮次已不是最后一轮
    """
    try:
        restored = AnswerVersionRepository().activate(session_id, version_id)
    except AnswerVersionError as exc:
        raise HTTPException(
            status_code=409 if exc.kind == "anchor_not_last" else 404,
            detail={"type": exc.kind, "message": str(exc)},
        ) from exc
    return {"ok": True, "restored": restored}


# ==================== M2 (2026-11-07) 群聊参与者 ====================


class ParticipantAddRequest(BaseModel):
    agent_ids: List[str] = []


@router.get("/sessions/{session_id}/participants", response_model=dict)
@with_db_lock
def get_session_participants(session_id: str):
    """列出群聊参与者（含头像 / 名字 / 角色 / 发言顺序）。"""
    conn = get_database().get_connection()
    return {"participants": list_participants(conn, session_id)}


@router.post("/sessions/{session_id}/participants", response_model=dict)
@with_db_lock
def add_session_participants(session_id: str, data: ParticipantAddRequest):
    """拉专家进群（幂等：已存在自动跳过）。

    首个成员成为 host；会话 conversation_type 升级为 group。
    - 404 —— 会话不存在
    """
    session = SessionRepository().get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail={"type": "session_not_found", "message": f"会话 {session_id!r} 不存在"},
        )

    from backend.data.agent_repo import AgentRepository

    agent_repo = AgentRepository()
    valid_ids = [
        aid for aid in data.agent_ids if isinstance(aid, str) and agent_repo.get(aid) is not None
    ]
    conn = get_database().get_connection()
    participants = add_participants(conn, session_id, valid_ids)
    conn.execute(
        "UPDATE sessions SET conversation_type = 'group' WHERE id = ?", (session_id,)
    )
    conn.commit()
    return {"participants": participants}


@router.delete("/sessions/{session_id}/participants/{agent_id}", response_model=dict)
@with_db_lock
def remove_session_participant(session_id: str, agent_id: str):
    """移除群聊成员。

    - 200 + ``{ok: true}``
    - 404 —— 该成员不存在
    """
    conn = get_database().get_connection()
    if not remove_participant(conn, session_id, agent_id):
        raise HTTPException(
            status_code=404,
            detail={"type": "participant_not_found", "message": f"成员 {agent_id!r} 不在该会话中"},
        )
    return {"ok": True}
