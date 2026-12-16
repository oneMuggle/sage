# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
# ruff: noqa: UP006, UP007, UP035 — pydantic v1 + Python 3.8 兼容：
# pydantic v1 resolve_annotations 用 eval() 处理 forward refs，
# eval 在 Python 3.8 上无法解析 PEP 585 (List[X]) 和 PEP 604 (X | Y)，
# 所以本文件保留 typing.List/Optional/Union 写法
"""
API 路由定义
"""

from __future__ import annotations

import asyncio
import contextlib
import json

# I5: 流式视觉延迟 — DONE 事件的 content 拆成 chunk 逐个入队,
# 让前端能逐字渲染 (避免 LLM 一次返回完整字符串时 "砰一下" 全显示)。
# 真 LLM streaming 需要 OpenAI stream=true + adapter 支持 tool_calls (大改),
# 先用这个 producer 端的 fake stream 解决 90% 的视觉体验。
_STREAMING_CHUNK_SIZE = 6
_STREAMING_CHUNK_DELAY_S = 0.04
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.memory import get_memory_manager
from backend.memory.feedback_store import attach_feedback
from backend.memory.quality_scorer import MemoryQualityScorer
from backend.memory.summary import (
    list_summaries_for_session as _list_summaries_for_session,
)
from backend.memory.title_text import derive_title

logger = logging.getLogger(__name__)

from backend.data.database import (  # noqa: F401 — _SQLITE_LOCK 由 with_db_lock 闭包解析
    _SQLITE_LOCK,
    make_with_db_lock,
)


def with_db_lock(func):
    """装饰器：把 sync 函数包在全局 `_SQLITE_LOCK` 内,串行化 SQLite 访问。

    D3 同款（镜像 orch_routes）：make_with_db_lock 把 wrapper 的
    __globals__ 重绑到本模块（FastAPI 字符串注解须在本模块解析，body
    模型如 MemorySaveRequest），_SQLITE_LOCK 经 import 共享同一对象，
    与 legacy_routes 的锁语义一致。
    """
    return make_with_db_lock(globals())(func)


_MEMORY_LIST_MAX_PAGE_SIZE = 100
_MEMORY_LIST_MAX_FETCH = 1000
_MEMORY_LIST_MAX_PAGE = _MEMORY_LIST_MAX_FETCH // _MEMORY_LIST_MAX_PAGE_SIZE

router = APIRouter()


def _filter_items_by_agent(
    items: List[Dict[str, Any]],
    agent_id: Optional[str],
) -> List[Dict[str, Any]]:
    """按 agent 维度精确过滤列表（M3-Task 6 管理视图）。

    精确匹配（与存储层的"私有 ∪ 共享"语义不同，管理视图要能定位某专家私有行）：

    - ``agent_id is None``：不过滤（默认管理口径，全量返回）。
    - ``agent_id == 'shared'``：仅返回 ``agent_id IS NULL`` 的共享行。
    - 其它字符串：仅返回 ``agent_id == <value>`` 的私有行。

    工作记忆 / 摘要行无 ``agent_id`` 字段：按 ``get('agent_id')`` 取到
    None，匹配共享语义； specialist-x 精确匹配时会被剔除（符合管理视图预期）。
    """
    if agent_id is None:
        return items
    if agent_id == "shared":
        return [it for it in items if not it.get("agent_id")]
    return [it for it in items if it.get("agent_id") == agent_id]


# ==================== 记忆 list/summaries API（C1 第一刀第二片）=====
@router.get("/memory/list")
@with_db_lock
def list_memories(
    page: int = 1,
    page_size: int = 20,
    offset: Optional[int] = None,
    type: Optional[str] = None,
    session_id: Optional[str] = None,
    agent_id: Optional[str] = None,
):
    """获取记忆列表（带 layer / source / 分页 envelope）。

    Task 2 起:
    - 分页参数 clamp 到合法范围 (``page >= 1``, ``page_size`` in ``[1, 100]``)。
    - 返回 envelope ``{items, total, page, page_size, layer, source_breakdown}``,
      替代旧实现返回裸 list 的契约。
    - ``type`` 可为 ``None`` / ``''`` / ``'all'`` → 合并 episodic + semantic
      (其他 type 仍走对应层)。
    - 每条记录带 ``source`` (``'episodic'`` / ``'semantic'``) 与 ``layer``
      字段,与 ``MemoryManager.search_memories`` 对齐。

    批次三 step 6 起 (spec §4.3 line 150):
    - ``type=None`` / ``'all'`` / ``''`` 现在合并**四层**: working +
      session_summary + episodic + semantic（不再只返回 episodic + semantic）。
    - 新增 ``offset`` query 参数：调用方可直接传 offset 游标,不必先算 page。
    - 新增 ``session_id`` query 参数: 按 session 隔离列表,呼应 step 5 的
      session 隔离不变量。
    - ``source_breakdown`` 输出新增 ``working`` 和 ``session_summary`` 计数。
    """
    try:
        # 1. 输入 clamp
        safe_page = max(
            1,
            min(
                _MEMORY_LIST_MAX_PAGE,
                int(page) if page is not None else 1,
            ),
        )
        safe_page_size = max(
            1,
            min(
                _MEMORY_LIST_MAX_PAGE_SIZE,
                int(page_size) if page_size is not None else 20,
            ),
        )
        # offset 默认从 page 派生;调用方显式传 offset 时优先使用。
        safe_offset = (
            max(0, int(offset))
            if offset is not None
            else (safe_page - 1) * safe_page_size
        )
        fetch_limit = min(
            _MEMORY_LIST_MAX_FETCH,
            safe_offset + safe_page + safe_page_size,
        )
        normalized_type = type if type and type not in ("", "all") else None

        mm = get_memory_manager()
        # 2. 取数 (按 type 路由)
        if normalized_type == "long_term":
            # 长期记忆视图：仅 episodic + semantic；working/session_summary
            # 是会话运行态上下文，仍可通过各自 type 显式查看。
            episodic_items = mm.episodic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            semantic_items = mm.semantic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            attach_feedback(mm.episodic.db, episodic_items)
            attach_feedback(mm.episodic.db, semantic_items)
            scorer = _build_quality_scorer(episodic_items, semantic_items)
            merged = _enrich_memory_records(
                episodic_items,
                layer="episodic",
                source="episodic",
                scorer=scorer,
            )
            merged.extend(
                _enrich_memory_records(
                    semantic_items,
                    layer="semantic",
                    source="semantic",
                    scorer=scorer,
                )
            )
            merged = _filter_items_by_agent(merged, agent_id)
            merged.sort(
                key=lambda x: x.get("created_at_ms", x.get("timestamp_ms", 0)),
                reverse=True,
            )
            items = merged
            if agent_id is not None:
                total = len(items)
                source_breakdown = {
                    "working": 0,
                    "session_summary": 0,
                    "episodic": sum(
                        1 for it in items if it.get("source") == "episodic"
                    ),
                    "semantic": sum(
                        1 for it in items if it.get("source") == "semantic"
                    ),
                }
            else:
                total = mm.episodic.count(session_id=session_id) + mm.semantic.count(
                    session_id=session_id
                )
                source_breakdown = {
                    "working": 0,
                    "session_summary": 0,
                    "episodic": len(episodic_items),
                    "semantic": len(semantic_items),
                }
        elif normalized_type == "episodic":
            episodic_items = mm.episodic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            # P1: 打分前挂载用户反馈（👍 加分 / 👎 扣分）。
            attach_feedback(mm.episodic.db, episodic_items)
            scorer = _build_quality_scorer(episodic_items)
            items = _filter_items_by_agent(
                _enrich_memory_records(
                    episodic_items, layer="episodic", source="episodic", scorer=scorer
                ),
                agent_id,
            )
            # step 5: session_id 给定时,total 必须按会话统计,否则分页 envelope
            # 会把其它会话的内存以 total 形式泄漏给 UI
            # M3-Task 6: agent_id 过滤时 total 以过滤后条数为准
            total = (
                len(items)
                if agent_id is not None
                else mm.episodic.count(session_id=session_id)
            )
            source_breakdown = {
                "working": 0,
                "session_summary": 0,
                "episodic": len(items),
                "semantic": 0,
            }
        elif normalized_type == "semantic":
            semantic_items = mm.semantic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            # P1: 打分前挂载用户反馈（👍 加分 / 👎 扣分）。
            attach_feedback(mm.episodic.db, semantic_items)
            scorer = _build_quality_scorer(semantic_items)
            items = _filter_items_by_agent(
                _enrich_memory_records(
                    semantic_items, layer="semantic", source="semantic", scorer=scorer
                ),
                agent_id,
            )
            total = (
                len(items)
                if agent_id is not None
                else mm.semantic.count(session_id=session_id)
            )
            source_breakdown = {
                "working": 0,
                "session_summary": 0,
                "episodic": 0,
                "semantic": len(items),
            }
        elif normalized_type == "working":
            working_items = mm.working.get_context(
                session_id=session_id, limit=fetch_limit
            ) if session_id else list(mm.working.messages)[-fetch_limit:]
            items = _filter_items_by_agent(
                _enrich_working_records(working_items, session_id=session_id),
                agent_id,
            )
            total = len(items)
            source_breakdown = {
                "working": len(items),
                "session_summary": 0,
                "episodic": 0,
                "semantic": 0,
            }
        elif normalized_type == "session_summary":
            # step 6 兼容:旧 MemoryManager 没有 summary_store → 返空 envelope,不 500
            if mm.summary_store is None or not session_id:
                items = []
                total = 0
            else:
                summaries = _list_summaries_for_session(
                    db=mm.summary_store.db,
                    session_id=session_id,
                    limit=fetch_limit,
                )
                items = _filter_items_by_agent(
                    _enrich_summary_records(summaries),
                    agent_id,
                )
                total = len(items)
            source_breakdown = {
                "working": 0,
                "session_summary": total,
                "episodic": 0,
                "semantic": 0,
            }
        else:
            # 'all' / '' / None → 合并四层: working + session_summary +
            # episodic + semantic,按 created_at 倒序
            episodic_items = mm.episodic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            semantic_items = mm.semantic.get_recent(
                limit=fetch_limit, session_id=session_id
            )
            # P1: 打分前挂载用户反馈（👍 加分 / 👎 扣分）。
            attach_feedback(mm.episodic.db, episodic_items)
            attach_feedback(mm.episodic.db, semantic_items)

            # Working memory: 当 session_id 给定时取该会话;否则取全局最后 N 条
            if session_id:
                working_items = mm.working.get_context(
                    session_id=session_id, limit=fetch_limit
                )
            else:
                # 全局视图: 跨会话聚合(粗粒度,按 timestamp 排序)
                working_items = list(mm.working.messages)[-fetch_limit:]

            # Session summaries: 只在 session_id 给定时注入
            # (不输出"全 session 摘要",以防跨 session 串味)
            summaries = []
            if session_id and mm.summary_store is not None:
                summaries = _list_summaries_for_session(
                    db=mm.summary_store.db,
                    session_id=session_id,
                    limit=fetch_limit,
                )

            merged: List[Dict] = []
            # all 视图里 episodic 与 semantic 互为独特性语料 —— 两层的
            # 重复内容都该被识别,否则同一事实在两层各存一份仍打满分
            scorer = _build_quality_scorer(episodic_items, semantic_items)
            merged.extend(
                _enrich_memory_records(
                    episodic_items,
                    layer="episodic",
                    source="episodic",
                    scorer=scorer,
                )
            )
            merged.extend(
                _enrich_memory_records(
                    semantic_items,
                    layer="semantic",
                    source="semantic",
                    scorer=scorer,
                )
            )
            merged.extend(_enrich_working_records(working_items, session_id=session_id))
            merged.extend(_enrich_summary_records(summaries))
            # M3-Task 6: agent_id 精确过滤（管理视图，与存储层的私有∪共享语义不同）
            merged = _filter_items_by_agent(merged, agent_id)
            # 按 created_at_ms / timestamp 倒序
            merged.sort(
                key=lambda x: x.get("created_at_ms", x.get("timestamp_ms", 0)),
                reverse=True,
            )
            items = merged
            # M3-Task 6: agent_id 给定时 total 以过滤后条数为准
            if agent_id is not None:
                total = len(items)
            else:
                try:
                    # step 5: total 必须按 session 隔离,否则 envelope 会把其它
                    # 会话的条目数泄漏给当前会话的 UI
                    total = (
                        mm.episodic.count(session_id=session_id)
                        + mm.semantic.count(session_id=session_id)
                        + len(working_items)
                        + len(summaries)
                    )
                except Exception:
                    total = len(items)
            if agent_id is not None:
                # M3-Task 6: 过滤态下 source_breakdown 必须与 filtered total 同源，
                # 否则计数会把其它专家的私有行数量泄漏给当前 UI。
                source_breakdown = {
                    "working": sum(
                        1 for it in items if it.get("source") == "working"
                    ),
                    "session_summary": sum(
                        1 for it in items if it.get("source") == "session_summary"
                    ),
                    "episodic": sum(
                        1 for it in items if it.get("source") == "episodic"
                    ),
                    "semantic": sum(
                        1 for it in items if it.get("source") == "semantic"
                    ),
                }
            else:
                source_breakdown = {
                    "working": len(working_items),
                    "session_summary": len(summaries),
                    "episodic": len(episodic_items),
                    "semantic": len(semantic_items),
                }

        # 3. 分页 slice
        page_items = items[safe_offset : safe_offset + safe_page_size]
        # Task 4.5: 批量补 user_feedback（一次 IN 查询，避免卡片逐条打库）
        attach_feedback(mm.episodic.db, page_items)

        # 4. Envelope
        return {
            "items": page_items,
            "total": total,
            "page": safe_page,
            "page_size": safe_page_size,
            "offset": safe_offset,
            "layer": normalized_type or "all",
            "source_breakdown": source_breakdown,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _enrich_memory_records(
    records: List[Dict[str, Any]],
    layer: str,
    source: str,
    scorer: Optional[MemoryQualityScorer] = None,
) -> List[Dict[str, Any]]:
    """给每条记忆记录补 ``source`` / ``layer`` / ``created_at_ms`` / ``quality_score``。

    字段约定:
    - ``id`` / ``content`` / ``memory_type`` / ``source`` / ``session_id``
      / ``importance`` / ``created_at_ms`` / ``summary``
    - ``created_at`` 字段若存在,映射成 ``created_at_ms``(毫秒)。
    - ``quality_score`` 可选:Phase 4 起,scorer 传入时为 0-1 浮点数;
      缺失 scorer 或 working/session_summary 等无 importance/recency
      语义的行不设该字段(前端按 null 处理)。

    ``source`` 强制覆盖(不用 setdefault):DB 里 ``source`` 列存的是
    'auto'/'manual'/'review' 之类的"写入来源",而这里我们要的是"层来源"
    (episodic/semantic)。两者语义不同,务必区分,UI 按这个字段决定走
    哪个标签样式。
    """
    enriched: List[Dict[str, Any]] = []
    for raw in records or []:
        item = dict(raw)
        item["source"] = source  # 强制覆盖,与 DB 列 source 解耦
        item["layer"] = layer
        # 2026-11-17 记忆详情化:title 缺失(存量行/旧写入路径)时确定性兜底,
        # 前端无需再把 content 首行截断当"标题"。
        if not str(item.get("title") or "").strip():
            item["title"] = derive_title(item.get("content") or item.get("summary") or "")
        # created_at (秒) → created_at_ms (毫秒)
        if "created_at_ms" not in item and "created_at" in item:
            ts = item["created_at"]
            # 数据库列存的就是毫秒（int(time.time() * 1000)），原样复制
            with contextlib.suppress(TypeError, ValueError):
                item["created_at_ms"] = int(ts)
        if scorer is not None:
            try:
                item["quality_score"] = round(scorer.calculate_quality_score(item), 3)
            except Exception:
                # 评分失败不应让整条记录丢失 —— 前端按 None 处理
                item["quality_score"] = None
        enriched.append(item)
    return enriched


def _build_quality_scorer(
    *record_lists: List[Dict[str, Any]],
) -> MemoryQualityScorer:
    """把若干层记录拼成语料,构建一个 MemoryQualityScorer。

    独特性是 O(N*M) 比较,语料太大时 scorer 内部已 cap 到 ``MAX_CORPUS``。
    空输入返回空语料 scorer(独特性恒 1.0,其他维度仍正常计算)。
    """
    corpus: List[Dict[str, Any]] = []
    for records in record_lists:
        corpus.extend(records or [])
    return MemoryQualityScorer(corpus=corpus)


def _enrich_working_records(
    messages: List[Dict[str, Any]], session_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """把工作记忆消息序列化成 ``/memory/list`` 的统一记录格式。

    工作记忆是 in-memory deque,不是 DB 行,所以这里手填
    ``source='working'`` / ``layer='working'`` 让 UI 走对应的徽章样式。
    ``created_at_ms`` 用 ``timestamp * 1000``(秒→毫秒,spec §4.4 step 1)。
    """
    enriched: List[Dict[str, Any]] = []
    for msg in messages or []:
        item = dict(msg)
        sid = item.get("session_id", session_id or "")
        seq = item.get("seq", 0)
        item["id"] = item.get("id") or f"wm:{sid}:{seq}"
        item["source"] = "working"
        item["layer"] = "working"
        item["memory_type"] = "working"
        ts = item.get("timestamp", 0)
        try:
            item["created_at_ms"] = int(float(ts) * 1000)
        except (TypeError, ValueError):
            item["created_at_ms"] = 0
        item["timestamp_ms"] = item["created_at_ms"]
        item["content"] = item.get("content", "")
        item["importance"] = item.get("importance", 0)
        # 2026-11-17 记忆详情化:工作记忆无标题列,按内容确定性推导。
        item["title"] = derive_title(item["content"])
        enriched.append(item)
    return enriched


def _enrich_summary_records(
    summaries: List[Any],
) -> List[Dict[str, Any]]:
    """把 :class:`SessionSummary` 行转成 ``/memory/list`` 的统一格式。

    ``source='session_summary'`` / ``layer='session_summary'`` 区分于持久层
    (episodic/semantic)。``created_at_ms`` 已经是 spec §4.4 规范的毫秒,
    直接透传。
    """
    enriched: List[Dict[str, Any]] = []
    for s in summaries or []:
        enriched.append(
            {
                "id": s.id,
                "source": "session_summary",
                "layer": "session_summary",
                "memory_type": "session_summary",
                "session_id": s.session_id,
                "source_turn_id": s.source_turn_id,
                "content": s.content,
                "title": derive_title(s.content),
                "status": s.status,
                "error_message": s.error_message,
                "created_at_ms": s.created_at_ms,
                "updated_at_ms": s.updated_at_ms,
                "importance": 0,
                "summary": (s.content or "")[:100],
            }
        )
    return enriched


@router.get("/memory/summaries")
@with_db_lock
def list_session_summaries(
    session_id: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
):
    """按 session 列出 session_summaries 行(批次三 step 6,spec §4.3)。

    跨 session 串味是 step 5 严令禁止的,所以 ``session_id`` **必填**:
    不存在"全部 session 的摘要列表"这种视图。漏传 session_id 直接
    400,而不是默认某 session。

    包含 READY/FAILED/PENDING 三种 status 行,这样 UI 能正确显示
    "上一次生成失败"等诊断,而不会把失败伪装成 READY。
    """
    if not session_id:
        raise HTTPException(
            status_code=400,
            detail="session_id is required for /memory/summaries "
            "(spec §4.3 step 5 forbids cross-session reads)",
        )

    try:
        safe_page = max(1, int(page))
        safe_page_size = max(
            1, min(_MEMORY_LIST_MAX_PAGE_SIZE, int(page_size))
        )
        safe_offset = (safe_page - 1) * safe_page_size

        mm = get_memory_manager()
        if mm.summary_store is None:
            # 没有 store (旧版 MemoryManager) 就直接返空,避免 500。
            return {
                "session_id": session_id,
                "items": [],
                "total": 0,
                "page": safe_page,
                "page_size": safe_page_size,
                "offset": safe_offset,
            }

        # 用 session_id 强过滤(防 step 5 跨 session 串味)
        all_rows = _list_summaries_for_session(
            db=mm.summary_store.db,
            session_id=session_id,
            limit=_MEMORY_LIST_MAX_FETCH,
        )
        total = len(all_rows)
        page_items = all_rows[safe_offset : safe_offset + safe_page_size]

        return {
            "session_id": session_id,
            "items": _enrich_summary_records(page_items),
            "total": total,
            "page": safe_page,
            "page_size": safe_page_size,
            "offset": safe_offset,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/memory/summaries/recent")
@with_db_lock
def list_recent_summary_sessions(limit: int = 20):
    """列出最近有摘要的会话（管理视图，跨会话只读聚合）。

    与 ``/memory/summaries`` 的差别：后者按单会话读取、供注入使用；
    本端点只服务记忆页的会话选择器与统计，返回会话标题/摘要数/最新
    摘要预览，不参与任何提示词注入。
    """
    try:
        safe_limit = max(1, min(_MEMORY_LIST_MAX_PAGE_SIZE, int(limit)))
        mm = get_memory_manager()
        if mm.summary_store is None:
            return {"items": [], "total_sessions": 0, "total_summaries": 0}
        conn = mm.summary_store.db.get_connection()
        rows = conn.execute(
            """
            SELECT s.session_id AS session_id,
                   COALESCE(ses.title, '') AS title,
                   COUNT(*) AS summary_count,
                   MAX(s.created_at_ms) AS updated_at_ms,
                   (SELECT s2.content FROM session_summaries s2
                     WHERE s2.session_id = s.session_id AND s2.status = 'ready'
                     ORDER BY s2.created_at_ms DESC, s2.rowid DESC LIMIT 1) AS latest_content
            FROM session_summaries s
            LEFT JOIN sessions ses ON ses.id = s.session_id
            WHERE s.status = 'ready'
            GROUP BY s.session_id
            ORDER BY updated_at_ms DESC
            LIMIT ?
            """,
            [safe_limit],
        ).fetchall()
        total_summaries = conn.execute(
            "SELECT COUNT(*) FROM session_summaries WHERE status = 'ready'"
        ).fetchone()[0] or 0
        total_sessions = conn.execute(
            "SELECT COUNT(DISTINCT session_id) FROM session_summaries"
            " WHERE status = 'ready'"
        ).fetchone()[0] or 0
        items = [
            {
                "session_id": row["session_id"],
                "title": row["title"] or "",
                "summary_count": int(row["summary_count"] or 0),
                "updated_at_ms": int(row["updated_at_ms"] or 0),
                "latest_content": row["latest_content"] or "",
            }
            for row in rows
        ]
        return {
            "items": items,
            "total_sessions": int(total_sessions),
            "total_summaries": int(total_summaries),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Wave 2 P1-4 (2026-08-14): 编排 run 读取/resume/计划更新端点挂载。
# orch_routes 用独立 APIRouter(prefix="/orch")，经 include_router 并入
# legacy_router → main.py 挂载后最终前缀 /api/v1/orch。


# ==================== 记忆可追溯性 API (Gap E / Task 5) ====================


def _get_memory_port(request: Request):
    """返回 MemoryAdapter（MemoryPort 实现）。

    生产路径：``main.py`` lifespan 把 adapter 挂在 ``app.state.memory_port``。
    测试路径（不走 lifespan）：惰性构造一个绑定当前 MemoryManager 的
    adapter —— conftest 已把 MemoryManager 重置到临时 DB，因此查询
    打到测试库。
    """
    port = getattr(request.app.state, "memory_port", None)
    if port is not None:
        return port
    from backend.adapters.out.memory.adapter import MemoryAdapter

    return MemoryAdapter(get_memory_manager())


@router.get("/memory/by-turn/{turn_id}")
async def get_memories_by_turn(turn_id: str, request: Request):
    """按来源 turn 查询记忆（可追溯性：从记忆点击跳回产生它的轮次）。"""
    memory_port = _get_memory_port(request)
    memories = await memory_port.find_by_turn(turn_id)
    return {"memories": list(memories)}


@router.get("/memory/summary/{session_id}")
async def get_session_summary(session_id: str, request: Request):
    """按会话聚合 task_summary 记忆（会话摘要 Tab）。"""
    memory_port = _get_memory_port(request)
    summaries = await memory_port.find_by_category_and_session("task_summary", session_id)
    return {"summaries": list(summaries), "session_id": session_id}


# ==================== 记忆 SSE 流 (Task 6) ====================


@router.get("/memory/events")
async def memory_events(request: Request):
    """SSE 流：订阅 ``memory_written`` 生命周期事件 (Task 6)。

    每个连接持有独立的 ``asyncio.Queue(maxsize=100)``；进程内
    HookRegistry 触发 ``memory_written`` 时把事件序列化后推给连接。
    15s 无事件时发心跳 ``: heartbeat`` 保持连接。客户端断开
    (``request.is_disconnected()``) 或请求取消时在 ``finally`` 注销
    监听器，避免 per-connection 闭包泄漏。

    Electron 主进程 (``electron/main.ts``) 通过 EventSource 消费此流，
    再通过 IPC ``sage:memory:event`` 转发给渲染进程。
    """
    from backend.memory.hooks import HookRegistry
    from backend.memory.lifecycle import MemoryWriteEvent

    hooks: HookRegistry = getattr(request.app.state, "hooks", None)
    if hooks is None:
        raise HTTPException(
            status_code=503,
            detail="memory hook registry not initialized",
        )

    queue: asyncio.Queue = asyncio.Queue(maxsize=100)

    def on_memory_written(event: object) -> None:
        """Hook 监听器（同步）：入队；队列满则丢弃并告警，绝不上抛。"""
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("memory events queue full, dropping event")

    hooks.on("memory_written", on_memory_written)

    async def event_stream():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:  # noqa: UP041 — Py3.10 asyncio.TimeoutError
                    yield ": heartbeat\n\n"
                    continue
                if not isinstance(event, MemoryWriteEvent):
                    continue
                payload = json.dumps(
                    {
                        "memory_id": event.memory_id,
                        "content": event.content,
                        "memory_type": event.memory_type,
                        "memory_category": event.memory_category,
                        "session_id": event.session_id,
                        "turn_id": event.turn_id,
                        "timestamp": event.timestamp.isoformat(),
                    },
                    ensure_ascii=False,
                )
                yield f"data: {payload}\n\n"
        finally:
            hooks.off("memory_written", on_memory_written)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
