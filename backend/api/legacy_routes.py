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
import sys

# I5: 流式视觉延迟 — DONE 事件的 content 拆成 chunk 逐个入队,
# 让前端能逐字渲染 (避免 LLM 一次返回完整字符串时 "砰一下" 全显示)。
# 真 LLM streaming 需要 OpenAI stream=true + adapter 支持 tool_calls (大改),
# 先用这个 producer 端的 fake stream 解决 90% 的视觉体验。
_STREAMING_CHUNK_SIZE = 6
_STREAMING_CHUNK_DELAY_S = 0.04

# 标题生成等待上限（秒）：DONE 已先行推送，producer 最多再等这么久让
# title_updated 事件在 SENTINEL 关闭流之前送达；超时则任务转入后台继续
# （落库后由前端轮询兜底），不阻塞流收尾过久。
_TITLE_WAIT_S = 3.0

import json
import logging
import os
import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from fastapi import APIRouter, HTTPException, Request

from backend.api.chat_request_policy import (  # C2b: 唯一实现，原五份逐字重复收编
    _check_request_within_window,
    _resolve_effective_window,
)
from backend.api.chat_stream_registry import (
    SessionBusyError,
    StreamEntry,
    StreamRegistry,
)
from backend.api.orch_plan_block import (
    PLAN_OVERRIDE_REASONING,
    build_orch_plan_block,
    load_confirmed_plan_items,
)
from backend.api.orch_routes import router as orch_routes_router
from backend.chat.executors import resolve_attachments
from backend.chat.history_context import (
    build_request_messages,
    build_request_messages_from_events,
    history_token_budget,
)
from backend.chat.sources_extractor import extract_sources_from_tool, merge_sources
from backend.chat.title_generator import (
    DEFAULT_TITLE,
    TitleGenerator,
    needs_title,
)
from backend.chat.token_estimator import estimate_agent_tools_tokens
from backend.core.errors import LLMError
from backend.core.lazy import load_attr, module_getattr
from backend.core.legacy.llm_total_timeout import llm_total_timeout_or_none
from backend.data import answer_version_repo as answer_versions
from backend.data.database import get_database
from backend.data.session_repo import (
    Message as DbMessage,
    MessageRepository,
    SessionRepository,
)
from backend.office.chat_refs import authorize_chat_office_request
from backend.office.workspace_errors import (
    WorkspaceDocumentNotFoundError,
    WorkspaceNotBoundError,
    WorkspacePathMismatchError,
    WorkspaceSessionNotFoundError,
)
from backend.orchestration.chat_dispatcher import (
    _classify_orchestration_mode,
)
from backend.orchestration.title_model_factory import TitleModelFactory
from backend.ports.llm import ModelCapabilities
from backend.services.scheduler import get_scheduler_service

if TYPE_CHECKING:
    from backend.core.legacy.agent import SageAgent

logger = logging.getLogger(__name__)

router = APIRouter()

# Phase 3 (startup perf): SageAgent 惰性解析的源模块（见 backend/core/lazy.py）
_AGENT_MODULE = "backend.core.legacy.agent"

# 保持 `patch("backend.api.legacy_routes.SageAgent")` 这类模块级属性契约：
# 首次访问时按需从源模块解析，并把真实对象缓存回 globals。
_LAZY_EXPORTS = {"SageAgent": _AGENT_MODULE}


def __getattr__(name: str) -> Any:
    return module_getattr(name, _LAZY_EXPORTS, globals(), __name__)

# 收尾后台任务强引用集合：asyncio 只持弱引用，不保留强引用时任务可能被 GC。
_POST_TURN_TASKS: Set[asyncio.Task] = set()


def _spawn_post_turn_task(coro) -> None:
    """Fire-and-forget 收尾任务（stop hooks / 记忆抽取）。

    这些是 best-effort 工作，绝不能阻塞 DONE：旧实现同步 await，记忆抽取
    打向不可达的默认 endpoint 时实测让光标停住 136s。
    """
    task = asyncio.create_task(coro)
    _POST_TURN_TASKS.add(task)
    task.add_done_callback(_POST_TURN_TASKS.discard)


async def drain_post_turn_tasks(timeout: float = 5.0) -> None:
    """等待未完成的收尾任务（测试 / 关停用）。

    ``_POST_TURN_TASKS`` 是模块级集合，跨测试事件循环会残留旧任务；
    py3.8 的 ``asyncio.wait`` 拒绝其它 loop 的 Task（ValueError），
    因此只等待当前运行 loop 上的任务。
    """
    loop = asyncio.get_running_loop()
    pending = [t for t in _POST_TURN_TASKS if not t.done() and t.get_loop() is loop]
    if pending:
        await asyncio.wait(pending, timeout=timeout)


def _event_repo():
    """SE2: SessionEventRepository 惰性构造（避免模块级 import 环）。"""
    from backend.data.session_event_repo import SessionEventRepository

    return SessionEventRepository()


def _resolve_step_confirm_flag(
    requested: Optional[bool], complexity: Optional[str]
) -> bool:
    """Phase 3 (2026-10-28): 解析步骤级确认开关。

    三态语义（与 ``ChatStreamRequest.step_confirm`` 对齐）：

    - ``None``（请求未指定）→ 自动模式：仅 ``complexity == "complex"`` 启用
      （计划文档风险表："步骤确认频繁 → 仅 complex 任务启用"）。
    - ``True`` / ``False`` → 调用方显式覆盖。

    复杂度来自 preflight 分类；preflight 关闭/无 LLM 时为 None → 不启用，
    等价于既有行为（不弹确认）。
    """
    if requested is None:
        return complexity == "complex"
    return bool(requested)


# §1.2 修复（PR #294）配套：全局 SQLite 串行化锁。
#
# Why: 34 个 `async def` handler 降级为 `def` 后，FastAPI 自动把它们 dispatch 到 anyio
# threadpool（默认 40 worker 线程）。`backend/data/database.py` 维护**单例**
# `sqlite3.Connection(check_same_thread=False)`，多线程并发访问同一连接会触发
# `cannot start a transaction within a transaction` 异常（实测，30 并发 session POST
# 即触发）。`busy_timeout=5000` 只能吸收 SQLITE_BUSY 锁冲突，不能吸收应用层事务嵌套错误。
#
# How: 用一个模块级 `threading.Lock` 串行化所有走 `_db._connection` 的写操作。锁
# 在 threadpool worker 线程内等待，**不阻塞事件循环**（事件循环的 SSE/chat handler
# 仍能持续响应）。这把"事件循环上串行跑 sync"语义平移到了"threadpool 上串行跑 sync"，
# 既修了 §1.2 阻塞问题，又避开单连接多线程冲突。
#
# Future: 计划在 PR B 把单连接拆成 thread-local connection pool（每 thread 一个
# sqlite3.Connection），那时可移除本锁。详见 `docs/plans/2026-08-09_*.md` §1.2。

# PR B §1.2 (CRITICAL fix): 共用 backend.data.database._SQLITE_LOCK,
# 而不是本模块私有的 threading.Lock。PR B 的 SqliteStorageAdapter._sync_X
# 在 to_thread worker 内获取同一把锁,两条路径才能在同一 sqlite3.Connection
# (check_same_thread=False) 上互斥,避免 "cannot start a transaction within
# a transaction"。
#
# 注意:with_db_lock 必须定义在本模块(而非 database.py)。FastAPI 在
# get_typed_signature 里用 ``call.__globals__`` 解析 `from __future__ import
# annotations` 产生的字符串注解(wrapper.__globals__ 是**定义装饰器的模块**
# 的 dict)。若 decorator 定义在 database.py,本文件 34 个带 body 模型的
# handler(ChatRequest 等)会报 PydanticUndefinedAnnotation。orch_routes.py
# 因此也保留同构的本地定义,共用同一把 _SQLITE_LOCK。
from backend.data.database import (  # noqa: F401 — _SQLITE_LOCK 由测试与文档语义保留
    _SQLITE_LOCK,
    make_with_db_lock,
)
from backend.utils.py_compat import TIMEOUT_ERRORS, to_thread


def with_db_lock(func):
    """装饰器：把 sync 函数包在全局 `_SQLITE_LOCK` 内,串行化 SQLite 访问。

    适用对象：34 个降级为 `def` 的 FastAPI handler —— 它们跑在 anyio threadpool,
    内部 `SessionRepository`/`MessageRepository` 等 sync 调用必须串行访问单连接。
    D3 (P6): 实现统一收敛到 ``database.make_with_db_lock`` (约束与解法
    见 orch_routes.with_db_lock docstring)。
    """
    return make_with_db_lock(globals())(func)




# ==================== Pydantic 模型 ====================

# C1e (DSH 对标 R27): 13 个 legacy 请求/响应模型迁出至 legacy_models.py
# （纯物理拆分；本模块再导出保持既有 import 路径——含测试——不变）。
#: PM1 (round8): 计划模式 system 指令 —— 只读调研 + 结构化计划产出；
#: 执行被权限门（per-run READ_ONLY）与指令双重约束，批准后由前端衔接。
#: 计划前置 Round (2026-09-19): 追加"歧义先澄清"——对照 Claude Code plan
#: mode，调研之前先把范围/格式/验收标准的歧义问清（数量遵循系统澄清指引），
#: 未答按合理默认并在计划中写明假设（P2-M：不再硬编码上限）。
_PLAN_MODE_DIRECTIVE = (

    "\n\n【计划模式】当前为计划模式：你只能做只读调研（读文件/搜索/列目录等），"
    "不能写文件、执行命令或出网修改任何状态。"
    "若目标存在会显著影响方案的歧义（范围/交付格式/验收标准），先用 "
    "ask_user_question 向用户澄清（问题数量遵循系统澄清指引）；用户未回答则按合理默认值"
    "执行，并在计划中写明关键假设。请基于调研输出一份结构化执行计划，"
    "格式：\n## 目标\n## 分步计划\n（每步：做什么 / 涉及哪些文件或命令 / 预期结果）\n"
    '## 验收标准\n## 已确认边界\n（来自需求澄清的用户明确结论；无则写"无"）\n'
    '## 关键假设\n（未澄清项按合理默认值形成的假设）\n## 待定问题\n（仍需用户确认的点；无则写"无"）\n'
    "## 风险与注意\n计划要具体到可直接执行。用户批准计划后，"
    "你将在后续消息中被要求严格按计划执行——本轮不要尝试执行任何计划步骤。"
)






from backend.api.legacy_models import (  # noqa: F401 — 再导出面
    AgentCreate,
    AgentToggle,
    AgentUpdate,
    ChatErrorInfo,
    ChatRequest,
    ChatResponse,
    EvolutionLogResponse,
    InterruptRequest,
    LearnRequest,
    MessageResponse,
    SessionCreate,
    SessionUpdate,
    SteerRequest,
)

# ==================== 依赖注入 ====================


def get_session_repo() -> SessionRepository:
    return SessionRepository()


# C2c (DSH 对标 R28): 流状态注册表 + 中断函数迁出至 chat_stream_state.py
# （本模块再导出——orch_routes 经 legacy_routes 导入 _RUN_CONFIRM_EVENTS
#  的既有路径不变；对注册表只做原地变异，跨模块共享同一对象即正确）。
from backend.api.chat_stream_state import (  # noqa: F401 — 再导出面
    _ACTIVE_STREAMS,
    _PENDING_RUN_CANCELLATIONS,
    _RUN_CONFIRM_EVENTS,
    interrupt_run,
    interrupt_stream,
)

# C2f (DSH 对标 R31): 聊天流支撑函数迁出至 chat_stream_support.py
# （本模块再导出：调用方在 producer 内，测试 patch legacy_routes 命名空间
#  的既有 seam 不变）。
from backend.api.chat_stream_support import (  # noqa: F401 — 再导出面
    _CHAT_IMAGE_MAX_BYTES,
    _CHAT_IMAGE_MAX_COUNT,
    _build_orchestration_dispatcher,
    _clear_working_segment,
    _finalize_orch_run,
    _memory_used_event_from_hits,
    _ndjson,
    _validate_chat_images,
    deliver_pending_agent_notes,
)


def get_agent() -> SageAgent:
    agent_cls = load_attr(_AGENT_MODULE, "SageAgent", globals())
    return agent_cls(scheduler_service_getter=get_scheduler_service)


# ==================== 会话 API ====================
#
# S7-3 (P7): 会话 CRUD 与会话级模型覆盖 7 端点已拆至
# backend/api/legacy_session_routes.py (复用本模块 router 对象,
# 装配顺序见 main.py)。本文件保留 compact/fork 等与流/LLM 装配
# 耦合的会话端点。


# ---------------------------------------------------------------------------
# G5 (2026-09-06): 会话级模型覆盖 —— {session_id: model_id} KV
# ---------------------------------------------------------------------------






# 进程内重入护栏（MEDIUM-1 后端兜底）：同一会话并发手动压缩时，两者都会在
# 对方落盘前通过 should_compact 检查，导致续接消息行重复写入。前端
# isLoading 守卫是第一道防线，这里是便宜的第二道。
_compact_in_progress: Set[str] = set()


# C2d (DSH 对标 R29): 会话压缩/分叉/检查点/记忆提取五函数 + _safe_log_field
# 迁出至 chat_session_lifecycle.py（本模块再导出——legacy_session_routes
# 经 _legacy_routes._persist_compaction 等模块属性访问与测试导入路径不变）。
from backend.api.chat_session_lifecycle import (  # noqa: F401 — 再导出面
    _auto_checkpoint_if_enabled,
    _build_compaction_llm_callable,
    _extract_legacy_chat_memory,
    _maybe_auto_compact_session,
    _persist_compaction,
    _safe_log_field,
)

# ==================== 消息 API ====================
# C2e (DSH 对标 R30): Agent API 迁出至 legacy_agent_routes.py
# （纯物理拆分，路径/行为零变更；与 C1a/b/c/d 同款 include 模式）。
from backend.api.legacy_agent_routes import (  # noqa: F401 — 经 include 挂载
    _VALID_AGENT_ROLES,  # noqa: F401 — 再导出（测试经 legacy_routes 导入）
    router as legacy_agent_routes_router,
)

router.include_router(legacy_agent_routes_router)

# M1-D (2026-11-03): 专家包导入/导出 zip API 独立成组。
from backend.api.specialist_routes import (  # noqa: F401 — 经 include 挂载
    router as specialist_routes_router,
)

router.include_router(specialist_routes_router)

# C1 第二刀 (DSH 对标 R15): 技能 API 迁出至 legacy_skills_routes.py
# （纯物理拆分，路径/行为零变更；与 orch_routes 同款 include 模式）。
from backend.api.legacy_skills_routes import (  # noqa: F401 — skills handler 引用 _get_skill_adapter
    _get_skill_adapter,
    router as legacy_skills_routes_router,
)

router.include_router(legacy_skills_routes_router)

# C1d (DSH 对标 R25): settings / preferences API 迁出至 legacy_settings_routes.py
# （纯物理拆分，路径/行为零变更；与 C1a/b/c 同款 include 模式）。
from backend.api.legacy_settings_routes import (  # noqa: F401 — 经 include 挂载
    router as legacy_settings_routes_router,
)

router.include_router(legacy_settings_routes_router)

# G1 (2026-10-27): 全局规则 (~/.sage/SAGE.md) 读写端点。
from backend.api.global_rules_routes import (  # noqa: F401 — 经 include 挂载
    router as global_rules_routes_router,
)

router.include_router(global_rules_routes_router)


# C2g (DSH 对标 R32): 非流式聊天/attach/interrupt/steer/进化/learn 端点迁出至
# legacy_chat_routes.py（纯物理拆分，路径/行为零变更；include 模式同前）。
from backend.api.legacy_chat_routes import (  # noqa: F401 — include 挂载 + 再导出面
    get_active_chat_stream,  # noqa: F401 — 测试经 legacy_routes 导入
    router as legacy_chat_routes_router,
)

router.include_router(legacy_chat_routes_router)


#: 计划模式执行模式分类的墙钟上限（秒）—— 分类是增强不是门槛，超时即降级
#: ask_user，绝不拖住计划收尾（DONE 事件）。
_EXECUTION_MODE_CLASSIFY_TIMEOUT_S = 20.0


async def _emit_execution_mode_recommendation(
    entry: StreamEntry,
    session_id: str,
    plan_text: str,
) -> None:
    """计划模式收尾时判定执行模式（single/multi/ask_user）并推事件。

    2026-10-28 (Plan Mode 增强)：读计划原文经 LLM 分类器判定最佳执行模式，
    随 ``plan_execution_mode`` 事件下发给前端 PlanApprovalBar 做"推荐 +
    可覆盖"。事件必须在 DONE 之前推 —— DONE 之后前端流即收尾。

    降级铁律：分类是增强不是门槛 —— 无 LLM 配置 / 超时 / 任何异常一律降级
    ``ask_user``（让用户自己选），绝不阻塞计划收尾，也绝不抛错。
    """
    try:
        from backend.orchestration.execution_mode_classifier import (
            ExecutionModeClassification,
            classify_execution_mode,
        )

        try:
            classification = await asyncio.wait_for(
                classify_execution_mode(plan_text),
                timeout=_EXECUTION_MODE_CLASSIFY_TIMEOUT_S,
            )
        except asyncio.TimeoutError:  # noqa: UP041 — py38 LTS 的 asyncio.TimeoutError 与内置 TimeoutError 不同类
            logger.warning(
                "计划模式执行模式分类超时（%ss），降级 ask_user",
                _EXECUTION_MODE_CLASSIFY_TIMEOUT_S,
            )
            classification = ExecutionModeClassification(
                mode="ask_user",
                confidence=0.0,
                reasoning="执行模式分类超时，降级为 ask_user",
            )
        await entry.queue.put(
            {
                "state": "plan_execution_mode",
                "session_id": session_id,
                "execution_mode": classification.mode,
                "execution_mode_confidence": classification.confidence,
                "execution_mode_reasoning": classification.reasoning,
            }
        )
    except Exception:  # noqa: BLE001 — 分类绝不阻塞计划收尾
        logger.warning("计划模式执行模式分类失败（已忽略）", exc_info=True)


@router.post("/chat/stream")
async def chat_stream_create(data: ChatRequest, request: Request):
    """创建 chat 流 (I2)。

    立即返回 ``{"streamId": "..."}``,后台启动 ``agent.run_loop`` 跑一次 LLM,
    事件入 ``app.state.streams[streamId].queue``。

    Electron 端拿到 streamId 后调 ``GET /chat/stream/{streamId}`` attach 取事件。
    这样 LLM 只被调一次(原方案 invoke 阶段读首行 + relay 重放 = 两次)。

    Args:
        data: 与原 /chat 相同的 ChatRequest 体
        request: FastAPI Request,用于访问 app.state

    Returns:
        ``{"streamId": "<uuid4>"}``
    """
    request_id = str(uuid.uuid4())
    stream_id = str(uuid.uuid4())
    logger.info(
        f"[REQ {request_id}] /chat/stream create: "
        f"streamId={stream_id}, "
        f"session_id={_safe_log_field(data.session_id)}, "
        f"api_key={'***' if data.api_key else 'MISSING'}, "
        f"model={_safe_log_field(data.model or 'default')}"
    )

    # Task 6 (M1-M2): 同步授权 ChatOfficeRef. 这一步必须在
    # ``registry.create`` 之前完成 — 一旦 stream id 进入注册表,
    # 失败路径就必须显式清理才能避免孤儿. 把授权放到 producer 启动
    # 之前还有一个好处:授权失败时既不消耗 stream slot,也不浪费 LLM token.
    # 错误映射见 ``backend.office.workspace_errors`` 模块注释.
    try:
        db = get_database()
        _auth_conn = db.get_connection()
        _auth_result = authorize_chat_office_request(
            _auth_conn,
            data.session_id,
            data.workspace_path,
            data.office_refs,
        )
    except WorkspacePathMismatchError as exc:
        logger.warning(
            f"[REQ {request_id}] /chat/stream office-ref path mismatch: {exc.safe_message}"
        )
        raise HTTPException(
            status_code=400,
            detail={
                "type": exc.code,
                "message": exc.safe_message,
            },
        )
    except WorkspaceNotBoundError as exc:
        logger.warning(f"[REQ {request_id}] /chat/stream office-ref not bound: {exc.safe_message}")
        raise HTTPException(
            status_code=403,
            detail={
                "type": exc.code,
                "message": exc.safe_message,
            },
        )
    except WorkspaceSessionNotFoundError as exc:
        logger.warning(
            f"[REQ {request_id}] /chat/stream office-ref session not found: {exc.safe_message}"
        )
        raise HTTPException(
            status_code=404,
            detail={
                "type": exc.code,
                "message": exc.safe_message,
            },
        )
    except WorkspaceDocumentNotFoundError as exc:
        logger.warning(
            f"[REQ {request_id}] /chat/stream office-ref doc not found: {exc.safe_message}"
        )
        raise HTTPException(
            status_code=404,
            detail={
                "type": exc.code,
                "message": exc.safe_message,
            },
        )

    registry: StreamRegistry = request.app.state.streams

    # C2: 原位重新生成只允许会话最后一轮 (在占用 stream slot 之前拒绝)
    if data.regenerate_of and not await to_thread(
        answer_versions.AnswerVersionRepository().is_last_turn, data.session_id, data.regenerate_of
    ):
        raise HTTPException(
            status_code=409,
            detail={"type": "anchor_not_last", "message": "只能原位重新生成会话的最后一轮"},
        )

    async def producer(entry: StreamEntry) -> None:
        """后台跑 agent.run_loop,事件入 entry.queue。

        这里把 AgentEvent.to_dict() 在入队时序列化,避免对象跨 task 边界泄漏
        内部状态(detached Pydantic / cyclic ref 等)。
        """
        # Task 9 (M1-M2): build a ToolExecutionContext from the captured
        # authorization so Office tools can read the session's binding.
        # set/reset around ``agent.run_loop`` via try/finally so the
        # ContextVar never leaks across producer invocations.
        # M3-Task 4: 解析会话绑定的专家身份，贯穿到工具上下文与记忆写入
        from backend.chat.specialist_binding import (
            resolve_bound_specialist,
            resolve_effective_agent_id_for_message,
            touch_specialist_usage,
        )
        from backend.tools.context import (
            ToolExecutionContext,
            reset_tool_context,
            set_tool_context,
        )

        # M2 (2026-11-07) 群聊：显式 agent_id > 消息内 @专家 > 会话绑定。
        _effective_agent_id = resolve_effective_agent_id_for_message(
            data.session_id, data.agent_id, data.message
        )

        _tool_ctx_token = None
        if _auth_result is not None:
            _tool_ctx = ToolExecutionContext(
                session_id=_auth_result.session_id,
                stream_id=stream_id,
                binding_generation=_auth_result.binding_generation,
                office_doc_scope=_auth_result.office_doc_scope,
                agent_id=resolve_bound_specialist(_auth_result.session_id),
            )
        else:
            # F2 (2026-08-12): 普通聊天（无 office 授权）也设置上下文 —— 否则
            # write_file 等工具的 artifact 记录会因 current_tool_context() 为
            # None 静默早退，产物无法在 Artifacts 面板展示。binding_generation
            # = 0 表示无 workspace 绑定；office 工具不在普通聊天 profile 白名单
            # （primary/researcher/coder/memory_manager/writer 均无）。
            _tool_ctx = ToolExecutionContext(
                session_id=data.session_id,
                stream_id=stream_id,
                binding_generation=0,
                office_doc_scope=frozenset(),
                agent_id=resolve_bound_specialist(data.session_id),
            )
        _tool_ctx_token = set_tool_context(_tool_ctx)
        # live-events P2 (2026-09-07) / P1 todo 接线 / S7 产物 / right-panel R5:
        # 四路事件推送原为四个内联闭包（会话过滤 + put_nowait + 静默降级），
        # C2a 收敛为 StreamEventSink（见 chat_stream_sinks.py，行为逐字节等价）。
        # producer 与各事件源同一事件循环,put_nowait 安全;finally 注销
        # （sink 持有 queue 引用,不注销会向已关闭的流推送 / 随全局表泄漏）。
        from backend.api.chat_stream_sinks import StreamEventSink

        sink = StreamEventSink(entry.queue, data.session_id)
        sink.register()
        # B4 (2026-09-09): 流启动时推送持久化的 todo 快照 —— 此前 todo 只在
        # todo_write 写入时推送，重启/重开会话后任务板为空。get() 命中
        # session_todos 持久层（缓存 miss 回填），恢复上次任务清单。
        await sink.push_persisted_todo()
        # TEC M5: 本轮并入上下文的"待送达唤醒通知"（预算耗尽时暂存的）。
        # 前置声明 —— 失败路径（finally）要把它放回暂存区，不能因未赋值而崩。
        wake_notes_taken: List[str] = []
        try:
            # P0-4 (2026-08-20): 终态变量前置到 try 顶部 —— finally 无条件读取
            # 它们，若留在数百行之后声明，早期异常（如 resolve_attachments 抛错、
            # CancelledError）会让 finally 触发 UnboundLocalError，既掩盖原始异常
            # 又跳过后续的 reset_tool_context 清理。
            done_content: Optional[str] = None
            run_outcome = "failed"
            # S1 (2026-09-06): 失败原因摘要 —— finally 落库 sessions.last_error。
            _producer_error: Optional[str] = None
            # P0-4 扩展 (2026-11-05): run_id/dispatcher 同样前置初始化。
            # 二者原先在 spend-limit 块之前才绑定，该点之前的任何异常都会
            # 让 finally 读取未绑定变量（UnboundLocalError），掩盖原始失败。
            run_id: Optional[str] = None
            dispatcher = None

            # S1 (2026-09-06): 会话运行态落库（running）。写库点收敛两处：
            # 此处置 running，finally 落终态；失败 fail-open 只 debug，不影响主流。
            # /btw 等伪会话（sessions 表无行）update 零命中，静默即可。
            # 刻意 new 一个独立实例而非用下方 producer 内的 session_repo 变量 ——
            # 那个变量在数百行之后才绑定，早期失败路径 finally 会 UnboundLocalError。
            run_status_applied = False
            # 2026-12-25 第二轮 M6: 在置 running（会清空 last_error）前捕获上一轮
            # 终态 —— 供尾部 <resume-digest>（中断提示：应用重启/失败原因/步数）。
            _resume_run_state = None
            try:
                from backend.chat.resume_digest import capture_run_state

                _resume_run_state = await to_thread(
                    capture_run_state, data.session_id
                )
            except Exception as resume_err:  # noqa: BLE001 — fail-open
                logger.debug("续接状态捕获失败: %s", resume_err)
            try:
                run_status_applied = await to_thread(
                    SessionRepository().update_run_status, data.session_id, "running"
                )
            except Exception as status_err:  # noqa: BLE001 — fail-open
                logger.debug("会话运行态(running)写入失败: %s", status_err)
            # TEC M1.2: 用户回合开始 → 目标续跑驱动让路（用户活动优先于自动续跑）。
            try:
                from backend.services.goal_continuation_driver import (
                    get_continuation_driver,
                )

                get_continuation_driver().notify_user_run_started(data.session_id)
            except Exception as cont_err:  # noqa: BLE001 — fail-open
                logger.debug("续跑让路通知失败: %s", cont_err)
            # TEC M5: 用户回合开始 → 重置该会话的自动唤醒预算（wake 风暴保护）。
            try:
                _wake_scheduler = getattr(request.app.state, "wake_scheduler", None)
                if _wake_scheduler is not None:
                    _wake_scheduler.reset_wake_budget(data.session_id)
            except Exception as wake_err:  # noqa: BLE001 — fail-open
                logger.debug("唤醒预算重置失败: %s", wake_err)
            # 2026-11-19 实时排序：running 落库后推送 run_started，前端据此把
            # 会话即时置顶（SQL 已按 run_status 排序，此前运行期间无刷新信号，
            # 侧栏要等流结束 loadSessions 才重排）。伪会话（无 sessions 行）
            # rowcount=0 → 不推送。fail-open：事件推送失败不影响主流。
            if run_status_applied:
                try:
                    await entry.queue.put(
                        {
                            "type": "session_updated",
                            "subtype": "run_started",
                            "session_id": data.session_id,
                        }
                    )
                except Exception as evt_err:  # noqa: BLE001 — fail-open
                    logger.debug("session_updated/run_started 事件推送失败: %s", evt_err)

            # ===== B-2 (round5 批次 B): 发送前自动快照 BEGIN =====
            # 偏好 auto_checkpoint 非显式 "0"（缺省=开）且会话绑定工作区时, run
            # 开始前打一份 checkpoint（一键回滚安全网）。zip 是秒级同步操作, 丢 executor
            # 跑, 不阻塞事件循环与流启动; 全程 fail-open（函数内部已兜底）。
            try:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    None, _auto_checkpoint_if_enabled, data.session_id
                )
            except Exception as auto_cp_err:  # noqa: BLE001 — fail-open
                logger.debug(
                    "[B-2] 自动快照调度失败(忽略): %s", auto_cp_err
                )
            # ===== B-2 自动快照 END =====

            llm_config = None
            if data.api_key and data.api_url:
                llm_config = {
                    # 修: provider 不再硬写,从前端请求透传;
                    # 默认 "custom" 保留向后兼容(老客户端/无 provider 字段)
                    "provider": data.provider or "custom",
                    "api_key": data.api_key,
                    "base_url": data.api_url,
                    "model": data.model or "gpt-3.5-turbo",
                    # temperature=0 是合法值 (确定性输出), 不能用 or 兜底
                    "temperature": 0.7 if data.temperature is None else data.temperature,
                }
            else:
                # M0 修复: 请求未带端点配置时,从全局设置加载 + profile 模型覆盖
                # (与 legacy_chat_routes.py /chat 端点对齐)
                from backend.data.agent_repo import AgentRepository
                from backend.orchestration.llm_factory import load_llm_config_for_chat

                # 此时 SageAgent 尚未构造，直接按已解析的 agent_id 读
                # agents 表取 model_config（M2 群聊 @ 已包含在 _effective_agent_id）。
                _profile_row = AgentRepository().get(_effective_agent_id) or {}
                _profile_model_config = _profile_row.get("model_config")
                _profile_model_config = (
                    _profile_model_config if isinstance(_profile_model_config, dict) else {}
                )
                llm_config = load_llm_config_for_chat(
                    session_id=data.session_id,
                    profile_model=_profile_model_config.get("model"),
                    profile_max_tokens=_profile_model_config.get("max_tokens"),
                    task_type=data.task_type,
                )
                # M0: profile temperature 覆盖（如显式设置）
                if (
                    llm_config is not None
                    and _profile_model_config.get("temperature") is not None
                ):
                    llm_config["temperature"] = _profile_model_config["temperature"]

            # 推理参数 / fallback / endpoint / 日志 —— 请求自带端点与「全局设置」
            # 两条来源共用。load_llm_config_for_chat 无可用端点时返回 None
            # （调用方降级），以下覆盖项不得对 None 下标。
            if llm_config is not None:
                # 推理参数:None 时不传,避免污染老 LLM
                if data.reasoning_effort is not None:
                    llm_config["reasoning_effort"] = data.reasoning_effort
                if data.thinking_budget is not None:
                    llm_config["thinking_budget"] = data.thinking_budget
                # D-1 (round5 批次 D): 偏好 fallback_model —— 主模型重试耗尽
                # 后同 endpoint 降级; 未配置时为 None（LLMConfig 默认不降级）
                from backend.data.settings_repo import SettingsRepository

                fallback_pref = SettingsRepository().get("fallback_model")
                if fallback_pref and fallback_pref != (data.model or ""):
                    llm_config["fallback_model"] = fallback_pref
                # Task 5: resolve endpoint_id for usage attribution
                # Priority: request data.endpoint_id > persisted settings
                if data.endpoint_id:
                    # Request provided endpoint_id directly — use it
                    llm_config["endpoint_id"] = data.endpoint_id
                else:
                    # Fallback to persisted settings
                    try:
                        from backend.data.settings_canonicalizer import to_camel
                        _raw_settings = SettingsRepository().get_json("app_settings")
                        if isinstance(_raw_settings, dict):
                            _camel = to_camel(_raw_settings)
                            _eps = _camel.get("endpoints") or []
                            _sel = (_camel.get("modelSelections") or {}).get("chatModel") or {}
                            _ep_id = _sel.get("endpointId")
                            if _ep_id:
                                for _ep in _eps:
                                    if isinstance(_ep, dict) and _ep.get("id") == _ep_id:
                                        llm_config["endpoint_id"] = _ep_id
                                        break
                    except Exception:
                        pass  # fail-open: endpoint_id is best-effort
                logger.info(
                    f"[REQ {request_id}] /chat/stream producer LLM config: "
                    f"model={_safe_log_field(llm_config['model'])}"
                )
            else:
                logger.info(
                    f"[REQ {request_id}] /chat/stream producer: "
                    "no LLM endpoint configured; deferring to agent defaults"
                )

            # Task 9 (2026-10-28): 智能路由 —— 仅 routing.mode == "auto" 且会话
            # 未锁定模型时，在同 endpoint 上按 task_type 重选模型。默认 manual,
            # 未改动时此调用立即原样返回 llm_config。
            if llm_config:
                from backend.orchestration.llm_factory import apply_auto_routing_overlay

                llm_config = apply_auto_routing_overlay(
                    llm_config,
                    task_type=data.task_type,
                    session_id=data.session_id,
                )

            # ===== L11 user_prompt_submit 钩子 BEGIN (批次 C-2) =====
            # 用户自定义钩子可在消息进入 agent 循环前检查/拦截 (deny)。
            # fail-open: 钩子故障视为放行。deny → failed 事件, 不消耗 LLM。
            try:
                from backend.data.settings_repo import SettingsRepository
                from backend.hooks.config import load_hooks
                from backend.hooks.runner import run_event_hooks

                l11_hooks = load_hooks(SettingsRepository())
                if l11_hooks:
                    l11_outcome = await run_event_hooks(
                        l11_hooks,
                        "user_prompt_submit",
                        "",  # 无工具名; matcher 仅 "*" 对本事件有意义
                        {
                            "hook_event_name": "user_prompt_submit",
                            "prompt": data.message,
                            "session_id": data.session_id,
                        },
                    )
                    if l11_outcome.denied:
                        logger.info(
                            "[REQ %s] user_prompt_submit 钩子拦截: %s",
                            request_id,
                            l11_outcome.reason,
                        )
                        # 2026-09: 失败信封统一 dict {type, message};
                        # reason 来自本地钩子, 非用户敏感内容, 可回显。
                        await entry.queue.put(
                            {
                                "state": "failed",
                                "error": {
                                    "type": "prompt_blocked_by_hook",
                                    "message": l11_outcome.reason
                                    or "该消息已被本地钩子拦截",
                                },
                            }
                        )
                        return
            except Exception as l11_prompt_err:
                logger.debug(
                    f"[REQ {request_id}] user_prompt_submit hooks skipped: {l11_prompt_err}"
                )
            # ===== L11 user_prompt_submit 钩子 END =====

            # F5 花费限额 (批次 C): 今日已花费(持久化估算, 重启不丢)达到
            # 限额时拒绝本次聊天。限额 0/未配置 = 不限。DB 故障 fail-open
            # (today_cost_usd 返回 0 → 永不拦截)。注: run_id/dispatcher 已在
            # producer 顶部前置初始化（P0-4），此处提前 return 不会让 finally
            # 读到未绑定变量。
            try:
                from backend.data.settings_repo import SettingsRepository
                from backend.services.usage_tracker import usage_tracker as _usage_tracker

                _raw_limit = SettingsRepository().get("spend_limit_usd")
                _spend_limit = float(_raw_limit) if _raw_limit and _raw_limit.strip() else 0.0
            except Exception as limit_read_err:
                logger.debug(f"[REQ {request_id}] 花费限额读取失败(视为不限): {limit_read_err}")
                _spend_limit = 0.0
            if _spend_limit > 0:
                _today_cost = _usage_tracker.today_cost_usd()
                if _today_cost >= _spend_limit:
                    logger.warning(
                        "[REQ %s] 花费限额拦截: today=%.4f USD >= limit=%.2f USD",
                        request_id,
                        _today_cost,
                        _spend_limit,
                    )
                    # S1: finally 落库 failed + 原因
                    # 2026-10-22: 带出具体上限数值，用户才知道该调到多少
                    _producer_error = (
                        f"今日花费已达限额（今日 {_today_cost:.2f} USD，"
                        f"上限 {_spend_limit:.2f} USD），"
                        "为控制成本本次请求未发送（可在 设置 → 通用 调整）"
                    )
                    # 2026-09 修复: 失败信封统一为 dict {type, message} ——
                    # 与 _run_producer 的 LLMError.to_dict() 同构, 前端已双态兼容。
                    await entry.queue.put(
                        {
                            "state": "failed",
                            "error": {
                                "type": "spend_limit_exceeded",
                                "message": _producer_error,
                            },
                        }
                    )
                    return

            # M0/M2: 显式 agent_id > @专家 > 会话绑定（见 _effective_agent_id）
            agent_cls = load_attr(_AGENT_MODULE, "SageAgent", globals())
            agent = agent_cls(
                agent_id=_effective_agent_id,
                scheduler_service_getter=get_scheduler_service,
            )
            # 2026-12-25 M10: 延迟工具组 —— 会话持久化组 / @office 文档 /
            # 用户消息关键词信号 → 自动激活（技能 allowed-tools 信号在 R38 块补齐）。
            try:
                from backend.tools.tool_groups import activate_chat_deferred_groups

                _activated_groups = activate_chat_deferred_groups(
                    agent.tool_registry,
                    data.session_id,
                    text=data.message or "",
                    office_scope=bool(getattr(_tool_ctx, "office_doc_scope", None)),
                )
                if _activated_groups:
                    logger.info(
                        f"[REQ {request_id}] 延迟工具组已激活: {_activated_groups}"
                    )
            except Exception as _group_err:  # noqa: BLE001 — fail-open
                logger.debug(
                    f"[REQ {request_id}] deferred tool-group activation skipped: {_group_err}"
                )
            # 2026-10-28: 输出长度 —— 请求自带端点配置时, 上方 llm_config 直接由
            # request 字段组装(不经 load_llm_config_for_chat), 全局 maxOutputTokens
            # 与 profile max_tokens 需在此单独并入; agent 刚创建, profile 才可读。
            if llm_config is not None:
                from backend.orchestration.llm_factory import resolve_max_output_tokens

                _profile_cfg = (agent.profile or {}).get("model_config")
                _profile_max_tokens = (
                    _profile_cfg.get("max_tokens")
                    if isinstance(_profile_cfg, dict)
                    else None
                )
                _resolved_max_output = resolve_max_output_tokens(
                    profile_max_tokens=_profile_max_tokens
                )
                if _resolved_max_output is not None:
                    llm_config["max_tokens"] = _resolved_max_output
            # Task 8 (2026-10-15): 前端推断的 capabilities 覆盖后端 provider 推断。
            # 前端从 discoveredModels 查找，比后端 heuristic 更准确（用户选了哪个模型）。
            if data.capabilities:
                _frontend_vision = "vision" in data.capabilities
                _original_resolver = agent.capability_resolver

                def _frontend_overridden_resolver(
                    model_id: str,
                    _fv: bool = _frontend_vision,
                    _orig: object = _original_resolver,
                ):
                    return ModelCapabilities(vision=_fv)

                agent.capability_resolver = _frontend_overridden_resolver
            # PM1 (round8): 计划模式 per-run 只读门 —— 实例级 enforcer 注入
            # （run_loop 对非空 permission_enforcer 直接复用），override 为
            # READ_ONLY；全局 settings 的 permission_mode 不动。失败降级为
            # 仅指令约束（门禁是纵深防御的第二层，缺一层不阻塞）。
            if data.plan_mode:
                try:
                    from backend.tools.permissions import PermissionMode

                    plan_enforcer = agent._build_permission_enforcer()
                    plan_enforcer.force_mode(PermissionMode.READ_ONLY)
                    agent.permission_enforcer = plan_enforcer
                except Exception as pm_exc:  # noqa: BLE001 — 降级不阻塞
                    logger.warning("计划模式只读门注入失败（仅指令约束）: %s", pm_exc)
            # P0 cancellation: register the primary before any blocking await.
            # session_id 供 /chat/steer 落库插话消息时确定归属会话。
            _ACTIVE_STREAMS[stream_id] = {
                "agent": agent,
                "run_id": None,
                "dispatcher": None,
                "cancelled": False,
                "session_id": data.session_id,
            }
            # 2026-11-07: 注册即开启插话接收窗口 —— 编排模式分类是一次独立
            # LLM 调用（1–3s），该窗口内 run_loop 尚未启动。此前 inject 判据
            # 依赖 _run_loop_active，窗口内插话被 409 拒绝，前端静默降级为
            # 排队（用户感知为"插话变成下一轮消息"）。
            agent.begin_accept_steer()
            # P1-1（2026-12-09）：补达上一轮未投递的后台子代理结果 ——
            # 完成时注入窗口关闭/进程重启的 pending 记录在此进入主 agent
            # 队列（下一迭代边界生效），投递成功即标记 delivered。
            deliver_pending_agent_notes(agent, data.session_id)

            # Build system prompt with specialist persona support (M0)
            from backend.chat.specialist_prompt_composer import compose_system_prompt

            system_content = compose_system_prompt(specialist_profile=agent.profile)

            # PM1 (round8): 单 agent 计划模式 —— 只读调研 + 计划产出指令；
            # 与编排互斥（计划模式在主对话内调研，不派子代理），批准后由
            # 前端经普通消息衔接执行。
            # P1-7: 事实账本随轮次增长且每轮不同 —— 收集到尾部易变区，
            # 保持头部 system 前缀逐字节稳定（prompt cache 命中）。
            _plan_fact_tail = ""
            if data.plan_mode:
                system_content += _PLAN_MODE_DIRECTIVE
                # M12 (2026-12-04): 计划模式同样消费事实账本 —— 已确认事实
                # 免重复调研；load_fact_context 自身 fail-open。
                from backend.orchestration.fact_context import load_fact_context

                _fact_block = load_fact_context(data.session_id)
                if _fact_block:
                    _plan_fact_tail = (
                        "## 事实账本（此前规划期已确认，供调研参考）\n"
                        + _fact_block
                    )

            # ===== Multi-Agent Orchestration (spec 2026-08-11) =====
            # tool-toggle 门: 语义判定（独立轻量 LLM 二分类）决定 mode。
            # single → 不注册 dispatch_subagents 工具、不跑 decompose_request
            #          （简单任务结构上无法被过度拆解 — 硬约束 2）
            # multi  → 复用 Planner 预规划 + conductor 经 dispatch 工具执行
            #          （复杂任务必出 task_plan + 必注册工具 — 硬约束 1）
            from backend.orchestration.llm_factory import (
                build_llm_client_from_settings,
                build_utility_llm_client,
            )
            from backend.orchestration.plan_progress import (
                PLAN_STAGE_CLARIFY,
                PLAN_STAGE_COMPLEXITY_CLASSIFY,
                PLAN_STAGE_DECOMPOSE,
                PLAN_STAGE_MODE_CLASSIFY,
                PLAN_STAGE_SCOUT,
                PLAN_STAGE_SCOUT_DEEP,
                emit_planning_skipped,
                make_stream_progress_emitter,
                run_planning_stage,
            )

            # 2026-11-27: 事实侦察清单落库载荷（messages.client_meta）。
            # 只用于气泡回显，不参与 LLM 上下文；序列化失败或超 32 KiB 时
            # 丢弃展示元数据，但不影响消息本身落库。声明前置到 mode 分支
            # 之前 —— 计划模式（P2-M）与 multi preflight 都会回填它。
            scout_facts_client_meta_json: Optional[str] = None
            scout_facts_client_meta_written = False
            # A10 (2026-08-14): plan_override 非空 → 视为 force_multi，跳过语义判定。
            if data.plan_mode:
                # PM1: 计划模式与编排互斥 —— 主对话内只读调研。
                mode = "single"
                await emit_planning_skipped(
                    entry.queue.put,
                    stages=[PLAN_STAGE_MODE_CLASSIFY],
                    reason="计划模式跳过编排判定",
                )
                # P2-M: 计划模式复用只读预检（澄清 + 侦察 + FactReconBlock）。
                # 产物进尾部易变区（头部前缀不变）；预检异常/关闭 → 空串。
                from backend.orchestration.plan_mode_preflight import (
                    run_plan_mode_preflight,
                )

                _plan_pf_tail, _plan_pf_meta = await run_plan_mode_preflight(
                    data.message,
                    emit=entry.queue.put,
                    session_id=data.session_id,
                )
                if _plan_pf_tail:
                    _plan_fact_tail = (
                        f"{_plan_fact_tail}\n\n{_plan_pf_tail}".strip()
                        if _plan_fact_tail
                        else _plan_pf_tail
                    )
                if _plan_pf_meta:
                    scout_facts_client_meta_json = _plan_pf_meta
            elif data.plan_override:
                mode = "multi"
                await emit_planning_skipped(
                    entry.queue.put,
                    stages=[PLAN_STAGE_MODE_CLASSIFY],
                    reason="沿用既有计划，跳过编排判定",
                )
            else:
                try:
                    mode = await run_planning_stage(
                        entry.queue.put,
                        stage=PLAN_STAGE_MODE_CLASSIFY,
                        runner=lambda: _classify_orchestration_mode(
                            data.message,
                            data.orchestration_mode or "auto",
                            llm_client=build_utility_llm_client(task_type="classification")
                            or build_llm_client_from_settings(),
                        ),
                        describe_result=lambda value: (
                            "多智能体编排" if value == "multi" else "单智能体执行"
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 — 编排判定失败必须降级 single
                    logger.warning("编排语义判定失败，降级 single: %s", exc)
                    mode = "single"
            if mode == "multi":
                from backend.orchestration.chat_dispatcher import _ACTIVE_DISPATCHERS
                from backend.orchestration.planner import Planner
                from backend.orchestration.scout_facts import (
                    build_client_meta_json as build_scout_client_meta_json,
                )
                from backend.orchestration.task_registry import TaskRegistry
                from backend.orchestration.team_registry import TeamRegistry
                from backend.tools.replan_tool import (
                    AddTaskToPlanTool,
                    CancelPendingTaskTool,
                    UpdatePendingTaskTool,
                )
                from backend.tools.subagent_tool import (
                    CollectSubagentsTool,
                    DispatchSubagentsTool,
                    SendMessageTool,
                )

                # Phase 3 (2026-10-28): preflight 复杂度决策步骤级确认的自动开关
                # （complex → 弹确认；preflight 关闭/override 路径 → None → 不弹）。
                preflight_complexity: Optional[str] = None
                if data.plan_override:
                    # A10 (2026-08-14): override 路径 —— items 自带 task_id，
                    # 直接透传，不重枚举；run_id 复用 resume 返回的 new_run_id。
                    plan_tasks = data.plan_override
                    run_id = data.run_id or f"orch-{uuid.uuid4()}"
                    # 沿用既有计划时拆解阶段不执行；显式推 skipped 事件，
                    # 避免前端规划时间线停在「等待」态。
                    await emit_planning_skipped(
                        entry.queue.put,
                        stages=[PLAN_STAGE_DECOMPOSE],
                        reason="沿用既有计划，跳过拆解",
                    )
                else:
                    # P2-8 (2026-08-14): orchestration_mode=template:<id> → 确定性模板拆解。
                    orchestration_mode = data.orchestration_mode or "auto"
                    template_id = (
                        orchestration_mode.split(":", 1)[1]
                        if orchestration_mode.startswith("template:")
                        else None
                    )
                    try:
                        if template_id is not None:
                            plan = await run_planning_stage(
                                entry.queue.put,
                                stage=PLAN_STAGE_DECOMPOSE,
                                runner=lambda: Planner(
                                    task_registry=TaskRegistry(),
                                    team_registry=TeamRegistry(),
                                    llm_client=build_llm_client_from_settings(),
                                ).decompose_from_template(template_id, data.message),
                                describe_result=lambda value: (
                                    f"模板拆解为 {len(getattr(value, 'tasks', []) or [])} 个任务"
                                ),
                            )
                        else:
                            # 计划前置 (2026-09-19, docs/plans/2026-09-19_
                            # orch-plan-preflight-plan.md): 拆解前先澄清需求
                            # （QuestionGate 结构化提问）+ 只读侦察（事实清单），
                            # 产出注入 planner context。内部任何失败降级为
                            # None —— 等价于现状 decompose_request(message)。
                            from backend.orchestration.plan_preflight import (
                                run_plan_preflight,
                            )

                            preflight_context = await run_plan_preflight(
                                data.message,
                                emit=entry.queue.put,
                                # scout_deep 需要会话工作区定位 .llm-wiki；
                                # 未绑定时内部回落 cwd。
                                session_id=data.session_id,
                            )
                            if isinstance(preflight_context, dict):
                                # 事实清单仅供前端展示 —— 从 planner context 摘除，
                                # 避免与 scout_facts 原文重复进 prompt（planner 只
                                # 需要原文那份）。
                                _scout_detail = preflight_context.pop(
                                    "scout_facts_detail", None
                                )
                            else:
                                # preflight 失败/降级为 None —— 归一化为空 dict，
                                # 后续事实账本注入与会话引用仍然生效。
                                preflight_context = {}
                                _scout_detail = None
                            # M12 + 2026-12-05：事实账本**无条件**回读 ——
                            # preflight 未产出 context 时也要把同会话已入账的
                            # active/contested 事实注入拆解上下文。
                            # load_fact_context 自身 fail-open（返回空串）。
                            from backend.orchestration.fact_context import (
                                attach_fact_context,
                            )

                            preflight_context = attach_fact_context(
                                preflight_context, data.session_id
                            )
                            if isinstance(_scout_detail, dict):
                                scout_facts_client_meta_json = (
                                    build_scout_client_meta_json(_scout_detail)
                                )
                            _complexity_info = preflight_context.get("complexity")
                            if isinstance(_complexity_info, dict):
                                _level = _complexity_info.get("complexity")
                                if isinstance(_level, str):
                                    preflight_complexity = _level
                            # Task 6 (2026-12-02): 注入 session_references
                            # 供 planner 在拆解时参考相关历史会话。
                            # 任何失败降级为空列表，不阻断编排流程。
                            if not isinstance(preflight_context, dict):
                                preflight_context = {}
                            try:
                                from backend.orchestration.session_reference import (
                                    SessionReferenceResolver,
                                )
                                _sr_resolver = SessionReferenceResolver(
                                    get_session_repo()
                                )
                                _sr_refs = _sr_resolver.resolve(
                                    data.message, limit=3
                                )
                                preflight_context["session_references"] = [
                                    {
                                        "session_id": r.session_id,
                                        "title": r.title,
                                        "created_at": r.created_at,
                                        "score": r.score,
                                        "snippet": r.snippet,
                                    }
                                    for r in _sr_refs
                                ]
                            except Exception:
                                preflight_context["session_references"] = []
                            decompose_progress = make_stream_progress_emitter(
                                entry.queue.put, stage=PLAN_STAGE_DECOMPOSE
                            )
                            plan = await run_planning_stage(
                                entry.queue.put,
                                stage=PLAN_STAGE_DECOMPOSE,
                                runner=lambda: Planner(
                                    task_registry=TaskRegistry(),
                                    team_registry=TeamRegistry(),
                                    llm_client=build_llm_client_from_settings(),
                                ).decompose_request(
                                    data.message,
                                    context=preflight_context,
                                    progress=decompose_progress,
                                ),
                                describe_result=lambda value: (
                                    f"拆解为 {len(getattr(value, 'tasks', []) or [])} 个任务"
                                ),
                            )
                        plan_tasks = list(plan.tasks if plan else [])
                    except Exception as exc:  # noqa: BLE001 — 模板/规划失败降级 single
                        if template_id is not None:
                            logger.warning(
                                "编排模板 %s 拆解失败，降级 single: %s", template_id, exc
                            )
                        else:
                            logger.warning("编排规划失败，降级 single: %s", exc)
                        mode = "single"
                        plan_tasks = []
                    run_id = f"orch-{uuid.uuid4()}"
                if len(plan_tasks) <= 1 and not data.plan_override:
                    # LLM 没拆开（或降级单任务）→ 视为没开编排；
                    # override 单任务仍保持 multi（恢复流尊重用户指定计划）。
                    mode = "single"
                if mode == "multi":
                    # 归一为 {task_id, agent_id, goal, depends_on} 列表 —— 下游
                    # plan_block / init / task_plan 事件同构。override 路径透传
                    # 自带 task_id；decompose 路径从 Task 对象重新编号 t1..tN。
                    from backend.orchestration.planner import (
                        normalize_plan_acceptance,
                    )
                    from backend.orchestration.write_scope import (
                        annotate_plan_write_overlaps,
                        normalize_write_scopes,
                    )

                    plan_items: List[Dict[str, Any]]
                    if data.plan_override:
                        plan_items = [
                            {
                                "task_id": str(it["task_id"]),
                                "agent_id": str(it.get("agent_id", "primary")),
                                "goal": str(it.get("goal", "")),
                                "depends_on": list(it.get("depends_on") or []),
                                # 层级透传（override 可带 parent；depth 由下方
                                # 归一化统一重算，客户端值不作权威）。
                                "parent_task_id": it.get("parent_task_id"),
                                # M3.3: 预估字段透传（缺省 None，前端可选展示）。
                                "estimated_iterations": it.get("estimated_iterations"),
                                "complexity": it.get("complexity"),
                                # P1-5（2026-12-11）：写范围（告警用，不做硬锁）。
                                "writes": normalize_write_scopes(it.get("writes")),
                                # P2（2026-12-18）：验收标准透传（override 可选）。
                                "acceptance": normalize_plan_acceptance(
                                    it.get("acceptance")
                                ),
                            }
                            for it in data.plan_override
                        ]
                    else:
                        # 任务层级（spec 2026-09-19）：Task 的 parent 是真实
                        # task_id，计划项用 t1..tN 编号 → 需要索引映射后透传，
                        # 否则前端树与 dispatcher 都拿不到父子关系。
                        _index_by_task_id = {
                            t.task_id: f"t{i}"
                            for i, t in enumerate(plan_tasks, 1)
                        }
                        plan_items = [
                            {
                                "task_id": f"t{i}",
                                "agent_id": t.parameters.get("agent_hint", "primary"),
                                "goal": t.description or t.name,
                                "depends_on": list(t.blocked_by),
                                "parent_task_id": (
                                    _index_by_task_id.get(t.parent_task_id)
                                    if getattr(t, "parent_task_id", None)
                                    else None
                                ),
                                "depth": int(getattr(t, "depth", 0) or 0),
                                # M3.3: Planner 预估（缺省 None，前端可选展示）。
                                "estimated_iterations": t.parameters.get(
                                    "estimated_iterations"
                                ),
                                "complexity": t.parameters.get("complexity"),
                                # P1-5（2026-12-11）：写范围（planner 可选声明）。
                                "writes": list(t.parameters.get("writes") or []),
                                # P2（2026-12-18）：模板验收标准透传（可选）。
                                "acceptance": normalize_plan_acceptance(
                                    t.parameters.get("acceptance")
                                ),
                            }
                            for i, t in enumerate(plan_tasks, 1)
                        ]
                    # 层级归一化（spec 2026-09-19）：depth 以后端计算为准，
                    # override 传入值不采信；坏引用/超深 fail-open 剪枝为根。
                    try:
                        from backend.orchestration.plan_hierarchy import (
                            normalize_task_hierarchy,
                        )

                        plan_items = normalize_task_hierarchy(plan_items)
                    except Exception as hierarchy_err:  # noqa: BLE001 — 降级铁律
                        logger.warning(
                            "计划层级归一化失败，回落无层级: %s", hierarchy_err
                        )
                        plan_items = [
                            {
                                k: v
                                for k, v in item.items()
                                if k not in {"depth", "parent_task_id"}
                            }
                            for item in plan_items
                        ]

                    # P1-5（2026-12-11）：波内写范围重叠注解 —— 计划卡在派发
                    # 前即可见徽章。仅告警（不改调度/不加依赖），失败降级跳过。
                    try:
                        annotate_plan_write_overlaps(plan_items)
                    except Exception as scope_err:  # noqa: BLE001 — 告警增强
                        logger.warning(
                            "写范围重叠检测失败，跳过: %s", scope_err
                        )

                    # Phase 3 (2026-10-28): 步骤级确认 —— 开启时对计划条目跑
                    # confirm_marker 规则引擎（零 LLM/零网络），命中破坏性/不可逆
                    # 步骤写 auto_confirm + confirm_categories；dispatcher 派发前弹
                    # StepConfirmDialog 等用户 continue/skip/abort。
                    # 缺省按复杂度自动决策（complex 才开），显式值可覆盖。
                    step_confirm_enabled = _resolve_step_confirm_flag(
                        getattr(data, "step_confirm", None), preflight_complexity
                    )
                    if step_confirm_enabled:
                        try:
                            from backend.orchestration.confirm_marker import (
                                mark,
                                matched_categories,
                            )

                            plan_items = [
                                {
                                    **item,
                                    "auto_confirm": mark(item),
                                    "confirm_categories": matched_categories(item),
                                }
                                for item in plan_items
                            ]
                        except Exception as marker_err:  # noqa: BLE001 — 降级铁律
                            logger.warning(
                                "步骤确认标记失败，跳过 auto_confirm: %s", marker_err
                            )

                    dispatcher_workspace_root = None
                    try:
                        from backend.office.session_workspace import get_workspace_binding

                        binding = get_workspace_binding(
                            get_database().get_connection(), data.session_id
                        )
                        if binding is not None and binding.workspace_path:
                            dispatcher_workspace_root = binding.workspace_path
                    except Exception as workspace_err:  # noqa: BLE001 — 降级旧 scratch
                        logger.debug(
                            "编排 workspace 绑定读取失败，回落 scratch: %s",
                            workspace_err,
                        )
                    dispatcher = _build_orchestration_dispatcher(
                        stream_id=stream_id,
                        entry_queue=entry.queue,
                        run_id=run_id,
                        llm_config=llm_config,
                        total_tasks=len(plan_items),
                        workspace_root=dispatcher_workspace_root,
                        # O3 (2026-09-08): 会话归因 —— 子代理用量计入本会话。
                        session_id=data.session_id,
                        # Phase 3 (2026-10-28): 步骤级确认开关传给 dispatcher，
                        # 派发前对计划条目跑 confirm_marker 判定是否暂停。
                        step_confirm=step_confirm_enabled,
                        # 2026-12-08：与 HeartbeatMonitor 共享同一 LaneRegistry
                        # （此前 dispatcher 自建实例，心跳监控对聊天编排失效）。
                        lane_registry=getattr(request.app.state, "lane_registry", None),
                        # P2-U（2026-12-16）：首次派发钉死父 agent 权限快照
                        # （仅收紧交集继承给子代理；含 plan mode force_mode）。
                        permission_snapshot_getter=lambda: agent.permission_snapshot(),
                    )
                    # P2-9 (2026-08-14): 进程内注册表登记 —— 长连接期间 run 级
                    # cancel 端点能定位到本 dispatcher 并置位取消事件。
                    _ACTIVE_DISPATCHERS[run_id] = dispatcher
                    stream_entry = _ACTIVE_STREAMS.get(stream_id)
                    if stream_entry is not None:
                        stream_entry["run_id"] = run_id
                        stream_entry["dispatcher"] = dispatcher
                        if (
                            stream_entry.get("cancelled")
                            or run_id in _PENDING_RUN_CANCELLATIONS
                        ):
                            stream_entry["cancelled"] = True
                            _PENDING_RUN_CANCELLATIONS.discard(run_id)
                            agent.interrupt()
                            dispatcher.cancel()
                    # TEC M3.2: 续跑防自派生 —— 当主 agent 的 policy 禁止后台派发，
                    # DispatchSubagentsTool 同样拒绝 background=true。
                    from backend.domain.tool_policy import BACKGROUND_DENY

                    _deny_bg = getattr(
                        getattr(agent, "tool_policy", None), "background_mode", None
                    ) == BACKGROUND_DENY
                    agent.tool_registry.register(
                        DispatchSubagentsTool(dispatcher, deny_background=_deny_bg)
                    )
                    # BD (round12): 后台派发的收集侧工具（与 dispatch 配对）。
                    agent.tool_registry.register(CollectSubagentsTool(dispatcher))
                    # P2-S（2026-12-16）：运行中双向消息 —— conductor 给运行中
                    # 子任务发补充消息（steer=下一迭代边界注入 / queue=任务
                    # 成功后转 followup）。与 dispatch 同一 tool-toggle 门。
                    agent.tool_registry.register(SendMessageTool(dispatcher))
                    if (
                        agent.profile is not None
                        and agent.profile.get("tools") is not None
                    ):
                        agent.profile["tools"].append("dispatch_subagents")
                        # BD (round12): collect 与 dispatch 成对加入白名单。
                        agent.profile["tools"].append("collect_subagents")
                        agent.profile["tools"].append("send_message")
                    # P2（2026-12-19）：可选 workflow 脚本工具 —— 默认关
                    # （SAGE_WORKFLOW_SCRIPTS=1 开启），避免默认请求多背 schema。
                    from backend.tools.workflow_script_tool import (
                        register_workflow_script_tools,
                    )

                    register_workflow_script_tools(
                        agent,
                        dispatcher,
                        workspace_root=dispatcher_workspace_root,
                    )
                    # RP1 (round34, 2026-09-19): re-plan 工具族 —— conductor 在
                    # run 中动态调整计划（改 goal / 取消任务 / 加任务并声明依赖）。
                    # 与 dispatch_subagents 同一 tool-toggle 门：仅 multi 模式注册。
                    agent.tool_registry.register(UpdatePendingTaskTool(dispatcher))
                    agent.tool_registry.register(CancelPendingTaskTool(dispatcher))
                    agent.tool_registry.register(AddTaskToPlanTool(dispatcher))
                    if (
                        agent.profile is not None
                        and agent.profile.get("tools") is not None
                    ):
                        agent.profile["tools"].append("update_pending_task")
                        agent.profile["tools"].append("cancel_pending_task")
                        agent.profile["tools"].append("add_task_to_plan")
                    # O4 (2026-09-08): observe_subagents 注册 —— conductor 主动
                    # 轮询子任务进度的只读工具（此前类已实现但从未接线，生产
                    # 不可用）。快照通道未装配时降级不注册，不阻塞编排。
                    try:
                        from backend.api.orch_run_control import get_snapshot_store
                        from backend.tools.observe_tool import ObserveSubagentsTool

                        snapshot_store = get_snapshot_store()
                        if snapshot_store is not None:
                            agent.tool_registry.register(
                                ObserveSubagentsTool(
                                    snapshot_store, default_run_id=run_id
                                )
                            )
                            if (
                                agent.profile is not None
                                and agent.profile.get("tools") is not None
                            ):
                                agent.profile["tools"].append("observe_subagents")
                    except Exception as obs_exc:  # noqa: BLE001 — 观测降级
                        logger.warning(
                            "observe_subagents 注册失败（跳过）: %s", obs_exc
                        )
                    # 计划块注入延后到确认门控之后 —— 用户在计划卡确认前的
                    # goal 编辑 / 自然语言修订会经 update_plan 落库，若在此处
                    # 注入，conductor 将拿到过期计划（见门控后的
                    # build_orch_plan_block 调用）。
                    # 计划先行：子 agent 跑之前先推 task_plan（可展示、可取消）
                    # Wave 2 P1-4: 首次 dispatch 前把 run + plan 落库,供 resume 端点重建。
                    # 失败降级（logger.warning）,绝不阻塞聊天。
                    # A10: reasoning 捕获 —— override 路径 plan 未定义 → 哨兵
                    # 常量（落库用，事件侧见下方过滤）；decompose 路径
                    # plan.reasoning（可为空串）。避免 override 路径直接引用
                    # 未定义的 plan 抛 NameError。
                    reasoning = (
                        PLAN_OVERRIDE_REASONING
                        if data.plan_override
                        else (plan.reasoning if plan else "")
                    )
                    try:
                        if dispatcher is not None and hasattr(dispatcher, "init_orch_run"):
                            dispatcher.init_orch_run(
                                session_id=data.session_id,
                                plan_json=json.dumps(
                                    {"tasks": plan_items, "reasoning": reasoning, "complexity": preflight_complexity},
                                    ensure_ascii=False,
                                ),
                                # Wave 3 A9: resume 恢复流逐字重发原始请求。
                                original_request=data.message,
                            )
                    except Exception as exc:  # noqa: BLE001 — 降级铁律
                        logger.warning("dispatcher.init_orch_run 失败: %s", exc)
                    await entry.queue.put(
                        {
                            "state": "task_plan",
                            "run_id": run_id,
                            "plan": plan_items,
                            # 规划思路随事件下发 —— 前端 PlanCard 折叠展示，
                            # 用户据此判断拆解是否合理再决定是否执行。
                            # 哨兵值不外泄：override 路径没有真实推理过程，
                            # 宁可给空串（前端不渲染该区块）也别把内部标记
                            # 当规划思路展示。
                            "reasoning": (
                                "" if reasoning == PLAN_OVERRIDE_REASONING else reasoning
                            ),
                        }
                    )
                    # 进度可视化 P0-2 (2026-08-12): task_plan 之后立即推
                    # 一次 task_progress 初始化事件,前端 taskBoard 在子
                    # agent 跑之前就能拿到 total,UI 可立即渲染"已拆解为 N
                    # 个子任务,等待结果中…"。后续 5 元组由 reducer 从
                    # task_status 实时聚合。
                    await entry.queue.put(
                        {
                            "state": "task_progress",
                            "run_id": run_id,
                            "total": len(plan_items),
                            "done": 0,
                            "running": 0,
                            "queued": len(plan_items),
                            "failed": 0,
                        }
                    )
                    # Fix #3 (2026-09-06): 用户确认门控 —— producer 在此暂停,
                    # 等待前端调用 POST /orch/runs/{id}/confirm（用户点击
                    # "开始执行"）。cancel_run 也会唤醒（以取消状态退出）。
                    # 超时自动取消,避免 producer 永久挂起。
                    # SAGE_ORCH_CONFIRM_TIMEOUT: 等待秒数（默认 600）。测试套件
                    # 里 5 个 multi-mode 集成测试不 confirm,曾各挂满 600s 导致
                    # CI Backend job 从 ~6min 涨到 ~77min（#1587 起的回归）;
                    # tests/conftest.py 将其设为 1s,测试走超时取消路径秒过。
                    confirm_timeout = float(
                        os.environ.get("SAGE_ORCH_CONFIRM_TIMEOUT", "600")
                    )
                    confirm_event = asyncio.Event()
                    _RUN_CONFIRM_EVENTS[run_id] = confirm_event
                    try:
                        try:
                            await asyncio.wait_for(
                                confirm_event.wait(), timeout=confirm_timeout
                            )
                        except TIMEOUT_ERRORS:  # py38: wait_for 抛 asyncio.TimeoutError（与本型不同类）
                            logger.warning(
                                "编排确认超时 (%ss)，自动取消 run %s",
                                confirm_timeout,
                                run_id,
                            )
                            from backend.data.orch_run_repo import OrchRunRepository

                            OrchRunRepository().update_status(run_id, "cancelled")
                            await entry.queue.put(
                                {
                                    "state": "task_review",
                                    "run_id": run_id,
                                    "verdict": "cancelled",
                                    "summary": (
                                        "编排计划确认超时（"
                                        f"{confirm_timeout:g} 秒无响应），已自动取消"
                                    ),
                                    "assertions": [],
                                }
                            )
                            mode = "single"  # 跳过后续 conductor 启动
                    finally:
                        _RUN_CONFIRM_EVENTS.pop(run_id, None)
                    # 确认后回读权威计划 —— 计划卡在确认窗口内的 goal 编辑 /
                    # 自然语言修订已落库（POST /orch/runs/{id}/plan），conductor
                    # 的 system prompt 与 dispatcher 的任务计数必须反映最终计划。
                    # 读库失败或计划为空时回落内存 plan_items（原行为）。
                    confirmed_items = load_confirmed_plan_items(run_id)
                    if confirmed_items:
                        plan_items = confirmed_items
                        if dispatcher is not None:
                            dispatcher.total_tasks = len(plan_items)
                    system_content += build_orch_plan_block(plan_items)
            else:
                await emit_planning_skipped(
                    entry.queue.put,
                    stages=[
                        PLAN_STAGE_COMPLEXITY_CLASSIFY,
                        PLAN_STAGE_CLARIFY,
                        PLAN_STAGE_SCOUT,
                        PLAN_STAGE_SCOUT_DEEP,
                        PLAN_STAGE_DECOMPOSE,
                    ],
                    reason="单智能体执行，无需编排拆解",
                )
            try:
                from backend.core.diagram_prompt import (
                    DIAGRAM_TOOL_PROMPT,
                    registry_has_drawio_tool,
                )

                # Check if any drawio MCP tools are registered. Prefix
                # scan (mcp__drawio__*) — M3 renamed tools to
                # mcp__<server>__<tool>, and a fixed-name exists() check
                # would silently die on the next server-side rename.
                _registry = getattr(agent, "tool_registry", None)
                if _registry and registry_has_drawio_tool(_registry):
                    system_content += DIAGRAM_TOOL_PROMPT
            except Exception:
                pass  # Graceful fallback if diagram module unavailable

            try:
                from backend.core.zotero_prompt import (
                    ZOTERO_TOOL_PROMPT,
                    registry_has_zotero_tool,
                )

                # 2026-10-27 feat/zotero-llm-visible: 与 drawio 同模式，
                # 前缀扫描 mcp__zotero__*，服务器增删工具不会静默关闭注入。
                _zotero_registry = getattr(agent, "tool_registry", None)
                if _zotero_registry and registry_has_zotero_tool(_zotero_registry):
                    system_content += ZOTERO_TOOL_PROMPT
            except Exception:
                logger.debug("zotero tool prompt injection skipped", exc_info=True)

            # P2-4（2026-12-12）：引用接地规则 —— 仅在存在网页检索类工具时
            # 注入（要求答案用 [标题](URL) 标注来源、自身知识标 [unverified]），
            # DONE 时由 grounded_citations 做确定性核对。失败静默跳过。
            try:
                from backend.chat.grounded_citations import (
                    CITATION_GROUNDING_PROMPT,
                )

                _cite_registry = getattr(agent, "tool_registry", None)
                if _cite_registry is not None and any(
                    _cite_registry.exists(name)
                    for name in ("web_search", "web_fetch", "browser_navigate")
                ):
                    system_content += CITATION_GROUNDING_PROMPT
            except Exception:
                logger.debug(
                    "citation grounding prompt injection skipped", exc_info=True
                )

            # ===== M6 PROJECT CONTEXT BEGIN =====
            # SAGE.md/CLAUDE.md 向上发现 → 注入 system prompt。仅当会话已
            # 绑定 workspace 时注入; 任何失败静默跳过 (见 backend/chat/
            # project_context.py)。独立标记块, rebase 友好。
            # P2-D: 指令块在「会话首轮 → 下一次 LLM 压缩」窗口内逐字节冻结
            # （文件变化不再重写头部前缀）; 变化以尾部
            # <project-instructions-update> 公告告知模型（见下方尾部拼接）。
            m6_instruction_notice = ""
            try:
                from backend.chat import project_context_cascade
                from backend.office.session_workspace import get_workspace_binding

                m6_binding = get_workspace_binding(
                    get_database().get_connection(), data.session_id
                )
                if m6_binding is not None and m6_binding.workspace_path:
                    m6_cascade = project_context_cascade.discover_project_context_cascade(
                        m6_binding.workspace_path
                    )
                    try:
                        from backend.chat.instruction_window import (
                            compute_instruction_deviation,
                            instruction_windows,
                            instructions_from_cascade,
                            render_instruction_notice,
                        )

                        m6_live_entries = instructions_from_cascade(m6_cascade)
                        m6_scope_key = os.path.normcase(
                            os.path.realpath(str(m6_binding.workspace_path))
                        )
                        m6_frozen = instruction_windows().freeze(
                            data.session_id,
                            m6_live_entries,
                            m6_cascade.render(),
                            scope_key=m6_scope_key,
                        )
                        m6_context_block = m6_frozen.block
                        m6_instruction_notice = render_instruction_notice(
                            compute_instruction_deviation(
                                m6_frozen.entries, m6_live_entries
                            )
                        )
                    except Exception as m6_freeze_err:  # noqa: BLE001 — fail-open 退回活体渲染
                        logger.debug(
                            f"[REQ {request_id}] P2-D instruction freeze skipped: "
                            f"{m6_freeze_err}"
                        )
                        m6_context_block = m6_cascade.render()
                    if m6_context_block:
                        system_content += "\n\n" + m6_context_block
            except Exception as m6_ctx_err:
                logger.debug(f"[REQ {request_id}] M6 project context skipped: {m6_ctx_err}")
            # ===== M6 PROJECT CONTEXT END =====

            # ===== M3 PROJECT OVERVIEW + MATERIALS BEGIN (2026-09-15) =====
            # 项目元数据 (description + instructions) 与用户显式添加的资料。
            # 优先级: 应用安全规则 > 项目指令 (此处注入) > 全局风格偏好。
            # 资料标注"不得覆盖上方指令", 沿用 PER_FILE_CHAR_CAP / TOTAL_CHAR_CAP
            # 预算裁剪, 详见 backend/chat/project_context.py。独立标记块, rebase 友好。
            # P1-7: 约束块（active_files 来自当前消息）与语义资料块（用当前
            # 消息做匹配）每轮不同 —— 收集到尾部易变区, 头部只留跨轮稳定的
            # 元数据/里程碑, 保持 system 前缀逐字节稳定。
            m3_tail_blocks: List[str] = []
            try:
                from backend.chat.project_context import (
                    build_constraints_block,
                    build_project_materials_block_semantic,
                    build_project_metadata_block,
                    build_project_stage_milestones_block,
                    extract_active_files_from_text,
                )
                from backend.data.project_repo import ProjectRepository

                m3_session = SessionRepository().get(data.session_id)
                m3_project = (
                    ProjectRepository().get(m3_session.project_id)
                    if m3_session is not None and m3_session.project_id
                    else None
                )
                if m3_project is not None:
                    active_files = extract_active_files_from_text(data.message) or None
                    for blk in (
                        build_project_metadata_block(m3_project),
                        build_project_stage_milestones_block(m3_project),
                    ):
                        if blk:
                            system_content += "\n\n" + blk
                    constraints_block = build_constraints_block(
                        m3_project.id, active_files=active_files
                    )
                    if constraints_block:
                        m3_tail_blocks.append(constraints_block)
                    # L4 语义检索注入 (M4, 2026-10-12): 用用户消息做语义匹配,
                    # 只注入最相关的 chunks; 降级时自动回退到全量注入。
                    materials_block = build_project_materials_block_semantic(
                        m3_project.id, data.message
                    )
                    if materials_block:
                        m3_tail_blocks.append(materials_block)
            except Exception as m3_ctx_err:
                logger.debug(
                    f"[REQ {request_id}] M3 project overview skipped: {m3_ctx_err}"
                )
            # ===== M3 PROJECT OVERVIEW + MATERIALS END =====

            # ===== L5 环境上下文 + 技能清单 BEGIN (对标增强第二轮批次 B) =====
            # 告知模型平台/日期/工作区/git 状态与可用技能（此前模型对工作区
            # 状态零感知、技能只能盲调 skill 工具发现）。内部全 fail-safe:
            # 任何一段收集失败静默省略,绝不阻断聊天。独立标记块, rebase 友好。
            # L4' (round4 批次 C): 环境块含分钟级时间戳 + git 状态 —— 每轮必
            # 变。若拼进头部 system,前缀缓存(OpenAI 系/DeepSeek 逐字节前缀
            # 命中)每轮全灭;改为收集进 dynamic_context_parts,经
            # build_request_messages(trailing_system=...) 注入到历史之后的
            # 尾部独立 system 消息,让"稳定 system + 追加式历史"保持缓存前缀。
            dynamic_context_parts: List[str] = []
            # TEC M5: 预算耗尽时暂存的唤醒通知 —— 并入本轮尾部上下文，
            # 避免通知永久滞留（此后既没有新 wake、用户也不再交互）。
            # 该块无 source marker，不受 apply_context_budget 截断。
            try:
                _wake_scheduler = getattr(request.app.state, "wake_scheduler", None)
                if _wake_scheduler is not None:
                    wake_notes_taken = _wake_scheduler.take_deferred_notes(
                        data.session_id
                    )
                    if wake_notes_taken:
                        dynamic_context_parts.append(
                            "[待送达的自动唤醒通知]\n" + "\n".join(wake_notes_taken)
                        )
            except Exception as wake_err:  # noqa: BLE001 — fail-open
                logger.debug("唤醒通知并入失败: %s", wake_err)
            # P1-7: 迁移到尾部的块（M3 约束/资料 + 计划模式事实账本）——
            # 随轮次变化的内容不进头部前缀，经 trailing_system 注入。
            if m3_tail_blocks:
                dynamic_context_parts.extend(m3_tail_blocks)
            if _plan_fact_tail:
                dynamic_context_parts.append(_plan_fact_tail)
            # P2-D: 项目指令更新公告（窗口内文件变化，每轮从冻结基线重算）。
            if m6_instruction_notice:
                dynamic_context_parts.append(m6_instruction_notice)
            # P2-K: 当前会话 todo 未完成项注入尾部（尾部每轮重建 → LLM
            # 压缩后清单依然可见；完成项不注入；SAGE_TODO_CONTEXT=0 关闭）。
            try:
                from backend.chat.todo_context import build_todo_context

                _todo_block = build_todo_context(data.session_id)
                if _todo_block:
                    dynamic_context_parts.append(_todo_block)
            except Exception as _todo_ctx_err:  # noqa: BLE001 — 注入失败不阻断
                logger.debug(
                    f"[REQ {request_id}] todo 上下文注入跳过: {_todo_ctx_err}"
                )
<<<<<<< HEAD
=======
            # 2026-12-25 第二轮 M6: 会话续接摘要（中断/失败态 + 最近修改文件 +
            # 用户最近指令）——「继续」/中断后直接续接，不重探索（SAGE_RESUME_DIGEST=0 关闭）。
            try:
                from backend.chat.resume_digest import build_resume_digest

                _resume_block = build_resume_digest(
                    data.session_id, _resume_run_state
                )
                if _resume_block:
                    dynamic_context_parts.append(_resume_block)
            except Exception as _resume_digest_err:  # noqa: BLE001 — 注入失败不阻断
                logger.debug(
                    f"[REQ {request_id}] resume digest 注入跳过: {_resume_digest_err}"
                )
>>>>>>> origin/main
            # 专家技能允许集（M1，spec §5.1）：从 agent.profile 解析一次，
            # L5 技能清单 + R38 自动激活共用。None = 不受限（主助手）。
            # 首次调用 _get_skill_adapter 会同步扫盘，用 to_thread 包裹。
            #
            # P1-7 作用域语义（fail-closed）：
            # - ``_skill_patterns`` = 专家**静态声明**的模式集合 → 窗口身份
            #   （``_scope_key``）。必须用静态声明，不能用展开后的允许集：
            #   通配符 ``*`` 是按**当前注册表**展开的，注册表一变化允许集就
            #   变 → "注册表变了"被误判成"作用域变了" → 窗口重冻 → 头部重写
            #   → 冻结窗口想解决的正是这个场景，却在这里被自己破坏。
            # - ``_skill_allowed`` = 展开后的允许集，**只作过滤输入**。
            # - 作用域解析失败 → **不放宽**（不退回 unrestricted）：沿用既有
            #   冻结清单（peek，且作用域键必须一致，防跨专家泄漏），R38
            #   自动激活按空允许集处理（fail-closed），不生成偏差公告
            #   （活体状态未知）。
            _skill_allowed: Optional[set] = None
            _skill_patterns: Optional[List[str]] = None
            _scope_failed = False
            try:
                from backend.domain.skill_scope import resolve_skill_allowlist

                _raw_patterns = (
                    (agent.profile or {}).get("skills")
                    if isinstance(agent.profile, dict)
                    else None
                )
                if _raw_patterns:
                    _skill_patterns = [str(p) for p in _raw_patterns]
                    _scope_adapter = await to_thread(_get_skill_adapter)
                    _available_names = [
                        s.name for s in _scope_adapter.list_skills()
                    ]
                    _skill_allowed = resolve_skill_allowlist(
                        _skill_patterns, _available_names
                    )
            except Exception as _scope_err:
                _scope_failed = True
                # fail-closed：空允许集（全部拒绝），不退回"不受限"
                _skill_allowed = set()
                logger.debug(
                    f"[REQ {request_id}] specialist skill scope failed "
                    f"(fail-closed): {_scope_err}"
                )
            # 窗口身份 = 专家静态声明的模式集合（不受注册表变化影响）
            _scope_key = (
                frozenset(_skill_patterns) if _skill_patterns else None
            )
            # 对标 S2：临时聊天 —— 本轮跳过记忆注入 / 召回事件 / 事后提取。
            memory_off = (data.memory_mode or "on") == "off"
            try:
                from backend.chat.env_context import (
                    build_configuration_summary_block,
                    build_environment_block,
                )

                l5_binding = get_workspace_binding(
                    get_database().get_connection(), data.session_id
                )
                dynamic_context_parts.append(
                    build_environment_block(
                        workspace_path=(
                            l5_binding.workspace_path if l5_binding is not None else None
                        )
                    )
                )
                # P119 Config Advisor (Phase 1.1): 当前配置摘要注入
                # 让 LLM 自然看到关键配置（orch/general/model_selections），
                # 无须主动调用 read_sage_config 工具。fail-safe: 任何失败
                # 静默省略，绝不阻断聊天。受 apply_context_budget 裁剪。
                config_block = build_configuration_summary_block()
                if config_block:
                    dynamic_context_parts.append(config_block)
                # 专家技能作用域（M1，spec §5.1）：使用上方解析的允许集，
                # None / 空 → 不受限（主助手）；非空 → fail-closed 过滤。
                # P1-7: 清单在"会话首轮 → 下一次 LLM 压缩"窗口内逐字节冻结
                # （注册表变化不再重写头部前缀，prompt cache 不整段失效）；
                # 活体注册表的实际变化以尾部偏差公告告知模型，窗口结束后
                # 下一轮才把新技能并入清单本体。
                from backend.chat.skill_catalog_window import (
                    compute_deviation,
                    live_entries,
                    render_catalog_block,
                    render_deviation_notice,
                    skill_catalog_windows,
                )

                if _scope_failed:
                    # 作用域解析失败 → fail-closed：沿用既有冻结清单（不读
                    # 注册表，头部字节不变）；作用域键不一致（换专家）时
                    # peek 返回 None → 空清单（不跨作用域泄漏技能名）；
                    # 活体未知 → 不生成偏差公告。
                    _frozen_skills = (
                        skill_catalog_windows().peek(
                            data.session_id, allowed_key=_scope_key
                        )
                        or []
                    )
                    _live_skills = None
                else:
                    # live_entries 返回 None = 注册表**读失败**（不是"没有
                    # 技能"）：此时不能拿空清单当冻结基线（那会让模型以为
                    # 一个技能都没有）。窗口内的清单本就与注册表无关，
                    # freeze() 会沿用既有冻结清单（头部字节不变）；作用域
                    # 变化且读不到注册表时丢弃旧窗口。
                    _live_skills = live_entries(allowed=_skill_allowed)
                    _frozen_skills = skill_catalog_windows().freeze(
                        data.session_id, _live_skills, allowed_key=_scope_key
                    )
                skills_block = render_catalog_block(_frozen_skills)
                if skills_block:
                    system_content += "\n\n" + skills_block
                if _live_skills is not None:
                    _deviation_notice = render_deviation_notice(
                        compute_deviation(_frozen_skills, _live_skills)
                    )
                    if _deviation_notice:
                        dynamic_context_parts.append(_deviation_notice)
            except Exception as l5_env_err:
                logger.debug(
                    f"[REQ {request_id}] L5 environment context skipped: {l5_env_err}"
                )
            # ===== L5 环境上下文 + 技能清单 END =====

            # ===== R38 A16 技能自动激活 BEGIN (对标 chat_service.py 2.6) =====
            # legacy /chat/stream 此前缺少 A16 自动激活(仅 hex 路径有),
            # 补齐后用户消息匹配 SKILL.md when_to_use 时自动注入技能指令。
            # fail-safe: 任何故障静默降级,不影响对话主流程。
            # MEDIUM-1 修复: 改用 _get_skill_adapter() (委托 InprocSkillAdapter),
            # 而非 getattr(agent, "skills", None) (SageAgent 无 skills 属性, 恒 None)。
            # 首次调用 _get_skill_adapter() 会同步扫描文件系统, 用 asyncio.to_thread
            # 包裹避免阻塞事件循环。
            r38_activated_skill_list: List[dict] = []
            try:
                from backend.application.services.chat_service import (
                    _skill_activation_block,
                )

                r38_skills_port = await to_thread(_get_skill_adapter)
                r38_block, r38_activated_skill_list = _skill_activation_block(
                    data.message or "", r38_skills_port, allowed=_skill_allowed
                )
                if r38_block:
                    dynamic_context_parts.append(r38_block)
                # 2026-12-25 M10: 激活技能的 allowed-tools 命中延迟工具组 → 自动加载
                if r38_activated_skill_list:
                    try:
                        _r38_names = [
                            str(s.get("name"))
                            for s in r38_activated_skill_list
                            if isinstance(s, dict) and s.get("name")
                        ]
                        _allowed_for = getattr(
                            r38_skills_port, "allowed_tools_for", None
                        )
                        _r38_tools = (
                            _allowed_for(_r38_names) if callable(_allowed_for) else []
                        )
                        if _r38_tools:
                            from backend.tools.tool_groups import (
                                activate_chat_deferred_groups,
                            )

                            activate_chat_deferred_groups(
                                agent.tool_registry,
                                data.session_id,
                                tool_names=_r38_tools,
                            )
                    except Exception as _r38_grp_err:  # noqa: BLE001 — fail-open
                        logger.debug(
                            f"[REQ {request_id}] skill→tool-group activation skipped: {_r38_grp_err}"
                        )
            except Exception as r38_skill_err:
                logger.debug(
                    f"[REQ {request_id}] R38 A16 skill auto-activation skipped: {r38_skill_err}"
                )
            # ===== R38 A16 技能自动激活 END =====

            # R82 (2026-09-19) 去重说明: 此处原有的第一段 L13 记忆注入 + R17-E
            # 召回事件已删除 —— 它与下方 Task 14 段隔离版完全重复,导致每次
            # 请求把记忆上下文注入两遍（双倍 token）,且旧版无 segment 隔离,
            # 会把旧段工作记忆残留在 Task 14 修复后继续漏进请求。召回事件与
            # r38_memories 捕获统一收敛到下方段隔离版本。
            # R38 (2026-09-18): r38_memories 提升到本轮作用域 —— 随 assistant
            # 行落盘（重载后 memory chip 不丢）；捕获点在下方段隔离召回处。
            r38_memories: list = []


            # ===== R38 技能激活展示事件 BEGIN =====
            # A16 自动激活后推送 skill_activated 事件,前端渲染可展开 chip。
            # fail-safe: 任何异常只跳过事件,绝不影响对话主流程。
            # MEDIUM-3 修复: r38_activated_skill_list 已是事件载荷形状
            # [{"name": str, "triggers_matched": List[str]}], 直接透传。
            if r38_activated_skill_list:
                try:
                    entry.queue.put_nowait({
                        "state": "skill_activated",
                        "session_id": data.session_id,
                        "skills": r38_activated_skill_list,
                    })
                except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                    logger.debug(
                        f"[REQ {request_id}] skill_activated event push failed, ignored"
                    )
            # ===== R38 技能激活展示事件 END =====

            # ===== R37 文本文档附件注入 BEGIN =====
            # 已上传文本文档（attachment_media_ids）按 id 读全文，截断后并入
            # 尾部 dynamic 块。fail-safe：单条失败跳过，绝不阻断聊天。
            # R81 (2026-09-19): r71 citations 除推事件外还要随 assistant 行
            # 落盘（重载后引用区块不丢）；capture 后挂首条 assistant 行。
            # P0 修复(2026-11-04): 每附件处理结果记录到 r_attachments_status,
            # 推 attachments_processed 事件让前端能展示"已读取/已跳过/失败";
            # <attached_document> 块带 name/type 属性,模型能识别文件名与类型。
            r81_rag_citations: list = []
            r81_rag_citations_written = False
            r_attachments_status: list = []
            r37_figures_total = 0
            try:
                from backend.api import chat_attachment_routes as _r66_car
                from backend.services import attachment_pdf as _attachment_pdf
                from backend.services.attachment_context import (
                    AttachmentRagOptions,
                    build_attachment_context,
                    embed_query_via_http,
                )
                from backend.services.attachment_rag import attachment_vector_store_path
                from backend.services.multimodal.media_store import (
                    MEDIA_ROOT,
                    MediaKind,
                    MediaStore,
                )

                r37_store = MediaStore(root=MEDIA_ROOT)
                # r66: opt-in 检索配置（缺省 = 现状全文截断注入）
                r66_rag = None
                if (
                    isinstance(data.attachment_rag, dict)
                    and isinstance(data.attachment_rag.get("embed"), dict)
                ):
                    r66_rag = AttachmentRagOptions(
                        embed={str(k): str(v) for k, v in data.attachment_rag["embed"].items()},
                        top_k=int(data.attachment_rag.get("top_k") or 6),
                    )
                r66_store_path = attachment_vector_store_path(MEDIA_ROOT.parent)
                for r37_mid in data.attachment_media_ids[:10]:
                    # 每条状态记录:前端据此渲染 per-file 状态
                    r37_filename: str = r37_mid  # 兜底显示 media id
                    r37_mime: str = "application/octet-stream"
                    r37_status_entry = {
                        "media_id": r37_mid,
                        "filename": r37_filename,
                        "mime_type": r37_mime,
                        "status": "error",
                        "reason": "load_failed",
                    }
                    try:
                        _r37_loaded = r37_store.load(r37_mid)
                    except Exception as r37_load_err:
                        logger.debug(
                            f"[REQ {request_id}] attachment %s load failed: %s",
                            r37_mid, r37_load_err,
                        )
                        _r37_loaded = None
                    if _r37_loaded is None:
                        r_attachments_status.append(r37_status_entry)
                        continue
                    _r37_ref, r37_bytes = _r37_loaded
                    r37_filename = (
                        (_r37_ref.metadata or {}).get("original_filename") or r37_mid
                    )
                    r37_mime = _r37_ref.mime_type or r37_mime
                    r37_status_entry["filename"] = r37_filename
                    r37_status_entry["mime_type"] = r37_mime
                    if _r37_ref.kind != MediaKind.DOCUMENT:
                        # P0: 历史遗留媒体被误判为 AUDIO 时给明确的 skipped 原因,
                        # 不再静默 continue —— 让前端能告诉用户"文件类型不支持,请重新上传"。
                        r37_status_entry["status"] = "skipped"
                        r37_status_entry["reason"] = (
                            f"not_document(got={_r37_ref.kind.value})"
                        )
                        r_attachments_status.append(r37_status_entry)
                        continue
                    # 全文提取（txt 直读；pdf/docx/xlsx/pptx 走统一二进制提取器）。
                    # 提取是秒级同步 CPU 活，放线程池避免卡事件循环（r68）。
                    # 2026-11-15: 发送侧与上传侧共用 extract_attachment_text，
                    # 修复 xlsx 曾被当 UTF-8 文本解码 → not_utf8 的回归。
                    try:
                        _r37_ext = (
                            (_r37_ref.file_path or "").rsplit(".", 1)[-1].lower()
                            if "." in (_r37_ref.file_path or "")
                            else "txt"
                        )
                        r37_text = await _r66_car.extract_attachment_text_async(
                            r37_bytes,
                            _r37_ext,
                        )
                    except asyncio.TimeoutError:  # noqa: UP041 — py3.8 上不是 builtin TimeoutError 别名
                        r37_status_entry["status"] = "error"
                        r37_status_entry["reason"] = "parse_timeout"
                        logger.debug(
                            f"[REQ {request_id}] attachment %s parse timed out", r37_mid
                        )
                        r_attachments_status.append(r37_status_entry)
                        continue
                    except UnicodeDecodeError as r37_ud_err:
                        r37_status_entry["status"] = "skipped"
                        r37_status_entry["reason"] = "not_utf8"
                        logger.debug(
                            f"[REQ {request_id}] attachment %s not utf-8: %s",
                            r37_mid, r37_ud_err,
                        )
                        r_attachments_status.append(r37_status_entry)
                        continue
                    except Exception as r37_extract_err:
                        r37_status_entry["status"] = "error"
                        r37_status_entry["reason"] = (
                            f"extract_failed:{type(r37_extract_err).__name__}"
                        )
                        logger.debug(
                            f"[REQ {request_id}] attachment %s extract failed: %s",
                            r37_mid, r37_extract_err,
                        )
                        r_attachments_status.append(r37_status_entry)
                        continue
                    # 2026-11-15: PDF 图表清单（裁图 + 图注 + 页码），供模型内联引用。
                    # 首次构建会裁图落盘，之后读媒体旁 manifest 缓存。
                    r37_figures: list = []
                    if _r37_ext == "pdf":
                        try:
                            r37_figures = await asyncio.get_running_loop().run_in_executor(
                                None,
                                _r66_car.load_pdf_figure_manifest,
                                r37_store,
                                _r37_ref,
                                r37_bytes,
                            )
                        except Exception as r37_fig_err:  # noqa: BLE001 — fail-safe
                            logger.debug(
                                f"[REQ {request_id}] attachment %s figure manifest failed: %s",
                                r37_mid,
                                r37_fig_err,
                            )
                            r37_figures = []
                    if not r37_text.strip():
                        if not r37_figures:
                            r37_status_entry["status"] = "skipped"
                            r37_status_entry["reason"] = "empty_text"
                            r_attachments_status.append(r37_status_entry)
                            continue
                        # 无文本层但有图：仍注入图清单，让模型能引用扫描页插图。
                        r37_text = "（该 PDF 未提取到文本层，请参考下方图片清单。）"
                    # r66: 注入决策（全文 ≤100k 现状注入；超长且配置 rag →
                    # 检索 top_k；否则截断前 100k）。fail-safe。
                    r37_ctx = await build_attachment_context(
                        r37_mid,
                        full_text=r37_text,
                        query=data.message,
                        rag=r66_rag,
                        store_path=r66_store_path,
                        query_embedder=embed_query_via_http if r66_rag else None,
                    )
                    if r37_ctx is None:
                        r37_status_entry["status"] = "skipped"
                        r37_status_entry["reason"] = "context_build_failed"
                        r_attachments_status.append(r37_status_entry)
                        continue
                    # r71: RAG 检索注入发生 → 推引用溯源事件（气泡内展示）
                    if r37_ctx.mode == "rag":
                        r81_chunks = []
                        for c in r37_ctx.chunks:
                            chunk_payload = {"index": c.index, "score": round(c.score, 2)}
                            if c.page_start:
                                chunk_payload["page_start"] = c.page_start
                            if c.page_end:
                                chunk_payload["page_end"] = c.page_end
                            r81_chunks.append(chunk_payload)
                        r81_citation = {
                            "media_id": r37_mid,
                            "filename": r37_filename,
                            "mode": "rag",
                            "chunks": r81_chunks,
                        }
                        r81_rag_citations.append(r81_citation)
                        try:
                            entry.queue.put_nowait(
                                {
                                    "state": "attachment_rag_used",
                                    "session_id": data.session_id,
                                    "citations": [r81_citation],
                                }
                            )
                        except Exception:
                            logger.debug(f"[REQ {request_id}] rag_used event push failed, ignored")
                    # P0: 注入块带 filename/type,模型能识别附件身份
                    # 2026-11-15: PDF 带 pages 属性与 <attached_figures> 清单
                    if r37_figures:
                        r37_figures_total += len(r37_figures)
                    r37_pages = _attachment_pdf.count_page_markers(r37_text)
                    # 2026-12-25 M2.2: 原始文件绝对路径 —— 模型可 read_file 分页回读
                    # 附件原文，不必把大段附件正文重新生成写盘（会话优化：91 次
                    # heredoc 转写 6 万字的根因就是附件不可寻址）。
                    r37_abs_path = ""
                    try:
                        if _r37_ref.file_path:
                            _r37_cand = os.path.realpath(
                                os.path.join(str(r37_store.root), _r37_ref.file_path)
                            )
                            if os.path.exists(_r37_cand):
                                r37_abs_path = _r37_cand
                    except Exception:  # noqa: BLE001 — 路径解析失败不阻断注入
                        r37_abs_path = ""
                    r37_doc_attrs = (
                        f" id={repr(r37_mid)}"
                        + f" name={repr(r37_filename)}"
                        + f" type={repr(r37_mime)}"
                        + (f" path={repr(r37_abs_path)}" if r37_abs_path else "")
                    )
                    if r37_pages:
                        r37_doc_attrs += f' pages="{r37_pages}"'
                    r37_figure_xml = _attachment_pdf.render_figure_manifest_xml(
                        r37_filename, r37_figures
                    )
                    dynamic_context_parts.append(
                        "<attached_document"
                        + r37_doc_attrs
                        + ">" + chr(10)
                        + r37_ctx.text
                        + (chr(10) + r37_figure_xml if r37_figure_xml else "")
                        + chr(10)
                        + "</attached_document>"
                    )
                    r37_status_entry["status"] = "ok"
                    r37_status_entry["mode"] = r37_ctx.mode
                    r37_status_entry["chars"] = len(r37_ctx.text)
                    if r37_pages:
                        r37_status_entry["pages"] = r37_pages
                    if r37_figures:
                        r37_status_entry["figures"] = len(r37_figures)
                    r37_status_entry.pop("reason", None)
                    r_attachments_status.append(r37_status_entry)
                if r37_figures_total > 0:
                    dynamic_context_parts.append(_attachment_pdf.FIGURE_REFERENCE_HINT)
                # P0: 推 attachments_processed 事件,前端据此渲染 per-file 状态
                if r_attachments_status:
                    try:
                        # 关联到具体 user 消息 —— 前端据此 updateMessage 更新气泡
                        _ap_user_id = (
                            f"u-{data.client_message_id}"
                            if data.client_message_id
                            else None
                        )
                        entry.queue.put_nowait(
                            {
                                "state": "attachments_processed",
                                "session_id": data.session_id,
                                "user_message_id": _ap_user_id,
                                "attachments_status": list(r_attachments_status),
                            }
                        )
                    except Exception:
                        logger.debug(
                            f"[REQ {request_id}] attachments_processed event push failed, ignored"
                        )
            except Exception as r37_att_err:
                logger.debug(f"[REQ {request_id}] attachment media inject skipped: {r37_att_err}")
            # ===== R37 文本文档附件注入 END =====
            # 2026-12-25 M2.3: 会话历史附件清单（跨轮常驻）—— 附件正文只在当轮
            # 作为 <attached_document> 注入，下一轮即从上下文消失；常驻清单给出
            # 原始文件路径（read_file 可分页回读），避免模型重抄/重找。
            try:
                from backend.chat.attachment_manifest import (
                    build_session_attachment_block,
                )

                _sam_exclude = {
                    str(item.get("media_id") or "")
                    for item in r_attachments_status
                    if isinstance(item, dict)
                }
                _sam_block = build_session_attachment_block(
                    data.session_id, exclude_ids=_sam_exclude
                )
                if _sam_block:
                    dynamic_context_parts.append(_sam_block)
            except Exception as _sam_err:  # noqa: BLE001 — 注入失败不阻断聊天
                logger.debug(
                    f"[REQ {request_id}] session attachment manifest skipped: {_sam_err}"
                )

            # 项目 allowed_paths 命中的工作区外文件允许注入；未命中按
            # skipped 原因透出给模型（见 attachment_resolver 模块文档）。
            from backend.office.allowed_paths import get_session_allowed_paths

            attachment_block = await resolve_attachments(
                data.message,
                data.workspace_path or "",
                allowed_paths=get_session_allowed_paths(data.session_id),
                project_root=data.workspace_path,
            )

            # ===== S3 实体引用 (@memory:/@wiki:/@skill:/@agent:) BEGIN =====
            # 对标 S3（统一入口）：把消息里的实体引用解析为 <references> 块，
            # 并入尾部 dynamic system（易变上下文，保前缀缓存）。同步 I/O
            # 走附件线程池；任何失败静默省略，绝不阻断聊天。
            # R86: @memory:/@wiki: 的命中同时抽取为结构化来源（process_with_sources
            # 一次解析两用，不为溯源重跑检索），暂存后并入 r81_turn_sources。
            r81_entity_sources: list = []
            try:
                from backend.chat import entity_refs as _entity_refs
                from backend.chat.executors import ATTACHMENT_EXECUTOR

                if _entity_refs.extract_entity_refs(data.message):
                    refs_block, r81_entity_hits = (
                        await asyncio.get_running_loop().run_in_executor(
                            ATTACHMENT_EXECUTOR,
                            _entity_refs.process_with_sources,
                            data.message,
                            data.session_id,
                        )
                    )
                    r81_entity_sources.extend(r81_entity_hits)
                    if refs_block:
                        dynamic_context_parts.append(refs_block)
            except Exception as refs_err:  # noqa: BLE001
                logger.debug(f"[REQ {request_id}] entity refs skipped: {refs_err}")
            # ===== S3 实体引用 END =====

            # G6 (2026-09-06): 图片附件校验提前（多模态 user 消息在下方
            # 历史组装后转换,与 L1 历史接线共用 build_request_messages 流程）
            if data.images:
                multimodal_error = _validate_chat_images(data.images)
                if multimodal_error:
                    raise HTTPException(status_code=400, detail=multimodal_error)

            # Task 5 (2026-09-15): catalog-based context budget.
            # Resolve effective window from model catalog, then compute budget
            # as window - reserve. Old >=20000 gate removed.
            effective_window = _resolve_effective_window(
                model_id=data.model,
                max_context=data.max_context,
                request_endpoint_id=data.endpoint_id,
                auto_context=data.auto_context,
            )
            # 把窗口透传给 run_loop：其预防性压缩阈值按实际窗口派生
            # （window − output 预留 − 缓冲），而不是固定 100k 常量。
            # 解析不到时保持缺省，run_ctx_budget_tokens 回退默认常量。
            if llm_config is not None and effective_window:
                llm_config["context_window"] = int(effective_window)
                # 2026-10-28: 输出上限不能吃掉整个窗口 —— prompt + max_tokens
                # 超过模型长度时上游 vLLM 直接 400。留 512 token 给 prompt 起步。
                _max_out = llm_config.get("max_tokens")
                if isinstance(_max_out, int) and _max_out > 0:
                    _window_cap = max(int(effective_window) - 512, 512)
                    if _max_out > _window_cap:
                        llm_config["max_tokens"] = _window_cap
            # 工具 schema 随每个请求发送但不属于消息历史：压缩阈值按窗口派生
            # 时必须先扣掉这块刚性开销，否则工具越多压缩触发越晚。
            _tools_tokens = estimate_agent_tools_tokens(agent)

            # M4 自动压缩: run_loop 之前检查历史是否达到压缩阈值,达到则
            # 先压缩再继续。整块 try/except 隔离——压缩失败只记日志,
            # 绝不阻塞本次聊天(流式事件照常产出)。
            # R38 (2026-09-18): 压缩成功后推送 compact_triggered 事件,
            # 前端渲染特殊系统消息气泡。
            # L1 (2026-09-06): 压缩必须在加载历史之前 —— 它缩的是持久化
            # 历史,而历史马上会注入本轮 LLM 请求(见下)。
            compact_result = None
            try:
                # 2026-11-03: 压缩本身也走 LLM 重试；把重试状态透出到聊天流，
                # 避免压缩期间（实测可达 2 分钟）用户只看到"思考中"。
                def _compact_retry_cb(retry_evt: Any) -> None:
                    from backend.core.legacy.agent import _retry_info_from_event

                    try:
                        retry_info = _retry_info_from_event(retry_evt)
                        retry_info["source"] = "compaction"
                        entry.queue.put_nowait({
                            "state": "retry",
                            "session_id": data.session_id,
                            "retry_info": retry_info,
                        })
                    except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞压缩
                        logger.debug(
                            f"[REQ {request_id}] compaction retry event push failed, ignored"
                        )

                compact_result = await _maybe_auto_compact_session(
                    data.session_id, llm_config, retry_callback=_compact_retry_cb,
                    query=data.message,
                    context_window=effective_window,
                    tools_tokens=_tools_tokens,
                    # P2-D: 临时聊天（memory_mode=off）不把压缩摘要写进记忆
                    flush_memory=not memory_off,
                )
            except Exception as compact_err:
                logger.warning(
                    f"[REQ {request_id}] 自动压缩失败(忽略, 继续未压缩聊天): {compact_err}"
                )
            # R38: 推送 compact_triggered 事件（fail-safe）
            if compact_result is not None:
                try:
                    entry.queue.put_nowait({
                        "state": "compact_triggered",
                        "session_id": data.session_id,
                        "compact": compact_result,
                    })
                except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                    logger.debug(f"[REQ {request_id}] compact_triggered event push failed, ignored")

            # L1 会话历史接线 (对标增强第二轮, docs/plans/2026-09-06-parity-round2):
            # 把持久化历史注入本轮 LLM 请求 —— 此前只发 [system, attachments?, user],
            # 用户第二条消息起 agent"失忆",压缩也不省每轮 token。此处本轮 user
            # 消息尚未落盘(落盘在下方),历史天然不含本轮消息。历史加载失败时
            # 降级为无历史的旧行为,绝不阻断聊天。
            repo = MessageRepository()
            try:
                # Task 4 (2026-09-17): 显式上下文重置
                if data.context_reset:
                    # Task 14 (context-isolation): 记录旧段 id,advance 后只清旧段
                    # 工作记忆,避免 clear() 把其他段一并擦掉破坏段隔离语义。
                    _old_seg = repo.get_active_segment_id(data.session_id)
                    await to_thread(repo.advance_segment, data.session_id)
                    try:
                        _clear_working_segment(agent, data.session_id, _old_seg)
                    except Exception as mem_err:
                        logger.warning("working memory clear_segment failed: %s", mem_err)

                history_rows = await to_thread(
                    repo.get_active_segment, data.session_id
                )
            except Exception as hist_err:
                logger.warning(
                    f"[REQ {request_id}] 历史消息加载失败(降级为无历史): {hist_err}"
                )
                history_rows = []
            # C2: 原位重新生成 —— 历史剔除锚点 user 消息与旧回答 (事件投影同样剔除)
            regen_excluded = await to_thread(
                answer_versions.regenerate_excluded_ids, data.session_id, data.regenerate_of
            )
            history_rows = answer_versions.drop_excluded(history_rows, regen_excluded)
            # Task 10 (2026-09-17): 自动话题检测 — 用户未显式 context_reset
            # 且 auto_topic_detection 启用时，扫描最近 N 条 assistant 文本；
            # 正则层命中或向量层平均相似度 < 阈值即视作话题切换，自动
            # advance_segment 并推 topic_shifted SSE。设置严格 opt-in:
            # 仅 "true" (大小写不敏感) 启用;缺失或其他值视为关闭,避免
            # 未显式配置的会话发生隐式上下文切换 (2026-09-18)。
            try:
                from backend.data.settings_repo import SettingsRepository as _SettingsRepo
                _auto_detect_raw = _SettingsRepo().get("auto_topic_detection")
            except Exception:
                _auto_detect_raw = None
            _auto_detect_on = (
                _auto_detect_raw is not None
                and _auto_detect_raw.strip().lower() == "true"
            )
            if not data.context_reset and _auto_detect_on and not data.regenerate_of:
                recent_assistant = [
                    r.content for r in (history_rows or [])[-6:]
                    if getattr(r, "role", None) == "assistant"
                ]
                embed_fn = None
                try:
                    from backend.memory.embedder_factory import create_embedder
                    _embedder = create_embedder()
                    def embed_fn(t):
                        return _embedder.encode(t)
                except Exception:
                    pass

                from backend.chat.topic_detection import detect_topic_shift
                is_new, _shift_reason = detect_topic_shift(
                    data.message, recent_assistant, embed_fn=embed_fn
                )
                if is_new:
                    # Task 14 (context-isolation): 记录旧段 id,advance 后清旧段
                    # 工作记忆,与显式 context_reset 路径保持一致清理口径。
                    _old_seg_auto = repo.get_active_segment_id(data.session_id)
                    new_seg = await to_thread(repo.advance_segment, data.session_id)
                    try:
                        _clear_working_segment(agent, data.session_id, _old_seg_auto)
                    except Exception as wm_err:
                        logger.warning("working memory clear_segment (auto) failed: %s", wm_err)
                    history_rows = await to_thread(
                        repo.get_active_segment, data.session_id
                    )
                    try:
                        await entry.queue.put(
                            {
                                "state": "topic_shifted",
                                "segment_id": new_seg,
                                "reason": _shift_reason,
                            }
                        )
                    except Exception:
                        logger.warning("failed to emit topic_shifted event")
            # ===== L13 记忆上下文注入 BEGIN (Task 14 context-isolation) =====
            # legacy /chat/stream 此前完全不注入记忆上下文(只能靠 LLM 主动
            # 调 memory_search)——与 PHILOSOPHY"记忆优先"定位相悖。对齐
            # agent.chat() 单发路径的注入口径(get_context limit=10),fail-safe。
            # L4': 记忆随会话演进,同属易变上下文 → 并入尾部 dynamic 块。
            # Task 14: 从 history_rows[-1].segment_id 推导当前活跃段 id,透传给
            # MemoryManager.get_context → WorkingMemory.get_context,避免把
            # 旧段的工作记忆残留混进当前段的 LLM 请求。
            # R99: hits 先声明再进 try —— 注入抛错时下游事件块仍可安全判空
            # （未绑定变量会让 producer 整个 run 崩掉,CI smoke 已抓到）。
            l13_hits: list = []
            try:
                l13_memory_manager = getattr(agent, "memory_manager", None)
                if l13_memory_manager is not None and not memory_off:
                    # P2: 动态记忆预算 —— 按本轮窗口、system 与历史实际大小
                    # 计算剩余空间可分配给记忆的 token 数。任何一步失败都回退
                    # None（manager 走硬编码默认），绝不阻断聊天。
                    memory_budget_tokens = None
                    try:
                        from backend.chat.context_budget_model import (
                            resolve_memory_budget,
                        )
                        from backend.chat.token_estimator import (
                            estimate_messages_tokens as _estimate_memory_msgs,
                            estimate_tokens as _estimate_memory_text,
                        )

                        _memory_window = effective_window
                        if _memory_window:
                            _system_tokens = _estimate_memory_text(system_content)
                            _history_tokens = _estimate_memory_msgs(
                                [
                                    {
                                        "role": getattr(row, "role", ""),
                                        "content": getattr(row, "content", ""),
                                    }
                                    for row in history_rows
                                ]
                            )
                            memory_budget_tokens = resolve_memory_budget(
                                int(_memory_window),
                                _system_tokens,
                                _history_tokens,
                            )
                    except Exception as budget_err:  # noqa: BLE001 — 预算失败回退默认
                        logger.debug(
                            f"[REQ {request_id}] memory budget skipped: {budget_err}"
                        )
                    active_segment_id = repo.get_active_segment_id(data.session_id)
                    # R99: get_context_with_hits —— 一次检索同时产出注入文本
                    # 与结构化命中（替代原先独立的 recall() 第二次查询）。
                    l13_memory, l13_hits = l13_memory_manager.get_context_with_hits(
                        limit=10,
                        session_id=data.session_id,
                        segment_id=active_segment_id,
                        memory_budget_tokens=memory_budget_tokens,
                    )
                    if l13_memory and str(l13_memory).strip():
                        dynamic_context_parts.append(
                            "以下是相关的记忆上下文：\n" + str(l13_memory)
                        )
            except Exception as l13_mem_err:
                logger.debug(
                    f"[REQ {request_id}] L13 memory context skipped: {l13_mem_err}"
                )
            # ===== L13 记忆上下文注入 END =====

            # ===== R17-E 记忆召回展示事件 BEGIN =====
            # L13 注入是静默的 —— 用户无法知道回答用了哪些记忆。注入成功
            # 后推送 memory_used 流事件；前端 Message 气泡显示"N 条记忆已
            # 应用"并可展开查看明细。
            # fail-safe：任何异常只跳过事件，绝不影响注入与对话主流程。
            # R82 (2026-09-19): 本事件唯一推送点（原上方无段隔离的重复推送
            # 已删除）。
            # R99 (2026-09-23): r38_memories 直接取注入命中的 hits —— 芯片
            # 展示与实际注入上下文严格同源，且不再单独跑 recall()。
            if dynamic_context_parts and not memory_off and l13_hits:
                l13_evt = _memory_used_event_from_hits(
                    l13_hits, session_id=data.session_id
                )
                r38_memories = l13_evt["memories"]
                try:
                    entry.queue.put_nowait(l13_evt)
                except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                    logger.debug(
                        f"[REQ {request_id}] memory_used event push failed, ignored"
                    )
            # ===== R17-E 记忆召回展示事件 END =====
            # ===== M2-Task 4/5 专家知识检索注入 BEGIN =====
            # 专家绑定的知识库（wiki / project_material / specialist_private）
            # 在每轮对话前检索 top-k：上下文块并入 dynamic_context_parts，
            # 来源条目以 kind="knowledge" 进入统一引用管道。无绑定 / 检索
            # 失败一律 fail-open（返回空），绝不阻断对话主流程。
            # M2-Task 5：有绑定但 0 命中时注入 no_hit_hint（拒答引导）。
            r81_knowledge_sources: list = []
            try:
                from backend.chat.specialist_knowledge import (
                    retrieve_knowledge_context,
                )

                (
                    l14_knowledge_block,
                    r81_knowledge_sources,
                    l14_knowledge_no_hit_hint,
                ) = await retrieve_knowledge_context(
                    getattr(agent, "profile", None), data.message
                )
                if l14_knowledge_block:
                    dynamic_context_parts.append(l14_knowledge_block)
                if l14_knowledge_no_hit_hint:
                    dynamic_context_parts.append(l14_knowledge_no_hit_hint)
            except Exception as l14_knowledge_err:
                logger.debug(
                    f"[REQ {request_id}] specialist knowledge skipped: {l14_knowledge_err}"
                )
            # ===== M2-Task 4/5 专家知识检索注入 END =====
            # UX-IA R2-B: 注入上下文统一预算——超出时按优先级截断低优先级块
            # （资料 → 记忆 → 技能 → 概览 → 约束 → SAGE.md），而非整块丢弃;
            # 窗口未知 / 未超预算 / 异常时原样放行。详见 backend/chat/context_budget.py。
            from backend.chat.context_budget import apply_context_budget

            system_content, dynamic_context_parts, _budget_report = apply_context_budget(
                system_content, dynamic_context_parts, effective_window, data.message
            )
            # P1-7: 前缀漂移观测 —— 在**消息装配之后**观测（见下方
            # build_request_messages 之后）：观测点必须是真正发出的头部
            # system 字节（含历史截断说明），否则指纹与实际请求不一致。
            # 只观测不冻结工具：工具集合必须反映真实可用性（断开 MCP 后仍
            # 声明其工具会让模型调用必然失败）。
            # 上下文明细改造: reserve 不再硬编码 16384——本轮非历史开销
            # (system/附件/动态上下文/当前输入/工具 schema) 按实际大小实测,
            # 另加输出预算 (LLMConfig.max_tokens 默认 4096)。测量失败或
            # 窗口未知时回退旧默认口径,绝不阻断聊天。
            l9_reserve: Optional[int] = None
            try:
                if effective_window:
                    from backend.chat.context_breakdown import (
                        DEFAULT_OUTPUT_RESERVE_TOKENS,
                        measure_request_reserve,
                    )

                    # 2026-10-28: 输出预算与 llm_config.max_tokens 对齐 —— 用户调大
                    # 输出上限后，历史预算必须多留同样多的空间，否则 prompt 溢出。
                    _output_reserve = (
                        llm_config.get("max_tokens")
                        if llm_config is not None
                        and isinstance(llm_config.get("max_tokens"), int)
                        else DEFAULT_OUTPUT_RESERVE_TOKENS
                    )

                    l9_trailing = (
                        "\n\n".join(dynamic_context_parts)
                        if dynamic_context_parts
                        else None
                    )
                    l9_user_content: Any = data.message
                    if data.images:
                        l9_user_content = [
                            {"type": "text", "text": data.message},
                            *[
                                {"type": "image_url", "image_url": {"url": image_url}}
                                for image_url in data.images
                            ],
                        ]
                    l9_reserve = measure_request_reserve(
                        system_content,
                        attachment_block=attachment_block or None,
                        trailing_system=l9_trailing,
                        user_content=l9_user_content,
                        tools=agent.get_available_tools(),
                        output_reserve=_output_reserve,
                    )
            except Exception as reserve_err:  # noqa: BLE001 — 实测失败回退默认
                logger.debug(
                    f"[REQ {request_id}] 预留位实测失败(回退默认 16384): {reserve_err}"
                )
                l9_reserve = None
            l9_budget = history_token_budget(
                effective_window=effective_window,
                reserve=l9_reserve if l9_reserve is not None else 16384,
            )
            # Task 7 (2026-09-17): context-isolation turn limit.
            # Read ``context_turn_limit`` from settings (whitelisted in Task 6).
            # Setting is stored as str; parse defensively — bad value falls back
            # to None rather than 500-ing the chat request.
            turn_limit: Optional[int] = None
            try:
                from backend.data.settings_repo import SettingsRepository

                turn_limit_raw = SettingsRepository().get("context_turn_limit")
                if turn_limit_raw:
                    try:
                        turn_limit = int(turn_limit_raw)
                    except (ValueError, TypeError):
                        logger.warning(
                            "[REQ %s] context_turn_limit setting is invalid: %r, ignoring",
                            request_id,
                            turn_limit_raw,
                        )
                        turn_limit = None
            except Exception as sl_err:  # noqa: BLE001 — 任何 settings 读取失败都不应阻断聊天
                logger.warning(
                    "[REQ %s] context_turn_limit 读取失败(降级为不限): %s",
                    request_id,
                    sl_err,
                )
                turn_limit = None
            # SE2 (DSH 对标 R2): 历史从事件日志投影（"Model-visible ⟺ logged"）。
            # 事件为空且表里有历史（回填竞态/双写缺口）时防御性回退旧表投影。
            try:
                _session_events = await to_thread(
                    lambda: _event_repo().get_by_session(data.session_id)
                )
            except Exception as ev_err:  # noqa: BLE001 — 事件读取失败回退表投影
                logger.warning(
                    "[REQ %s] 事件日志读取失败(回退表投影): %s", request_id, ev_err
                )
                _session_events = []
            _session_events = answer_versions.drop_excluded(_session_events, regen_excluded)
            # v8: 事件投影按 surface 顺序渲染（续接摘要位于被遮蔽前缀位置，
            # 与 messages 表 created_at 契约一致）；SAGE_EVENT_PROJECTION_
            # SURFACE_FOLD=0 可回退旧追加序（事件流不可完整折叠时投影内部
            # 自动回退，无需在此处理）。
            _surface_fold_enabled = os.environ.get(
                "SAGE_EVENT_PROJECTION_SURFACE_FOLD", "1"
            ).strip().lower() not in ("0", "false", "off", "no")
            if _session_events or not history_rows:
                messages, omitted_history = build_request_messages_from_events(
                    system_content=system_content,
                    user_text=data.message,
                    events=_session_events,
                    attachment_block=attachment_block or None,
                    budget_tokens=l9_budget,
                    # L4': 易变上下文(环境块/记忆)注入尾部,保前缀缓存
                    trailing_system=(
                        "\n\n".join(dynamic_context_parts)
                        if dynamic_context_parts
                        else None
                    ),
                    turn_limit=turn_limit,
                    surface_fold=_surface_fold_enabled,
                )
            else:
                logger.warning(
                    "[REQ %s] 会话 %s 无事件但有 %s 条表历史(疑似回填缺口)，回退表投影",
                    request_id,
                    data.session_id,
                    len(history_rows),
                )
                messages, omitted_history = build_request_messages(
                    system_content=system_content,
                    user_text=data.message,
                    history_rows=history_rows,
                    attachment_block=attachment_block or None,
                    budget_tokens=l9_budget,
                    # L4': 易变上下文(环境块/记忆)注入尾部,保前缀缓存
                    trailing_system=(
                        "\n\n".join(dynamic_context_parts)
                        if dynamic_context_parts
                        else None
                    ),
                    turn_limit=turn_limit,
                )
            if omitted_history > 0:
                logger.info(
                    "[REQ %s] 历史已省略最早 %s 条 (turn_limit %s, token 预算 %s)",
                    request_id,
                    omitted_history,
                    turn_limit,
                    l9_budget,
                )
            # P1-7: 前缀漂移观测 —— 记录**实际发出**的头部 system 与工具
            # schema 指纹，供 prompt cache 破坏归因回答"缓存为什么断"
            # （原因 prefix_drift）。观测点在消息装配之后：此时的字节才是
            # 真正发给模型的前缀。历史截断说明已迁到尾部 system（不占头部），
            # 头部只含跨轮稳定的块 + 冻结的技能清单 + 工具声明（tools 不冻结，
            # 其变化同样计入漂移）。
            try:
                from backend.chat.prefix_stability import prefix_stability_tracker

                _head_text = ""
                if messages and isinstance(messages[0], dict):
                    _head_text = str(messages[0].get("content") or "")
                prefix_stability_tracker().observe(
                    data.session_id, _head_text, agent.get_available_tools()
                )
            except Exception as fp_err:  # noqa: BLE001 — 观测失败绝不影响聊天
                logger.debug(f"[REQ {request_id}] 前缀指纹观测失败: {fp_err}")
            # TM1 (DSH 对标 R4): 上下文水位计量 —— 确定性估算本请求的
            # total/by_role/budget/pressure，结构化日志供观测与后续
            # 状态栏/性能预算消费。纯计量，不影响任何阈值行为。
            try:
                from backend.chat.token_meter import measure_request_messages

                _pressure = measure_request_messages(
                    messages, effective_window=effective_window
                )
                logger.info(
                    "[REQ %s] context_pressure: %s",
                    request_id,
                    _pressure.to_dict(),
                )
            except Exception as tm_err:  # noqa: BLE001 — 计量失败绝不阻断聊天
                logger.debug("[REQ %s] context_pressure 计量失败: %s", request_id, tm_err)
            else:
                # TM2: 水位随活跃流推送（duck-typed dict，与 compact_triggered
                # 同构；队列满/关闭静默降级——水位是增强信息不阻断聊天）。
                try:
                    entry.queue.put_nowait(
                        {
                            "state": "context_pressure",
                            "session_id": data.session_id,
                            "context_pressure": _pressure.to_dict(),
                        }
                    )
                except Exception:  # noqa: BLE001 — 队列满/关闭不阻断主流程
                    logger.debug(
                        "[REQ %s] context_pressure 事件推送失败，忽略", request_id
                    )

            # G6 (2026-09-06): 图片附件处理。
            # 智能降级：优先使用 chatModel 的原生 vision 能力，不足时降级到 visionModel。
            if data.images:
                messages = await agent._prepare_messages_with_images(
                    messages, data.images, data.image_ocr_texts or None
                )

            # Task 5 (round 2): explicit reject when the assembled request
            # exceeds the catalog-resolved window. History was already
            # truncated to ``l9_budget`` (= effective_window - reserve), so
            # this only fires when system / attachments / trailing_system /
            # current user input alone overshoot the reserve. Brief line 16
            # requires this guard; without it we silently send an over-budget
            # request the upstream LLM truncates or errors on.
            _check_request_within_window(messages, effective_window)

            # PR-7: 流式 chat 持久化。run_loop() 自身不写库(保持通用 ReAct
            # 迭代器纯净),由 producer 整合层负责落 user+assistant 消息 + 更新
            # session metadata。每个落盘独立 try/except,失败只 logger.warning
            # 不破坏流。
            message_repo = MessageRepository()
            session_repo = SessionRepository()
            if data.regenerate_of:  # C2: 旧回答在本轮首次落库前归档为版本
                message_repo = answer_versions.ArchiveOnFirstSave(
                    message_repo, data.session_id, data.regenerate_of
                )
            # R38 (2026-09-18): 通知载荷序列化 —— sqlite3 不能直接绑定
            # dict/list，必须 json.dumps（ensure_ascii=False 保留中文）。
            # memory_refs 落**本轮第一条** assistant 行（与前端把 chip 挂在
            # 首个流式气泡上的行为一致）；flag 防多步 run 重复落盘。
            r38_activated_skills_json = (
                json.dumps(r38_activated_skill_list, ensure_ascii=False)
                if r38_activated_skill_list
                else None
            )
            r38_memory_refs_json = (
                json.dumps(r38_memories, ensure_ascii=False) if r38_memories else None
            )
            r38_memory_refs_written = False
            # R81: r71 附件检索 citations 与本轮工具来源落库载荷 —— 均为
            # JSON-in-TEXT 列, 序列化失败降级 None（列缺失仅丢展示不丢消息）。
            r81_rag_citations_json = (
                json.dumps(r81_rag_citations, ensure_ascii=False)
                if r81_rag_citations
                else None
            )
            r81_sources_json: Optional[str] = None
            # 2026-10-28: 用户消息展示元数据（附件 / @ 文件引用 / office 引用）。
            # 只用于气泡回显，不参与 LLM 上下文；序列化失败或超 32 KiB 时
            # 丢弃展示元数据，但不影响消息本身落库。
            user_client_meta_json: Optional[str] = None
            # P0 (2026-11-04): 把附件处理状态并入 user 消息 client_meta 落库 ——
            # 刷新会话后气泡仍能显示"已读取/已跳过/失败"，而不是只在流式期间可见。
            _meta_payload = dict(data.message_meta) if data.message_meta else {}
            if r_attachments_status:
                _meta_payload["attachments_status"] = list(r_attachments_status)
            if _meta_payload:
                try:
                    serialized_meta = json.dumps(_meta_payload, ensure_ascii=False)
                    if len(serialized_meta.encode("utf-8")) <= 32768:
                        user_client_meta_json = serialized_meta
                    else:
                        logger.warning(
                            f"[REQ {request_id}] message_meta 超过 32 KiB，已丢弃展示元数据"
                        )
                except (TypeError, ValueError):
                    user_client_meta_json = None
            user_now = int(time.time() * 1000)
            try:
                # client_message_id (2026-09): 确定性 user id —— 前端乐观消息
                # 用同一 id, 对账按 id 精确命中 (同 id 重复落库为同内容覆写,
                # 天然幂等); 未传时维持 UUID。
                user_message_id = (
                    f"u-{data.client_message_id}"
                    if data.client_message_id
                    else str(uuid.uuid4())
                )
                # client_message_id 幂等 (2026-09): 同 cmid 重试时复用既有
                # user 消息 (内容一致), 不再重复落库 —— 避免 INSERT 主键冲突
                # 告警与重复行。仅在带 cmid 的路径检查 (UUID 路径天然唯一)。
                reuse_existing = False
                if data.client_message_id:
                    existing_user = await to_thread(
                        message_repo.get, user_message_id
                    )
                    reuse_existing = (
                        existing_user is not None
                        and existing_user.content == data.message
                    )
                    if reuse_existing:
                        logger.info(
                            "[REQ %s] client_message_id 幂等复用: %s",
                            request_id,
                            user_message_id,
                        )
                # C2: 原位重新生成沿用锚点 user 消息, 不再落库
                if data.regenerate_of:
                    user_message_id, reuse_existing = data.regenerate_of, True
                if not reuse_existing:
                    message_repo.save(
                        DbMessage(
                            id=user_message_id,
                            session_id=data.session_id,
                            role="user",
                            content=data.message,
                            activated_skills=r38_activated_skills_json,
                            client_meta=user_client_meta_json,
                            created_at=user_now,
                        )
                    )
            except Exception as db_err:
                logger.warning(f"[REQ {request_id}] 用户消息持久化失败: {db_err}")

            done_reasoning: Optional[str] = None
            # P2-4（2026-12-12）：引用接地报告 —— DONE 收尾时计算并推送
            # （fail-open，None = 无报告/无 web 来源）。
            citation_report: Optional[Dict[str, Any]] = None

            # L2 真流式 (2026-09-06): run_loop 在 THINKING 段实时发 CONTENT_DELTA
            # 事件时置位 —— 此时 DONE.content 已实时下发过,不再做假切块,
            # 否则前端会收到两遍内容。
            streamed_content_delta = False

            # RT7 (round7): 流式增量累积 —— 用户中断时把已产出的 partial
            # 内容落盘（DONE 才落盘的旧语义会留下无回复的悬空 user 消息，
            # 已渲染内容重载即丢）。
            streamed_partial_parts: List[str] = []
            # 2026-09 step-by-step: 当前迭代的 tool_calls 累积,STEP_DONE 时落盘并重置
            accumulated_tool_calls: list = []

            # R81 统一参考来源: OBSERVING 事件里的检索类工具命中（web_search/
            # web_fetch/wiki_search/wiki_answer/MCP）解析成结构化来源,done 前
            # 推 sources_used 事件并随终稿 assistant 行落盘。提取/合并全
            # fail-safe（sources_extractor 内部吞异常）,绝不影响对话主流程。
            r81_turn_sources: list = []
            # R86: @memory:/@wiki: 实体引用命中并入统一来源（按 url/path/title 去重）
            r81_turn_sources[:] = merge_sources(r81_turn_sources, r81_entity_sources)
            # M2-Task 4: 专家知识命中并入统一来源（按源类型/源 ID/文档/片段去重）
            r81_turn_sources[:] = merge_sources(
                r81_turn_sources, r81_knowledge_sources
            )
            # R83 增量推送: 每个 STEP_DONE 边界把已累积来源快照推给前端（长
            # run 中"先搜索后长文写作"时用户不必等 DONE 才看到来源）。记录
            # 上次推送时的条数,仅在有新增时推,避免逐 step 空转刷事件。
            r81_pushed_sources_len: int = 0

            # 暂存 DONE 事件 — 待 post-loop 标题生成后再推入队列，
            # 确保前端 onDone 时 loadSessions() 能读到已更新的标题。
            done_event = None

            # 2026-09 step-by-step: 本次 run 已落盘为 assistant 行的中间 step 数
            # (STEP_DONE 触发,不含最终 DONE 行)。message_count 增量 =
            # 1 (user) + steps_completed (中间 step) + 1 (最终 done)。
            steps_completed: int = 0
            # 2026-09 step-by-step: 追踪最近一次 agent 事件 — RT7 中断落盘 partial
            # 行时,partial 内容是"当前 step 的累加器",step_index 需对齐这次事件的
            # iteration 范围。
            last_evt = None

            # P0-2 (2026-08-20): registration is created immediately after agent.
            # Keep the same entry and only refresh late-bound fields here.
            stream_entry = _ACTIVE_STREAMS.get(stream_id)
            if stream_entry is not None:
                stream_entry["run_id"] = run_id
                stream_entry["dispatcher"] = dispatcher
                if run_id in _PENDING_RUN_CANCELLATIONS:
                    stream_entry["cancelled"] = True
                    _PENDING_RUN_CANCELLATIONS.discard(run_id)
                    agent.interrupt()
                    if dispatcher is not None:
                        dispatcher.cancel()
                elif stream_entry.get("cancelled") and dispatcher is not None:
                    dispatcher.cancel()

            # Wall-clock timeout: 包裹 agent.run_loop() 防止 LLM API hang
            # 导致 session 永远 running。默认 600s，可通过环境变量覆盖。
            _producer_started_at = time.monotonic()

            # 2026-12-18：停滞分级前台看门狗 —— 进度感知（idle 450s / in-tool
            # 1200s），超阈中断本轮并改写失败文案为 stall_timeout。
            from backend.orchestration.stall_guard import (
                ForegroundStallWatch,
                StallConfig,
                stall_abort_error_if_applicable,
                stall_abort_error_message,
                watch_stall as _watch_stall,
            )

            _stall_cfg = StallConfig.from_env()
            _fg_watch = ForegroundStallWatch(_stall_cfg) if _stall_cfg.enabled else None
            _stall_abort_verdict = None

            async def _consume_run_loop():
                """Execute agent.run_loop() with event processing.

                Extracted to enable asyncio.wait_for() wall-clock timeout.
                Mutates enclosing scope via nonlocal.
                """
                nonlocal last_evt, streamed_content_delta, done_content
                nonlocal done_event, run_outcome, done_reasoning
                nonlocal steps_completed, accumulated_tool_calls
                nonlocal streamed_partial_parts, r38_memory_refs_written
                nonlocal r81_rag_citations_written, r81_pushed_sources_len
                # 2026-11-27: 事实侦察清单挂本轮首条 assistant 行（首写语义）
                nonlocal scout_facts_client_meta_written
                # 2026-10-22: _producer_error 在 _consume_run_loop 内赋值,
                # 缺 nonlocal 会创建函数局部变量,外层 finally 读到的仍是 None →
                # sessions.last_error 降级为 "运行失败" 而非真实原因。
                nonlocal _producer_error

                async for evt in agent.run_loop(
                    messages, llm_config=llm_config, session_id=data.session_id
                ):
                    # 2026-12-18：停滞分级 —— 每个事件都是进度活动并更新阶段
                    # （acting→in-tool / observing→清 / 等待用户→挂起）。
                    if _fg_watch is not None:
                        _fg_watch.on_event(evt)
                    # 2026-09 step-by-step: 追踪最近一次事件 → RT7 partial 落盘时取
                    # step_index 用。中断发生在 for 循环中,loop 变量 evt 仍存最后一次值,
                    # 但显式存到 last_evt 更稳。
                    last_evt = evt
                    # L2 真流式: run_loop 流式 THINKING 产出的内容增量直接转发
                    # (事件结构与旧 fake stream 的 content_delta 完全一致,前端无感)。
                    if evt.state.value == "content_delta":
                        streamed_content_delta = True
                        streamed_partial_parts.append(str(evt.content or ""))
                        await entry.queue.put(evt.to_dict())
                    # I5: DONE 事件的 content 拆成 chunk 逐个入队,前端累积实现逐字显示。
                    # 真 LLM streaming 已由 run_loop 的 CONTENT_DELTA 覆盖(streamed_content_delta
                    # 置位时跳过);非流式回退路径(不支持的 provider / 流式首块前失败)
                    # 仍走这里,保持旧视觉行为。
                    elif evt.state.value == "done" and evt.content:
                        done_content = evt.content
                        if not streamed_content_delta:
                            content = evt.content
                            for i in range(0, len(content), _STREAMING_CHUNK_SIZE):
                                delta = content[i : i + _STREAMING_CHUNK_SIZE]
                                await entry.queue.put(
                                    {
                                        "state": "content_delta",
                                        "iteration": evt.iteration,
                                        "content": delta,
                                    }
                                )
                                # 2026-12-18：分块回放本身是进度活动，刷新停滞时钟。
                                if _fg_watch is not None:
                                    _fg_watch.tracker.touch()
                                await asyncio.sleep(_STREAMING_CHUNK_DELAY_S)
                        # 暂存 DONE 事件，不立即推入队列 —
                        # 待 post-loop 标题生成 + session_updated 事件后再推送，
                        # 保证前端 onDone → loadSessions() 时标题已落盘。
                        # 2026-09 step-by-step: 显式把 evt.iteration 写回 step_index,
                        # 前端消费 DONE 事件时也能拿到该步序号(便于流式气泡定位)。
                        evt.step_index = evt.iteration
                        done_event = evt
                        run_outcome = "completed"
                    elif evt.state.value == "reasoning_delta" and evt.reasoning:
                        # 2026-11-02: 适配器已按增量下发思考内容，这里只累积
                        # 供落库，并原样直通事件（不再二次切块 / sleep）。
                        if done_reasoning is None:
                            done_reasoning = evt.reasoning
                        else:
                            done_reasoning += evt.reasoning
                        await entry.queue.put(evt.to_dict())
                    elif evt.state.value == "reasoning" and evt.reasoning:
                        # PR-7b: 累积 reasoning 事件,持久化时一起写入 DB
                        if done_reasoning is None:
                            done_reasoning = evt.reasoning
                        else:
                            done_reasoning += evt.reasoning
                        # 流式输出 reasoning: 拆成小块逐个入队,模拟逐字显示效果
                        reasoning = evt.reasoning
                        for i in range(0, len(reasoning), _STREAMING_CHUNK_SIZE):
                            delta = reasoning[i : i + _STREAMING_CHUNK_SIZE]
                            await entry.queue.put(
                                {
                                    "state": "reasoning_delta",
                                    "iteration": evt.iteration,
                                    "reasoning": delta,
                                    "agent_id": evt.agent_id,
                                }
                            )
                            # 2026-12-18：分块回放本身是进度活动，刷新停滞时钟。
                            if _fg_watch is not None:
                                _fg_watch.tracker.touch()
                            await asyncio.sleep(_STREAMING_CHUNK_DELAY_S)
                        # 2026-09-02 bug fix: 之前用 evt.to_dict() 复制出来的 final 事件
                        # state 字段是 "reasoning",前端 appendReasoning 又把它当作增量追加,
                        # 导致 reasoning_delta + reasoning 双重累积 (用户视觉上"重复两遍")。
                        # 改成显式 state="reasoning_final" 区分:
                        #   - reasoning_delta: 增量,前端 append
                        #   - reasoning_final: 全量(对齐持久化字段),前端 replace 兜底
                        # 不再依赖 evt.to_dict() 的隐式 state,避免类似 future 漂移。
                        await entry.queue.put(
                            {
                                "state": "reasoning_final",
                                "iteration": evt.iteration,
                                "agent_id": evt.agent_id,
                                "reasoning": done_reasoning,
                            }
                        )
                    # alpha.36 (Bug #4): 累积工具调用请求(ACTING)和结果(OBSERVING),
                    # 持久化时写入 assistant 消息的 tool_calls 字段。
                    elif evt.state.value == "acting" and evt.tool_call:
                        tc = evt.tool_call
                        accumulated_tool_calls.append(
                            {
                                "id": tc.id,
                                "name": tc.name,
                                "args": dict(tc.arguments) if isinstance(tc.arguments, dict) else {},
                            }
                        )
                        await entry.queue.put(evt.to_dict())
                    elif evt.state.value == "observing" and evt.tool_result:
                        # 把结果回填到最后一条匹配的 tool_call(按 id)
                        tr = evt.tool_result
                        for tc in reversed(accumulated_tool_calls):
                            if tc.get("id") == tr.tool_call_id:
                                tc["result"] = tr.content
                                break
                        # R81: 检索类工具命中 → 解析成参考来源条目（fail-safe）
                        r81_tool_name = getattr(evt.tool_call, "name", "") or ""
                        if r81_tool_name:
                            r81_turn_sources[:] = merge_sources(
                                r81_turn_sources,
                                extract_sources_from_tool(r81_tool_name, tr.content),
                            )
                        await entry.queue.put(evt.to_dict())
                    # 2026-10-20: 处理 agent 循环的 FAILED 事件（如 max_iterations_exceeded）
                    # 将错误信息传递给 _producer_error，避免默认的"运行失败"
                    elif evt.state.value == "failed":
                        _raw_error = getattr(evt, "error", None)
                        _failed_error = _raw_error or "Agent 运行失败"
                        _failed_payload: Optional[Dict[str, Any]] = None
                        _stall_error = stall_abort_error_if_applicable(
                            _raw_error, _stall_abort_verdict
                        )
                        if _stall_error is not None:
                            # 前台停滞 abort：把 "interrupted by user"/空错误
                            # 改写为明确的 stall_timeout 文案。
                            _failed_error = _stall_error
                            _failed_payload = evt.to_dict()
                            _failed_payload["error"] = _failed_error
                        _producer_error = _failed_error
                        logger.warning(
                            "[REQ %s] agent run_loop failed: %s",
                            request_id,
                            _producer_error,
                        )
                        await entry.queue.put(
                            _failed_payload
                            if _failed_payload is not None
                            else evt.to_dict()
                        )
                    # 2026-09 step-by-step: 每完成一次 ReAct 迭代(OBSERVING 之后),
                    # agent.py 在该迭代边界 yield STEP_DONE。这里把"当前 step 的累加器"
                    # 快照成一行 assistant 消息,重置累加器准备下一步。最终步骤由 done
                    # 分支单独处理(无 tool_calls,只含 LLM 终稿 content)。
                    elif evt.state.value == "step_done":
                        try:
                            step_now = int(time.time() * 1000)
                            step_content = "".join(streamed_partial_parts)
                            step_tool_calls_json = (
                                json.dumps(accumulated_tool_calls, ensure_ascii=False)
                                if accumulated_tool_calls
                                else None
                            )
                            message_repo.save(
                                DbMessage(
                                    id=str(uuid.uuid4()),
                                    session_id=data.session_id,
                                    role="assistant",
                                    content=step_content,
                                    reasoning_content=done_reasoning,
                                    tool_calls=step_tool_calls_json,
                                    # step_index=evt.step_index (== evt.iteration,
                                    # agent.py 在并行/串行路径都同步设置)
                                    step_index=evt.step_index,
                                    # R38: 记忆召回挂本轮首条 assistant 行
                                    memory_refs=(
                                        r38_memory_refs_json
                                        if not r38_memory_refs_written
                                        else None
                                    ),
                                    # R81: 附件检索 citations 同挂首条 assistant 行
                                    rag_citations=(
                                        r81_rag_citations_json
                                        if not r81_rag_citations_written
                                        else None
                                    ),
                                    # 2026-11-27: 事实侦察清单同挂首条 assistant 行
                                    client_meta=(
                                        scout_facts_client_meta_json
                                        if not scout_facts_client_meta_written
                                        else None
                                    ),
                                    created_at=step_now,
                                    model=(llm_config.get("model") if llm_config else "local"),
                                ),
                            )
                            if r38_memory_refs_json and not r38_memory_refs_written:
                                r38_memory_refs_written = True
                            if r81_rag_citations_json and not r81_rag_citations_written:
                                r81_rag_citations_written = True
                            if (
                                scout_facts_client_meta_json
                                and not scout_facts_client_meta_written
                            ):
                                scout_facts_client_meta_written = True
                            steps_completed += 1
                        except Exception as step_db_err:
                            logger.warning(
                                f"[REQ {request_id}] step {evt.step_index} 持久化失败: {step_db_err}"
                            )
                        # 重置 per-step 累加器,让下一步的 delta/reasoning/tool_call
                        # 累积到空 buffer(后续 STEP_DONE 看到的是干净的当前 step)。
                        accumulated_tool_calls = []
                        done_reasoning = None
                        streamed_partial_parts = []
                        # R83 增量推送: 有新增来源时在 step 边界推送累积快照 ——
                        # 前端 updateMessage 对 sources 是整体替换语义,快照幂等。
                        if len(r81_turn_sources) > r81_pushed_sources_len:
                            r81_pushed_sources_len = len(r81_turn_sources)
                            try:
                                await entry.queue.put(
                                    {
                                        "state": "sources_used",
                                        "session_id": data.session_id,
                                        "sources": list(r81_turn_sources),
                                    }
                                )
                            except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                                logger.debug(
                                    f"[REQ {request_id}] incremental sources_used push failed, ignored"
                                )
                        # STEP_DONE 转发到前端,前端据此把当前 streaming 气泡快照成
                        # completed step + 重置 streaming 准备下一步。
                        await entry.queue.put(evt.to_dict())
                    else:
                        await entry.queue.put(evt.to_dict())

            # 整轮任务 wall-clock 上限（函数式读取：app_settings > env > 默认 1800s；
            # UI 改后立即生效，无须重启后端）。0 → None = 不限。
            _timeout_s = llm_total_timeout_or_none()

            async def _foreground_stall_watchdog() -> None:
                """停滞分级看门狗：超阈即记录 verdict 并中断主 run（abort）。"""
                nonlocal _stall_abort_verdict
                if _fg_watch is None:
                    return

                def _on_stall_verdict(verdict: Any) -> None:
                    nonlocal _stall_abort_verdict
                    _stall_abort_verdict = verdict
                    logger.warning(
                        "[REQ %s] 前台停滞 abort：%s",
                        request_id,
                        stall_abort_error_message(verdict),
                    )
                    agent.interrupt()

                await _watch_stall(
                    _fg_watch.tracker,
                    _on_stall_verdict,
                    poll_interval_s=_fg_watch.config.poll_interval_s,
                    stop_after_first=True,
                    pre_poll=lambda: bool(
                        getattr(getattr(agent, "_pause_state", None), "paused", False)
                    ),
                )

            _stall_watch_task: Optional[asyncio.Task] = None
            if _fg_watch is not None:
                _stall_watch_task = asyncio.create_task(_foreground_stall_watchdog())
            try:
                await asyncio.wait_for(
                    _consume_run_loop(),
                    timeout=_timeout_s,
                )
            except asyncio.TimeoutError:  # noqa: UP041 — py3.8 兼容显式标注
                # _timeout_s 为 None 时 wait_for 永不抛 TimeoutError；此处必为正值
                _wall = time.monotonic() - _producer_started_at
                _limit_s = _timeout_s if _timeout_s is not None else 0.0
                # wire 形式进 sessions.last_error（侧栏 tooltip），
                # 与 feat/agent-limit-error-details 的 "<code> (limit=<N>)" 格式一致，
                # 复用前端现成的 parseAgentErrorLimit + mapAgentErrorToText 链路。
                _producer_error = f"llm_total_timeout (limit={_limit_s:.0f})"
                logger.error(
                    f"[REQ {request_id}] 整轮任务总耗时 {_wall:.1f}s "
                    f"超出上限 {_limit_s:.0f}s，已强制终止。"
                    f" session_id={data.session_id}, stream_id={stream_id}"
                )
                await entry.queue.put(
                    {
                        "state": "failed",
                        "error": {
                            "type": "llm_total_timeout",
                            # 展示文案进流式 error envelope（聊天横幅）。
                            # 明确"整轮任务总耗时上限"、排除网络语义、指路设置入口，
                            # 与"请求超时"/"模型端点响应超时"彻底区分。
                            "message": (
                                f"整轮任务总耗时超出上限（{_wall:.0f}s，"
                                f"上限 {_limit_s:.0f}s）。"
                                f"这是 LLM 调用 + 工具执行 + 子代理的累计耗时，"
                                f"与网络或端点连通性无关。"
                                f"可在「设置 → 基础 → LLM 任务上限」调高后重试。"
                            ),
                        },
                    }
                )
            finally:
                if _stall_watch_task is not None:
                    _stall_watch_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await _stall_watch_task

            # run_loop 正常结束 (DONE) → 持久化 assistant + 更新 session。
            # LLMError 走 except 分支,此块不执行 (无 assistant 可保存)。
            if done_content:
                assistant_now = int(time.time() * 1000)
                assistant_persisted = False
                assistant_db_id = str(uuid.uuid4())
                # R81: 本轮工具来源此时已收集完毕,序列化一次供终稿行落库。
                if r81_turn_sources:
                    r81_sources_json = json.dumps(
                        r81_turn_sources, ensure_ascii=False
                    )
                # P2-4（2026-12-12）：答案级引用接地 —— 计算报告并合并
                # scout_facts client_meta（fail-open：异常/无来源 → 不生成）。
                citation_client_meta_json: Optional[str] = None
                try:
                    from backend.chat.grounded_citations import (
                        build_citation_client_meta,
                    )

                    citation_report, citation_client_meta_json = (
                        build_citation_client_meta(
                            done_content,
                            r81_turn_sources,
                            (
                                scout_facts_client_meta_json
                                if not scout_facts_client_meta_written
                                else None
                            ),
                        )
                    )
                    if citation_client_meta_json != scout_facts_client_meta_json:
                        # 报告已并入 —— 终稿行只写合并载荷，scout 不再单独挂。
                        scout_facts_client_meta_written = True
                except Exception as citation_err:  # noqa: BLE001 — fail-open
                    citation_report = None
                    logger.debug(
                        f"[REQ {request_id}] citation grounding skipped: {citation_err}"
                    )
                try:
                    message_repo.save(
                        DbMessage(
                            id=assistant_db_id,
                            session_id=data.session_id,
                            role="assistant",
                            content=done_content,
                            reasoning_content=done_reasoning,
                            # alpha.36 (Bug #4): 持久化工具调用中间信息,
                            # 切会话再切回时前端 loadMessages 能恢复。
                            # 2026-09 step-by-step: 最终步骤 LLM 通常不再发工具调用,
                            # accumulated_tool_calls 已被前序 STEP_DONE 重置,这里
                            # 落盘通常为 None。仅在 LLM 在终稿同时含 tool_call 的
                            # 边界 case 下才会有值,语义上仍正确(那就是该步的 tool calls)。
                            tool_calls=(
                                json.dumps(accumulated_tool_calls, ensure_ascii=False)
                                if accumulated_tool_calls
                                else None
                            ),
                            # 2026-09 step-by-step: 最终步骤的 step_index 即
                            # done_event.iteration (与 evt.iteration 同步)。
                            step_index=(
                                done_event.iteration if done_event is not None else 0
                            ),
                            # R38: 单步 run 无 STEP_DONE，记忆召回挂这条终稿行
                            memory_refs=(
                                r38_memory_refs_json
                                if not r38_memory_refs_written
                                else None
                            ),
                            # R81: 引用落库 —— 附件 citations 同款首写 flag；
                            # 工具来源挂终稿行（前端来源区块所在的气泡）。
                            rag_citations=(
                                r81_rag_citations_json
                                if not r81_rag_citations_written
                                else None
                            ),
                            # 2026-11-27: 事实侦察清单 —— 单步 run 无 STEP_DONE，
                            # 清单挂这条终稿行。
                            # P2-4（2026-12-12）：引用接地报告并入同一条
                            # client_meta（已合并的载荷优先）。
                            client_meta=(
                                citation_client_meta_json
                                if citation_client_meta_json is not None
                                else (
                                    scout_facts_client_meta_json
                                    if not scout_facts_client_meta_written
                                    else None
                                )
                            ),
                            sources=r81_sources_json,
                            finish_reason=getattr(done_event, "finish_reason", None),  # B2 截断标记
                            generation_stats=getattr(done_event, "generation_stats_json", None),
                            created_at=assistant_now,
                            model=(llm_config.get("model") if llm_config else "local"),
                        )
                    )
                    assistant_persisted = True
                    # M2 群聊：标注实际发言专家（best-effort，失败不影响流）
                    if _effective_agent_id and _effective_agent_id != "primary":
                        try:
                            _sender_conn = get_database().get_connection()
                            _sender_conn.execute(
                                "UPDATE messages SET sender_agent_id = ? WHERE id = ?",
                                (_effective_agent_id, assistant_db_id),
                            )
                            _sender_conn.commit()
                        except Exception as sender_err:  # noqa: BLE001
                            logger.debug(
                                f"[REQ {request_id}] sender_agent_id 写入失败: {sender_err}"
                            )
                    if r38_memory_refs_json and not r38_memory_refs_written:
                        r38_memory_refs_written = True
                    if r81_rag_citations_json and not r81_rag_citations_written:
                        r81_rag_citations_written = True
                    if (
                        scout_facts_client_meta_json
                        and not scout_facts_client_meta_written
                    ):
                        scout_facts_client_meta_written = True
                except Exception as db_err:
                    logger.warning(f"[REQ {request_id}] 助手消息持久化失败: {db_err}")
                # WS-C P0-2: 统一记忆写入路径 — assistant 落盘**成功后**才触发
                # 提取（落盘失败则跳过, 避免产生无对应消息的脏记忆）。
                # best-effort + autoMemory 开关, 失败只 warning, 不影响流。
                if assistant_persisted:

                    async def _run_post_turn_side_effects() -> None:
                        # ===== L11 stop 钩子 (批次 C-2, observe-only) =====
                        # run 正常结束通知; deny/modify 无语义, 一律忽略。
                        try:
                            import backend.data.settings_repo as _settings_repo_mod
                            from backend.hooks.config import load_hooks as _load_hooks_fn
                            from backend.hooks.runner import run_event_hooks as _run_hooks_fn

                            _stop_hooks = _load_hooks_fn(
                                _settings_repo_mod.SettingsRepository()
                            )
                            if _stop_hooks:
                                _capped = done_content[:4096]
                                await _run_hooks_fn(
                                    _stop_hooks,
                                    "stop",
                                    "",
                                    {
                                        "hook_event_name": "stop",
                                        "session_id": data.session_id,
                                        "final_content": _capped,
                                    },
                                )
                        except Exception as l11_stop_err:
                            logger.debug(
                                f"[REQ {request_id}] stop hooks skipped: {l11_stop_err}"
                            )
                        # Important-1 (win7 Task 6): when lifespan has installed a
                        # lifecycle manager, use it so memory_written hooks and
                        # traceability are emitted. Otherwise fall back to the
                        # async extraction queue.
                        lifecycle = getattr(request.app.state, "lifecycle", None)
                        if lifecycle is not None and not memory_off:
                            try:
                                await lifecycle.on_turn_complete(
                                    data.session_id,
                                    [
                                        {"role": "user", "content": data.message},
                                        {"role": "assistant", "content": done_content},
                                    ],
                                    source_message_id=assistant_db_id,
                                    # M3-Task 4: 记忆写入归会话专家的私有层
                                    agent_id=resolve_bound_specialist(data.session_id),
                                )
                            except Exception as exc:
                                logger.warning(
                                    f"[REQ {request_id}] lifecycle on_turn_complete failed: {exc}"
                                )
                        elif not memory_off:
                            # 对标 S2: 临时聊天（memory_mode='off'）不提取记忆
                            try:
                                await _extract_legacy_chat_memory(
                                    request_id,
                                    data.session_id,
                                    data.message,
                                    done_content,
                                    agent_id=_effective_agent_id,
                                )
                            except Exception as exc:
                                logger.warning(
                                    f"[REQ {request_id}] legacy memory extraction failed: {exc}"
                                )

                    # P2-b: 记录专家最近使用时间（用实际发言者，群聊 @ 场景更准确）
                    touch_specialist_usage(_effective_agent_id)

                    # 收尾工作移出 DONE 关键路径：钩子/记忆抽取是 best-effort，
                    # 让 done 立即入队，避免前端光标长时间不结束。
                    _spawn_post_turn_task(_run_post_turn_side_effects())
                # win7 分支同款防御 (回流): sess 先初始化为 None。否则
                # session_repo.get 抛错时 except 吞掉后, 下方标题生成判断行
                # `if done_event and sess` 触发 UnboundLocalError, 一路冒穿
                # producer —— 用户在内容已全部生成后收到 state=failed,
                # DONE 事件/标题/session_updated 全部丢失。
                sess = None
                try:
                    sess = session_repo.get(data.session_id)
                    if sess is not None:
                        session_repo.update(
                            data.session_id,
                            last_message_at=assistant_now,
                            # 2026-09 step-by-step: 多步 run 产生 (steps_completed+1)
                            # 条 assistant 行 (中间 step + 最终 done) 加 1 条 user 行,
                            # 共 steps_completed+2 条新增消息 (C2 重新生成不落 user 行: +1)。
                            message_count=sess.message_count
                            + steps_completed
                            + (1 if data.regenerate_of else 2),
                        )
                except Exception as db_err:
                    logger.warning(f"[REQ {request_id}] 会话更新失败: {db_err}")

                # 推送暂存的 DONE 事件先行 —— 2026-09 修复: 标题生成内部
                # 自带 3 次退避重试, 最长可拖 15s+, 此前阻塞在 DONE 之前,
                # 用户盯着已生成完的内容转圈。现 DONE 立即推送, 标题转后台
                # 任务生成; 完成后落库 (侧栏在下次自然刷新时呈现)。
                # R81: DONE 之前推送 sources_used —— 前端在收到 DONE 收尾前
                # 就能把参考来源挂到 assistant 气泡上（与 memory_used 同为
                # 增强信息, 非空才推）。R83: 这里是全量兜底推送 —— 覆盖无
                # STEP_DONE 的单步 run（增量推送只在 step 边界触发）;对多步
                # run 与前端整体替换语义幂等,重复无害。
                if r81_turn_sources:
                    try:
                        await entry.queue.put(
                            {
                                "state": "sources_used",
                                "session_id": data.session_id,
                                "sources": r81_turn_sources,
                            }
                        )
                    except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                        logger.debug(
                            f"[REQ {request_id}] sources_used event push failed, ignored"
                        )
                # P2-4：引用接地报告在 DONE 前推送 —— 前端把「引用接地 N%」
                # 徽章挂到 assistant 气泡（与 sources_used 同通道，fail-open）。
                if citation_report is not None:
                    try:
                        await entry.queue.put(
                            {
                                "state": "citation_report",
                                "session_id": data.session_id,
                                "citation_report": citation_report,
                            }
                        )
                    except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                        logger.debug(
                            f"[REQ {request_id}] citation_report event push failed, ignored"
                        )
                # 2026-10-28 (Plan Mode 增强): 计划模式执行模式推荐 ——
                # 分类器读计划原文判定 single/multi/ask_user，随 DONE 之前推给
                # 前端 PlanApprovalBar 做"推荐 + 可覆盖"。必须在 DONE 之前推：
                # DONE 之后前端流即收尾，事件会丢。
                # 降级铁律: 分类是增强不是门槛 —— 无 LLM 配置/超时/异常一律降级
                # ask_user(让用户自己选)，绝不阻塞计划收尾。
                if data.plan_mode and done_content:
                    # 2026-10-28 修复 #11 → #17 (code review): fire-and-forget
                    # 会让 LLM 分类（最长 20s）与 DONE 推送竞争 —— 分类还没完成
                    # 时 DONE 已经入队,SENTINEL 关闭流后前端已退订,事件丢失。
                    # 改为 await 内联,函数自带 try/except+timeout 不抛错不阻塞。
                    await _emit_execution_mode_recommendation(
                        entry, data.session_id, done_content
                    )
                if done_event:
                    done_payload = done_event.to_dict()
                    # client_message_id (2026-09): DONE 附带 assistant 消息的
                    # 服务端 id, 前端据此把乐观占位 id 替换为真实 id —— 对账
                    # 按 id 精确命中, 根治重复显示。
                    if assistant_persisted:
                        done_payload["message_id"] = assistant_db_id
                    # 标题尚未就绪（占位值且未达重试上限）时提示前端补刷侧栏。
                    if sess is not None and needs_title(sess):
                        done_payload["title_pending"] = True
                    await entry.queue.put(done_payload)

                # 标题自动生成：只要标题仍是占位值且未达重试上限，每轮都可
                # 尝试（旧逻辑仅 message_count<=2 的两轮触发，一旦失败永不
                # 重试 —— 长对话长期停在「新对话」）。DONE 已先行推送，此处
                # 最多等 _TITLE_WAIT_S 让 title_updated 在 SENTINEL 关闭流前
                # 送达；超时则任务转入后台继续，落库后由前端轮询兜底。
                if done_event and sess is not None and needs_title(sess):

                    async def _generate_title() -> None:
                        attempts = (sess.title_attempts or 0) + 1
                        try:
                            title_client = TitleModelFactory.build()
                            title = await TitleGenerator(title_client).generate(
                                data.message, done_content
                            )
                        except Exception as e:  # noqa: BLE001 — 任何故障都不影响流收尾
                            logger.warning(
                                f"[REQ {request_id}] 标题生成失败: {e}"
                            )
                            title = DEFAULT_TITLE
                        try:
                            # 无论成功与否都计一次尝试，避免失败会话每轮重试。
                            session_repo.update(
                                data.session_id,
                                title=title,
                                title_attempts=attempts,
                            )
                        except Exception as db_err:
                            logger.warning(
                                f"[REQ {request_id}] 标题落库失败: {db_err}"
                            )
                            return
                        # 占位标题不推事件（UI 无变化）；流已关闭则无人消费。
                        if title != DEFAULT_TITLE and entry.status in (
                            "pending",
                            "running",
                        ):
                            await entry.queue.put(
                                {
                                    "type": "session_updated",
                                    "subtype": "title_updated",
                                    "session_id": data.session_id,
                                    "title": title,
                                }
                            )

                    title_task = asyncio.create_task(_generate_title())
                    await asyncio.wait({title_task}, timeout=_TITLE_WAIT_S)
        except LLMError as e:
            logger.warning(
                f"[REQ {request_id}] /chat/stream LLM error: "
                f"type={e.type.value}, message={e.message}"
            )
            # S1: finally 落库 failed + 原因
            _producer_error = e.message
            # R120: 失败路径同样推送已收集的参考来源 —— 失败场景恰恰是
            # 用户最需要核对"搜索到了什么"的时机（落库侧 partial 行已带
            # sources，此处补齐前端实时可见性）。
            if r81_turn_sources:
                try:
                    await entry.queue.put(
                        {
                            "state": "sources_used",
                            "session_id": data.session_id,
                            "sources": r81_turn_sources,
                        }
                    )
                except Exception:  # noqa: BLE001 — 队列满/关闭不阻塞主流程
                    logger.debug(
                        f"[REQ {request_id}] sources_used push on failed, ignored"
                    )
            await entry.queue.put({"error": e.to_dict(), "state": "failed"})
        finally:
            # S1 (2026-09-06): 会话运行态终态落库。优先级：
            #   suspended > 用户中断(idle) > completed > failed。
            # cancelled 标志必须在 _ACTIVE_STREAMS 注销前读取；未捕获异常时
            # sys.exc_info() 仍在传播中，可取到错误摘要。/btw 伪会话零命中静默。
            _cancelled_by_user = bool(_ACTIVE_STREAMS.get(stream_id, {}).get("cancelled"))
            # RT7 (round7): 用户中断且 DONE 未产出时，把已流出的 partial
            # 内容落盘为 assistant 消息（带 [已中断] 标记）——对齐 Claude
            # Code 的 partial 保留语义：重载后 UI 与 DB 一致，续聊上下文
            # 完整。
            # 2026-12-24: 首字后失败（LLM 连接中断/超时等非用户取消的 failed）
            # 同口径落盘当前未完成 step 的 partial，finish_reason="interrupted"，
            # 前端据此展示「生成中断」提示 +「继续生成」。失败路径正文不 strip、
            # 不加尾标（与前端 live 内容逐字节一致，便于 (role, content) 对账；
            # 中断语义交给 finish_reason）。自然完成由 done_content 落库、
            # suspended 挂起等待批准 —— 两者都不落 partial。
            _partial_from_failure = (
                not _cancelled_by_user
                and getattr(entry, "status", None) != "suspended"
                and run_outcome != "completed"
                and _producer_error is not None
            )
            if (
                (_cancelled_by_user or _partial_from_failure)
                and not done_content
                and streamed_partial_parts
            ):
                raw_partial_text = "".join(streamed_partial_parts)
                partial_text = (
                    raw_partial_text.strip() if _cancelled_by_user else raw_partial_text
                )
                if partial_text.strip():
                    try:
                        message_repo.save(
                            DbMessage(
                                id=str(uuid.uuid4()),
                                session_id=data.session_id,
                                role="assistant",
                                content=(
                                    partial_text + "\n\n[已中断]"
                                    if _cancelled_by_user
                                    else partial_text
                                ),
                                reasoning_content=(
                                    None if _cancelled_by_user else done_reasoning
                                ),
                                # alpha.36 (Bug #4): 中断时也持久化已累积的工具调用,
                                # 切会话再切回能看到中断前已发生的工具步骤。
                                # 2026-09 step-by-step: 累加器已在 STEP_DONE 时重置,
                                # 这里只含"当前未完成 step"的 tool calls(等价于
                                # 旧行为的"最后一次 STEP_DONE 后的剩余部分")。
                                tool_calls=(
                                    json.dumps(accumulated_tool_calls, ensure_ascii=False)
                                    if accumulated_tool_calls
                                    else None
                                ),
                                # 2026-09 step-by-step: partial 行归属到当前
                                # 中断时正在执行的 iteration(== last_evt.iteration)。
                                step_index=(
                                    last_evt.iteration if last_evt is not None else 0
                                ),
                                # R81: 中断行也带上已捕获的引用信息（首写 flag
                                # 置位防与已落库的 step 行重复）。
                                rag_citations=(
                                    r81_rag_citations_json
                                    if not r81_rag_citations_written
                                    else None
                                ),
                                sources=(
                                    json.dumps(r81_turn_sources, ensure_ascii=False)
                                    if r81_turn_sources
                                    else None
                                ),
                                # 2026-11-27: 用户中断且首个 STEP_DONE 尚未发生时,
                                # 事实侦察清单挂这条 partial 行 —— 否则刷新后该轮
                                # 没有任何气泡能渲染「事实侦察」区块。
                                client_meta=(
                                    scout_facts_client_meta_json
                                    if not scout_facts_client_meta_written
                                    else None
                                ),
                                created_at=int(time.time() * 1000),
                                model=(llm_config.get("model") if llm_config else "local"),
                                # 2026-12-24: 失败中断标记（前端渲染「生成中断」+「继续生成」）
                                finish_reason=(
                                    None if _cancelled_by_user else "interrupted"
                                ),
                            )
                        )
                        if (
                            scout_facts_client_meta_json
                            and not scout_facts_client_meta_written
                        ):
                            scout_facts_client_meta_written = True
                        await entry.queue.put(
                            {"state": "partial_persisted", "content": partial_text}
                        )
                        logger.info(
                            "[REQ %s] %s partial 已落盘 (%d 字符)",
                            request_id,
                            "中断" if _cancelled_by_user else "失败",
                            len(partial_text),
                        )
                    except Exception as partial_err:  # noqa: BLE001 — 收尾尽力而为
                        logger.warning(
                            "[REQ %s] partial 落盘失败: %s", request_id, partial_err
                        )
            if getattr(entry, "status", None) == "suspended":
                _terminal_status = "suspended"
                _terminal_error = None
            elif _cancelled_by_user:
                _terminal_status = "idle"
                _terminal_error = None
            elif run_outcome == "completed":
                _terminal_status = "completed"
                _terminal_error = None
            else:
                _terminal_status = "failed"
                if _producer_error:
                    _terminal_error = _producer_error
                else:
                    _exc_info = sys.exc_info()
                    _terminal_error = (
                        str(_exc_info[1]) if _exc_info and _exc_info[0] else "运行失败"
                    )
            # TEC M5: 本轮失败 → 把已取出但未送达的唤醒通知放回暂存区，
            # 等下一轮交互或下一条 wake 再送（不丢通知）。
            if _terminal_status == "failed" and wake_notes_taken:
                try:
                    _wake_scheduler = getattr(request.app.state, "wake_scheduler", None)
                    if _wake_scheduler is not None:
                        _wake_scheduler.restore_deferred_notes(
                            data.session_id, wake_notes_taken
                        )
                except Exception as wake_err:  # noqa: BLE001 — fail-open
                    logger.debug("唤醒通知放回暂存区失败: %s", wake_err)
            try:
                await to_thread(
                    SessionRepository().update_run_status,
                    data.session_id,
                    _terminal_status,
                    _terminal_error,
                )
                # TEC M1.2: 回合正常落定（完成/被取消回 idle）→ 若该会话挂着
                # active 续跑目标，唤醒驱动安排下一轮。suspended/failed 不续跑。
                if _terminal_status in ("completed", "idle"):
                    try:
                        from backend.services.goal_continuation_driver import (
                            get_continuation_driver,
                        )

                        get_continuation_driver().notify_session_settled(
                            data.session_id
                        )
                    except Exception as cont_err:  # noqa: BLE001 — fail-open
                        logger.debug("续跑调度触发失败: %s", cont_err)
            except Exception as status_err:  # noqa: BLE001 — fail-open
                logger.debug("会话运行态(%s)写入失败: %s", _terminal_status, status_err)
            # C2a: 注销四路事件监听（sink 持有 entry/queue 引用，不注销
            # 会向已关闭的流推送 / 随全局 listener 表泄漏）。
            sink.unregister()
            # P2-9 (2026-08-14): 长连接结束注销注册表条目（run 级 cancel 不再命中）。
            # run_id 为 None（single 路径）时跳过 —— 从未注册过。
            if run_id:
                _ACTIVE_DISPATCHERS.pop(run_id, None)
            # 2026-11-07: 关闭插话接收窗口 —— run_loop 未启动即失败的路径
            # 不会走到自身的 finally，必须在此兜底清空未消费插话。
            agent.end_accept_steer()
            # P0-2 (2026-08-20): 注销流注册表 —— stream 结束 / interrupt 不再命中陈旧实例。
            _ACTIVE_STREAMS.pop(stream_id, None)
            # P0-4 (2026-08-20): orch run 终态闭环 —— 让 run 离开 "running"。
            _finalize_orch_run(run_id, run_outcome, done_content)
            # Task 9 (M1-M2): always reset the tool context so the
            # ContextVar never leaks into the next producer invocation.
            if _tool_ctx_token is not None:
                reset_tool_context(_tool_ctx_token)

    # RT6 (round7): 同会话已有活跃流时服务端仲裁 409（此前纯靠前端守卫）。
    try:
        await registry.create(stream_id, queue_maxsize=1000, producer=producer)
    except SessionBusyError as busy_err:
        logger.warning(
            "[REQ %s] /chat/stream create 409 session_busy: active=%s",
            request_id,
            busy_err.active_stream_id,
        )
        raise HTTPException(
            status_code=409,
            detail={"code": "session_busy", "active_stream_id": busy_err.active_stream_id},
        )
    return {"streamId": stream_id}




# ==================== 消息 API ====================




# C1 第三刀 (DSH 对标 R16): Skill Draft/Audit/Rollback/Consolidation 迁出至
# legacy_skill_draft_routes.py（纯物理拆分，路径/行为零变更；与 orch_routes
# 同款 include 模式）。
from backend.api.legacy_skill_draft_routes import router as legacy_skill_draft_routes_router

router.include_router(legacy_skill_draft_routes_router)
# C1 第一刀 (DSH 对标 R14): 记忆 API 迁出至 legacy_memory_routes.py
# （纯物理拆分，路径/行为零变更；与 orch_routes 同款 include 模式）。
# 2026-12-12 P2: 归档（软失效）记忆只读视图。
from backend.api.legacy_memory_archive_routes import (
    router as legacy_memory_archive_routes_router,
)
from backend.api.legacy_memory_feedback_routes import (
    router as legacy_memory_feedback_routes_router,
)

# 2026-12-10 P0: 记忆治理统计（计数 + 最近运行 + 策略值）。
from backend.api.legacy_memory_governance_routes import (
    router as legacy_memory_governance_routes_router,
<<<<<<< HEAD
=======
)
from backend.api.legacy_memory_list_routes import router as legacy_memory_list_routes_router
from backend.api.legacy_memory_observation_routes import (
    router as legacy_memory_observation_routes_router,
)
from backend.api.legacy_memory_quality_routes import (
    router as legacy_memory_quality_routes_router,
>>>>>>> origin/main
)
from backend.api.legacy_memory_list_routes import router as legacy_memory_list_routes_router
from backend.api.legacy_memory_observation_routes import (
    router as legacy_memory_observation_routes_router,
)
from backend.api.legacy_memory_quality_routes import router as legacy_memory_quality_routes_router
from backend.api.legacy_memory_routes import router as legacy_memory_routes_router

# 2026-11-17 记忆详情化: PUT /memory/{id} 编辑端点独立成模块（保持
# legacy_memory_routes.py 在 800 行架构红线内）。
from backend.api.legacy_memory_update_routes import router as legacy_memory_update_routes_router

router.include_router(legacy_memory_routes_router)
router.include_router(legacy_memory_list_routes_router)
router.include_router(legacy_memory_quality_routes_router)
router.include_router(legacy_memory_feedback_routes_router)
router.include_router(legacy_memory_governance_routes_router)
router.include_router(legacy_memory_archive_routes_router)
router.include_router(legacy_memory_observation_routes_router)
router.include_router(legacy_memory_update_routes_router)
router.include_router(orch_routes_router)
