"""编排停滞分级守护（stall guard，2026-12-18）。

对标 hermes-agent 双档停滞阈值（idle 450s vs in-tool 1200s）与 ZCode 后台
退避提醒：以**进度事件**（而非心跳 ping）刷新活动时钟，按当前阶段选阈值：

- 迭代间 / 等待模型（无工具在飞）：``idle_limit_s``（默认 450s）
- 有工具调用在飞（in-tool）：``in_tool_limit_s``（默认 1200s）
- 等待用户（审批/提问）：时钟挂起（不计停滞）

本模块只做纯判定（无 IO / 无事件发送）；接线在 dispatcher（后台退避提醒）
与 legacy_routes（前台 abort）。
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Set

logger = logging.getLogger(__name__)

ENV_GUARD = "SAGE_ORCH_STALL_GUARD"
ENV_IDLE_S = "SAGE_ORCH_STALL_IDLE_S"
ENV_IN_TOOL_S = "SAGE_ORCH_STALL_IN_TOOL_S"
ENV_POLL_S = "SAGE_ORCH_STALL_POLL_S"
ENV_MAX_REMINDERS = "SAGE_ORCH_STALL_MAX_REMINDERS"
ENV_BACKOFF = "SAGE_ORCH_STALL_BACKOFF"

#: 迭代间 / 等待模型（无工具在飞）停滞阈值（秒）—— 对标 hermes 450s。
DEFAULT_IDLE_LIMIT_S = 450.0
#: 工具执行中停滞阈值（秒）—— 对标 hermes 1200s。
DEFAULT_IN_TOOL_LIMIT_S = 1200.0
#: 看门狗轮询间隔（秒）。
DEFAULT_POLL_INTERVAL_S = 5.0
#: 同一停滞段最多提醒次数（退避序列）。
DEFAULT_MAX_REMINDERS = 3
#: 退避倍数：第 k 次提醒在 threshold * backoff**(k-1) 静默时长时发出。
DEFAULT_BACKOFF = 2.0

#: ForegroundStallWatch：这两个事件状态表示"等待用户"，停滞时钟挂起。
_WAITING_STATES = frozenset({"permission_request", "ask_user_question"})

#: 2026-12-18：待决审批 request_id → 前台 watch 注册表 —— /permissions/{id}/answer
#: 路由应答后回调结束等待态（否则审批通过后的工具执行期仍被当作"等待用户"，
#: in-tool 档失效）。容量上限防泄漏（正常应答/事件推进都会清理）。
_APPROVAL_WATCHES: Dict[str, ForegroundStallWatch] = {}
_MAX_APPROVAL_WATCHES = 64


def register_approval_watch(request_id: str, watch: ForegroundStallWatch) -> None:
    """登记待决审批对应的前台 stall watch（fail-open，超限淘汰最旧）。"""
    if not request_id or watch is None:
        return
    try:
        if len(_APPROVAL_WATCHES) >= _MAX_APPROVAL_WATCHES:
            _APPROVAL_WATCHES.pop(next(iter(_APPROVAL_WATCHES)), None)
        _APPROVAL_WATCHES[str(request_id)] = watch
    except Exception:  # noqa: BLE001 — 注册失败不影响主流程
        logger.debug("register_approval_watch 失败", exc_info=True)


def resolve_approval_watch(request_id: str) -> None:
    """审批已应答 → 通知对应前台 watch 结束等待态（幂等；未命中静默）。"""
    try:
        watch = _APPROVAL_WATCHES.pop(str(request_id), None)
    except Exception:  # noqa: BLE001
        return
    if watch is not None:
        watch.on_approval_resolved()


def clear_approval_watches() -> None:
    """清空注册表（测试用）。"""
    _APPROVAL_WATCHES.clear()


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def _env_float(name: str, default: float, minimum: float = 0.001) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


@dataclass(frozen=True)
class StallConfig:
    """停滞分级配置（env 驱动，默认 idle 450s / in-tool 1200s / 3 次退避提醒）。"""

    enabled: bool = True
    idle_limit_s: float = DEFAULT_IDLE_LIMIT_S
    in_tool_limit_s: float = DEFAULT_IN_TOOL_LIMIT_S
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S
    max_reminders: int = DEFAULT_MAX_REMINDERS
    backoff: float = DEFAULT_BACKOFF

    @classmethod
    def from_env(cls) -> StallConfig:
        return cls(
            enabled=_env_flag(ENV_GUARD, True),
            idle_limit_s=_env_float(ENV_IDLE_S, DEFAULT_IDLE_LIMIT_S),
            in_tool_limit_s=_env_float(ENV_IN_TOOL_S, DEFAULT_IN_TOOL_LIMIT_S),
            poll_interval_s=_env_float(ENV_POLL_S, DEFAULT_POLL_INTERVAL_S),
            max_reminders=_env_int(ENV_MAX_REMINDERS, DEFAULT_MAX_REMINDERS),
            backoff=_env_float(ENV_BACKOFF, DEFAULT_BACKOFF),
        )


@dataclass(frozen=True)
class StallVerdict:
    """一次停滞判定（提醒 / 中止的信号）。"""

    tier: str  # "idle" | "in_tool"
    quiet_s: float
    threshold_s: float
    ordinal: int
    max_reminders: int

    def to_payload(self) -> Dict[str, Any]:
        """canonical 事件 / 通知载荷（数值取整秒，字段稳定）。"""
        return {
            "tier": self.tier,
            "quiet_s": int(self.quiet_s),
            "threshold_s": int(self.threshold_s),
            "ordinal": self.ordinal,
            "max_reminders": self.max_reminders,
        }

    def summary_text(self) -> str:
        phase = "工具执行" if self.tier == "in_tool" else "等待模型"
        return (
            f"{phase}已超过 {int(self.quiet_s)}s 无进展"
            f"（阈值 {int(self.threshold_s)}s，第 {self.ordinal}/{self.max_reminders} 次提醒）"
        )


def build_stalled_payload(verdict_payload: Dict[str, Any]) -> Dict[str, Any]:
    """把 ``StallVerdict.to_payload()`` 补全为 canonical ``task.stalled`` 载荷。"""
    quiet_s = verdict_payload.get("quiet_s", 0)
    threshold_s = verdict_payload.get("threshold_s", 0)
    ordinal = verdict_payload.get("ordinal", 1)
    max_reminders = verdict_payload.get("max_reminders", 1)
    phase = "工具执行" if verdict_payload.get("tier") == "in_tool" else "等待模型"
    return {
        **verdict_payload,
        "action": "remind",
        "summary": (
            f"{phase}已超过 {quiet_s}s 无进展"
            f"（阈值 {threshold_s}s，第 {ordinal}/{max_reminders} 次提醒）"
        ),
    }


async def emit_stalled_event(
    publish: Any,
    entity: Dict[str, Any],
    run_id: str,
    task_id: str,
    verdict_payload: Dict[str, Any],
) -> None:
    """发布 canonical ``task.stalled`` + 推 run 停滞通知（后台退避提醒路径）。"""
    from backend.services.orch_run_notifications import push_run_notification

    payload = build_stalled_payload(verdict_payload)
    await publish("task.stalled", entity, payload)
    # push_run_notification 自身吞错；与审批等待同一条通知通道。
    push_run_notification(
        run_id,
        "stalled",
        task_id=task_id,
        body=str(payload.get("summary") or ""),
    )


def stall_abort_error_message(verdict: StallVerdict) -> str:
    """前台 abort 的错误面文案（写入 chat failed 事件 / sessions.last_error）。"""
    phase = "工具执行" if verdict.tier == "in_tool" else "等待模型"
    return (
        f"stall_timeout: 超过 {int(verdict.threshold_s)} 秒无进展"
        f"（{phase}，已静默 {int(verdict.quiet_s)}s），已自动中止本轮"
    )


def stall_abort_error_if_applicable(
    raw_error: Optional[str], verdict: Optional[StallVerdict]
) -> Optional[str]:
    """failed 事件错误改写判定：仅当已触发 stall abort 且原错误为
    interrupted/空 时返回 ``stall_timeout`` 文案；否则 None（保持原错误）。"""
    if verdict is None:
        return None
    if raw_error and "interrupted" not in str(raw_error).lower():
        return None
    return stall_abort_error_message(verdict)


class StallTracker:
    """单个执行单元的进度时钟 + 分级停滞判定（纯逻辑，时钟可注入）。

    调用方在每个进度事件调用 ``touch()``，状态变化时调用 ``set_state()``，
    看门狗周期性调用 ``poll()`` 取判定。同一停滞段按 ``backoff`` 递增最多
    发出 ``max_reminders`` 次判定（ordinal 1..N）；任何 ``touch()`` 恢复活动
    都会重置停滞段。
    """

    def __init__(
        self,
        config: Optional[StallConfig] = None,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or StallConfig()
        self._now = now_fn
        self._last_progress_at = self._now()
        self.in_tool = False
        self.waiting = False
        self._stall_tier: Optional[str] = None
        self._ordinal = 0

    @property
    def ordinal(self) -> int:
        """当前停滞段已发出的判定次数（0 = 未处于停滞）。"""
        return self._ordinal

    @property
    def last_progress_at(self) -> float:
        return self._last_progress_at

    def _reset_stall(self) -> None:
        self._stall_tier = None
        self._ordinal = 0

    def touch(self, now: Optional[float] = None) -> bool:
        """记录一次进度活动；返回是否从停滞状态恢复。"""
        t = self._now() if now is None else now
        recovered = self._ordinal > 0
        self._last_progress_at = t
        self._reset_stall()
        return recovered

    def set_state(
        self,
        *,
        in_tool: bool,
        waiting: bool,
        now: Optional[float] = None,
    ) -> None:
        """更新阶段标志；进入/离开等待用户态时重置时钟（等待不计停滞）。"""
        t = self._now() if now is None else now
        if waiting != self.waiting:
            self._last_progress_at = t
            self._reset_stall()
        self.in_tool = bool(in_tool)
        self.waiting = bool(waiting)

    def poll(self, now: Optional[float] = None) -> Optional[StallVerdict]:
        """检查是否到下一次判定；返回新判定或 None（每次判定只发一次）。"""
        if not self.config.enabled:
            return None
        t = self._now() if now is None else now
        if self.waiting:
            # 等待用户期间：时钟挂起，停滞段作废。
            self._last_progress_at = t
            self._reset_stall()
            return None
        tier = "in_tool" if self.in_tool else "idle"
        threshold = (
            self.config.in_tool_limit_s
            if self.in_tool
            else self.config.idle_limit_s
        )
        quiet = t - self._last_progress_at
        if quiet < threshold:
            self._reset_stall()
            return None
        if self._stall_tier != tier:
            self._reset_stall()
            self._stall_tier = tier
        next_ordinal = self._ordinal + 1
        if next_ordinal > self.config.max_reminders:
            return None
        due_at = threshold * (self.config.backoff ** (next_ordinal - 1))
        if quiet + 1e-9 < due_at:
            return None
        self._ordinal = next_ordinal
        return StallVerdict(
            tier=tier,
            quiet_s=quiet,
            threshold_s=threshold,
            ordinal=next_ordinal,
            max_reminders=self.config.max_reminders,
        )


class ForegroundStallWatch:
    """交互式主 run（legacy_routes 流式消费侧）事件 → StallTracker 状态映射。

    消费 ``SageAgent.run_loop`` 的事件流即可驱动：
    - ``acting`` → 在飞工具集合加入（in-tool 计时）；
    - ``observing`` → 移除（按 tool_call_id 配对，缺失 id 时按占位/弹出兜底）；
    - ``permission_request`` / ``ask_user_question`` → 等待用户（时钟挂起）；
      下一其它事件恢复；
    - 任何事件都是进度活动（``touch``），含 content_delta/reasoning_delta/
      retry/heartbeat 等。
    """

    def __init__(
        self,
        config: Optional[StallConfig] = None,
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tracker = StallTracker(config, now_fn=now_fn)
        self._pending_tools: Set[str] = set()
        self._placeholder_seq = 0

    @property
    def config(self) -> StallConfig:
        return self.tracker.config

    def on_event(self, evt: Any) -> None:
        """喂一条 AgentEvent（任何异常都吞掉 —— 观测绝不打断主循环）。"""
        try:
            state = getattr(evt, "state", None)
            state_value = str(getattr(state, "value", state) or "")
            self.tracker.touch()
            if state_value == "acting":
                tc = getattr(evt, "tool_call", None)
                tid = getattr(tc, "id", None) if tc is not None else None
                if not tid:
                    self._placeholder_seq += 1
                    tid = f"__tool_{self._placeholder_seq}"
                self._pending_tools.add(str(tid))
            elif state_value == "observing":
                tr = getattr(evt, "tool_result", None)
                tid = getattr(tr, "tool_call_id", None) if tr is not None else None
                if tid:
                    self._pending_tools.discard(str(tid))
                elif self._pending_tools:
                    self._pending_tools.pop()
            elif state_value == "permission_request":
                req = getattr(evt, "permission_request", None) or {}
                rid = req.get("request_id") if isinstance(req, dict) else None
                if rid:
                    register_approval_watch(str(rid), self)
            self.tracker.set_state(
                in_tool=bool(self._pending_tools),
                waiting=state_value in _WAITING_STATES,
            )
        except Exception:  # noqa: BLE001 — 观测失败不阻塞主循环
            logger.debug("ForegroundStallWatch.on_event 失败", exc_info=True)

    def on_approval_resolved(self) -> None:
        """审批已应答（路由回调）：结束等待态并恢复计时（幂等，观测异常吞掉）。"""
        try:
            if not self.tracker.waiting:
                return
            self.tracker.set_state(
                in_tool=bool(self._pending_tools), waiting=False
            )
            self.tracker.touch()
        except Exception:  # noqa: BLE001 — 观测失败不阻塞主流程
            logger.debug("on_approval_resolved 失败", exc_info=True)

    def poll(self, now: Optional[float] = None) -> Optional[StallVerdict]:
        return self.tracker.poll(now)


async def watch_stall(
    tracker: StallTracker,
    on_verdict: Callable[[StallVerdict], Any],
    *,
    poll_interval_s: Optional[float] = None,
    stop_after_first: bool = False,
    pre_poll: Optional[Callable[[], bool]] = None,
) -> None:
    """看门狗协程：周期 ``poll`` 并在判定非空时回调（同步/异步皆可）。

    ``stop_after_first=True``（前台 abort 场景）在第一次判定后退出；否则
    持续运行直至被调用方 cancel（CancelledError 静默退出）。
    ``pre_poll`` 返回 True（如主循环处于用户暂停态）时本轮跳过判定并
    ``touch`` 刷新时钟（暂停不计停滞）。
    """
    interval = (
        poll_interval_s
        if poll_interval_s is not None
        else tracker.config.poll_interval_s
    )
    interval = max(0.005, float(interval))
    try:
        while True:
            await asyncio.sleep(interval)
            if pre_poll is not None and pre_poll():
                tracker.touch()
                continue
            verdict = tracker.poll()
            if verdict is None:
                continue
            try:
                result = on_verdict(verdict)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 — 回调异常不杀死看门狗/不掩盖主流程
                logger.warning("watch_stall 回调失败", exc_info=True)
            if stop_after_first:
                return
    except asyncio.CancelledError:
        return


__all__ = [
    "DEFAULT_BACKOFF",
    "DEFAULT_IDLE_LIMIT_S",
    "DEFAULT_IN_TOOL_LIMIT_S",
    "DEFAULT_MAX_REMINDERS",
    "DEFAULT_POLL_INTERVAL_S",
    "ENV_BACKOFF",
    "ENV_GUARD",
    "ENV_IDLE_S",
    "ENV_IN_TOOL_S",
    "ENV_MAX_REMINDERS",
    "ENV_POLL_S",
    "ForegroundStallWatch",
    "StallConfig",
    "StallTracker",
    "StallVerdict",
    "build_stalled_payload",
    "clear_approval_watches",
    "emit_stalled_event",
    "register_approval_watch",
    "resolve_approval_watch",
    "stall_abort_error_if_applicable",
    "stall_abort_error_message",
    "watch_stall",
]
