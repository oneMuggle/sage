"""M2: ``agent(background=True)`` —— 后台子代理调度与完成通知。

从 ``AgentTool`` 拆出（保持 agent_tool.py < 800 行棘轮）：

- 后台任务登记（``_BACKGROUND_TASKS``）与每 stream 在飞计数；
- 完成/失败/取消时**先落交付账本**（``agent_deliveries``，write-ahead），
  再经主 agent 的 ``inject_system_note`` 把结果注入下一迭代边界；
  注入被接受后由 drain 回执标记 delivered，窗口关闭/进程重启的 pending
  记录由下一次会话轮次补达；
- 主 agent 默认从活跃聊天流注册表（``chat_stream_state._ACTIVE_STREAMS``）
  解析，测试可注入 resolver。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import suppress
from typing import Any, Callable, Dict, Optional

from backend.domain.job import JOB_CHANNEL, JobKind, JobSpec, JobStatus
from backend.domain.off_peak import is_off_peak_turn
from backend.services.job_registry import get_job_registry
from backend.tools.base import ToolResult

logger = logging.getLogger(__name__)

#: 每 stream 同时在跑的后台子代理上限（防主代理一轮派发过多）。
MAX_BACKGROUND_AGENTS_PER_STREAM = 4

#: 进度心跳轮询间隔（秒）；Phase 2 批次 2c 进度式卡死检测。
PROGRESS_POLL_SECONDS = 60.0

#: 后台子代理任务登记（handle_id → asyncio.Task）。
_BACKGROUND_TASKS: Dict[str, asyncio.Task[Any]] = {}
#: 每 stream 的后台子代理在飞计数。
_BACKGROUND_COUNTS: Dict[str, int] = {}
#: handle_id → JobRegistry 的 job_id（供生命周期绑定与查询）。
_BACKGROUND_JOB_IDS: Dict[str, str] = {}


def resolve_main_agent(resolver: Any, stream_id: Optional[str]) -> Any:
    """定位主 agent（用于回传完成通知）。默认经域层注册表解析（api 层注册）。"""
    if resolver is not None:
        return resolver(stream_id)
    if not stream_id:
        return None
    from backend.domain.active_agent_registry import (
        resolve_main_agent as _resolve_from_registry,
    )

    return _resolve_from_registry(stream_id)


def _inject_accepts_delivery_id(inject: Any) -> bool:
    """探测 ``inject_system_note`` 是否接受 ``delivery_id`` kwarg。"""
    import inspect

    try:
        signature = inspect.signature(inject)
    except (TypeError, ValueError):  # noqa: BLE001
        return False
    return "delivery_id" in signature.parameters


def _notify_main_agent(
    main_agent: Any, note: str, delivery_id: Optional[str] = None
) -> bool:
    """注入系统通知；返回主 agent 是否**接受**（窗口已开）。

    P1-1（2026-12-09）：返回值表示笔记已进入待消费队列；delivered 由
    ``SageAgent._drain_pending_system_notes`` 的回执标记（真正进入上下文
    才算送达）。``delivery_id`` 随笔记排队供回执使用 —— 旧 agent 实现
    不接受该 kwarg 时自动回退（探测签名，兼容测试桩）。
    """
    try:
        inject = getattr(main_agent, "inject_system_note", None)
        if callable(inject):
            if delivery_id and _inject_accepts_delivery_id(inject):
                return bool(inject(note, delivery_id=delivery_id))
            return bool(inject(note))
    except Exception:  # noqa: BLE001 — 通知失败绝不影响任务收尾
        logger.debug("后台子代理完成通知注入失败", exc_info=True)
    return False


def _record_delivery(
    *,
    session_id: Optional[str],
    stream_id: Optional[str],
    handle_id: str,
    job_id: Optional[str],
    kind: str,
    description: str,
    content: str,
) -> Optional[str]:
    """write-ahead 落库；返回 delivery_id（未入账/失败 → None）。fail-open。"""
    if not session_id:
        return None
    try:
        from backend.data.agent_delivery_repo import AgentDeliveryRepository

        return AgentDeliveryRepository().record(
            session_id=session_id,
            stream_id=stream_id,
            handle_id=handle_id,
            job_id=job_id,
            kind=kind,
            description=description,
            content=content,
        )
    except Exception:  # noqa: BLE001 — 账本故障不得影响任务收尾
        logger.debug("交付账本落库失败 handle=%s", handle_id, exc_info=True)
        return None


def _mark_delivery_dropped(delivery_id: Optional[str]) -> None:
    """通知被抑制（owner Stop 窗口/重复）→ dropped：可追溯且不再补达。"""
    if not delivery_id:
        return
    try:
        from backend.data.agent_delivery_repo import AgentDeliveryRepository

        AgentDeliveryRepository().mark_dropped(delivery_id)
    except Exception:  # noqa: BLE001
        logger.debug("交付账本标记丢弃失败 id=%s", delivery_id, exc_info=True)


async def start_background(
    *,
    tool: Any,
    resolver: Any,
    description: str,
    prompt: str,
    subagent_type: Optional[str],
) -> ToolResult:
    """登记并启动后台子代理，立即返回 running 句柄。

    J9：后台子代理走 ``job`` 通道——每个 owner（会话）一个**串行 lane**，
    同一会话的 fan-out 逐个跑；全局另有组预算（默认 3）。拿不到槽位时
    作业排队等待（``status="queued"``），不拒绝、不丢。
    """
    # O5：闲时执行轮内禁止再派发后台子代理（无人值守隔离）。
    if is_off_peak_turn():
        return ToolResult(
            success=False,
            error="闲时任务执行轮内禁止启动后台子代理（避免递归派生）。",
        )
    from backend.tools.context import current_tool_context

    ctx = current_tool_context()
    stream_id = ctx.stream_id if ctx is not None else None
    session_id = ctx.session_id if ctx is not None else None
    main_agent = resolve_main_agent(resolver, stream_id)
    if not stream_id or main_agent is None:
        return ToolResult(
            success=False,
            error=(
                "background_requires_stream: 后台子代理需要活跃的聊天流"
                "（无法定位主 agent 以回传结果）"
            ),
        )
    running = _BACKGROUND_COUNTS.get(stream_id, 0)
    if running >= MAX_BACKGROUND_AGENTS_PER_STREAM:
        return ToolResult(
            success=False,
            error=f"background_agent_limit (limit={MAX_BACKGROUND_AGENTS_PER_STREAM})",
        )
    handle_id = f"bg-{uuid.uuid4().hex[:12]}"

    def _starter(job_id: Optional[str]) -> None:
        """拿到 lane 槽位后真正起跑（J9：可能延后到前一个作业结束）。"""
        task = asyncio.create_task(
            _run_background(
                tool,
                handle_id,
                stream_id,
                description,
                prompt,
                subagent_type,
                main_agent,
                session_id,
            )
        )
        _BACKGROUND_TASKS[handle_id] = task
        if not job_id:
            return
        try:
            get_job_registry().attach_task(job_id, task)
        except Exception:  # noqa: BLE001 — attach 失败不影响后台执行
            logger.debug(
                "后台子代理 JobRegistry attach 失败 handle=%s", handle_id,
                exc_info=True,
            )
            return
        _record_job_output(job_id, f"[start] {description}")

    def _release_queued(job_id: str) -> None:
        """排队期间被取消：执行体从未启动，回收 stream 配额与句柄索引。"""
        _BACKGROUND_JOB_IDS.pop(handle_id, None)
        _release_background_count(stream_id)

    # 先登记 JobRegistry 再起 task：owner 并发超限时必须显式拒绝，不能
    # 起了一个脱离注册表（不可观测 / 不可取消）的孤儿作业。
    try:
        job_id = _register_job(
            handle_id,
            session_id,
            stream_id,
            description,
            starter=_starter,
            on_pending_cancel=_release_queued,
        )
    except RuntimeError as exc:
        return ToolResult(
            success=False,
            error=f"background_agent_job_limit: {exc}",
        )
    _BACKGROUND_COUNTS[stream_id] = running + 1
    if job_id is not None:
        _BACKGROUND_JOB_IDS[handle_id] = job_id
    else:
        # 未登记（无 session_id 或登记失败）：直接起跑，脱离 J9 lane 约束。
        _starter(None)
    queued = _is_queued(job_id)
    logger.info(
        "后台子代理已派发 handle=%s stream=%s running=%d status=%s",
        handle_id,
        stream_id,
        running + 1,
        "queued" if queued else "running",
    )
    return ToolResult(
        success=True,
        content={
            "status": "queued" if queued else "running",
            "handle_id": handle_id,
            "description": description,
            "message": (
                "子代理已排队（当前会话已有后台子代理在跑），"
                "起跑后会以【后台子代理完成】通知你。"
                if queued
                else "子代理已在后台运行；完成后会以【后台子代理完成】通知你，"
                "期间可以继续其他工作。"
            ),
        },
    )


def _is_queued(job_id: Optional[str]) -> bool:
    """作业是否处于排队等待起跑的状态（J9）。"""
    if not job_id:
        return False
    try:
        return get_job_registry().status_of(job_id) is JobStatus.PENDING
    except Exception:  # noqa: BLE001 — 状态查询失败按"已起跑"处理
        return False


def _release_background_count(stream_id: str) -> None:
    """回收该 stream 的在飞计数（幂等）。"""
    left = _BACKGROUND_COUNTS.get(stream_id, 1) - 1
    if left > 0:
        _BACKGROUND_COUNTS[stream_id] = left
    else:
        _BACKGROUND_COUNTS.pop(stream_id, None)


def reset_background_state() -> None:
    """重置模块级后台状态（测试用）。

    排队中的作业（J9）会占住 owner 的 lane，测试之间若不清理，后一个用例
    拿到的会是 ``queued`` 而不是 ``running``。
    """
    for task in list(_BACKGROUND_TASKS.values()):
        with suppress(Exception):
            task.cancel()
    _BACKGROUND_TASKS.clear()
    _BACKGROUND_COUNTS.clear()
    _BACKGROUND_JOB_IDS.clear()


def _register_job(
    handle_id: str,
    session_id: Optional[str],
    stream_id: str,
    description: str,
    *,
    starter: Optional[Callable[[Optional[str]], None]] = None,
    on_pending_cancel: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """把后台子代理登记进 JobRegistry，返回 job_id。

    owner 取 ``session_id``（会话生命周期即作业生命周期）；``stream_id``
    只作为元数据留档。owner 并发超限时 ``RuntimeError`` 向上传播，由调用方
    显式拒绝派发；其它登记异常只记日志（不影响后台执行，但作业会失去统一
    可观测性）。

    走 ``JOB_CHANNEL`` 通道 → 参与 J9 的 per-owner 串行 lane 与组预算；
    ``starter`` 在真正拿到槽位时调用（排队中的作业不会提前起跑）。
    """
    if not session_id:
        return None
    try:
        registry = get_job_registry()
        return registry.register(
            JobSpec(
                kind=JobKind.AGENT,
                label=description,
                owner_session_id=session_id,
                metadata={"handle_id": handle_id, "stream_id": stream_id},
                channel=JOB_CHANNEL,
            ),
            starter=starter,
            on_pending_cancel=on_pending_cancel,
        )
    except RuntimeError:
        raise
    except Exception:  # noqa: BLE001 — 注册失败不阻断后台执行
        logger.debug(
            "后台子代理 JobRegistry 登记失败 handle=%s", handle_id,
            exc_info=True,
        )
        return None


def _record_job_output(job_id: str, text: str) -> None:
    """向 JobRegistry 输出环追加一行（fail-open）。"""
    try:
        get_job_registry().record_output(job_id, text)
    except Exception:  # noqa: BLE001 — 输出记录失败不影响后台执行
        logger.debug("JobRegistry 输出记录失败 job=%s", job_id, exc_info=True)


def _record_job_progress(job_id: Optional[str], reason: str) -> None:
    """显式进度信号（J4：区分 agent turn / token delta 等来源）。"""
    if not job_id:
        return
    try:
        get_job_registry().record_progress(job_id, reason=reason)
    except Exception:  # noqa: BLE001
        logger.debug("JobRegistry 进度记录失败 job=%s", job_id, exc_info=True)


def _claim_job_notification(job_id: Optional[str]) -> bool:
    """J6/J7：作业完成通知只送达一次；Stop 抑制窗口内不送达。"""
    if not job_id:
        return True
    try:
        return get_job_registry().claim_notification(job_id)
    except Exception:  # noqa: BLE001 — 去重失败按可通知处理
        return True


async def _watch_session_progress(job_id: str, session_id: str) -> None:
    """用 owner 会话的 token 增量作为真实进度信号。

    每 ``PROGRESS_POLL_SECONDS`` 读一次该会话的累计 token；只有增长时才
    刷新 JobRegistry 进度（record_progress）。没有活动就不续命——这样
    ``stalled`` 才是"真的没在动"，而不是简单按运行时长误报。
    """
    try:
        from backend.services.usage_tracker import UsageTracker

        tracker = UsageTracker()
        registry = get_job_registry()
        last_total = tracker.session_usage_since(session_id, 0)
        while True:
            await asyncio.sleep(PROGRESS_POLL_SECONDS)
            total = tracker.session_usage_since(session_id, 0)
            if total > last_total:
                registry.record_progress(job_id, reason="token_delta")
                last_total = total
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — 进度心跳失败不影响后台执行
        logger.debug("后台作业进度心跳失败 job=%s", job_id, exc_info=True)


def _finish_job(handle_id: str, status: str, summary: Optional[str] = None) -> None:
    """回写 JobRegistry 的作业终态。"""
    job_id = _BACKGROUND_JOB_IDS.pop(handle_id, None)
    if job_id is None:
        return
    _record_job_output(
        job_id, f"[{status}] {summary}" if summary else f"[{status}]"
    )
    try:
        registry = get_job_registry()
        if status == "completed":
            registry.complete(job_id, summary)
        elif status == "failed":
            registry.fail(job_id, summary)
        else:
            registry.kill(job_id, summary)
    except Exception:  # noqa: BLE001 — 回写失败不影响任务收尾
        logger.debug("后台子代理 JobRegistry 回写失败 handle=%s", handle_id, exc_info=True)


async def _run_background(
    tool: Any,
    handle_id: str,
    stream_id: str,
    description: str,
    prompt: str,
    subagent_type: Optional[str],
    main_agent: Any,
    session_id: Optional[str] = None,
) -> None:
    job_id = _BACKGROUND_JOB_IDS.get(handle_id)
    progress_task: Optional[asyncio.Task[Any]] = None
    if job_id and session_id:
        progress_task = asyncio.create_task(
            _watch_session_progress(job_id, session_id)
        )
    try:
        _record_job_progress(job_id, "agent_turn")
        result = await tool.execute_async(
            description=description,
            prompt=prompt,
            subagent_type=subagent_type,
            background=False,
        )
        _record_job_progress(job_id, "agent_result")
    except asyncio.CancelledError:
        # P1-1：write-ahead —— 先落库再判断通知抑制（抑制 → dropped）。
        _delivery_id = _record_delivery(
            session_id=session_id,
            stream_id=stream_id,
            handle_id=handle_id,
            job_id=job_id,
            kind="cancelled",
            description=description,
            content="",
        )
        if _claim_job_notification(job_id):
            _notify_main_agent(
                main_agent,
                f"【后台子代理已取消】任务：{description}",
                delivery_id=_delivery_id,
            )
        else:
            _mark_delivery_dropped(_delivery_id)
        _finish_job(handle_id, "killed", "cancelled")
        raise
    except Exception as exc:  # noqa: BLE001 — 后台崩溃转通知，不冒泡
        logger.exception("后台子代理崩溃 handle=%s", handle_id)
        _delivery_id = _record_delivery(
            session_id=session_id,
            stream_id=stream_id,
            handle_id=handle_id,
            job_id=job_id,
            kind="failed",
            description=description,
            content=str(exc)[:2000],
        )
        if _claim_job_notification(job_id):
            _notify_main_agent(
                main_agent,
                f"【后台子代理失败】任务：{description}\n错误：{exc}",
                delivery_id=_delivery_id,
            )
        else:
            _mark_delivery_dropped(_delivery_id)
        _finish_job(handle_id, "failed", str(exc))
        return
    finally:
        if progress_task is not None:
            progress_task.cancel()
            with suppress(asyncio.CancelledError):
                await progress_task
        _BACKGROUND_TASKS.pop(handle_id, None)
        _release_background_count(stream_id)

    if result.success:
        payload = result.content if isinstance(result.content, dict) else {}
        answer = payload.get("answer", result.content)
        # P1-1：record 先于 JobRegistry 终态/通知 claim（write-ahead）。
        _delivery_id = _record_delivery(
            session_id=session_id,
            stream_id=stream_id,
            handle_id=handle_id,
            job_id=job_id,
            kind="completed",
            description=description,
            content=str(answer)[:2000],
        )
        if _claim_job_notification(job_id):
            _notify_main_agent(
                main_agent,
                f"【后台子代理完成】任务：{description}\n结果：{str(answer)[:2000]}",
                delivery_id=_delivery_id,
            )
        else:
            _mark_delivery_dropped(_delivery_id)
        _finish_job(handle_id, "completed", str(answer)[:2000])
    else:
        _delivery_id = _record_delivery(
            session_id=session_id,
            stream_id=stream_id,
            handle_id=handle_id,
            job_id=job_id,
            kind="failed",
            description=description,
            content=str(result.error or "unknown")[:2000],
        )
        if _claim_job_notification(job_id):
            _notify_main_agent(
                main_agent,
                f"【后台子代理失败】任务：{description}\n错误：{result.error or 'unknown'}",
                delivery_id=_delivery_id,
            )
        else:
            _mark_delivery_dropped(_delivery_id)
        _finish_job(handle_id, "failed", result.error or "unknown")
<<<<<<< HEAD
=======


def adopt_timed_out_task(
    *,
    task: asyncio.Task[Any],
    resolver: Any,
    description: str,
    finalize: Callable[[str, Optional[str]], None],
    trace: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """2026-12-25 第二轮 M9: 把超时的子代理任务**转入后台继续跑**（不取消）。

    与 ``start_background`` 共享前置约束：闲时执行轮拒绝、需要活跃聊天流 +
    可解析主 agent、每 stream 后台子代理配额。任一不满足返回 None —— 调用方
    负责取消 ``task`` 并走原「超时取消 + lane FAILED」路径（无流测试/离线
    调用方行为不变）。

    转入成功后：句柄登记进 ``_BACKGROUND_TASKS``（可被
    ``reset_background_state`` 统一取消）；任务完成时经 done-callback：
    ``finalize(answer, error)``（lane/task 终态 + 合成事件）→ write-ahead
    交付账本 → 「【后台子代理完成/失败】」通知注入主 agent 下一迭代边界。
    不注册 JobRegistry（任务已在进行中，``register(starter=…)`` 语义不匹配；
    ``trace`` 仅留档于返回值，不参与通知文案）。

    Returns:
        句柄字典 ``{"handle_id": str, "status": "running"}``；不可转入返回 None。
    """
    if is_off_peak_turn():
        return None
    from backend.tools.context import current_tool_context

    ctx = current_tool_context()
    stream_id = getattr(ctx, "stream_id", None) if ctx is not None else None
    session_id = getattr(ctx, "session_id", None) if ctx is not None else None
    main_agent = resolve_main_agent(resolver, stream_id)
    if not stream_id or main_agent is None:
        return None
    running = _BACKGROUND_COUNTS.get(stream_id, 0)
    if running >= MAX_BACKGROUND_AGENTS_PER_STREAM:
        return None
    handle_id = f"bg-{uuid.uuid4().hex[:12]}"
    _BACKGROUND_TASKS[handle_id] = task
    _BACKGROUND_COUNTS[stream_id] = running + 1
    logger.info(
        "超时子代理转入后台继续 handle=%s stream=%s running=%d",
        handle_id,
        stream_id,
        running + 1,
    )

    def _on_done(t: asyncio.Task[Any]) -> None:
        answer = ""
        error: Optional[str] = None
        cancelled = False
        try:
            answer, error = t.result()
        except asyncio.CancelledError:
            cancelled = True
            error = "cancelled: 后台子代理被取消"
        except Exception as exc:  # noqa: BLE001 — 后台崩溃转通知，不冒泡
            logger.exception("后台接管的子代理崩溃 handle=%s", handle_id)
            error = str(exc) or exc.__class__.__name__
        try:
            finalize(answer, error)
        except Exception:  # noqa: BLE001 — 终态收尾失败不影响通知
            logger.debug("后台接管终态收尾失败 handle=%s", handle_id, exc_info=True)
        try:
            if cancelled:
                _delivery_id = _record_delivery(
                    session_id=session_id,
                    stream_id=stream_id,
                    handle_id=handle_id,
                    job_id=None,
                    kind="cancelled",
                    description=description,
                    content="",
                )
                if _claim_job_notification(None):
                    _notify_main_agent(
                        main_agent,
                        f"【后台子代理已取消】任务：{description}",
                        delivery_id=_delivery_id,
                    )
                else:
                    _mark_delivery_dropped(_delivery_id)
            elif error is not None:
                _delivery_id = _record_delivery(
                    session_id=session_id,
                    stream_id=stream_id,
                    handle_id=handle_id,
                    job_id=None,
                    kind="failed",
                    description=description,
                    content=str(error)[:2000],
                )
                if _claim_job_notification(None):
                    _notify_main_agent(
                        main_agent,
                        f"【后台子代理失败】任务：{description}\n错误：{error}",
                        delivery_id=_delivery_id,
                    )
                else:
                    _mark_delivery_dropped(_delivery_id)
            else:
                _delivery_id = _record_delivery(
                    session_id=session_id,
                    stream_id=stream_id,
                    handle_id=handle_id,
                    job_id=None,
                    kind="completed",
                    description=description,
                    content=str(answer)[:2000],
                )
                if _claim_job_notification(None):
                    _notify_main_agent(
                        main_agent,
                        f"【后台子代理完成】任务：{description}\n结果：{str(answer)[:2000]}",
                        delivery_id=_delivery_id,
                    )
                else:
                    _mark_delivery_dropped(_delivery_id)
        except Exception:  # noqa: BLE001 — 通知失败不影响句柄回收
            logger.debug("后台接管通知失败 handle=%s", handle_id, exc_info=True)
        finally:
            _BACKGROUND_TASKS.pop(handle_id, None)
            _release_background_count(stream_id)

    task.add_done_callback(_on_done)
    return {"handle_id": handle_id, "status": "running"}
>>>>>>> origin/main
