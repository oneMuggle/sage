"""WakeScheduler —— A4 Suspend-Resume 的唤醒消费循环。

在 FastAPI lifespan 中以后台 asyncio task 运行，每 ``tick_seconds`` 扫描
一次 ``WakeStore.get_due_wakes()``，把到期的 wake 逐条交给注入的
``resumer`` 恢复对应会话（fire-once：先标记 FIRED 再恢复，保证每条 wake
至多消费一次，resumer 失败只记日志不重试）。

策略对齐 OpenWorker ``automation/scheduler.py``：

- **run-once-catch-up** —— 启动后立即跑首轮 tick，进程停机期间到期的
  wake 在启动时补放一次；
- **顺序消费** —— resumer 契约是"快速返回"（内部自行 spawn 长任务），
  因此单循环顺序 await 即可，既避免重复消费也不需要 overlap guard。

与 ``backend.services.scheduler.SchedulerService``（APScheduler，跑用户
配置的 cron / 定时任务）职责分离：本调度器只服务 agent 自注册的唤醒。

**Wake 预算与通知路由**（M5）：多作业同时完成会引发 wake 风暴 —— 连续
自动唤醒把会话拖进无限回合。因此单会话设有连续自动唤醒预算
（``MAX_CONSECUTIVE_WAKE_BUDGET``），且每条 wake 按主 agent 状态路由：

- agent **正在跑** → ``injector`` 注入当前轮上下文，不另起回合（不消耗预算）；
- agent **空闲** → ``resumer`` 另起一个回合（消耗预算）；
- 预算耗尽 → 通知暂存，等下一次投递时合并送出（不再自动起新回合）。

用户与该会话交互一次即重置预算（``reset_wake_budget``），暂存的通知在
用户下一轮交互时并入本轮上下文（``take_deferred_notes``），不丢通知。

预算按**风暴窗口**累计：窗口内连续唤醒共享同一份预算，窗口
（``_WAKE_STORM_WINDOW_S``）内没有新的自动唤醒则视为新一轮风暴，预算恢复
—— 定时 / 周期唤醒不会被前一天的预算永久静音。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import time
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional

from backend.application.services.wake_store import WakeStore
from backend.domain.wake import Wake

logger = logging.getLogger(__name__)

# Timeout for resumer callback (default 30s)
# Prevents single slow resumer from blocking entire wake consumption loop
_WAKE_RESUMER_TIMEOUT_S = float(
    os.environ.get("SAGE_WAKE_RESUMER_TIMEOUT_S", "30")
)

#: 单会话连续自动唤醒预算 —— 超过后不再自动起新回合（降级为 inject/暂存）。
#: 用户与该会话交互一次即重置（见 ``reset_wake_budget``）。
MAX_CONSECUTIVE_WAKE_BUDGET = 3

#: 单会话最多暂存多少条待送达通知（超出丢弃最旧的）。
_MAX_DEFERRED_NOTES = 20

#: 连续唤醒风暴窗口（秒）—— 窗口内共享同一份预算；超窗无新唤醒则预算恢复。
_WAKE_STORM_WINDOW_S = 600.0

#: 暂存通知里的唤醒类型中文标签（避免与外层 "[系统唤醒: timer]" 前缀重复）。
_WAKE_KIND_LABELS = {
    "timer": "定时唤醒",
    "completion": "后台任务完成",
    "event": "事件触发",
}

# Python 3.8 不支持 typing.Awaitable[] subscript（与 chat_stream_registry
# 同款约束）—— resumer 签名: async (Wake) -> None
ResumerFn = Callable[..., Any]

#: injector 签名: async (Wake) -> bool —— 把唤醒通知注入运行中的主 agent。
#: 返回 True 表示注入被接受（agent 正在跑，本轮不再另起回合）。
InjectorFn = Callable[..., Any]


def format_wake_note(wake: Wake) -> str:
    """唤醒通知正文（followup 与 inject 共用同一份文案）。"""
    return f"[系统唤醒: {wake.kind.value}] {wake.note or '继续之前挂起的任务。'}"


class WakeScheduler:
    """周期性消费到期 wake 并恢复挂起会话的后台调度器。"""

    def __init__(
        self,
        store: WakeStore,
        resumer: ResumerFn,
        *,
        tick_seconds: float = 15.0,
        injector: Optional[InjectorFn] = None,
        max_consecutive_wakes: int = MAX_CONSECUTIVE_WAKE_BUDGET,
    ) -> None:
        """
        Args:
            store:        wake 记录仓储。
            resumer:      ``async (wake: Wake) -> None`` 回调；负责在
                          ``wake.session_id`` 会话中**另起**一个唤醒回合。
                          契约：快速返回，耗时工作自行 spawn task，否则会
                          阻塞后续 wake 的消费。
            tick_seconds: 扫描间隔（秒）。
            injector:     ``(wake: Wake) -> bool`` 回调（同步或异步均可）；
                          负责把唤醒通知注入**正在运行**的主 agent。
                          返回 True 表示注入被接受（不再另起回合）。
                          未注入（None）时所有 wake 都走 followup 路径。
            max_consecutive_wakes: 单会话连续自动唤醒预算（0 = 一律不起
                          新回合，全部暂存）。
        """
        self.store = store
        self.resumer = resumer
        self.tick_seconds = tick_seconds
        self.injector = injector
        self.max_consecutive_wakes = max(0, int(max_consecutive_wakes))
        self._task: Optional[asyncio.Task] = None
        #: session_id -> 已消耗的连续自动唤醒次数
        self._consecutive_wakes: Dict[str, int] = {}
        #: session_id -> 预算耗尽后暂存的通知正文（下次投递时合并送出）
        self._deferred_notes: Dict[str, List[str]] = {}
        #: session_id -> 最近一次消耗预算的唤醒时刻（monotonic），用于风暴窗口判定
        self._last_wake_at: Dict[str, float] = {}

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """启动后台循环（幂等：已启动则 no-op）。"""
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name="wake-scheduler"
            )
            logger.info(
                "WakeScheduler 已启动（tick=%.1fs，catch-up 首轮立即执行）",
                self.tick_seconds,
            )

    async def stop(self) -> None:
        """取消后台循环并等待退出（幂等）。"""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
            logger.info("WakeScheduler 已停止")

    # ------------------------------------------------------------------ #
    # 预算
    # ------------------------------------------------------------------ #

    def reset_wake_budget(self, session_id: str) -> None:
        """重置单会话的自动唤醒预算（用户与该会话交互后调用）。

        已暂存的通知**不**清空 —— 它们会在下一次投递或用户下一轮交互时
        合并送出（见 ``take_deferred_notes``）。
        """
        self._consecutive_wakes.pop(session_id, None)
        self._last_wake_at.pop(session_id, None)

    def take_deferred_notes(self, session_id: str) -> List[str]:
        """取出并清空该会话暂存的通知（用户回合开始时并入本轮上下文）。

        返回空列表表示没有待送达通知。取出后不再随下一条 wake 重复送达。
        取出后若本轮投递失败，调用方须用 ``restore_deferred_notes`` 放回。
        """
        pending = self._deferred_notes.pop(session_id, None)
        return list(pending or [])

    def restore_deferred_notes(self, session_id: str, notes: List[str]) -> None:
        """把已取出但未送达的通知放回暂存区（投递失败时调用）。"""
        if not notes:
            return
        bucket = list(notes) + list(self._deferred_notes.get(session_id, ()))
        del bucket[_MAX_DEFERRED_NOTES:]
        self._deferred_notes[session_id] = bucket

    def wake_budget_status(self, session_id: str) -> Dict[str, Any]:
        """返回单会话的预算快照（可观测性 / 调试）。"""
        used = self._consecutive_wakes.get(session_id, 0)
        return {
            "session_id": session_id,
            "used": used,
            "limit": self.max_consecutive_wakes,
            "remaining": max(0, self.max_consecutive_wakes - used),
            "deferred": len(self._deferred_notes.get(session_id, ())),
            "storm_window_s": _WAKE_STORM_WINDOW_S,
        }

    # ------------------------------------------------------------------ #
    # 核心
    # ------------------------------------------------------------------ #

    async def tick(self) -> int:
        """单轮扫描：消费所有到期 wake。返回成功投递的数量。

        fire-once 语义：``mark_fired`` 在投递之前调用 —— wake 被消费即进终态，
        投递失败只记日志（不重试、不饿死后续 wake）。
        单轮 tick 内的异常被本方法吞掉并记录，绝不外抛到循环。
        """
        delivered = 0
        try:
            due = self.store.get_due_wakes()
        except Exception:  # noqa: BLE001 — DB 瞬时故障不得杀死调度循环
            logger.exception("wake 到期扫描失败")
            return 0
        for wake in due:
            self.store.mark_fired(wake.id)
            try:
                # 外层兜底超时（injector 挂死时保护循环）；resumer 的超时
                # 由 _deliver 内部处理，以便归还预算并暂存通知。
                route = await asyncio.wait_for(
                    self._deliver(wake),
                    timeout=_WAKE_RESUMER_TIMEOUT_S * 2,
                )
            except asyncio.TimeoutError:  # noqa: UP041 — py3.8 下 asyncio.TimeoutError 不等于内置 TimeoutError
                logger.warning(
                    "wake %s delivery timed out after %.1fs (session=%s), skipping",
                    wake.id,
                    _WAKE_RESUMER_TIMEOUT_S * 2,
                    wake.session_id,
                )
                # fire-once semantics: mark consumed, don't retry
                continue
            except Exception:  # noqa: BLE001 — resumer / injector 是不可信业务回调
                logger.exception(
                    "wake %s 恢复会话失败（session=%s）",
                    wake.id,
                    wake.session_id,
                )
                continue
            if route == "deferred":
                logger.info(
                    "wake %s 预算耗尽，通知已暂存（session=%s）",
                    wake.id,
                    wake.session_id,
                )
                continue
            delivered += 1
            logger.info(
                "wake %s 已消费：session=%s kind=%s route=%s",
                wake.id,
                wake.session_id,
                wake.kind.value,
                route,
            )
        return delivered

    # ------------------------------------------------------------------ #
    # 投递路由
    # ------------------------------------------------------------------ #

    async def _deliver(self, wake: Wake) -> str:
        """把一条 wake 投递给会话。

        Returns:
            投递路径 —— ``"inject"``（注入正在运行的 agent）、
            ``"followup"``（另起一个回合）、``"deferred"``（预算耗尽暂存）。
        """
        payload = self._merge_deferred(wake)
        # 1) agent 正在跑 → 注入当前轮（不另起回合，也不消耗预算）
        if await self._inject(payload):
            self._consume_deferred(wake.session_id)
            return "inject"
        # 2) 预算内 → 另起一个回合
        used = self._budget_used(wake.session_id)
        if used < self.max_consecutive_wakes:
            # 先占用预算再 await —— await 期间用户交互会重置预算，若 await
            # 之后才写回计数，会把用户刚重置的预算又写满。
            self._consecutive_wakes[wake.session_id] = used + 1
            try:
                # 超时保护放在投递内部：超时后能归还预算并暂存通知，
                # 而不是让外层 wait_for 取消协程（那样通知会直接丢失）。
                await asyncio.wait_for(
                    self.resumer(payload),
                    timeout=_WAKE_RESUMER_TIMEOUT_S,
                )
            except asyncio.TimeoutError:  # noqa: UP041 — py3.8 下 asyncio.TimeoutError 不等于内置 TimeoutError
                self._release_budget(wake.session_id, used)
                self._defer(wake)
                raise
            except Exception:
                # 投递失败：归还预算并暂存通知，等下一条 wake 或用户交互时送出
                self._release_budget(wake.session_id, used)
                self._defer(wake)
                raise
            self._last_wake_at[wake.session_id] = time.monotonic()
            self._consume_deferred(wake.session_id)
            return "followup"
        # 3) 预算耗尽 → 暂存通知，等下一次投递时合并送达
        self._defer(wake)
        return "deferred"

    def _budget_used(self, session_id: str) -> int:
        """当前已消耗的预算；超出风暴窗口则视为新一轮风暴，预算恢复。"""
        used = self._consecutive_wakes.get(session_id, 0)
        last = self._last_wake_at.get(session_id)
        if last is not None and (time.monotonic() - last) > _WAKE_STORM_WINDOW_S:
            self._consecutive_wakes.pop(session_id, None)
            self._last_wake_at.pop(session_id, None)
            return 0
        return used

    def _release_budget(self, session_id: str, previous_used: int) -> None:
        """投递失败时归还预算；若期间用户已重置预算则不覆盖。"""
        if self._consecutive_wakes.get(session_id) == previous_used + 1:
            self._consecutive_wakes[session_id] = previous_used

    async def _inject(self, wake: Wake) -> bool:
        """尝试把唤醒通知注入正在运行的 agent。返回是否被接受。"""
        injector = self.injector
        if injector is None:
            return False
        try:
            result = injector(wake)
            if inspect.isawaitable(result):
                result = await result
            return bool(result)
        except Exception:  # noqa: BLE001 — injector 是外部回调，不得杀死调度循环
            logger.exception("wake 注入失败（session=%s）", wake.session_id)
            return False

    def _merge_deferred(self, wake: Wake) -> Wake:
        """把暂存的通知合并进 wake 正文（无暂存时原样返回）。"""
        pending = self._deferred_notes.get(wake.session_id)
        if not pending:
            return wake
        body = "\n".join(list(pending) + [wake.note or ""]).strip()
        return replace(wake, note=body)

    def _consume_deferred(self, session_id: str) -> None:
        """清空已送达的暂存通知。"""
        self._deferred_notes.pop(session_id, None)

    def _defer(self, wake: Wake) -> None:
        """预算耗尽 —— 暂存通知正文，等下一次投递合并送出。"""
        bucket = self._deferred_notes.setdefault(wake.session_id, [])
        label = _WAKE_KIND_LABELS.get(wake.kind.value, wake.kind.value)
        bucket.append(f"{label}：{wake.note or ''}".strip())
        if len(bucket) > _MAX_DEFERRED_NOTES:
            del bucket[:-_MAX_DEFERRED_NOTES]

    async def _loop(self) -> None:
        # 首轮 = catch-up：补放停机期间到期的 wake
        await self.tick()
        try:
            while True:
                await asyncio.sleep(self.tick_seconds)
                await self.tick()
        except asyncio.CancelledError:
            return
