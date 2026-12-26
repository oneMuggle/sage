"""
Sage - 记忆型 AI 桌面助手
FastAPI 后端入口
"""

import asyncio
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ── Startup diagnostic timer (module-level) ───────────────────────────────
# 2026-09-10 (slow-startup incident): record monotonic start BEFORE any
# heavy import so we can diagnose which phase is slow on machines where the
# backend hangs between "python -m backend.main" and "uvicorn.run()".
# Guarded by __name__ == "__main__" so pytest imports don't emit noise.
# Carried over from release/win7 PR #585; equally applicable to main.
_startup_t0: float = time.monotonic() if __name__ == "__main__" else 0.0


def _startup_mark(step: str) -> None:
    """R22-D7: 启动逐步耗时埋点 —— 此前只有 4 个时点，db init 与
    lifespan-complete 之间的 ~20 步串行初始化是耗时黑盒。"""
    logger.info("[sage-startup] t=%.1fs %s complete", time.monotonic() - _startup_t0, step)


if __name__ == "__main__":
    # 2026-09-23 Win7 exit-code-3 诊断：启用 faulthandler 以便在 C 扩展崩溃
    # （DLL 加载失败、segfault）时也能在 stderr 看到 traceback。
    import faulthandler

    faulthandler.enable()
    print(  # noqa: T201
        f"[sage-startup] t=0.0s module load begin (pid={os.getpid()})",
        file=sys.stderr,
        flush=True,
    )

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sage_core import Message, Role

from backend.config import backend_connect_host, backend_host, is_web_mode
from backend.services.startup_status import (
    STATE_DEGRADED,
    STATE_FAILED,
    STATE_READY,
    STATE_WARMING,
    declare_all_modules,
    get_startup_status,
    mark_module,
    reset_startup_status,
)


def configure_ssl_ca_bundle(where: Callable[[], str]) -> Optional[str]:
    """为 ``httpx`` / ``requests`` / ``curl`` 兜底注入 certifi 的 CA bundle。

    返回最终选中的 CA 路径；任何异常（certifi 缺失、文件不存在、文件为空）
    都吞掉并返回 ``None``，避免阻塞后端启动。只有当对应环境变量尚未
    设置时（``setdefault``），才写入路径——用户自定义值永远不被覆盖。
    """
    try:
        ca_path = where()
        ca_file = Path(ca_path)
        if not ca_file.is_file() or ca_file.stat().st_size <= 0:
            return None
        for variable in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            os.environ.setdefault(variable, ca_path)
    except Exception:  # noqa: BLE001 — bootstrap failure must not crash import
        return None
    return ca_path


try:
    import certifi
except ImportError:
    certifi = None  # type: ignore[assignment]

if certifi is not None:
    configure_ssl_ca_bundle(certifi.where)

# S7-3 (P7): 会话 CRUD 端点注册到 legacy_router 上, 必须在 include 前导入
import backend.api.legacy_session_routes  # noqa: F401,E402
from backend.adapters.out.event.file_adapter import FileEventAdapter
from backend.adapters.out.llm.httpx_adapter import HttpxLLMAdapter
from backend.adapters.out.memory.adapter import MemoryAdapter
from backend.adapters.out.metric.prometheus_adapter import PrometheusMetricAdapter
from backend.adapters.out.storage.sqlite_adapter import SqliteStorageAdapter
from backend.adapters.out.tool.inproc_adapter import InprocToolAdapter
from backend.api.artifact_routes import router as artifact_router
from backend.api.asr_router import build_router as build_asr_router
from backend.api.browser_account_routes import router as browser_account_router
from backend.api.browser_extension_routes import router as browser_extension_router
from backend.api.browser_use_routes import router as browser_use_router
from backend.api.chat_attachment_routes import router as chat_attachment_router
from backend.api.chat_stream_registry import StreamRegistry

# B1 (P11): 记忆嵌入器状态/切换 API
from backend.api.diagnostic_routes import router as diagnostic_router
from backend.api.embedder_routes import router as embedder_router
from backend.api.endpoint_health_routes import router as endpoint_health_router
from backend.api.export_routes import router as export_router
from backend.api.feedback_routes import router as feedback_router
from backend.api.git_status_routes import router as git_status_router
from backend.api.harness_routes import router as harness_router
from backend.api.hex_routes import get_chat_service, router as hex_router
from backend.api.hooks_routes import router as hooks_router
from backend.api.jobs_router import router as jobs_router
from backend.api.legacy_routes import router as legacy_router
from backend.api.llm_proxy_routes import router as llm_proxy_router
from backend.api.local_auth import (
    LocalAuthMiddleware,
    initialize_local_auth_token,
    is_ownership_health_valid,
    ownership_health_proof,
)
from backend.api.mcp_routes import router as mcp_router
from backend.api.media_routes import router as media_router
from backend.api.mineru_routes import router as mineru_router
from backend.api.model_catalog_routes import build_router as build_model_catalog_router
from backend.api.ocr_routes import router as ocr_router
from backend.api.office_generate_routes import router as office_generate_router
from backend.api.office_quarantine_routes import router as office_quarantine_router
from backend.api.office_routes import (
    register_office_exception_handlers,
    router as office_router,
)

# 2026-12-04 M11: 跨平台 SSE 进度推送 /api/v1/orchestration/runs/{run_id}/events
from backend.api.orchestration_events_router import router as orchestration_events_router
from backend.api.orchestration_facts_router import router as orchestration_facts_router
from backend.api.orchestration_router import build_router as build_orchestration_router
from backend.api.permission_routes import router as permission_router
from backend.api.playbook_routes import router as playbook_router
from backend.api.plugin_routes import router as plugin_router
from backend.api.presentation_routes import router as presentation_router
from backend.api.project_ai_routes import router as project_ai_router
from backend.api.project_reference_routes import router as project_reference_router
from backend.api.project_routes import router as project_router
from backend.api.project_rules_routes import router as project_rules_router
from backend.api.prompt_routes import router as prompt_router
from backend.api.question_routes import router as question_router
from backend.api.report_router import build_router as build_report_router
from backend.api.request_body_limit import MaxRequestBodyMiddleware
from backend.api.rules_import_routes import router as rules_import_router
from backend.api.rules_routes import router as rules_router
from backend.api.runtime_routes import router as runtime_router
from backend.api.scheduled_router import build_router as build_scheduled_router
from backend.api.shell_routes import router as shell_router
from backend.api.system_routes import router as system_router
from backend.api.tasks_health_router import router as tasks_health_router
from backend.api.theme_router import router as theme_router
from backend.api.todo_router import build_router as build_todo_router
from backend.api.usage_routes import router as usage_router
from backend.api.v1 import updates as updates_router_module
from backend.api.wake_router import build_router as build_wake_router
from backend.api.web_access_routes import router as web_access_router
from backend.api.web_compat_routes import router as web_compat_router
from backend.api.wiki_routes import router as wiki_router
from backend.api.worklog_router import build_router as build_worklog_router
from backend.api.workspace_default_routes import router as workspace_default_router
from backend.api.workspace_routes import router as workspace_router
from backend.api.worktree_routes import router as worktree_router
from backend.api.zotero_routes import router as zotero_router
from backend.api.zotero_sync_routes import router as zotero_sync_router
from backend.application.services.chat_service import ChatService
from backend.application.services.wake_store import get_wake_store
from backend.data.database import _SQLITE_LOCK, get_database
from backend.data.session_repo import MessageRepository, SessionRepository
from backend.domain.active_agent_registry import resolve_main_agent_for_session
from backend.domain.wake import Wake
from backend.memory import get_memory_manager
from backend.model_catalog.repository import CatalogRepository
from backend.orchestration.wake_scheduler import WakeScheduler, format_wake_note
from backend.scheduler.todo_reminder import (
    init_todo_reminder_scheduler,
)
from backend.services.endpoint_probe import start_endpoint_probe_task
from backend.services.report_service import (
    get_report_service,
    init_report_service,
)
from backend.services.scheduler import (
    get_scheduler_service,
    init_scheduler_service,
)
from backend.services.todo_service import (
    get_todo_service,
    init_todo_service,
)
from backend.services.worklog_service import (
    get_worklog_service,
    init_worklog_service,
)

logger = logging.getLogger(__name__)


# Browser clients only need the local Vite dev origin. Electron's packaged
# ``file://`` renderer does not send CORS preflight requests, and requests
# without an Origin header remain unaffected.
_ALLOWED_CORS_ORIGINS = (
    "http://localhost:1420",
    "http://127.0.0.1:1420",
)


def _build_health_metadata() -> dict:
    """Return only the non-sensitive fields needed by the supervisor."""
    return {
        "buildId": os.environ.get("SAGE_BUILD_ID", "dev-build"),
        "pid": os.getpid(),
        "generation": int(os.environ.get("SAGE_BACKEND_GENERATION", "0")),
    }


def _shutdown_bash_sessions() -> None:
    """在后端退出时尽力终止并清理后台 shell 会话。"""
    try:
        from backend.tools.bash_session import get_registry

        get_registry().clear()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("后台 shell shutdown failed（异常类型=%s）", type(exc).__name__)


def _shutdown_browser_sessions() -> None:
    """在后端退出时终止全部受控浏览器实例并清理临时目录（G7）。"""
    try:
        from backend.tools.browser_cdp import get_browser_manager

        closed = get_browser_manager().close_all()
        if closed:
            logger.info("已关闭 %d 个受控浏览器实例", closed)
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("浏览器 shutdown failed（异常类型=%s）", type(exc).__name__)


def _startup_browser_temp_sweep() -> None:
    """启动兜底清扫：回收此前进程被硬杀（未走 shutdown）遗留的浏览器临时目录。"""
    try:
        from backend.tools.browser_cdp import sweep_stale_browser_dirs

        sweep_stale_browser_dirs()
    except Exception as exc:  # noqa: BLE001 — 清扫失败不阻断启动
        logger.warning("浏览器临时目录启动清扫失败（非致命，异常类型=%s）", type(exc).__name__)


def _shutdown_repl_cleanups() -> None:
    """在后端退出时尽力清理 REPL 残留资源。"""
    try:
        from backend.tools.repl_tool import shutdown_pending_cleanups

        shutdown_pending_cleanups()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("REPL shutdown failed（异常类型=%s）", type(exc).__name__)


def _shutdown_plugin_hosts() -> None:
    """停止全局插件宿主持有的进程外 worker（R83）。"""
    try:
        from backend.plugins.host import shutdown_plugin_hosts

        shutdown_plugin_hosts()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("Plugin host shutdown failed（异常类型=%s）", type(exc).__name__)


def _build_compute_adapter():
    """按 ``backend/config/ghm.yaml`` 装配 ComputePort。

    返回 ``None`` 时表示:

    - yaml 文件不存在(向后兼容,旧部署无 ghm 集成)
    - ``ghm.enabled = false`` (显式关闭)

    yaml 加载/解析异常会被记录并降级为 ``None``,不阻塞主流程。
    """
    from pathlib import Path

    import yaml

    cfg_path = Path("backend/config/ghm.yaml")
    if not cfg_path.is_file():
        return None

    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        ghm_cfg = raw.get("ghm") or {}
    except (OSError, yaml.YAMLError) as exc:
        logger.warning("ghm.yaml 加载失败，跳过 ComputePort 装配: %s", exc)
        return None

    if not ghm_cfg.get("enabled", False):
        return None

    adapter_type = ghm_cfg.get("adapter", "subprocess")
    if adapter_type == "subprocess":
        from backend.adapters.out.compute.subprocess_adapter import (
            SubprocessComputeAdapter,
        )

        return SubprocessComputeAdapter(ghm_cfg)
    raise ValueError(f"未知的 ghm.adapter 类型: {adapter_type!r},有效值: 'subprocess'")


def _build_chat_service(lifecycle=None, memory_port=None) -> ChatService:
    """工厂：装配 7 个 ports（7 个生产 adapter）。

    - llm:     HttpxLLMAdapter（包装既有 LLMClient）
    - tools:   InprocToolAdapter（如启用 ghm，则用 ComputeToolAdapter 包装合并）
    - skills:  InprocSkillAdapter（M2 part B 接线；包装既有 SkillRegistry，
               与 /api/v1/skills* REST 端点同源）
    - storage: SqliteStorageAdapter（包装既有 SessionRepository / MessageRepository）
    - metrics: PrometheusMetricAdapter
    - events:  FileEventAdapter（写 audit jsonl）
    - memory:  MemoryAdapter（包装 MemoryManager，提供三层记忆系统）
    - lifecycle: 可选的 MemoryLifecycleManager（Task 4 / Gap A）— 让 run_turn
      驱动 set_current_turn，从而在生产路径上填充 source_turn_id。

    装配在每次依赖注入时被调用——单例化由调用方（如 ``app.state``）自行管理。
    """
    # M2 part B: SkillPort 接线 —— 关闭 skills=None TODO。InprocSkillAdapter
    # 结构上满足 sage_core.repositories.SkillPort（list_skills / execute），
    # 构造对 SKILL.md 装载失败容错（guarded），不破坏 hex 模式装配。
    from backend.adapters.out.skill import InprocSkillAdapter

    skills_adapter = InprocSkillAdapter()

    inner_tools = InprocToolAdapter(scheduler_service_getter=get_scheduler_service)
    compute = _build_compute_adapter()
    if compute is not None:
        from backend.adapters.out.tool.compute_tool_adapter import ComputeToolAdapter

        tools = ComputeToolAdapter(compute=compute, inner=inner_tools)
        logger.info(
            "ComputeToolAdapter 已装配,注册 %d 个计算工具",
            len(compute.list_operations()),
        )
    else:
        tools = inner_tools

    # 装配 MemoryPort (Memory Integration)
    # 使用全局单例 MemoryManager，确保 WorkingMemory 跨请求持久存在。
    # 启动性能：lifespan 已构造的 MemoryAdapter（app.state.memory_port）
    # 优先复用，避免第二次 VectorStore 初始化/向量回填检查。
    memory_manager = get_memory_manager()
    memory_adapter = memory_port if memory_port is not None else MemoryAdapter(memory_manager)
    logger.info("MemoryAdapter 已装配（三层记忆系统：Working/Episodic/Semantic，全局单例）")

    # M2 工具调用预算守卫：从 OrchSettings（UI 可调，持久化到 app_settings）
    # 读 max_tool_calls_per_run，注入 ToolPolicy 传给 ChatService。
    from backend.domain.tool_policy import ToolPolicy
    from backend.orchestration.orch_settings import load_orch_settings

    try:
        orch = load_orch_settings()
        tool_policy = ToolPolicy(max_tool_calls_per_run=orch.max_tool_calls_per_run)
    except Exception:  # noqa: BLE001 — 读设置失败回落默认 ToolPolicy
        tool_policy = ToolPolicy()

    return ChatService(
        llm=HttpxLLMAdapter(),
        tools=tools,
        skills=skills_adapter,  # M2 part B: SkillPort 接线完成
        storage=SqliteStorageAdapter(),
        metrics=PrometheusMetricAdapter(),
        events=FileEventAdapter(),
        memory=memory_adapter,  # MemoryPort for memory integration
        lifecycle=lifecycle,  # Task 4 / Gap A — optional MemoryLifecycleManager
        tool_policy=tool_policy,  # M2: UI 可调工具预算
        wake_store=get_wake_store(),  # A4: 会话挂起 / 唤醒注册
        context_window_resolver=_resolve_default_context_window,  # UX-IA R2-D 注入预算
    )


def _build_lifecycle_extractor():
    """生产用的记忆事实提取器 — LLM 驱动（与 legacy ``_extract_and_store_memory``
    同级），而非 keyword-only 降级。

    ``MemoryExtractor`` 需要 ``llm_client``（支持 ``chat()``）; 适配器由
    ``build_httpx_adapter_from_settings`` 按已保存的 endpoint 构建。
    无可用 endpoint 时返回 ``None``，``MemoryExtractor`` 内部降级为关键词
    提取，不发起任何网络请求（旧实现用无配置的 ``HttpxLLMAdapter()``，
    会以空 key 打 ``api.openai.com`` 并重试数十秒，阻塞对话收尾）。
    Important-3 (final review)：之前 ``MemoryLifecycleManager`` 没传
    ``extractor=``，导致生命周期路径静默退化成
    ``MemoryExtractor(llm_client=None)`` 的关键词启发式。"""
    from backend.memory.extractor import MemoryExtractor
    from backend.orchestration.llm_factory import build_httpx_adapter_from_settings

    return MemoryExtractor(llm_client=build_httpx_adapter_from_settings())


def _mark_llm_configured() -> None:
    """L2 就绪条件：LLM 端点是否已配置（只查配置，不发起网络请求）。

    未配置时不记为 degraded —— 首次安装本来就是这种状态，设置页会引导
    配置；detail 里保留 ``configured: False`` 供状态详情展示。
    """
    try:
        from backend.orchestration.llm_factory import build_httpx_adapter_from_settings

        if build_httpx_adapter_from_settings() is None:
            mark_module("llm", STATE_READY, {"configured": False, "hint": "未配置 LLM 端点"})
        else:
            mark_module("llm", STATE_READY, {"configured": True})
    except Exception as exc:  # noqa: BLE001 — 配置探测失败不阻断启动
        mark_module("llm", STATE_DEGRADED, {"detail": str(exc)})


def _wire_scheduler_executor(app: Any, main_loop: asyncio.AbstractEventLoop) -> bool:
    """把 ChatService 暴露给 APScheduler 后台线程（execute 模式任务的入口）。

    调用方需确保 ``app.state.scheduler`` 与 ``app.state.chat_service`` 已装配。
    任一缺失 → 写 warning 并返回 ``False``，不抛异常（启动期不得因该装配
    失败被阻塞；存量 ``deliver`` 模式任务仍不受影响）。
    """
    scheduler = getattr(app.state, "scheduler", None)
    chat_service = getattr(app.state, "chat_service", None)
    if scheduler is None or chat_service is None:
        logger.warning(
            "ScheduledTask executor 未装配：scheduler=%s chat_service=%s；"
            "execute 模式任务将降级为 deliver",
            scheduler is not None,
            chat_service is not None,
        )
        return False
    from backend.application.services.scheduled_task_executor import (
        make_threadsafe_runner,
    )

    scheduler.set_executor(make_threadsafe_runner(chat_service, main_loop))
    logger.info(
        "ScheduledTask executor 已装配（execute 模式任务将运行真实对话）"
    )
    return True


def _resolve_default_context_window() -> Optional[int]:
    """hex 路径的有效窗口：按已保存设置解析（与 legacy 同一实现）；失败返回 None。"""
    try:
        from backend.api.chat_request_policy import _resolve_effective_window

        return _resolve_effective_window()
    except Exception:  # noqa: BLE001 — 窗口未知时预算不生效
        return None


def _check_storage() -> None:
    """L3 自检：用户数据目录剩余空间（<500MB 记 degraded）。"""
    mark_module("storage", STATE_WARMING)
    try:
        import shutil

        base = Path(os.environ.get("SAGE_USER_DATA_DIR") or "backend/data")
        usage = shutil.disk_usage(str(base))
        free_mb = int(usage.free // (1024 * 1024))
        if free_mb < 500:
            mark_module("storage", STATE_DEGRADED, {"free_mb": free_mb})
        else:
            mark_module("storage", STATE_READY, {"free_mb": free_mb})
    except Exception as exc:  # noqa: BLE001 — 磁盘探测失败不阻断启动
        mark_module("storage", STATE_DEGRADED, {"detail": str(exc)})


async def _watch_mcp_discovery() -> None:
    """后台观察 MCP 首次发现进度（逐服务器终态），写入就绪注册表。

    首次发现由 ``register_mcp_tools`` 在后台线程执行（不再阻塞 lifespan）；
    本协程只读池状态，1s 一次，全部服务器到达终态后标记 mcp 模块终态。
    """
    mark_module("mcp", STATE_WARMING)
    try:
        from backend.mcp.pool import get_pool

        pool = get_pool()
        pool.ensure_synced()
        # 观察者同时确保首次发现已启动（幂等）：若 ChatService 装配被
        # harness 裁剪或失败导致 register_mcp_tools 未执行，这里兜底推进，
        # 避免记录停在 DISCOVERING 空转 90s 后误报"后台发现超时"。
        pool.start_background_discovery()
        deadline = time.monotonic() + 90.0
        while True:
            report = pool.status_report()
            servers = [
                {
                    "name": s.name,
                    "state": s.state,
                    "tool_count": s.tool_count,
                    "error": s.last_error,
                }
                for s in report.servers
            ]
            terminal = all(
                s.state in ("ready", "failed", "disabled") for s in report.servers
            )
            if terminal:
                degraded = report.degraded or report.failed_required
                mark_module(
                    "mcp",
                    STATE_DEGRADED if degraded else STATE_READY,
                    {"servers": servers},
                )
                return
            mark_module("mcp", STATE_WARMING, {"servers": servers})
            if time.monotonic() >= deadline:
                mark_module(
                    "mcp", STATE_DEGRADED, {"servers": servers, "detail": "后台发现超时"}
                )
                return
            await asyncio.sleep(1.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — 自检失败不得影响后台任务
        mark_module("mcp", STATE_DEGRADED, {"detail": str(exc)})


def _finalize_pending_modules(reason: str) -> None:
    """Deferred 兜底：仍未到终态的模块标记 degraded，保证 L3 可达。

    ``mcp`` 例外：它由独立的后台观察协程（``_watch_mcp_discovery``）负责，
    自身保证 90s 内必达终态；deferred 结束时它几乎必然还在途中，这里
    强行标记反而会把 L3 提前拉起来又回退（且冻结 elapsed 计时）。
    """
    try:
        snapshot = get_startup_status().snapshot()
    except Exception:  # noqa: BLE001
        return
    for name, entry in snapshot.get("modules", {}).items():
        if name == "mcp":
            continue
        if entry.get("state") not in (STATE_READY, STATE_DEGRADED, STATE_FAILED):
            mark_module(name, STATE_DEGRADED, {"detail": reason})


def _start_leader_scheduler_services(app: Any, scheduler_service: Any) -> None:
    """Phase 3: 只有 leader 才启动的调度执行组件（幂等，接管时补启）。

    leader 启动路径与 follower 接管路径共用；``scheduler_services_started``
    防止同进程重复启动 evolution 维护。WakeScheduler / ReviewQueue 的
    ``start()`` 自身幂等。
    """
    if getattr(app.state, "scheduler_services_started", False):
        return
    app.state.scheduler_services_started = True
    scheduler_service.start()
    mark_module("scheduler", STATE_READY)
    # 进化任务补跑：桌面应用经常在凌晨不在线，启动后检查逾期任务。
    # 重任务（反思/固化）只在深度空闲时执行，避免抢用户资源。
    try:
        from backend.scheduler.evolution_maintenance import (  # noqa: PLC0415 — 延迟导入
            start_maintenance,
        )

        start_maintenance(scheduler_service, get_database())
    except Exception:
        logger.exception("evolution maintenance startup failed (ignored)")
    wake = getattr(app.state, "wake_scheduler", None)
    if wake is not None:
        try:
            wake.start()
        except Exception:  # noqa: BLE001 — 接管补启失败不阻断 API
            logger.exception("wake scheduler start failed (ignored)")
    try:
        from backend.skills.review_queue import get_review_queue

        get_review_queue().start()
    except Exception:  # noqa: BLE001
        logger.exception("review queue start failed (ignored)")


def _step_down_from_leadership(app: Any) -> None:
    """Phase 3: 心跳续约失败（租约被抢占/过期）→ 暂停 APScheduler，降级 API-only。

    已在执行的任务由 SQL 认领 + occurrence 账本保证不重复执行；
    降级只影响"新调度"。暂停（而非 shutdown）保留 evolution/system 等
    非持久化作业登记，租约过期后可被 watcher 直接恢复接管。
    """
    app.state.is_scheduler_leader = False
    logger.error(
        "[leader-lease] 调度租约丢失：暂停 APScheduler（任务级 SQL 认领兜底）"
    )
    scheduler = getattr(app.state, "scheduler", None)
    if scheduler is not None:
        try:
            scheduler.pause()
        except Exception:  # noqa: BLE001 — 降级路径不得抛
            logger.warning("scheduler pause on lease loss failed", exc_info=True)
    # 允许重新接管时再次启动 leader-only 服务（evolution/wake/review）。
    app.state.scheduler_services_started = False
    mark_module("scheduler", STATE_DEGRADED, {"detail": "leader-lease-lost"})
    # 重新进入 follower 观察循环：租约过期后再次尝试接管。
    watcher = getattr(app.state, "leader_watch_task", None)
    if watcher is None or watcher.done():
        try:
            loop = asyncio.get_running_loop()
            app.state.leader_watch_task = loop.create_task(
                _watch_leader_lease(app, getattr(app.state, "scheduler", None)),
                name="leader-lease-watch",
            )
            logger.warning("[leader-lease] 已重新启动接管 watcher")
        except RuntimeError:
            # 事件循环已关闭（进程退出路径）—— 无需重新接管。
            logger.debug("cannot restart leader watcher: loop closed")


async def _watch_leader_lease(app: Any, scheduler_service: Any) -> None:
    """Phase 3: follower 轮询接管调度执行权（leader 退出/崩溃后 TTL 过期）。"""
    from backend.services.leader_lease import LEADER_RETRY_SECONDS

    lease = app.state.leader_lease
    while True:
        await asyncio.sleep(LEADER_RETRY_SECONDS)
        try:
            acquired = lease.try_acquire()
        except Exception:  # noqa: BLE001 — 轮询失败继续下一轮
            logger.debug("leader lease acquire failed", exc_info=True)
            continue
        if not acquired:
            continue
        logger.warning("[leader-lease] 接管调度执行权（原 leader 退出或租约过期）")
        app.state.is_scheduler_leader = True
        _start_leader_scheduler_services(app, scheduler_service)
        await lease.start_heartbeat(
            on_lost=lambda: _step_down_from_leadership(app)
        )
        return

async def _periodic_background_job_recovery() -> None:
    """周期对账后台作业（review M1）。

    启动期的一次性对账会跳过 120s 内刚更新的行，以保护其它存活实例；
    若本进程崩溃后在 120s 内快速重启，孤儿行会被跳过且永不回收。周期重扫
    保证这类幽灵 running 作业最终收敛为 ``lost``。
    """
    from backend.services.task_recovery import recover_lost_background_jobs

    while True:
        await asyncio.sleep(60)
        try:
            recover_lost_background_jobs()
        except Exception:  # noqa: BLE001 — 对账失败不影响主循环
            logger.debug("periodic background job recovery failed", exc_info=True)


def _start_leader_scheduler_services(app: Any, scheduler_service: Any) -> None:
    """Phase 3: 只有 leader 才启动的调度执行组件（幂等，接管时补启）。

    leader 启动路径与 follower 接管路径共用；``scheduler_services_started``
    防止同进程重复启动 evolution 维护。WakeScheduler / ReviewQueue 的
    ``start()`` 自身幂等。
    """
    if getattr(app.state, "scheduler_services_started", False):
        return
    app.state.scheduler_services_started = True
    scheduler_service.start()
    mark_module("scheduler", STATE_READY)
    # 进化任务补跑：桌面应用经常在凌晨不在线，启动后检查逾期任务。
    # 重任务（反思/固化）只在深度空闲时执行，避免抢用户资源。
    try:
        from backend.scheduler.evolution_maintenance import (  # noqa: PLC0415 — 延迟导入
            start_maintenance,
        )

        start_maintenance(scheduler_service, get_database())
    except Exception:
        logger.exception("evolution maintenance startup failed (ignored)")
    wake = getattr(app.state, "wake_scheduler", None)
    if wake is not None:
        try:
            wake.start()
        except Exception:  # noqa: BLE001 — 接管补启失败不阻断 API
            logger.exception("wake scheduler start failed (ignored)")
    try:
        from backend.skills.review_queue import get_review_queue

        get_review_queue().start()
    except Exception:  # noqa: BLE001
        logger.exception("review queue start failed (ignored)")


def _step_down_from_leadership(app: Any) -> None:
    """Phase 3: 心跳续约失败（租约被抢占/过期）→ 暂停 APScheduler，降级 API-only。

    已在执行的任务由 SQL 认领 + occurrence 账本保证不重复执行；
    降级只影响"新调度"。暂停（而非 shutdown）保留 evolution/system 等
    非持久化作业登记，租约过期后可被 watcher 直接恢复接管。
    """
    app.state.is_scheduler_leader = False
    logger.error(
        "[leader-lease] 调度租约丢失：暂停 APScheduler（任务级 SQL 认领兜底）"
    )
    scheduler = getattr(app.state, "scheduler", None)
    if scheduler is not None:
        try:
            scheduler.pause()
        except Exception:  # noqa: BLE001 — 降级路径不得抛
            logger.warning("scheduler pause on lease loss failed", exc_info=True)
    # 允许重新接管时再次启动 leader-only 服务（evolution/wake/review）。
    app.state.scheduler_services_started = False
    mark_module("scheduler", STATE_DEGRADED, {"detail": "leader-lease-lost"})
    # 重新进入 follower 观察循环：租约过期后再次尝试接管。
    watcher = getattr(app.state, "leader_watch_task", None)
    if watcher is None or watcher.done():
        try:
            loop = asyncio.get_running_loop()
            app.state.leader_watch_task = loop.create_task(
                _watch_leader_lease(app, getattr(app.state, "scheduler", None)),
                name="leader-lease-watch",
            )
            logger.warning("[leader-lease] 已重新启动接管 watcher")
        except RuntimeError:
            # 事件循环已关闭（进程退出路径）—— 无需重新接管。
            logger.debug("cannot restart leader watcher: loop closed")


async def _watch_leader_lease(app: Any, scheduler_service: Any) -> None:
    """Phase 3: follower 轮询接管调度执行权（leader 退出/崩溃后 TTL 过期）。"""
    from backend.services.leader_lease import LEADER_RETRY_SECONDS

    lease = app.state.leader_lease
    while True:
        await asyncio.sleep(LEADER_RETRY_SECONDS)
        try:
            acquired = lease.try_acquire()
        except Exception:  # noqa: BLE001 — 轮询失败继续下一轮
            logger.debug("leader lease acquire failed", exc_info=True)
            continue
        if not acquired:
            continue
        logger.warning("[leader-lease] 接管调度执行权（原 leader 退出或租约过期）")
        app.state.is_scheduler_leader = True
        _start_leader_scheduler_services(app, scheduler_service)
        await lease.start_heartbeat(
            on_lost=lambda: _step_down_from_leadership(app)
        )
        return


async def _periodic_background_job_recovery() -> None:
    """周期对账后台作业（review M1）。

    启动期的一次性对账会跳过 120s 内刚更新的行，以保护其它存活实例；
    若本进程崩溃后在 120s 内快速重启，孤儿行会被跳过且永不回收。周期重扫
    保证这类幽灵 running 作业最终收敛为 ``lost``。
    """
    from backend.services.task_recovery import recover_lost_background_jobs

    while True:
        await asyncio.sleep(60)
        try:
            recover_lost_background_jobs()
        except Exception:  # noqa: BLE001 — 对账失败不影响主循环
            logger.debug("periodic background job recovery failed", exc_info=True)


async def _deferred_startup_init(
    app: FastAPI,
    main_loop: asyncio.AbstractEventLoop,
    scheduler_service: Any,
    hooks: Any = None,
) -> None:
    """非关键服务延迟初始化——server 开始接受请求后在后台执行。

    Phase 2 (startup perf): 将这些服务从 lifespan 关键路径移出，
    使 yield 提前 20-40s。各服务在后台初始化完成后立即可用。
    """
    try:
        import threading as _threading

        # ── 启动自检 / 后台就绪观察（Progressive Readiness） ──
        _check_storage()
        app.state.mcp_status_task = asyncio.create_task(
            _watch_mcp_discovery(), name="startup-mcp-watch"
        )
        app.state.job_recovery_task = asyncio.create_task(
            _periodic_background_job_recovery(),
            name="background-job-recovery",
        )

        # ── jieba 词典预热（Phase 3：从模块导入期挪到后台线程） ──
        def _warm_jieba_bg() -> None:
            from backend.data.database import warm_jieba

            warm_jieba()

        _threading.Thread(
            target=_warm_jieba_bg, name="jieba-warmup", daemon=True
        ).start()

        # ── 记忆提取异步化 ──
        from backend.memory.async_extractor import get_memory_extraction_queue

        get_memory_extraction_queue().start()
        logger.info("[deferred] MemoryExtractionQueue 已启动")

        # ── Scheduler 启动 + evolution 任务 + 定时备份 ──
        mark_module("scheduler", STATE_WARMING)
        if app.state.is_scheduler_leader:
            _start_leader_scheduler_services(app, scheduler_service)
        else:
            mark_module("scheduler", STATE_READY, {"leader": False})
            logger.warning(
                "[deferred] follower 实例：跳过 APScheduler / WakeScheduler / "
                "ReviewQueue 启动（等待 leader 退出后接管）"
            )
<<<<<<< HEAD
        _startup_mark("scheduler")
=======
>>>>>>> origin/main
        from backend.services._evolution_register import _register_evolution_tasks

        _evo_registered = _register_evolution_tasks(
            scheduler_service,
            config_path=Path(__file__).parent / "config.yaml",
            hooks=hooks,
        )
        # 事件驱动触发器：把 scheduler_service 注入全局单例，让
<<<<<<< HEAD
        # lifecycle 的 on_turn_complete 能通过触发器请求增量进化任务。
=======
        # MemoryAdapter 的写入路径（store/_resolve_conflict）通过触发器
        # 请求增量进化任务。
>>>>>>> origin/main
        try:
            from backend.scheduler.evolution_trigger import (
                set_evolution_trigger_scheduler,
            )

            set_evolution_trigger_scheduler(scheduler_service)
        except Exception:
            logger.exception("evolution trigger scheduler wiring failed (ignored)")
        logger.info(
            "[deferred] SchedulerService 已启动; Evolution tasks: %d — %s",
            len(_evo_registered),
            list(_evo_registered.keys()),
        )

        # 进化任务补跑由 _start_leader_scheduler_services 在 leader 路径启动
        # （follower 跳过——避免与 leader 重复执行反思/固化）。

        def _create_backup_daily() -> None:
            from backend.services.backup_service import create_backup

            try:
                create_backup("daily")
            except Exception:
                logger.exception("daily backup failed (ignored)")

        try:
            scheduler_service.register_system_task(
                "daily-backup", _create_backup_daily, "10 3 * * *"
            )
        except Exception:
            logger.exception("daily backup job registration failed (ignored)")

        # ── 启动备份线程 ──
        def _startup_backup() -> None:
            from backend.services.backup_service import create_backup

            try:
                create_backup("startup")
            except Exception:
                logger.exception("startup backup failed (ignored)")

        if app.state.is_scheduler_leader:
            _threading.Thread(
                target=_startup_backup, name="startup-backup", daemon=True
            ).start()

        # ── Zotero 启动期后台增量同步 ──
        try:
            from backend.api.zotero_sync_routes import run_background_sync

            app.state.zotero_sync_task = asyncio.create_task(run_background_sync())
        except Exception:
            logger.exception("zotero background sync task creation failed (ignored)")

        # ── Wiki 摄入队列 daemon ──
        try:
            from backend.wiki.queue_daemon import run_queue_daemon

            app.state.wiki_queue_task = asyncio.create_task(
                run_queue_daemon(), name="wiki-queue-daemon"
            )
        except Exception:
            logger.exception("wiki queue daemon task creation failed (ignored)")

        # ── Todo service + reminder scheduler ──
        todo_service = init_todo_service(get_database())
        app.state.todo_service = todo_service
        logger.info("[deferred] TodoService initialised")
        _startup_mark("todo_service")

        todo_reminder_scheduler = init_todo_reminder_scheduler(
            todo_service, scheduler_service=scheduler_service
        )
        app.state.todo_reminder_scheduler = todo_reminder_scheduler
        logger.info("[deferred] TodoReminderScheduler started")
        _startup_mark("todo_reminder_scheduler")
        mark_module("todo", STATE_READY)

        # ── Worklog service (P2 工作日志) ──
        # 与 TodoService 同款：进程级单例，工具层按需取用。
        worklog_service = init_worklog_service(get_database())
        app.state.worklog_service = worklog_service
        logger.info("[deferred] WorklogService initialised")
        _startup_mark("worklog_service")

        # ── Report service (P3 日报/周报) ──
        # 与 TodoService / WorklogService 同款：进程级单例，路由层按需取用。
        report_service = init_report_service(get_database())
        app.state.report_service = report_service
        logger.info("[deferred] ReportService initialised")
        _startup_mark("report_service")

        # ── 标题回补 ──
        from backend.scheduler.title_backfill import TitleBackfill

        title_backfill = TitleBackfill(
            session_repo=SessionRepository(),
            message_repo=MessageRepository(),
        )
        title_backfill.schedule()
        app.state.title_backfill = title_backfill
        logger.info("[deferred] TitleBackfill 已调度（启动 30s 后回补未命名会话）")

        # ── 闲时检测器 ──
        try:
            from backend.services.idle_detector import init_idle_detector

            init_idle_detector()
        except Exception:
            logger.exception("idle detector initialization failed (ignored)")

        # ── 闲时自主目标调度器 ──
        try:
            from backend.services.autonomous_goal_scheduler import (
                get_autonomous_scheduler,
            )

            autonomous_scheduler = get_autonomous_scheduler()
            autonomous_scheduler.register_to_scheduler(
                scheduler_service, cron_expr="*/5 * * * *", loop=main_loop
            )
        except Exception:
            logger.exception("autonomous goal scheduler registration failed (ignored)")

        # ── 项目健康定时检查（每天 09:00） ──
        try:
            from backend.services.project_health_scheduler import (
                get_project_health_scheduler,
            )

            get_project_health_scheduler().register_to_scheduler(scheduler_service)
        except Exception:
            logger.exception("project health scheduler registration failed (ignored)")

        # ── ReviewQueue ──
        from backend.skills.review_bootstrap import bootstrap_review_collaborators
        from backend.skills.review_queue import get_review_queue

        bootstrap_review_collaborators()
        if app.state.is_scheduler_leader:
            get_review_queue().start()
            logger.info("[deferred] ReviewQueue 协作对象已注入且 worker 已启动")
            _startup_mark("review-queue")
        mark_module("review_queue", STATE_READY)

        # ── Arena 自动化装配 ──
        # Win7 (2026-09-21 alpha.51): cryptography 47.0.0 在部分 Win7 SP1 机器
        # 加载失败（KB3033929 缺失 / AV 拦截 Rust 扩展）。仅当用户显式启用 arena
        # 时才探测 cryptography，探测失败降级为禁用，不阻塞启动。
        try:
            from backend.config.arena_automation import load_arena_automation_config

            _arena_cfg = load_arena_automation_config()
            if _arena_cfg.enabled:
                from backend.services.arena_accounts import crypto_available

                if not crypto_available():
                    logger.warning(
                        "[deferred] Arena 自动化启用但 cryptography 不可用 —— "
                        "功能降级为禁用（Arena 端点返回 403）"
                    )
                    _startup_mark("arena-skip-crypto-unavailable")
                    mark_module(
                        "arena", STATE_DEGRADED, {"detail": "cryptography unavailable"}
                    )
                else:
                    from backend.api.arena_routes import (
                        init_arena_service,
                        init_registration_service,
                    )
                    from backend.services.arena_accounts import get_or_create_master_key

                    _arena_dir = os.environ.get("SAGE_USER_DATA_DIR") or "backend/data"
                    _arena_db = str(Path(_arena_dir) / "arena_accounts.sqlite")
                    _arena_service = init_arena_service(
                        db_path=_arena_db,
                        encryption_key=get_or_create_master_key(),
                        config=_arena_cfg,
                    )
                    init_registration_service(
                        config=_arena_cfg, account_service=_arena_service
                    )
                    logger.info(
                        "[deferred] Arena 自动化已启用（db=%s）", _arena_db
                    )
                    _startup_mark("arena")
                    mark_module("arena", STATE_READY, {"enabled": True})
            else:
                logger.info(
                    "[deferred] Arena 自动化未启用（enabled=false）"
                )
                mark_module("arena", STATE_READY, {"enabled": False})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Arena 自动化装配失败（忽略）")
            mark_module("arena", STATE_DEGRADED, {"detail": str(exc)})

        # ── Design Studio ──
        try:
            from backend.data.design_repo import DesignRepo
            from backend.design.craft_loader import CraftRuleRegistry
            from backend.design.design_studio import DesignStudio
            from backend.design.generator import DesignGenerator
            from backend.design.systems import DesignSystemRegistry
            from backend.design.templates import DesignTemplateRegistry
            from backend.orchestration.llm_factory import (
                build_llm_client_from_settings,
            )

            _design_content_dir = Path(__file__).parent / "design" / "content"
            _design_workspace = (
                Path(os.environ.get("SAGE_USER_DATA_DIR") or "backend/data")
                / "workspace"
            )
            _llm_client = build_llm_client_from_settings()
            if _llm_client is None:
                # 首次安装尚未配置 LLM 是正常状态，不是"降级"：跳过装配，
                # 模块按 ready（configured=False）上报，避免健康安装常驻
                # "1 项功能降级"假警报。
                logger.info(
                    "[deferred] DesignStudio: LLM client not configured — skipped"
                )
                mark_module(
                    "design_studio",
                    STATE_READY,
                    {"configured": False, "skipped": "llm-not-configured"},
                )
            else:
                design_studio = DesignStudio(
                    repo=DesignRepo(get_database().get_connection()),
                    generator=DesignGenerator(llm_client=_llm_client),
                    systems=DesignSystemRegistry(_design_content_dir),
                    templates=DesignTemplateRegistry(_design_content_dir),
                    workspace_dir=_design_workspace,
                    craft_rules=CraftRuleRegistry(_design_content_dir),
                )
                app.state.design_studio = design_studio
                from backend.design import init_design_studio

                init_design_studio(design_studio)
                _startup_mark("design_studio")
                logger.info("[deferred] DesignStudio 装配完成")
                mark_module("design_studio", STATE_READY)
        except Exception as exc:  # noqa: BLE001
            logger.exception("DesignStudio 装配失败（ignored）")
            mark_module("design_studio", STATE_DEGRADED, {"detail": str(exc)})
            try:
                get_database().get_connection().rollback()
            except Exception:
                logger.error("rollback failed after design studio error", exc_info=True)

        # ── Wake scheduler ──
        app.state.wake_store = get_wake_store()

        # 唤醒触发的回合：resumer 契约要求"快速返回"，长回合自行 spawn ——
        # 否则一个跑几分钟的回合会把整个唤醒消费循环堵死（其他会话的 wake
        # 全部排队等待），且会被 WakeScheduler 的投递超时取消。
        _wake_turn_tasks = set()

        async def _resume_session_from_wake(wake: Wake) -> None:
            chat_service = getattr(app.state, "chat_service", None)
            if chat_service is None:
                logger.warning(
                    "wake %s (session=%s) 到期, 但 ChatService 未装配, 跳过恢复",
                    wake.id,
                    wake.session_id,
                )
                return
            task = asyncio.create_task(
                chat_service.run_turn(
                    wake.session_id,
                    Message(role=Role.USER, content=format_wake_note(wake)),
                ),
                name=f"wake-turn-{wake.id}",
            )
            # 持引用防止 task 被 GC；完成即移除。
            _wake_turn_tasks.add(task)
            task.add_done_callback(_wake_turn_tasks.discard)

            def _log_wake_turn_failure(finished: "asyncio.Task") -> None:
                if finished.cancelled():
                    return
                exc = finished.exception()
                if exc is not None:
                    logger.error(
                        "wake %s 触发的回合失败 (session=%s): %s",
                        wake.id,
                        wake.session_id,
                        exc,
                        exc_info=exc,
                    )

            task.add_done_callback(_log_wake_turn_failure)

        def _inject_wake_note(wake: Wake) -> bool:
            """主 agent 正在跑时把唤醒通知注入当前轮；未在跑返回 False。

            ``inject_system_note`` 只在 agent 接受 steer 时返回 True —— 因此
            注入成功本身就等价于"agent 正在跑"，无需另查运行态。
            """
            agent = resolve_main_agent_for_session(wake.session_id)
            inject = getattr(agent, "inject_system_note", None)
            if not callable(inject):
                return False
            try:
                return bool(inject(format_wake_note(wake)))
            except Exception:  # noqa: BLE001 — 注入失败降级为 followup
                logger.exception("wake %s 注入失败 (session=%s)", wake.id, wake.session_id)
                return False

        app.state.wake_scheduler = WakeScheduler(
            store=app.state.wake_store,
            resumer=_resume_session_from_wake,
            injector=_inject_wake_note,
            tick_seconds=15.0,
        )
        if app.state.is_scheduler_leader:
            app.state.wake_scheduler.start()
            logger.info("[deferred] WakeScheduler 已启动（A4 Suspend-Resume）")
            _startup_mark("wake-scheduler")
            mark_module("wake_scheduler", STATE_READY)
        else:
            mark_module("wake_scheduler", STATE_READY, {"leader": False})

        # ── Gateway supervisor ──
        try:
            from backend.gateway.supervisor import get_gateway_supervisor

            _gateway_supervisor = get_gateway_supervisor()
            app.state.gateway_supervisor = _gateway_supervisor
            _gateway_supervisor.start_enabled()
            _startup_mark("gateways")
            logger.info("[deferred] Gateway supervisor 已启动")
            mark_module("gateways", STATE_READY)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[deferred] 网关 supervisor 初始化失败: %s", exc)
            mark_module("gateways", STATE_DEGRADED, {"detail": str(exc)})

        # ── Wiki MCP Server ──
        try:
            from backend.wiki.mcp_server import server as wiki_mcp_server

            app.state.wiki_mcp_server = wiki_mcp_server
            logger.info("[deferred] Wiki MCP Server 模块已加载（7 个工具可用）")
        except Exception as e:
            logger.warning("[deferred] Wiki MCP Server 加载失败（非关键）: %s", e)
            app.state.wiki_mcp_server = None

        # ── Multi-agent core ──
        from backend.data.agent_repo import AgentRepository
        from backend.orchestration.agent_adapter import SeededAgentRegistry
        from backend.orchestration.heartbeat import HeartbeatMonitor
        from backend.orchestration.lane_health import make_lane_health_callback
        from backend.orchestration.lane_registry import LaneRegistry
        from backend.orchestration.planner import Planner
        from backend.orchestration.router import DispatchStrategy, Router
        from backend.orchestration.task_registry import TaskRegistry
        from backend.orchestration.team_registry import TeamRegistry

        app.state.task_registry = TaskRegistry()
        app.state.lane_registry = LaneRegistry()
        app.state.team_registry = TeamRegistry()
        app.state.planner = Planner(
            task_registry=app.state.task_registry,
            team_registry=app.state.team_registry,
        )
        app.state.router = Router(
            lane_registry=app.state.lane_registry,
            agent_registry=SeededAgentRegistry(AgentRepository()),
            strategy=DispatchStrategy.CAPABILITY_BASED,
        )
        app.state.heartbeat_monitor = HeartbeatMonitor(
            lane_registry=app.state.lane_registry,
            check_interval=30.0,
            stalled_after=300.0,
            dead_after=600.0,
            # 2026-12-08：检测到 stalled/dead 时外显 canonical lane.stalled
            # （只观测不杀执行；恢复动作留给 P1 recovery recipe）。
            on_stalled=make_lane_health_callback("stalled"),
            on_dead=make_lane_health_callback("dead"),
        )
        await app.state.heartbeat_monitor.start()
        logger.info(
            "[deferred] Multi-agent core 已装配（Planner + Router + HeartbeatMonitor）"
        )
        _startup_mark("multi-agent")
        mark_module("multi_agent", STATE_READY)

        # ── Tag graph 异步构建 ──
        if getattr(app.state, "memory_adapter", None) is not None:
            try:
                from backend.memory.tag_graph import build_tag_graph_async

                build_tag_graph_async(
                    app.state.memory_adapter.memory_manager.episodic,
                    app.state.memory_adapter.memory_manager.semantic,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[deferred] tag_graph 异步构建触发失败: %s", exc
                )

        if not app.state.is_scheduler_leader:
            app.state.leader_watch_task = asyncio.create_task(
                _watch_leader_lease(app, scheduler_service),
                name="leader-lease-watch",
            )
            logger.info("[deferred] follower: 已启动 leader-lease watcher")

        logger.info("[deferred] 所有非关键服务初始化完成")
        _finalize_pending_modules("deferred init complete")

    except asyncio.CancelledError:
        logger.warning("[deferred] 延迟初始化被取消（shutdown）")
        raise
    except Exception:
        logger.exception("[deferred] 延迟初始化异常（不影响已运行的服务）")
        _finalize_pending_modules("deferred init failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理。"""
    # Local desktop capability: resolve the token before serving any sensitive route.
    # The value is intentionally never logged or returned by the health endpoint.
    initialize_local_auth_token()

    # Progressive readiness（2026-11-16）：声明全部已知模块为 pending，
    # /health/ready 据此计算 L1/L2/L3 与 warmup 进度。先重置：同一进程内
    # 二次进入 lifespan（测试/进程内重启）不得继承上一轮的终态。
    reset_startup_status()
    declare_all_modules()
    mark_module("database", STATE_WARMING)

    # 捕获主事件循环：_wire_scheduler_executor 需要它把协程调度到 lifespan 所在的
    # 线程执行；APScheduler 后台线程通过 run_coroutine_threadsafe 跨过来。
    main_loop = asyncio.get_running_loop()

    # R84: 已采用的 fileized harness lock 必须在任何 DB/恢复副作用前通过。
    from backend.application.kernel.harness_files import assert_adopted_harness_files_valid

    assert_adopted_harness_files_valid()

    # R21-A: 应用待恢复备份（必须在 init_db 之前 —— 原子替换主库文件后
    # 再建连接，避免旧 WAL 污染恢复出的库）。fail-safe，不阻塞启动。
    try:
        from backend.services.backup_service import apply_pending_restore

        if apply_pending_restore():
            logger.info("pending backup restore applied at startup")
    except Exception:
        logger.exception("apply_pending_restore failed (ignored)")

    # 启动时初始化
    # PR A §1.2 测试隔离修复：lifespan 通过 ``get_database()`` 拿全局
    # 单例，测试可以把 ``backend.data.database._db`` 提前指向临时库。
    # 直接 ``Database()`` 会忽略该 hook，导致测试污染生产 ``data/sage.db``。
    # ``init_db()`` 全部走 ``CREATE TABLE IF NOT EXISTS``，重复调用幂等。
    db = get_database()
    # This must precede init_db: the routine startup backup below is post-migration.
    # Do not swallow errors: migrating without a valid recovery point is unsafe.
    from backend.services.upgrade_backup import ensure_upgrade_backup, installed_build_identity

    ensure_upgrade_backup(db.db_path, installed_build_identity())
    db.init_db()
    app.state.db = db
    app.state.catalog_repo = CatalogRepository(db)
    # TEC v2 B2: 初始化任务执行账本单例 —— scheduler / off-peak / evolution
    # 三条执行路径在运行时写入 task_run_ledger，doctor 与 /scheduled/runs
    # 读取它。必须在 db.init_db() 之后（表由迁移 v26 创建）。
    from backend.services.task_core.run_ledger import init_task_run_ledger

    init_task_run_ledger(db)

    # Phase 3: 多实例调度 leader lease —— 只有 leader 执行"进程假设"类
    # 启动恢复与后台调度执行；follower 以 API-only 运行，leader 退出后
    # 由 watcher 在租约过期后接管（见 _watch_leader_lease）。
    from backend.services.leader_lease import get_leader_lease

    leader_lease = get_leader_lease()
    try:
        is_leader = leader_lease.try_acquire()
    except Exception:
        logger.exception("leader lease acquire failed; falling back to follower")
        is_leader = False
    app.state.leader_lease = leader_lease
    app.state.is_scheduler_leader = is_leader
    if is_leader:
        await leader_lease.start_heartbeat(
            on_lost=lambda: _step_down_from_leadership(app)
        )
        logger.info(
            "scheduler leadership acquired (instance=%s)", leader_lease.instance_id
        )
    else:
        _holder = leader_lease.current_holder() or {}
        logger.warning(
            "scheduler leadership held by %s; running as API-only follower "
            "(scheduler/recovery skipped)",
            _holder.get("holder_id", "unknown"),
        )
    # SE0: 孤儿 messages 清理 —— 2026-08-10 PR #290 启用 PRAGMA foreign_keys=ON
    # 之前可能遗留的历史悬挂行(session 不存在但 messages 带其 session_id)。
    # 必须在 backfill_session_events 之前执行 —— 否则 backfill 的 INSERT INTO
    # session_events 触发 FK violation,连锁引发 database is locked(见 PR #1722)。
    # fail-safe,失败仅告警,不阻断启动。
    try:
        from backend.data.session_event_backfill import cleanup_orphan_messages

        _orphan_deleted = cleanup_orphan_messages(db)
        if _orphan_deleted:
            logger.info(
                "清理了 %d 条孤儿消息(session 已不存在)", _orphan_deleted
            )
    except Exception:
        logger.exception("orphan messages cleanup failed (ignored)")
        try:
            db.get_connection().rollback()
        except Exception:
            logger.error("rollback failed after orphan cleanup error", exc_info=True)
    # SE2 (DSH 对标 R2): 存量会话事件回填 —— SE1 之前的会话没有
    # session_events 记录，读取切换（历史从事件投影）前必须补齐。
    # 幂等（有事件即跳过）、fail-safe（失败仅告警，不阻断启动）。
    try:
        from backend.data.session_event_backfill import backfill_session_events

        _backfill = backfill_session_events(db)
        if _backfill["sessions_backfilled"]:
            logger.info(
                "session event backfill: %s sessions / %s events",
                _backfill["sessions_backfilled"],
                _backfill["events_written"],
            )
    except Exception:
        logger.exception("session event backfill failed (ignored)")
        # A3: 显式 rollback 避免未回滚事务在 SQLite WAL 模式下持有 RESERVED 锁，
        # 阻塞后续所有数据库操作（database is locked 连锁故障）。
        try:
            db.get_connection().rollback()
        except Exception:
            logger.error("rollback failed after backfill error", exc_info=True)
    # TEC M0.6: 崩溃恢复扫描 — 进程启动时扫描 SQLite 中卡死的 RUNNING 目标，
    # 回退到 PENDING（释放 claim），避免目标因上一次进程崩溃永久无法恢复。
    # fail-safe：任何异常仅告警，不阻断启动。
    try:
        from backend.services.task_recovery import recover_interrupted_goals

        _recovered = recover_interrupted_goals() if is_leader else 0
        if _recovered:
            logger.info("task recovery: restored %d interrupted goal(s) to PENDING", _recovered)
    except Exception:
        logger.exception("task recovery scan failed (ignored)")
    # TEC M0.4: 定时任务认领租约过期的回收（进程崩溃时 _fire 的 finally 不会执行）。
    try:
        from backend.services.task_recovery import recover_interrupted_scheduled_tasks

        _recovered_tasks = recover_interrupted_scheduled_tasks() if is_leader else 0
        if _recovered_tasks:
            logger.info(
                "task recovery: released %d expired scheduled task claim(s)",
                _recovered_tasks,
            )
    except Exception:
        logger.exception("scheduled task claim recovery failed (ignored)")
    # Phase 1: occurrence 槽位账本崩溃恢复 —— running 滞留 >15min 置 unknown
    # （at-most-once 语义下不再重跑）。fail-safe：异常仅告警。
    try:
        from backend.services.task_recovery import recover_interrupted_occurrences

        _recovered_occurrences = recover_interrupted_occurrences() if is_leader else 0
        if _recovered_occurrences:
            logger.info(
                "task recovery: marked %d stale occurrence slot(s) as unknown",
                _recovered_occurrences,
            )
    except Exception:
        logger.exception("occurrence recovery failed (ignored)")
    # TEC v2 B2: task_run_ledger 中滞留 state='running' 的孤儿行收口为 failed。
    # 进程崩溃时 begin() 已写入但 finish()/fail() 未来得及执行。
    # fail-safe：任何异常仅告警，不阻断启动。
    try:
        from backend.services.task_recovery import recover_orphaned_ledger_runs

        _recovered_runs = recover_orphaned_ledger_runs() if is_leader else 0
        if _recovered_runs:
            logger.info(
                "task recovery: marked %d orphaned ledger run(s) as failed",
                _recovered_runs,
            )
    except Exception:
        logger.exception("ledger orphan recovery failed (ignored)")
    # v36: 后台作业重启对账 —— JobRegistry 持久化的活跃作业若超过 120s
    # 无更新，标记 lost 并推送通知（不再静默消失）。所有实例执行（多实例
    # 下依赖 updated_at 新鲜度避免误伤存活实例）。
    try:
        from backend.services.task_recovery import recover_lost_background_jobs

        _lost_jobs = recover_lost_background_jobs()
        if _lost_jobs:
            logger.info(
                "task recovery: marked %d background job(s) as lost", _lost_jobs
            )
    except Exception:
        logger.exception("background job lost recovery failed (ignored)")
    # M7 (2026-12-04): 孤儿 lane 对账 —— 进程崩溃后 SQLite 里的 RUNNING lane
    # 心跳超时，启动期置 failed 并标其所属 run 为 interrupted。
    # P2-T (2026-12-16): 可续跑任务走持久化任务板有界自动续跑（默认 2 次，
    # env SAGE_ORCH_MAX_RESUME_ATTEMPTS，0=关闭）；超限任务等人工 rerun。
    # fail-safe：任何异常仅告警，不阻断启动。
    try:
        from backend.orchestration.lane_recovery import reconcile_orphaned_lanes

        _recovery_result = reconcile_orphaned_lanes() if is_leader else None
        if _recovery_result is not None and _recovery_result.orphaned_lane_ids:
            logger.warning(
                "孤儿 lane 对账：%d lane(s) → failed, %d run(s) → interrupted, "
                "%d task(s) → 自动续跑, %d task(s) → 续跑耗尽",
                len(_recovery_result.orphaned_lane_ids),
                len(_recovery_result.interrupted_run_ids),
                len(_recovery_result.resumed_task_ids),
                len(_recovery_result.exhausted_task_ids),
            )
    except Exception:
        logger.exception("orphaned lane reconciliation failed (ignored)")
    # Task 4: load builtin seed data if catalog is empty (no network access)
    # fail-safe — must not crash startup if seed parsing or DB write fails
    try:
        from backend.model_catalog.seed import seed_if_empty

        seed_count = seed_if_empty(app.state.catalog_repo)
        if seed_count:
            logger.info("Loaded %d builtin seed records", seed_count)

        # Task 12 (2026-10-28): reconcile endpoint-discovered models into
        # catalog bindings so RoutingEngine has candidates. Idempotent and
        # fail-safe — a bad settings blob or DB hiccup must never block startup.
        try:
            from backend.data.settings_repo import SettingsRepository
            from backend.model_catalog.discovery_ingest import (
                reconcile_endpoint_bindings,
            )

            ingest = reconcile_endpoint_bindings(
                app.state.catalog_repo,
                SettingsRepository(db).get_json("app_settings") or {},
            )
            logger.info(
                "catalog discovery ingest: bound=%s skipped=%s",
                ingest["bound"],
                ingest["skipped"],
            )
        except Exception:
            logger.warning(
                "catalog discovery ingest failed (ignored)", exc_info=True
            )
    except Exception:
        logger.exception("builtin seed failed (ignored)")
    if __name__ == "__main__":
        _elapsed_db = time.monotonic() - _startup_t0
        print(  # noqa: T201
            f"[sage-startup] t={_elapsed_db:.1f}s db.init_db() complete",
            file=sys.stderr,
            flush=True,
        )
    # DB 就绪 = 迁移/回填/种子完成，会话/设置/模型目录路由全部可用（L1）。
    mark_module("database", STATE_READY)
    mark_module("sessions", STATE_READY, {"routes": "mounted"})

    # ---------------------------------------------------------------
    # Task 4 / Gap A — wire memory lifecycle hooks + evolution scheduler.
    # ---------------------------------------------------------------
    from backend.data.settings_repo import SettingsRepository
    from backend.memory.hooks import HookRegistry
    from backend.memory.lifecycle import MemoryLifecycleManager

    class _AsyncSettingsAdapter:
        """Thin async wrapper so MemoryLifecycleManager can ``await``
        ``prefs.get(...)`` — the underlying SettingsRepository is sync."""

        def __init__(self, inner: SettingsRepository) -> None:
            self._inner = inner

        async def get(self, key: str):
            return self._inner.get(key)

    hooks = HookRegistry()
    preferences_repo = _AsyncSettingsAdapter(SettingsRepository(db=db))
    lifecycle = MemoryLifecycleManager(
        memory_manager=get_memory_manager(),
        hooks=hooks,
        preferences_repo=preferences_repo,
        extractor=_build_lifecycle_extractor(),  # Important-3 — LLM-backed facts
    )
    app.state.hooks = hooks
    app.state.lifecycle = lifecycle
    # Gap E (Task 5) — cache the MemoryPort adapter so the by-turn / profile /
    # summary endpoints don't rebuild (and re-init the VectorStore) per request.
    mark_module("memory", STATE_WARMING)
    app.state.memory_port = MemoryAdapter(get_memory_manager())
    mark_module("memory", STATE_READY)
    logger.info("MemoryLifecycleManager 已绑定 HookRegistry")
    if __name__ == "__main__":
        print(  # noqa: T201
            f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s memory-lifecycle wired",
            file=sys.stderr,
            flush=True,
        )

    # Session-end watchdog — every 60s, find sessions whose updated_at
    # is older than 30 min and fire on_session_end.
    async def _fetch_stale_session_ids(cutoff_ts: int) -> List[str]:
        """Return session ids whose ``updated_at`` is older than ``cutoff_ts``.

        Runs the synchronous SQLite SELECT through ``asyncio.to_thread`` so
        the event loop is not stalled by disk I/O. The DB connection is
        acquired lazily *inside* the worker thread (via
        ``db.get_connection``) — this keeps the single-connection / WAL /
        ``check_same_thread=False`` contract intact: only one thread at a
        time holds the connection, and ``sqlite3`` itself serialises its
        internal mutex.
        """
        def _query() -> List[str]:
            with _SQLITE_LOCK:
                conn = db.get_connection()
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id FROM sessions WHERE updated_at < ? LIMIT 50",
                    (cutoff_ts,),
                )
                return [row["id"] for row in cursor.fetchall()]

        return await asyncio.get_event_loop().run_in_executor(None, _query)

    async def _session_watchdog() -> None:
        from datetime import datetime, timedelta, timezone

        while True:
            try:
                await asyncio.sleep(60)
                cutoff_ts = int(
                    (datetime.now(timezone.utc) - timedelta(minutes=30)).timestamp()  # noqa: UP017 — py38: datetime.UTC is 3.11+
                )
                try:
                    stale_ids = await _fetch_stale_session_ids(cutoff_ts)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "session_watchdog: stale-id query failed: %s", exc
                    )
                    continue
                for sid in stale_ids:
                    try:
                        await lifecycle.on_session_end(sid)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "session_watchdog: on_session_end(%s) failed: %s",
                            sid,
                            exc,
                        )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.exception("session_watchdog unexpected error: %s", exc)

    watchdog_task = asyncio.create_task(
        _session_watchdog(), name="session-watchdog"
    )
    app.state.session_watchdog = watchdog_task
    # Test hook: expose the query helper so async-blocking tests can hit it
    # directly without waiting 60 s for the next watchdog tick. Production
    # callers should not depend on this attribute; it is prefixed with ``_``
    # to mark it as internal.
    app.state._watchdog_query_fn = _fetch_stale_session_ids
    logger.info("Session-end watchdog 已启动 (60s 周期)")
    # L15 SecretBox: 历史明文 apiKey 一次性加密回写(Windows DPAPI / macOS keychain /
    # Linux secret-tool)。fail-open — 任何失败保留明文, 不阻塞启动, doctor
    # secret_storage 检查会持续告警。
    from backend.services.secret_box import migrate_plaintext_settings

    try:
        _secret_report = migrate_plaintext_settings()
        if _secret_report.get("encrypted_now"):
            logger.info("SecretBox 迁移完成: %s", _secret_report)
    except Exception:
        logger.exception("SecretBox 迁移失败(保留明文, 不影响启动)")
    if __name__ == "__main__":
        print(  # noqa: T201
            f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s secret-box + watchdog done",
            file=sys.stderr,
            flush=True,
        )

    # S1 (2026-09-06): 会话运行态启动恢复 —— 上次进程被杀时 producer 的
    # finally 写库点没有机会执行，遗留 running 统一收口为 failed（与编排
    # finalize 的 default-failed 语义一致）；suspended 不动（A4 wake 仍在）。
    _stale_runs = (
        SessionRepository().recover_stale_run_states() if is_leader else 0
    )
    if _stale_runs:
        logger.info("启动恢复: %d 个遗留 running 会话已标记为 failed", _stale_runs)

    # O6 (2026-09-08): 编排 run 级启动恢复 —— orch_runs 滞留 running 同样
    # 收口为 failed（此前只有会话级有恢复，run 级永远滞留）。
    from backend.data.orch_run_repo import OrchRunRepository

    _stale_orch_runs = (
        OrchRunRepository().fail_stale_running_runs() if is_leader else 0
    )
    if _stale_orch_runs:
        logger.info("启动恢复: %d 个遗留 running 编排 run 已标记为 failed", _stale_orch_runs)

    # Off-Peak 闲时任务：上次进程被杀时 running 任务滞留，统一收口为 queued
    # 等下次空闲时重新 dispatch。fail-open —— 失败不阻塞启动。
    try:
        from backend.services.off_peak_service import init_off_peak_service

        init_off_peak_service(recover=is_leader)
    except Exception:
        logger.exception("Off-Peak 任务恢复失败(忽略, 不影响启动)")

    # C2 (2026-09-09): 审批决策 run/task 归属解析器注册（依赖反转）——
    # services 层不得 import orchestration（六边形 import 契约），故由
    # 顶层装配注入回查回调；子代理审批决策落库时经它归因 run/task。
    from backend.orchestration.chat_dispatcher import find_dispatcher_for_approval
    from backend.services import permission_gate as _approval_gate

    def _resolve_approval_context(request_id: str):
        dispatcher = find_dispatcher_for_approval(request_id)
        if dispatcher is None:
            return (None, None)
        return (dispatcher.run_id, dispatcher._pending_approvals.get(request_id))

    _approval_gate.set_approval_context_resolver(_resolve_approval_context)

    # PR-3: agents 表种子化 — 用 ensure_default_agents 替代 seed_defaults_if_empty:
    # 首次启动插全量默认集, 已存在的 DB 增量补 writer 等新增默认角色。
    from backend.agents.profiles import ensure_default_agents, validate_profile_tools

    ensure_default_agents()
    # T3 (2026-09-04): 启动期白名单校验 —— profile 引用未注册工具名
    # （改名/拼写漂移）时告警。仅告警不剔除：未注册名对 LLM 本就不可见，
    # 剔除会误伤引用 MCP 等动态工具的自定义 profile。
    validate_profile_tools()
    # CA1 (round9): .sage/agents/*.md 档案文件导入 —— 文件即真相（有差异才
    # upsert；enabled 开关保留 DB 现值）。失败仅告警，绝不阻塞启动。
    try:
        from backend.agents.agents_files import import_agents_from_files

        _agents_import = import_agents_from_files()
        if _agents_import["imported"]:
            logger.info(
                "agents-files: 启动导入 %d 个档案（%s）",
                len(_agents_import["imported"]),
                ", ".join(_agents_import["imported"]),
            )
        if _agents_import["errors"]:
            logger.warning(
                "agents-files: %d 个档案文件解析失败: %s",
                len(_agents_import["errors"]),
                "; ".join(_agents_import["errors"]),
            )
    except Exception as agents_files_exc:  # noqa: BLE001 — 增强面降级
        logger.warning("agents-files: 启动导入失败（忽略）: %s", agents_files_exc)
    if __name__ == "__main__":
        print(  # noqa: T201
            f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s agents-profiles done",
            file=sys.stderr,
            flush=True,
        )

    # I2: chat 流注册表 — 拆分 /chat/stream 为 create + attach,避免 LLM 被调两次
    app.state.streams = StreamRegistry()
    from backend.services.foreground_activity import (
        configure_foreground_activity_probe,
    )

    configure_foreground_activity_probe(
        lambda: app.state.streams.has_active()
    )
    sweeper_task = asyncio.create_task(
        _periodic_stream_sweeper(app.state.streams), name="chat-stream-sweeper"
    )
    logger.info("ChatStreamRegistry 已初始化(后台 sweeper 每 60s 清理孤儿流)")

    # ── Phase 2 (startup perf): 关键路径 —— 只构建 ChatService 所需的依赖 ──
    # Scheduler 仅构造（不 .start()），.start() 移至 _deferred_startup_init
    from pathlib import Path

    user_data_dir = os.environ.get("SAGE_USER_DATA_DIR")
    if user_data_dir:
        store_path = Path(user_data_dir) / "scheduled_tasks.json"
    else:
        store_path = Path("backend/data/scheduled_tasks.json")
    scheduler_service = init_scheduler_service(
        store_path=store_path,
        message_repo=MessageRepository(),
        session_repo=SessionRepository(),
        db=get_database(),
    )
    app.state.scheduler = scheduler_service
    logger.info("SchedulerService 已构造（.start() 延迟到 deferred init）")

    # M1 工具安全加固: 全局审批闸口 — agent 循环 await 审批, 路由解析应答
    from backend.services.permission_gate import init_permission_gate

    app.state.permission_gate = init_permission_gate()
    logger.info("PermissionGate 已初始化（工具审批闸口）")

    # M2 part B: 全局提问闸口 — agent 循环 await 用户应答, 路由解析应答
    from backend.services.question_gate import init_question_gate

    app.state.question_gate = init_question_gate()
    logger.info("QuestionGate 已初始化（AskUserQuestion 提问闸口）")

    # Phase 1 observability: SnapshotStore + EventHub + REST endpoints
    # 2026-09-24 Win7 exit-code-3 诊断: 细粒度 try/except 包裹每一步,
    # 失败时 traceback 直接写 stderr, 确保 Electron 能捕获到精确失败位置.
    try:
        from backend.api import orch_run_control
        from backend.data.orch_context_repo import OrchestrationContextRepository
        from backend.data.orch_events_repo import OrchEventRepository
        from backend.data.orch_task_repo import OrchTaskRepository
        from backend.orchestration.event_hub import EventHub
        from backend.orchestration.snapshot_store import SnapshotStore

        app.state.snapshot_store = SnapshotStore()
        if __name__ == "__main__":
            print(  # noqa: T201
                f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s [diag] SnapshotStore created",
                file=sys.stderr,
                flush=True,
            )

        app.state.orch_event_repository = OrchEventRepository()
        app.state.orch_task_repository = OrchTaskRepository()
        app.state.orch_context_repository = OrchestrationContextRepository()
        if __name__ == "__main__":
            print(  # noqa: T201
                f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s [diag] repos created",
                file=sys.stderr,
                flush=True,
            )

        app.state.event_hub = EventHub(
            event_repository=app.state.orch_event_repository,
            event_applier=app.state.snapshot_store.apply_event,
        )
        if __name__ == "__main__":
            print(  # noqa: T201
                f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s [diag] EventHub created",
                file=sys.stderr,
                flush=True,
            )

        restored_events = await app.state.event_hub.restore_runs()
        if __name__ == "__main__":
            print(  # noqa: T201
                f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s [diag] restore_runs done ({restored_events} events)",
                file=sys.stderr,
                flush=True,
            )

        orch_run_control.configure(
            app.state.snapshot_store,
            app.state.event_hub,
            context_repo=app.state.orch_context_repository,
            task_repo=app.state.orch_task_repository,
        )
        logger.info(
            "Phase 1 observability: SnapshotStore + EventHub + /orch/runs 已就绪，恢复 %s 个事件",
            restored_events,
        )
    except Exception as _obs_err:  # noqa: BLE001 — 诊断: 不得让 observability 失败静默
        import traceback

        print(  # noqa: T201
            f"[sage-startup] FATAL: observability setup failed: {type(_obs_err).__name__}: {_obs_err}",
            file=sys.stderr,
            flush=True,
        )
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        raise
    if __name__ == "__main__":
        print(  # noqa: T201
            f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s observability restored",
            file=sys.stderr,
            flush=True,
        )

    # S7-1 (P7): ChatService 无条件装配 —— runtime 路由复用其 tools 路径,
    # 与 API_MODE 无关 (此前 lifespan 默认 "hex" 恰好让 runtime 可用, 属于
    # 矛盾默认值的巧合而非设计); hex /chat 是否挂载由模块级 API_MODE 决定。
<<<<<<< HEAD
    # Wire the MemoryLifecycleManager into ChatService so run_turn drives
    # set_current_turn (F4 — production caller for source_turn_id).
    # 2026-09-24 Win7 exit-code-3 诊断: try/except 包裹, 失败写 stderr.
=======
    from backend.api.hex_routes import get_chat_service

    # 2026-09 修复: 覆盖工厂此前每个请求都新建 ChatService —— prompt
    # 快照缓存(_system_prompt_snapshots)跨请求永不命中, app.state 上的
    # 单例反而无人使用。注入单例访问器。
    mark_module("memory", STATE_WARMING)
    mark_module("chat_service", STATE_WARMING)
    app.state.chat_service = _build_chat_service()
    mark_module("memory", STATE_READY)
    app.dependency_overrides[get_chat_service] = lambda: app.state.chat_service
    # B1 (P11): MemoryAdapter 全局暴露 —— embedder select API 热重载用。
    # MemoryAdapter 在 _build_chat_service 内构造, 经 ChatService.memory 可达。
    app.state.memory_adapter = getattr(app.state.chat_service, "memory", None)
    # M4: 定时任务 execute 模式装配 —— 把 ChatService 桥接到 APScheduler 后台线程。
    # 任一依赖缺失会降级为 deliver（不阻塞启动）。
    _wire_scheduler_executor(app, main_loop)

    # Off-Peak 闲时任务：把 ChatService 桥接到 dispatch_due_tasks 执行器。
    # 装配时机：必须在 app.state.chat_service 就绪之后。失败不阻塞启动 ——
    # 未装配时执行器为 None，任务会被直接 mark_failed（见 OffPeakService）。
    try:
        from sage_core import Message, Role

        from backend.services.off_peak_service import get_off_peak_service

        _chat_svc = app.state.chat_service

        async def _off_peak_chat_executor(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            """闲时任务执行器。

            ``resume_session=True`` 在目标会话继续对话；否则新建一个独立
            会话执行（设计语义见 ``backend/domain/off_peak.py``），并返回
            实际执行的会话 ID 供任务记录与跳转。
            """
            target_session_id = session_id
            if not resume_session:
                target_session_id = await _chat_svc.create_session(
                    title=f"[闲时] {title}"
                )
            await _chat_svc.run_turn_tracked(
                target_session_id,
                Message(role=Role.USER, content=prompt),
                max_iterations=8,
            )
            return target_session_id

        get_off_peak_service().set_chat_executor(_off_peak_chat_executor)
    except Exception:
        logger.exception("Off-Peak chat executor 装配失败(降级: 任务将直接失败)")

    # M7 (2026-10-21): Harness 自进化埋点装配——工具/技能每次调用写入
    # harness_components 累积 effectiveness 指标（usage_count / success_rate
    # / avg_latency_ms），供 GET /api/v1/harness/components 消费。
    # 装配顺序：必须在 harness_routes 挂载之前（依赖覆盖工厂依赖注入）。
>>>>>>> origin/main
    try:
        from backend.api.hex_routes import get_chat_service

        # 2026-09 修复 (同步 #957): 覆盖工厂此前每请求新建 ChatService ——
        # prompt 快照缓存跨请求永不命中。注入单例访问器。
        if __name__ == "__main__":
            print(  # noqa: T201
                f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s [diag] building ChatService...",
                file=sys.stderr,
                flush=True,
            )

        mark_module("chat_service", STATE_WARMING)
        app.state.chat_service = _build_chat_service(
            lifecycle=lifecycle, memory_port=app.state.memory_port
        )
        app.dependency_overrides[get_chat_service] = lambda: app.state.chat_service
        # B1 (P11): MemoryAdapter 全局暴露 —— embedder select API 热重载用。
        # MemoryAdapter 在 _build_chat_service 内构造, 经 ChatService.memory 可达。
        app.state.memory_adapter = getattr(app.state.chat_service, "memory", None)
        # M4: 定时任务 execute 模式装配 —— 把 ChatService 桥接到 APScheduler 后台线程。
        # 任一依赖缺失会降级为 deliver（不阻塞启动）。
        _wire_scheduler_executor(app, main_loop)
        # M7 (2026-10-21): Harness 自进化埋点装配——工具/技能每次调用写入
        # harness_components 累积 effectiveness 指标（usage_count / success_rate
        # / avg_latency_ms），供 GET /api/v1/harness/components 消费。
        # 装配顺序：必须在 harness_routes 挂载之前（依赖覆盖工厂依赖注入）。
        try:
            from backend.adapters.out.harness import SqliteHarnessAdapter
            from backend.application.services.harness_recorder import (
                HarnessRecorder,
                install_recorder,
            )
            from backend.application.services.harness_service import HarnessService

            install_recorder(HarnessRecorder(HarnessService(SqliteHarnessAdapter())))
            logger.info("harness recorder 已装配（工具/技能 effectiveness 埋点）")
        except Exception as exc:  # noqa: BLE001 — 埋点装配失败不得阻塞启动
            logger.warning("harness recorder 装配失败（埋点变 no-op）: %s", exc)
        # Phase 2: 后台构建标签共现图谱（daemon thread，不阻塞启动）
        # build-then-swap 模式：图谱未完成前 retrieve() 走 2 路（keyword+vector），
        # 完成后自动升级为 3 路（keyword+vector+tag_graph）。
        if app.state.memory_adapter is not None:
            try:
                from backend.memory.tag_graph import build_tag_graph_async

                build_tag_graph_async(
                    app.state.memory_adapter.memory_manager.episodic,
                    app.state.memory_adapter.memory_manager.semantic,
                )
            except Exception as exc:  # noqa: BLE001 — 图谱构建失败不阻塞启动
                logger.warning("[tag_graph] 异步构建触发失败: %s", exc)
        logger.info(
            "ChatService 已装配 (runtime 与 hex /chat 共享); API_MODE=%s (路由挂载见模块级常量)",
            API_MODE,
        )
    except Exception as _cs_err:  # noqa: BLE001 — 诊断: 不得让 ChatService 失败静默
        mark_module("chat_service", STATE_FAILED, {"detail": str(_cs_err)})
        import traceback

        print(  # noqa: T201
            f"[sage-startup] FATAL: ChatService setup failed: {type(_cs_err).__name__}: {_cs_err}",
            file=sys.stderr,
            flush=True,
        )
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        raise

    # Off-Peak 闲时任务：把 ChatService 桥接到 dispatch_due_tasks 执行器。
    # 装配时机：必须在 app.state.chat_service 就绪之后。失败不阻塞启动 ——
    # 未装配时执行器为 None，任务会被直接 mark_failed（见 OffPeakService）。
    try:
        from sage_core import Message, Role

        from backend.services.off_peak_service import get_off_peak_service

        _chat_svc = app.state.chat_service

        async def _off_peak_chat_executor(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            """闲时任务执行器。

            ``resume_session=True`` 在目标会话继续对话；否则新建一个独立
            会话执行（设计语义见 ``backend/domain/off_peak.py``），并返回
            实际执行的会话 ID 供任务记录与跳转。
            """
            target_session_id = session_id
            if not resume_session:
                target_session_id = await _chat_svc.create_session(
                    title=f"[闲时] {title}"
                )
            await _chat_svc.run_turn_tracked(
                target_session_id,
                Message(role=Role.USER, content=prompt),
                max_iterations=8,
            )
            return target_session_id

        get_off_peak_service().set_chat_executor(_off_peak_chat_executor)
    except Exception:
        logger.exception("Off-Peak chat executor 装配失败(降级: 任务将直接失败)")

    mark_module("chat_service", STATE_READY)
    _mark_llm_configured()
    if __name__ == "__main__":
        print(  # noqa: T201
            f"[sage-startup] t={time.monotonic() - _startup_t0:.1f}s ChatService assembled",
            file=sys.stderr,
            flush=True,
        )
    # 浏览器一次性目录的启动兜底清扫（与下方 _shutdown_browser_sessions 对称）：
    # 进程被硬杀时 shutdown 钩子不会执行，遗留目录靠下次启动按 mtime 回收。
    # 2026-09-24 Win7 诊断: 清扫失败不得阻塞启动.
    try:
        _startup_browser_temp_sweep()
    except Exception:  # noqa: BLE001
        logger.warning("browser temp sweep failed (ignored)", exc_info=True)

    # worktree 模式 (2026-09-18): 启动对账——登记为 active 但目录已被外部
    # 删除的会话 worktree → 标 discarded + prune 主仓 + 悬空绑定退回主仓。
    try:
        from backend.api.worktree_routes import sweep_registered_worktrees

        swept = sweep_registered_worktrees(get_database().get_connection())
        if swept:
            logger.info("worktree 对账: 处理 %d 条失效登记", swept)
    except Exception:  # noqa: BLE001 — 对账失败不得阻塞启动
        logger.warning("worktree 对账失败（忽略）", exc_info=True)

    # ── Phase 2 (startup perf): 非关键服务延迟初始化 ──
    # 启动后台任务：server 已开始接受请求后在后台完成剩余服务初始化
    _deferred_task = asyncio.create_task(
        _deferred_startup_init(app, main_loop, scheduler_service, hooks=hooks),
        name="deferred-startup-init",
    )
    # 2026-11-26: 端点健康探测（仅 degraded/failed 端点，不消耗 token）。
    app.state.endpoint_probe_task = start_endpoint_probe_task()

    if __name__ == "__main__":
        _elapsed_lifespan = time.monotonic() - _startup_t0
        print(  # noqa: T201
            f"[sage-startup] t={_elapsed_lifespan:.1f}s lifespan startup complete (before yield)",
            file=sys.stderr,
            flush=True,
        )

    yield

    # ── Phase 2 (startup perf): 取消延迟初始化任务 ──
    _deferred_task.cancel()
    with suppress(asyncio.CancelledError):
        await _deferred_task
    _endpoint_probe_task = getattr(app.state, "endpoint_probe_task", None)
    if _endpoint_probe_task is not None:
        _endpoint_probe_task.cancel()
        with suppress(asyncio.CancelledError):
            await _endpoint_probe_task
    # Progressive readiness：deferred 内创建的 MCP 状态观察任务独立于
    # deferred 本身，shutdown 时显式取消（避免遗留轮询）。
    _mcp_status_task = getattr(app.state, "mcp_status_task", None)
    if _mcp_status_task is not None:
        _mcp_status_task.cancel()
        with suppress(asyncio.CancelledError):
            await _mcp_status_task

    # 关闭时清理
    # Round 6 / Round 16: 统一停止网关轮询线程（daemon 兜底，显式停更干净）
    _gateway_supervisor = getattr(app.state, "gateway_supervisor", None)
    if _gateway_supervisor is not None:
        with suppress(Exception):
            _gateway_supervisor.stop_all()
    _shutdown_bash_sessions()
    _shutdown_browser_sessions()
    _shutdown_repl_cleanups()
    _shutdown_plugin_hosts()
    # Arena：停观测泵 + 关账号池 SQLite 连接（best-effort，见 arena_routes）
    try:
        from backend.api.arena_routes import shutdown_arena_services

        shutdown_arena_services()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.debug("arena shutdown cleanup failed: %s", exc)
    sweeper_task.cancel()
    with suppress(asyncio.CancelledError, Exception):  # noqa: BLE001
        await sweeper_task
    # 取消所有残留的 producer task
    if hasattr(app.state, "streams") and app.state.streams is not None:
        for entry in list(app.state.streams._entries.values()):
            if entry.task is not None and not entry.task.done():
                entry.task.cancel()

    # Phase 8: stop APScheduler cleanly so jobs do not fire after shutdown
    if hasattr(app.state, "scheduler") and app.state.scheduler is not None:
        app.state.scheduler.shutdown()

    # Phase 3: leader lease —— 取消 follower watcher、停心跳并立即释放租约，
    # 其它实例无需等满 TTL 即可接管。
    _leader_watch_task = getattr(app.state, "leader_watch_task", None)
    if _leader_watch_task is not None:
        _leader_watch_task.cancel()
        with suppress(asyncio.CancelledError):
            await _leader_watch_task
    _leader_lease = getattr(app.state, "leader_lease", None)
    if _leader_lease is not None:
        await _leader_lease.stop()

    # Phase 8b: stop todo reminder scheduler
    if (
        hasattr(app.state, "todo_reminder_scheduler")
        and app.state.todo_reminder_scheduler is not None
    ):
        try:
            app.state.todo_reminder_scheduler.stop()
        except Exception as exc:  # noqa: BLE001 — shutdown must not raise
            logger.warning("TodoReminderScheduler stop failed: %s", exc)

    # Phase 8c: cancel pending title backfill
    if hasattr(app.state, "title_backfill") and app.state.title_backfill is not None:
        try:
            await app.state.title_backfill.stop()
        except Exception as exc:  # noqa: BLE001 — shutdown must not raise
            logger.warning("TitleBackfill stop failed: %s", exc)

    # Zotero 启动期后台同步任务：未跑完就取消（shutdown 不得挂起）
    zotero_sync_task = getattr(app.state, "zotero_sync_task", None)
    if zotero_sync_task is not None and not zotero_sync_task.done():
        zotero_sync_task.cancel()

    wiki_queue_task = getattr(app.state, "wiki_queue_task", None)
    if wiki_queue_task is not None and not wiki_queue_task.done():
        wiki_queue_task.cancel()

    # M1/M2 审批/提问闸口：关闭时重置全局单例。否则 TestClient（或多次
    # lifespan 启停）之后 `_global_gate` 残留装配——后续 agent 循环对
    # EXECUTE 工具调用会把审批挂起直到 300s 超时，测试间互相污染。
    # （对齐上面 scheduler / HeartbeatMonitor 的 shutdown 清理模式。）
    try:
        from backend.services.permission_gate import reset_permission_gate
        from backend.services.question_gate import reset_question_gate

        reset_permission_gate()
        reset_question_gate()
        logger.info("PermissionGate / QuestionGate 单例已清理")
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("PermissionGate/QuestionGate reset failed: %s", exc)

    # A4: stop WakeScheduler before tearing down chat services
    if hasattr(app.state, "wake_scheduler") and app.state.wake_scheduler is not None:
        await app.state.wake_scheduler.stop()

    # 记忆提取：优雅排空在途提取（best-effort，超时 5s 丢弃）
    try:
        from backend.memory.async_extractor import get_memory_extraction_queue

        await get_memory_extraction_queue().drain(timeout=5.0)
        get_memory_extraction_queue().stop()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("MemoryExtractionQueue shutdown failed: %s", exc)

    # ReviewQueue worker uses a daemon thread; stop it explicitly so shutdown
    # does not leave an active worker behind during orderly application exit.
    try:
        from backend.skills.review_queue import get_review_queue

        get_review_queue().stop()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("ReviewQueue shutdown failed: %s", exc)

    # Phase 2: stop HeartbeatMonitor background task
    if hasattr(app.state, "heartbeat_monitor") and app.state.heartbeat_monitor is not None:
        await app.state.heartbeat_monitor.stop()
        logger.info("HeartbeatMonitor 已停止")

    # Stop the bounded DNS resolver without waiting for uninterruptible
    # getaddrinfo worker threads; cancellation cannot stop those OS calls.
    try:
        from backend.api.llm_proxy_routes import shutdown_dns_executor

        shutdown_dns_executor()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("LLM proxy DNS executor shutdown failed: %s", exc)

    # M3: stop MCP server subprocesses held by the global pool
    try:
        from backend.mcp import shutdown_mcp_clients

        shutdown_mcp_clients()
    except Exception as exc:  # noqa: BLE001 — shutdown must not raise
        logger.warning("MCP client shutdown failed: %s", exc)

    # Task 4 / Gap A — stop the session-end watchdog so its 60 s
    # asyncio.sleep loop doesn't outlive the process.
    if hasattr(app.state, "session_watchdog") and app.state.session_watchdog is not None:
        app.state.session_watchdog.cancel()
        with suppress(asyncio.CancelledError, Exception):  # noqa: BLE001
            await app.state.session_watchdog
        logger.info("Session-end watchdog 已停止")


async def _periodic_stream_sweeper(registry: StreamRegistry, interval_s: float = 60.0) -> None:
    """每 60s 清理一次孤儿流(创建后 5 分钟仍未 done/failed 的)。"""
    try:
        while True:
            await asyncio.sleep(interval_s)
            removed = await registry.sweep_expired(max_age_seconds=300.0)
            if removed:
                logger.info("chat-stream sweeper removed %d stale streams", removed)
    except asyncio.CancelledError:
        return


# 创建 FastAPI 应用
app = FastAPI(
    title="Sage API",
    description="记忆型 AI 桌面助手后端 API",
    version="0.1.1",
    lifespan=lifespan,
)


#: 请求体校验失败时必须隐藏输入值的路由 → 固定非敏感错误体。
#:
#: 这些路径的 body 携带凭据或敏感设置；FastAPI 默认 422 会把
#: ``exc.errors()`` 里的 ``input`` 原样回显（含明文 cookie / token / 设置值），
#: 因此在这条边界上换成不含任何输入值的定值响应。
_SILENT_VALIDATION_RESPONSES: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("PUT", "/api/v1/settings"): {
        "detail": {
            "type": "invalid_settings_payload",
            "message": "设置内容无效，请检查字段格式",
        }
    },
    ("POST", "/api/v1/web-access/credentials/cookie"): {
        "ok": False,
        "error": "invalid_cookie_credential",
    },
    ("POST", "/api/v1/web-access/credentials/header"): {
        "ok": False,
        "error": "invalid_header_credential",
    },
}


@app.exception_handler(RequestValidationError)
async def settings_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Prevent Pydantic input values from leaking on sensitive request bodies.

    FastAPI's default validation response includes ``exc.errors()``.  That
    structure can contain the rejected input value, so this handler replaces
    it with a fixed, non-sensitive body only for routes whose payload carries
    credentials or settings; every other route keeps FastAPI's default
    validation behavior.
    """
    fixed_content = _SILENT_VALIDATION_RESPONSES.get(
        (request.method, request.url.path.rstrip("/"))
    )
    if fixed_content is not None:
        # settings PUT: 额外提取字段路径以对齐 legacy_routes.py handler 的
        # ``field`` 键约定 (test_put_settings_prevalidation_error_is_fixed_and_non_echoing
        # 断言 detail 必须含 ``field``). 字段路径形如 ('body', 'endpoints', 0, 'protocol')
        # → join 成 "endpoints.0.protocol".
        if request.method == "PUT" and request.url.path.rstrip("/") == "/api/v1/settings":
            field = "value"
            try:
                errors = exc.errors()
                if errors:
                    loc = errors[0].get("loc", ())
                    parts = [str(p) for p in loc if p != "body"]
                    if parts:
                        field = ".".join(parts)
            except Exception:  # noqa: BLE001 — Pydantic v1/v2 errors() 形态差异, 失败回退 "value"
                field = "value"
            fixed_content = {**fixed_content}
            fixed_content["detail"] = {**fixed_content.get("detail", {}), "field": field}
        return JSONResponse(status_code=422, content=fixed_content)
    from fastapi.exception_handlers import request_validation_exception_handler

    return await request_validation_exception_handler(request, exc)


# 配置 CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_ALLOWED_CORS_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Sage-Local-Authorization", "X-Request-ID"],
)

# 技能导入走 multipart, 业务层的 10MB 校验在 ``UploadFile`` 已经把 body 落盘之后
# 才执行, 中间件提前拦一道。limit = 业务上限 10MB + 2MB multipart overhead。
# 放在 LocalAuth 之前(add_middleware 是 prepend, 早加 = 外层), 保证 401 先于 413。
app.add_middleware(
    MaxRequestBodyMiddleware,
    limits={
        "/api/v1/skills/import": 12 * 1024 * 1024,
        "/api/v1/skills/import-directory": 12 * 1024 * 1024,
        # Browser-extension bridge.  Pairing/poll/detach are small and are
        # public to LocalAuthMiddleware, so cap them before Pydantic parses
        # the body.  Command results may carry screenshots (8 MiB protocol
        # cap + JSON envelope); session snapshots are capped at 500 cookies
        # + 50 origins by the service layer.
        "/api/v1/web-access/extension/pair": 64 * 1024,
        "/api/v1/web-access/extension/poll": 64 * 1024,
        "/api/v1/web-access/extension/detach": 16 * 1024,
        "/api/v1/web-access/extension/result": 9 * 1024 * 1024,
        "/api/v1/web-access/extension/sync-session": 2 * 1024 * 1024,
    },
)

# Local capability enforcement runs as a pure ASGI middleware (not
# BaseHTTPMiddleware) so it does not add per-request task-group/stream overhead
# to the event loop; see LocalAuthMiddleware's docstring for the measurement.
app.add_middleware(LocalAuthMiddleware)


@app.middleware("http")
async def add_request_id_header(request: Request, call_next):
    """为每个响应添加 x-request-id header（与 handler 共享同一 ID）。"""
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    return response


# S7-1 (P7): API_MODE 单一读取点。此前 lifespan (默认 "hex") 与路由挂载
# (默认 "legacy") 各读各的环境变量, 默认部署会装配 ChatService 却从不挂载
# hex 路由。现在: ChatService 无条件装配 (runtime 依赖), 本常量只决定
# hex /chat 是否挂载; 缺省 "legacy" 保持现行 wire 行为不变。
API_MODE = os.environ.get("API_MODE", "legacy").lower()

# 路由装配（P2 双轨）。缺省 API_MODE=legacy（见上方常量）：
# - API_MODE=legacy（默认）：仅注册 legacy。
# - API_MODE=hex（需显式设置）：先注册 hex（/chat 走 ChatService），
#   再注册 legacy（/sessions、/memory、/evolution、/interrupt）。
#   FastAPI 按注册顺序匹配——hex 的 /chat 优先命中，其余走 legacy。
# 通用 LLM 代理（/api/v1/llm/*）在两种模式下都注册 — 浏览器到 LLM 的
# 测试连接 / 拉取模型调用都走它，与 API_MODE 无关（见 llm_proxy_routes.py）。
# PG-A1 GREEN-2 的"临时切 legacy"已于 S7-1 (P7) 收口为单一读取点;
# 缺省仍为 "legacy", hex 的 /sessions 端点已随 ChatService DI 装配可安全启用
# (显式 API_MODE=hex 时)。
app.include_router(llm_proxy_router, prefix="/api/v1")
app.include_router(theme_router, prefix="/api/v1/theme")
app.include_router(office_router, prefix="/api/v1")
app.include_router(office_generate_router, prefix="/api/v1")
# 演示文稿：SVG/ppt-master 项目 -> 原生可编辑 PPTX（/api/v1/presentation/*）
app.include_router(presentation_router, prefix="/api/v1")
# 规则管理（P3）：/api/v1/rules/{groups,rules,extract,audit,check-conflicts,export,import}
app.include_router(rules_router, prefix="/api/v1")
# 本地 OCR：/api/v1/ocr/capabilities + /api/v1/ocr/image
app.include_router(ocr_router, prefix="/api/v1")
# MinerU 文档解析服务状态：/api/v1/mineru/status（只回 hasApiKey 布尔）
app.include_router(mineru_router, prefix="/api/v1")
# Office 隔离式清理 (staging quarantine): plan/run/report/restore 四端点。
# 有意不注册 purge —— 永久删除仍只保留 CLI 三重门禁（见模块 docstring）。
app.include_router(office_quarantine_router, prefix="/api/v1")
from backend.api.gateway_routes import router as gateway_router

app.include_router(gateway_router, prefix="/api/v1")
register_office_exception_handlers(app)
app.include_router(workspace_router, prefix="/api/v1")
# 默认工作区决策链 (2026-10-29): /api/v1/workspace/{default,preference,migrate}
app.include_router(workspace_default_router, prefix="/api/v1")
# ZCode-inspired: /api/v1/git/status?path=<workspace> 侧边栏 Git 状态面板
app.include_router(git_status_router, prefix="/api/v1")
# 会话级 worktree 模式 (2026-09-18): /api/v1/sessions/{id}/worktree[...]
app.include_router(worktree_router, prefix="/api/v1")
# 项目模块 P1 (2026-09-13): /api/v1/projects 最近项目注册表 + 项目内会话
app.include_router(project_router, prefix="/api/v1")
# 文件引用 P5 (2026-11-05): /api/v1/projects/{id}/references + /scan
app.include_router(project_reference_router, prefix="/api/v1")
# AI 增强 M1 (2026-10-12): /api/v1/projects/{id}/ai/decompose-tasks/*
app.include_router(project_ai_router, prefix="/api/v1")
# 项目规程 (2026-10-31): /api/v1/playbooks/* 与 /api/v1/projects/{id}/playbook/*
app.include_router(playbook_router, prefix="/api/v1")
# 规则中心 M3 (2026-11-07): /api/v1/projects/{id}/rules[/effective]（只读聚合）
app.include_router(project_rules_router, prefix="/api/v1")
# 规则中心 M6 (2026-11-07): /api/v1/projects/{id}/rules/export 与 /api/v1/rules/import/*
app.include_router(rules_import_router, prefix="/api/v1")
# M1 工具安全加固: /api/v1/permissions/{pending, <id>/answer}
app.include_router(permission_router, prefix="/api/v1")
app.include_router(web_access_router, prefix="/api/v1")
# Web 兼容诊断端点: /api/v1/web/compat, /api/v1/web/open-browser
app.include_router(web_compat_router, prefix="/api/v1")
# 浏览器多账号: /api/v1/browser-accounts[/{id}, /switch, /login]
app.include_router(browser_account_router, prefix="/api/v1")
# M3 受控浏览器控制面: /api/v1/browser/control[/{session_id}]
app.include_router(browser_use_router, prefix="/api/v1")
# 外部日常浏览器扩展桥: /api/v1/web-access/{extension,browser-extension}/*
app.include_router(browser_extension_router, prefix="/api/v1")
# M6 生态扩展 Phase 1: /api/v1/hooks/builtins 内置钩子元数据 (设置页"推荐 Hook")
app.include_router(hooks_router, prefix="/api/v1")
# M2 part B: /api/v1/questions/{pending, <id>/answer}（AskUserQuestion）
app.include_router(question_router, prefix="/api/v1")
app.include_router(build_orchestration_router(), prefix="/api/v1")
# 2026-12-03 M2: 事实账本（Fact Ledger）REST 端点
app.include_router(orchestration_facts_router, prefix="/api/v1")
# Phase 1 observability: run snapshot + NDJSON event stream
from backend.api.orch_run_control import router as orch_run_router

app.include_router(orch_run_router, prefix="/api/v1")
# M11: 跨平台 SSE 进度推送（Web / 远程客户端不再依赖 Electron IPC）
app.include_router(orchestration_events_router, prefix="/api/v1")
app.include_router(wiki_router, prefix="/api/v1")
# M6 生态扩展: 用量/成本面板 (内存态 tracker, 与 API_MODE 无关)
app.include_router(usage_router, prefix="/api/v1")
# U18: HTML 会话导出 (POST /sessions/{id}/export, 与 API_MODE 无关)
app.include_router(export_router, prefix="/api/v1")
# R19-C/D: 系统维护 (备份清单/手动备份/记忆导出, 与 API_MODE 无关)
app.include_router(system_router, prefix="/api/v1")
# R27-A: Prompt 模板库 CRUD (与 API_MODE 无关)
app.include_router(prompt_router, prefix="/api/v1")
# Artifacts 面板: /sessions/{id}/artifacts (list / content / reveal)
app.include_router(artifact_router, prefix="/api/v1")
# Harness 自进化: /api/v1/harness/* (组件注册表 + effectiveness 可观测性)
app.include_router(harness_router, prefix="/api/v1")
# 闲时延迟执行: /api/v1/idle/activity + /idle/status
from backend.api.autonomous_goals_router import idle_router

app.include_router(idle_router, prefix="/api/v1")

# 闲时自主目标执行系统: /api/v1/goals/*
from backend.api.autonomous_goals_router import router as autonomous_goals_router

app.include_router(autonomous_goals_router, prefix="/api/v1")

# P1-3.7 (UI 优化方案 2026-09-13): 全局搜索 /api/v1/search/global
from backend.api.search_routes import router as search_router

app.include_router(search_router, prefix="/api/v1")

# Workspace MCP Server 管理端点: /api/v1/remote-mcp/*（受 local_auth 保护；
# MCP 监听器本身在独立端口 127.0.0.1:8767，默认关闭）
from backend.remote_mcp.admin_routes import router as remote_mcp_router  # noqa: E402

app.include_router(remote_mcp_router, prefix="/api/v1")

# Update system: /api/v1/updates/{latest, history, channels}
app.include_router(updates_router_module.router, prefix="/api/v1")

# 本地开发环境助手: /api/v1/runtime/{probe, diagnose, exec}
# 复用 ChatService.tools 路径, runtime_exec 自动走 PermissionEnforcer 审批
# (与 BashTool 同等门禁), 见 docs/plans/2026-09-04_local-development-assistant.md
app.include_router(runtime_router, prefix="/api/v1")

# L8 PR-A (2026-09-09): Prometheus /metrics 端点从 hex_routes 抽出,
# 无条件挂载, 与 API_MODE 解耦 (历史仅 API_MODE=hex 时挂载, 默认 legacy 模式下
# /api/v1/metrics 不存在, Grafana 无法直接接入)。
from backend.api.metrics_routes import router as metrics_router

app.include_router(metrics_router, prefix="/api/v1")

if API_MODE == "hex":
    app.include_router(hex_router, prefix="/api/v1")
    app.include_router(legacy_router, prefix="/api/v1")
elif API_MODE == "legacy":
    app.include_router(legacy_router, prefix="/api/v1")
else:
    raise ValueError(f"API_MODE must be 'hex' or 'legacy', got: {API_MODE!r}")

# B1 (P11): 记忆嵌入器状态/切换 API (与 API_MODE 解耦, 挂在 legacy 命名空间)
app.include_router(embedder_router, prefix="/api/v1")

# Phase 8: scheduled tasks — mounted for both API modes (independent feature)
app.include_router(build_scheduled_router(get_scheduler_service), prefix="/api/v1")

# 2026-11-06 Phase 3: 后台 shell 列表 + 输出流（NDJSON）
app.include_router(shell_router, prefix="/api/v1")

# 后台作业统一注册表只读视图（JobRegistry）
app.include_router(jobs_router, prefix="/api/v1")

# 任务系统健康聚合视图（批次 2E-X3：各域 running/queued/stalled/lost 计数）
app.include_router(tasks_health_router, prefix="/api/v1")

# 2026-11-05: 会话唤醒 REST（A4 Suspend-Resume 的非 LLM 入口）。
# 与 LLM 工具 wake_session_at 共用 WakeStore 单一事实源。
app.include_router(build_wake_router(get_chat_service), prefix="/api/v1")

# Todo personal task management
app.include_router(build_todo_router(get_todo_service), prefix="/api/v1")

# Worklog —— 「当天做了什么」的持久化（P2 工作日志捕获子系统）
app.include_router(build_worklog_router(get_worklog_service), prefix="/api/v1")

# Report —— 日报 / 周报生成与存档（P3）
app.include_router(
    build_report_router(get_report_service, get_worklog_service), prefix="/api/v1"
)

app.include_router(build_asr_router(), prefix="/api/v1")

# M3: MCP multi-server management (status / servers CRUD)
app.include_router(mcp_router, prefix="/api/v1")

# Zotero: read-only library access for settings UI (status / search / items / collections)
app.include_router(zotero_router, prefix="/api/v1/zotero")

# Zotero 同步控制路由：sync 与 sync-status（并发锁 + 启动增量）
app.include_router(zotero_sync_router, prefix="/api/v1/zotero")

# LLM trace diagnostic preview (settings page card)
app.include_router(diagnostic_router, prefix="/api/v1")

# 用户反馈系统：双向会话(用户发起 + 管理员回复)
app.include_router(feedback_router, prefix="/api/v1")

# Multimodal: media file serving + chat attachment upload
app.include_router(media_router, prefix="/api/v1")
app.include_router(chat_attachment_router, prefix="/api/v1")

# Model catalog: candidate review, overrides, snapshot import/export, OpenRouter sync
app.include_router(build_model_catalog_router(), prefix="/api/v1/model-catalog")
app.include_router(endpoint_health_router, prefix="/api/v1")

# Smart model routing: POST /api/v1/routing/route
from backend.api.routing_routes import build_router as build_routing_router

app.include_router(build_routing_router())

# Arena automation: account pool management (feature-flagged via arena_automation.yaml)
from backend.api.arena_routes import router as arena_router

app.include_router(arena_router)

# Design studio: /api/v1/design/{systems,templates,projects,...}
from backend.api.v1.design_routes import router as design_router

app.include_router(design_router, prefix="/api/v1")

# Plugins: /api/v1/plugins/{status,invoke,install,...}
app.include_router(plugin_router, prefix="/api/v1")

# Design resources: /api/v1/design/{outline,projects/:id/chart,source/preview}
from backend.api.v1.design_resources_routes import (
    router as design_resources_router,
)

app.include_router(design_resources_router, prefix="/api/v1")

# Design progress: /api/v1/design/projects/:id/progress[/stream]
from backend.api.v1.design_progress_routes import (
    router as design_progress_router,
)

app.include_router(design_progress_router, prefix="/api/v1")

# Research projects: /api/v1/research-projects (CRUD + 阶段推进)
# 仓储按请求惰性构建，避免导入 backend.main 时即建库（xdist 并发建默认库会 database is locked）
from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository


def _research_repo() -> ResearchProjectRepository:
    repo = ResearchProjectRepository(get_database())
    repo.ensure_schema()
    return repo


app.include_router(create_research_router(_research_repo))


# Research ideation: /api/v1/research-ideation (选题对话 + RQ Brief)
from backend.research_ideation.router import create_ideation_router
from backend.research_ideation.store import IdeationSessionRepository


def _ideation_repo() -> IdeationSessionRepository:
    repo = IdeationSessionRepository(get_database())
    repo.ensure_schema()
    return repo


def _ideation_agent():
    from backend.orchestration.llm_factory import build_llm_client_from_settings
    from backend.research_ideation.agent import ResearchIdeationAgent

    llm = build_llm_client_from_settings()
    if llm is None:
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
    repo = _ideation_repo()
    return ResearchIdeationAgent(llm, repo)


app.include_router(create_ideation_router(_ideation_repo, _ideation_agent))


# Research writing: /api/v1/research-writing (论文结构化写作)
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.router import create_writing_router
from backend.research_writing.section_writer import SectionWriter
from backend.research_writing.store import WritingSessionRepository


def _writing_repo() -> WritingSessionRepository:
    repo = WritingSessionRepository(get_database())
    repo.ensure_schema()
    return repo


def _outline_agent() -> OutlineArchitect:
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    llm = build_llm_client_from_settings()
    if llm is None:
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
    return OutlineArchitect(llm)


def _section_writer() -> SectionWriter:
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    llm = build_llm_client_from_settings()
    if llm is None:
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")
    return SectionWriter(llm)


app.include_router(
    create_writing_router(
        _writing_repo,
        _ideation_repo,
        _outline_agent,
        section_writer_factory=_section_writer,
    )
)


# Research pipeline / peer review / revision coach:
# - /api/v1/research-pipeline  (9 阶段状态机 + 完整性门禁)
# - /api/v1/peer-review        (4-agent 模拟审稿)
# - /api/v1/revision-coach     (苏格拉底式修订教练)
from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.artifacts import (
    PipelineArtifactRepository,
    SqliteArtifactStore,
)
from backend.research_pipeline.passport_store import (
    ResetBoundaryRepository,
    SqliteResetBoundaryStore,
)
from backend.research_pipeline.router import create_research_pipeline_router
from backend.research_pipeline.store import PipelineStateRepository, SqliteStateStore
from backend.revision_coach.router import create_revision_coach_router


def _pipeline_store() -> SqliteStateStore:
    """流水线状态 SQLite 仓储（按请求惰性建库，避免 import 期建默认库）。"""
    repo = PipelineStateRepository(get_database())
    repo.ensure_schema()
    return SqliteStateStore(repo)


def _pipeline_artifacts_store() -> SqliteArtifactStore:
    """流水线阶段产物 SQLite 仓储（产物链 / handoff 记录）。"""
    repo = PipelineArtifactRepository(get_database())
    repo.ensure_schema()
    return SqliteArtifactStore(repo)


def _pipeline_reset_boundaries_store() -> SqliteResetBoundaryStore:
    """reset-boundary 账本 SQLite 仓储（护照导出 / 续接的审计轨迹）。"""
    repo = ResetBoundaryRepository(get_database())
    repo.ensure_schema()
    return SqliteResetBoundaryStore(repo)


def _pipeline_passport_root() -> Path:
    """护照默认导出根目录：``<数据库所在目录>/research_passports``。"""
    return Path(get_database().db_path).parent / "research_passports"


def _research_llm_call():
    """构造 prompt → text 的异步 LLM 调用，供审稿 / 修订教练 / 完整性检查使用。"""
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    llm = build_llm_client_from_settings()
    if llm is None:
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")

    async def _call(prompt: str) -> str:
        response = await llm.chat(messages=[{"role": "user", "content": prompt}])
        return response.content

    return _call


app.include_router(
    create_research_pipeline_router(
        llm_provider=_research_llm_call,
        store_factory=_pipeline_store,
        artifact_store_factory=_pipeline_artifacts_store,
        reset_boundary_store_factory=_pipeline_reset_boundaries_store,
        passport_root_factory=_pipeline_passport_root,
    )
)
app.include_router(
    create_peer_review_router(
        llm_provider=_research_llm_call,
        artifact_store_factory=_pipeline_artifacts_store,
    )
)
app.include_router(create_revision_coach_router(llm_provider=_research_llm_call))


# Literature runs: /api/v1/literature-runs（文献调研流水线内核的 HTTP 面）
from backend.literature.router import (
    create_literature_router,
    create_literature_sites_router,
)


def _literature_llm_provider():
    """文献 run /auto 端点的 LLM 客户端工厂（未配置 → None → 503）。"""
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    return build_llm_client_from_settings()


app.include_router(create_literature_router(llm_provider=_literature_llm_provider))
app.include_router(create_literature_sites_router())


# Patent line: /api/v1/patent（专利线确定性底座——路由 / 查新门禁 / 交底自检 / 对照表）
from backend.patent.router import create_patent_router

app.include_router(create_patent_router())


# Off-Peak 闲时任务: /api/v1/off-peak
from backend.api.off_peak_router import router as off_peak_router

app.include_router(off_peak_router, prefix="/api/v1")


@app.get("/health/proof")
async def health_proof(request: Request):
    """Return a token-bound proof; the ownership token itself never leaves backend."""
    if not is_ownership_health_valid(request):
        raise HTTPException(status_code=404, detail="Not Found")
    metadata = _build_health_metadata()
    token = os.environ.get("SAGE_BACKEND_OWNERSHIP_TOKEN", "")
    return {
        "status": "ok",
        **metadata,
        "proof": ownership_health_proof(
            token, metadata["buildId"], metadata["generation"], metadata["pid"]
        ),
    }


@app.get("/health")
async def health_check():
    """Return a machine-readable build and process ownership envelope."""
    return {"status": "ok", **_build_health_metadata()}


@app.get("/health/ready")
async def health_ready():
    """Progressive readiness snapshot: per-module warmup state.

    Read-only in-memory view (no IO) so it can be polled alongside /health
    during cold start; see backend/services/startup_status.py for layering.
    """
    return get_startup_status().snapshot()


# ── Web mode: serve static frontend files ────────────────────────────────────
# When SAGE_WEB_MODE=1, mount dist-web/ at "/" so browsers can load the UI.
# The path can be overridden via SAGE_WEB_DIST_PATH for testing / custom layouts.
_WEB_DIST_PATH = Path(
    os.environ.get("SAGE_WEB_DIST_PATH", str(Path(__file__).parent.parent / "dist-web"))
)

if is_web_mode():
    # Windows 注册表可能把 .js 登记为 text/plain，浏览器会按规范拒绝执行
    # <script type="module">；必须先覆盖 MIME 再挂载静态目录，否则整页白屏。
    from backend.api.web_static import register_web_static_mime_types

    register_web_static_mime_types()
    if _WEB_DIST_PATH.exists():
        from fastapi.staticfiles import StaticFiles

        app.mount("/", StaticFiles(directory=str(_WEB_DIST_PATH), html=True), name="web")
        logger.info("Web mode: serving static files from %s", _WEB_DIST_PATH)
    else:
        logger.warning("Web mode enabled but dist-web not found: %s", _WEB_DIST_PATH)


# ── Diagnostic: all module-level imports complete ─────────────────────────
# 2026-09-10: if this line never appears in stderr, the hang is inside the
# import chain. If it appears but uvicorn never starts, the hang is inside
# __main__ or lifespan(). Elapsed time isolates slow imports from slow init.
if __name__ == "__main__":
    _elapsed_imports = time.monotonic() - _startup_t0
    print(  # noqa: T201
        f"[sage-startup] t={_elapsed_imports:.1f}s all module imports complete",
        file=sys.stderr,
        flush=True,
    )


if __name__ == "__main__":
    import uvicorn

    from backend.utils.logging import set_log_timezone, setup_logging

    _elapsed_entry = time.monotonic() - _startup_t0
    print(  # noqa: T201
        f"[sage-startup] t={_elapsed_entry:.1f}s entering __main__",
        file=sys.stderr,
        flush=True,
    )

    port = int(os.environ.get("PYTHON_BACKEND_PORT", "8765"))
    host = backend_host()
    # v2: 把本机后端地址注入环境变量,让 backend.core.legacy.llm_client.LLMConfig
    # 知道走哪个 proxy URL(默认 http://127.0.0.1:8765,所以在大多数情况下是
    # no-op,但允许 dev/CI 通过环境变量覆盖)。
    os.environ.setdefault("BACKEND_URL", f"http://{backend_connect_host()}:{port}")

    # 日志基线修复 #1: 启用 setup_logging()。此前从未被调用,根 logger 保持
    # 默认 WARNING 且无文件 handler → 后端模块 logger.* 的 INFO/DEBUG 全丢。
    # SAGE_LOG_LEVEL 由 Electron 注入(取值 debug/info/warn/error,小写),
    # 需显式映射到大写 LOG_LEVELS key(尤其 warn → WARNING,upper() 会得到 WARN)。
    _LEVEL_MAP = {"debug": "DEBUG", "info": "INFO", "warn": "WARNING", "error": "ERROR"}
    _level = _LEVEL_MAP.get(os.environ.get("SAGE_LOG_LEVEL", "info").lower(), "INFO")
    setup_logging(log_level=_level)

    # 日志时区 (2026-09-17): 从 SAGE_LOG_TIMEZONE env 读取, 应用到 Python logger.
    # 由 Electron main.ts 注入; 默认 'local' (取不到回落到北京时间).
    _log_tz = os.environ.get("SAGE_LOG_TIMEZONE", "local")
    set_log_timezone(_log_tz)

    # uvicorn 0.27 的 uvicorn.error logger 无自带 handlers, 依赖 propagate=True
    # 传播到 uvicorn logger 的 "default" handler (stderr). 但 setup_logging() 已
    # 替换根 logger handlers, 且 Windows 上 Electron 子进程 stderr 捕获依赖
    # 直接 StreamHandler. 显式添加 stderr handler 确保 lifespan 失败的 traceback
    # 一定能到达 stderr → Electron 日志.
    _uv_err = logging.getLogger("uvicorn.error")
    _has_stderr = any(
        isinstance(h, logging.StreamHandler) and h.stream is sys.stderr
        for h in _uv_err.handlers
    )
    if not _has_stderr:
        _stderr_handler = logging.StreamHandler(sys.stderr)
        _stderr_handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        _uv_err.addHandler(_stderr_handler)
    _uv_err.propagate = True  # 保留向 uvicorn logger 传播

    for _name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(_name).setLevel(logging.INFO)

    _elapsed_serve = time.monotonic() - _startup_t0
    print(  # noqa: T201
        f"[sage-startup] t={_elapsed_serve:.1f}s calling uvicorn.run() on {host}:{port}",
        file=sys.stderr,
        flush=True,
    )
<<<<<<< HEAD

    # 2026-09-23 Win7 exit-code-3 诊断：atexit handler 在进程退出时输出诊断
    # 断，帮助确认是 uvicorn.run() 内部退出还是更底层的原因。
    import atexit

    def _exit_diag():
        elapsed = time.monotonic() - _startup_t0
        print(  # noqa: T201
            f"[sage-startup] atexit: pid={os.getpid()} t={elapsed:.1f}s",
            file=sys.stderr,
            flush=True,
        )

    atexit.register(_exit_diag)

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_config=None)
    except SystemExit as exc:
        # uvicorn 在 lifespan 失败时可能调 sys.exit() —— 捕获并写 stderr
        print(  # noqa: T201
            f"[sage-startup] uvicorn SystemExit: code={exc.code}",
            file=sys.stderr,
            flush=True,
        )
        raise
    except BaseException as exc:
        # 兜底：任何 Python 级异常都写 stderr，确保 Electron 能捕获到
        import traceback

        print(  # noqa: T201
            f"[sage-startup] uvicorn crashed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        raise
=======
    uvicorn.run(app, host=host, port=port, log_config=None)
>>>>>>> origin/main
