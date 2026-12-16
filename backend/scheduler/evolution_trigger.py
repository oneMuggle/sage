"""EvolutionTrigger: 事件驱动触发器，补充 APScheduler 定时调度。

定时任务最低粒度为 1 天，高活跃用户在一轮对话写入多条记忆后需等到
凌晨才能触发整合/反思。EvolutionTrigger 监听 memory 写入事件，
累积计数达阈值时向 scheduler_service 提交一次性 run-now 请求。

设计要点（对标 deepseek-harness compactIfNeeded）：
- 写入计数触发：累计 >= WRITE_THRESHOLD 条 → 触发增量 reflection（去重/合并）
- 冲突 ADD 触发：冲突消解返回 ADD（非 UPDATE）→ 触发即时 reflection
- 爆发检测：同一 scope+project 在 BURST_WINDOW_S 内写入 >= BURST_THRESHOLD
  条 → 触发去重（dedupe）
- 防抖：同类型触发在 COOLDOWN_S 内不重复提交，避免高频 LLM 调用

触发器不直接执行任务，仅向 scheduler_service 提交 run-now 请求；
scheduler_service 不可用时静默 no-op，绝不抛异常。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 触发阈值（可通过构造函数覆盖）
_DEFAULT_WRITE_THRESHOLD = 20       # 累计写入触发增量整合
_DEFAULT_BURST_THRESHOLD = 8        # 短时间爆发触发去重
_DEFAULT_BURST_WINDOW_S = 60.0      # 爆发检测时间窗口（秒）
_DEFAULT_COOLDOWN_S = 300.0         # 同类型触发的最小间隔（秒）


class EvolutionTrigger:
    """事件驱动触发器。

    生命周期：
    1. 进程启动时构造，注入 scheduler_service（可选）
    2. lifecycle.on_turn_complete 每次写入记忆后调用 on_memory_written()
    3. conflict.py 冲突消解返回 ADD 时调用 on_conflict_add()
    4. 内部计数器达阈值 → _request_run() 提交一次性任务

    scheduler_service 缺失时所有触发均为 no-op（仅 logger.debug），
    测试环境无需 mock。
    """

    def __init__(
        self,
        scheduler_service: Optional[Any] = None,
        *,
        write_threshold: int = _DEFAULT_WRITE_THRESHOLD,
        burst_threshold: int = _DEFAULT_BURST_THRESHOLD,
        burst_window_s: float = _DEFAULT_BURST_WINDOW_S,
        cooldown_s: float = _DEFAULT_COOLDOWN_S,
    ) -> None:
        self._scheduler = scheduler_service
        self._write_threshold = write_threshold
        self._burst_threshold = burst_threshold
        self._burst_window_s = burst_window_s
        self._cooldown_s = cooldown_s

        # scope_key ("{scope}:{project_key}") -> 自上次重置以来的写入计数
        self._write_counters: Dict[str, int] = {}
        # scope_key -> 最近写入的时间戳列表（爆发检测用，只保留窗口内的）
        self._burst_windows: Dict[str, List[float]] = {}
        # trigger_type -> 上次触发的 monotonic 时间戳（防抖用）
        self._last_triggered: Dict[str, float] = {}
        # 统计：各触发类型累计触发次数（监控/测试用）
        self.trigger_counts: Dict[str, int] = {}

    # ------------------------------------------------------------------
    # 公共接口
    # ------------------------------------------------------------------

    async def on_memory_written(
        self,
        memory_id: str,
        scope: str = "user",
        project_key: Optional[str] = None,
    ) -> None:
        """记忆写入后调用。

        累计写入达 WRITE_THRESHOLD 时触发增量 reflection（清理计数器）。
        合并/去重由 MemoryReflectionTask 负责；memory_consolidation 只做
        晋升与重要性衰减，由每周定时任务执行。
        同一 scope+project 在 BURST_WINDOW_S 内写入达 BURST_THRESHOLD 时
        触发增量 dedupe（清理爆发窗口）。

        两个触发相互独立：累积触发整合（全局），爆发触出去重（局部）。
        """
        scope_key = f"{scope}:{project_key or ''}"
        now = time.monotonic()

        # 更新写入计数
        self._write_counters[scope_key] = self._write_counters.get(scope_key, 0) + 1

        # 更新爆发窗口（清理超时的时间戳，追加当前时间）
        window = self._burst_windows.setdefault(scope_key, [])
        cutoff = now - self._burst_window_s
        self._burst_windows[scope_key] = [t for t in window if t > cutoff]
        self._burst_windows[scope_key].append(now)

        # 检测累积触发（整合）
        if self._write_counters[scope_key] >= self._write_threshold:
            if self._should_trigger("incremental_consolidation"):
                await self._request_run(
                    "memory_reflection", "incremental_consolidation"
                )
            self._write_counters[scope_key] = 0

        # 检测爆发触发（去重）
        if len(self._burst_windows[scope_key]) >= self._burst_threshold:
            if self._should_trigger("burst_dedupe"):
                await self._request_run("memory_reflection", "burst_dedupe")
            # 爆发触发后清空该 scope 的窗口，避免重复触发
            self._burst_windows[scope_key] = []

    async def on_conflict_add(
        self,
        memory_id: str,
        scope: str = "user",
        project_key: Optional[str] = None,
    ) -> None:
        """冲突消解返回 ADD（新事实，非 UPDATE）时调用。

        ADD 表示出现了无法取代旧记忆的新事实，跨时间积累会产生
        语义重复或矛盾。立即触发一次即时 reflection（topic 粒度），
        让反思任务在新事实还"新鲜"时就处理它，而不是等到下周一。
        """
        if self._should_trigger("conflict_add_reflection"):
            await self._request_run("memory_reflection", "conflict_add_reflection")

    def reset(self) -> None:
        """重置所有计数器（测试/调试用）。"""
        self._write_counters.clear()
        self._burst_windows.clear()
        self._last_triggered.clear()
        self.trigger_counts.clear()

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _should_trigger(self, trigger_type: str) -> bool:
        """防抖：同类型触发在 COOLDOWN_S 内不重复提交。

        返回 True 表示本次触发有效，应提交 run-now 请求；
        返回 False 表示冷却中，静默跳过。
        """
        now = time.monotonic()
        last = self._last_triggered.get(trigger_type, 0.0)
        if (now - last) < self._cooldown_s:
            logger.debug(
                "EvolutionTrigger: %s 在冷却中（距上次 %.0fs < %.0fs），跳过",
                trigger_type,
                now - last,
                self._cooldown_s,
            )
            return False
        self._last_triggered[trigger_type] = now
        return True

    async def _request_run(self, task_name: str, trigger_type: str) -> None:
        """向 scheduler_service 提交一次性 run-now 请求。

        scheduler_service 缺失或请求失败时静默 no-op，绝不抛异常。
        触发计数更新（monitor/测试可读）。
        """
        self.trigger_counts[trigger_type] = self.trigger_counts.get(trigger_type, 0) + 1
        scheduler = self._scheduler
        if scheduler is None:
            logger.debug(
                "EvolutionTrigger: scheduler_service 缺失，%s 触发已记录但未执行",
                trigger_type,
            )
            return
        # 注意：绑定方法每次 getattr 都会产生新对象，不能用 `is` 判定来源，
        # 必须一次性捕获属性再决定调用签名。
        launch = getattr(scheduler, "launch_evolution_task", None)
        if launch is not None:
            call, kwargs = launch, {"trigger": trigger_type}
        else:
            run_now = getattr(scheduler, "run_evolution_task_now", None)
            if run_now is None:
                logger.debug(
                    "EvolutionTrigger: scheduler_service 无 launch_evolution_task，"
                    "%s 触发已记录但未执行",
                    trigger_type,
                )
                return
            call, kwargs = run_now, {}
        try:
            result = call(task_name, **kwargs)
            if hasattr(result, "__await__"):
                await result
            logger.info(
                "EvolutionTrigger: 已提交 %s（trigger=%s）",
                task_name,
                trigger_type,
            )
        except Exception as exc:  # noqa: BLE001 — 触发失败不打断主流程
            logger.warning(
                "EvolutionTrigger: 提交 %s 失败（trigger=%s）: %s",
                task_name,
                trigger_type,
                exc,
            )


# ------------------------------------------------------------------
# 全局单例（进程级）
# ------------------------------------------------------------------

_trigger_instance: Optional[EvolutionTrigger] = None


def get_evolution_trigger() -> EvolutionTrigger:
    """返回全局 EvolutionTrigger 单例。

    首次调用时构造（无 scheduler_service）；lifespan 启动时通过
    set_evolution_trigger_scheduler() 注入 scheduler_service。
    """
    global _trigger_instance  # noqa: PLW0603
    if _trigger_instance is None:
        _trigger_instance = EvolutionTrigger()
    return _trigger_instance


def set_evolution_trigger_scheduler(scheduler_service: Any) -> None:
    """lifespan 启动时调用，把 scheduler_service 注入到全局单例。"""
    trigger = get_evolution_trigger()
    trigger._scheduler = scheduler_service  # noqa: SLF001


async def notify_memory_write(
    memory_manager: Any,
    memory_id: str,
    conflict_op: Optional[str],
    session_id: Optional[str],
) -> None:
    """统一的写入后触发器通知（best-effort，不向调用方抛异常）。"""
    try:
        from backend.memory.scope import derive_write_scope

        scope, project_key = "user", None
        db = getattr(getattr(memory_manager, "episodic", None), "db", None)
        if db is not None and session_id:
            try:
                scope, project_key = derive_write_scope(db, session_id)
            except Exception:  # noqa: BLE001 — scope 解析失败退回 user
                scope, project_key = "user", None
        trigger = get_evolution_trigger()
        await trigger.on_memory_written(
            memory_id or "", scope=scope, project_key=project_key
        )
        if conflict_op == "add":
            await trigger.on_conflict_add(
                memory_id or "", scope=scope, project_key=project_key
            )
    except Exception:  # noqa: BLE001 — 触发失败不打断主流程
        logger.debug("evolution trigger notify failed", exc_info=True)


def notify_memory_write_soon(
    memory_manager: Any,
    memory_id: str,
    conflict_op: Optional[str],
    session_id: Optional[str],
) -> None:
    """同步入口桥接：有运行 loop 则 create_task，否则 asyncio.run。"""
    coro = notify_memory_write(memory_manager, memory_id, conflict_op, session_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(coro)
        except Exception:  # noqa: BLE001 — 触发失败不打断主流程
            logger.debug("evolution trigger notify failed", exc_info=True)
        return
    try:
        loop.create_task(coro)
    except Exception:  # noqa: BLE001 — 无法调度时关闭协程避免告警
        coro.close()
        logger.debug("evolution trigger task scheduling failed", exc_info=True)
