# ruff: noqa: UP006, UP007, UP035
# release/win7（Python 3.8）兼容：保留 typing 注解写法
"""prompt 缓存前缀指纹与逐会话漂移检测（P1-7）。

Anthropic 的缓存顺序是 tools → system → messages：工具声明或头部 system
的任何字节变化都会让整段缓存失效。本模块逐会话记录上一轮请求的
(头部 system, 工具 schema) 指纹，供 prompt cache 破坏归因回答
"这轮缓存为什么断"（原因 ``prefix_drift``）。

漂移观测**带时间戳**并按会话保留最近若干条：归因要回答的是"两次 usage
采样之间是否发生过漂移"，而不是"最近一次观测是否漂移"——后者会把上一轮
的漂移错配到本轮（全局近似），也会漏掉"漂移后又恢复"的中间态。

不做的事：**不冻结工具声明** —— 断开 MCP 后仍声明其工具会让模型调用
必然失败；漂移只用于归因，不用于掩盖变化。

全部 fail-safe：指纹计算失败只记为"无漂移"，绝不阻断聊天。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Deque, Optional, Sequence

logger = logging.getLogger(__name__)

#: 每会话状态上限（防内存无界增长）
MAX_SESSIONS = 512
#: 会话键长度上限（``session_id`` 客户端可控 → 防内存放大）
MAX_SESSION_KEY_CHARS = 128
#: 每会话保留的漂移观测条数（够覆盖相邻两次 usage 采样的时间跨度）
MAX_OBSERVATIONS = 32


@dataclass(frozen=True)
class PrefixFingerprint:
    """一轮请求的缓存前缀指纹（sha256 十六进制）。"""

    system: str  # 头部 system 的 sha256
    tools: str  # 工具 schema 列表的 sha256


def _stable_default(obj: Any) -> str:
    """``json.dumps`` 的 ``default``：不可序列化对象的稳定占位。

    用 ``str(obj)`` 会把 ``repr`` 里的内存地址带进指纹（``<MagicMock
    id=0x7f...>``）→ 同一份 schema 每轮指纹都不同 → **每轮都误报漂移**，
    归因结论直接失效。故只取类型名，不含任何进程级信息。
    """
    return f"<{type(obj).__name__}>"


def compute_prefix_fingerprint(
    system_head: str, tools: Optional[Sequence[Any]] = None
) -> PrefixFingerprint:
    """计算缓存前缀指纹。

    工具列表按 ``json.dumps(sort_keys=True)`` 序列化：dict 键序不影响指纹
    （同一 schema 的不同构造顺序视为相同），列表元素顺序影响指纹
    （tools 数组顺序本身就是前缀的一部分）。
    """
    system_text = system_head or ""
    try:
        tools_text = json.dumps(
            list(tools or []),
            sort_keys=True,
            ensure_ascii=False,
            default=_stable_default,
        )
    except Exception:  # noqa: BLE001 — 不可序列化时退回稳定占位，仍可比对
        tools_text = "<unserializable-tools>"
    return PrefixFingerprint(
        system=hashlib.sha256(system_text.encode("utf-8")).hexdigest(),
        tools=hashlib.sha256(tools_text.encode("utf-8")).hexdigest(),
    )


@dataclass(frozen=True)
class _Observation:
    """一次漂移观测（时间戳 + 是否漂移）。"""

    ts_ms: int
    drifted: bool


class _State:
    __slots__ = ("fingerprint", "observations")

    def __init__(self, fingerprint: PrefixFingerprint, ts_ms: int) -> None:
        self.fingerprint = fingerprint
        self.observations: Deque[_Observation] = deque(maxlen=MAX_OBSERVATIONS)
        self.observations.append(_Observation(ts_ms=ts_ms, drifted=False))


class PrefixStabilityTracker:
    """逐会话前缀漂移检测（进程内、有界 LRU、线程安全）。

    首次观测只建立基线（后端重启后重新建基线，不算漂移）；之后与上一轮
    比对，变化记为漂移并更新基线。每次观测带时间戳入队，供归因按
    "两次采样之间"查询。
    """

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self._lock = threading.Lock()
        self._state: OrderedDict[str, _State] = OrderedDict()
        self._max_sessions = max(1, int(max_sessions))

    def observe(
        self,
        session_id: Optional[str],
        system_head: str,
        tools: Optional[Sequence[Any]] = None,
        ts_ms: Optional[int] = None,
    ) -> bool:
        """观测本轮前缀，返回本轮是否发生漂移（首次观测恒 False）。

        Args:
            ts_ms: 观测时刻（epoch 毫秒）；默认取当前时间。调用方可传入
                业务侧时间戳以便与 usage 采样对齐。
        """
        if not session_id or len(session_id) > MAX_SESSION_KEY_CHARS:
            return False
        try:
            fingerprint = compute_prefix_fingerprint(system_head, tools)
        except Exception as exc:  # noqa: BLE001 — 指纹失败按无漂移处理
            logger.debug("前缀指纹计算失败: %s", exc)
            return False
        stamp = int(ts_ms) if ts_ms is not None else int(time.time() * 1000)
        with self._lock:
            state = self._state.get(session_id)
            if state is None:
                self._state[session_id] = _State(fingerprint, stamp)
                drifted = False
            else:
                drifted = state.fingerprint != fingerprint
                state.fingerprint = fingerprint
                state.observations.append(_Observation(ts_ms=stamp, drifted=drifted))
                self._state.move_to_end(session_id)
            while len(self._state) > self._max_sessions:
                self._state.popitem(last=False)
            return drifted

    def last_drifted(self, session_id: Optional[str]) -> bool:
        """该会话最近一次观测是否发生漂移（未知会话恒 False）。

        仅供诊断/测试；归因请用 :meth:`drifted_between`（按时间窗查询）。
        """
        if not session_id:
            return False
        with self._lock:
            state = self._state.get(session_id)
            if state is None or not state.observations:
                return False
            return bool(state.observations[-1].drifted)

    def drifted_between(
        self, session_id: Optional[str], start_ms: int, end_ms: int
    ) -> bool:
        """``(start_ms, end_ms]`` 时间窗内是否发生过漂移。

        归因用：两次 usage 采样各有时间戳，缓存断在两次采样之间 → 只有落
        在该窗口内的漂移观测才是候选解释。窗口外（含更早的漂移）不算。

        边界：``start_ms >= end_ms`` 或时间戳非法 → 恒 False（不猜）。
        """
        if not session_id:
            return False
        try:
            start = int(start_ms)
            end = int(end_ms)
        except (TypeError, ValueError):
            return False
        if start <= 0 or end <= 0 or start >= end:
            return False
        with self._lock:
            state = self._state.get(session_id)
            if state is None:
                return False
            return any(
                start < obs.ts_ms <= end and obs.drifted
                for obs in state.observations
            )

    def observation_count(self, session_id: Optional[str]) -> int:
        """该会话已记录的漂移观测条数（未知会话为 0）。"""
        if not session_id:
            return 0
        with self._lock:
            state = self._state.get(session_id)
            return len(state.observations) if state is not None else 0

    def has_session(self, session_id: Optional[str]) -> bool:
        """是否已有该会话的前缀基线。"""
        if not session_id:
            return False
        with self._lock:
            return session_id in self._state

    def clear(self) -> None:
        with self._lock:
            self._state.clear()


_tracker_lock = threading.Lock()
_tracker: Optional[PrefixStabilityTracker] = None


def prefix_stability_tracker() -> PrefixStabilityTracker:
    """进程级单例漂移追踪器。"""
    global _tracker
    if _tracker is None:
        with _tracker_lock:
            if _tracker is None:
                _tracker = PrefixStabilityTracker()
    return _tracker


def reset_prefix_stability() -> None:
    """测试用：丢弃单例与全部状态。"""
    global _tracker
    with _tracker_lock:
        _tracker = None


__all__ = [
    "MAX_OBSERVATIONS",
    "MAX_SESSIONS",
    "MAX_SESSION_KEY_CHARS",
    "PrefixFingerprint",
    "PrefixStabilityTracker",
    "compute_prefix_fingerprint",
    "prefix_stability_tracker",
    "reset_prefix_stability",
]
