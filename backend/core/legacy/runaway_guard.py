"""多信号 runaway 守卫（2026-12-18，round5 对标 minimax runaway-guard）。

在既有 B2 复读守卫（相同「工具名+参数」签名累计计数 → 软提醒/硬拦截）之上，
补「多信号」软提醒：每步从 ``StepRecord`` 的增量观测里识别

- ``abab_cycle``        —— 最近工具调用签名呈 A,B,A,B 交替（每签名各 2 次，
                           单签名累计计数察觉不到）；
- ``same_error``        —— 窗口内相同错误结果 digest 重复出现（换参数撞同一堵墙）；
- ``unchanged_result``  —— 窗口内相同非空结果 digest 重复出现（轮询类工具参数
                           微变但结果不变）；
- ``unchanged_progress`` —— 连续多步 ``productive=False``（无新结果/无改动）。

命中后由 run_loop 注入一条 system 软提醒（每类信号全 run 至多一次，不硬阻断；
硬拦截仍归 B2 ``repeat_hard``）。``SAGE_RUNAWAY_GUARD=0`` 整体关闭。

纯逻辑无 IO（与 ``iteration_budget`` 同风格，便于单测）。
"""

from __future__ import annotations

import logging
import os
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, FrozenSet, Optional, Tuple

from backend.core.legacy.iteration_budget import StepRecord

logger = logging.getLogger(__name__)

#: 信号名（``RunawayVerdict.signal``）
SIGNAL_ABAB = "abab_cycle"
SIGNAL_SAME_ERROR = "same_error"
SIGNAL_UNCHANGED_RESULT = "unchanged_result"
SIGNAL_UNCHANGED_PROGRESS = "unchanged_progress"

#: 默认阈值（保守：窗口 8 / 重复 2–3 次）
DEFAULT_WINDOW = 8
DEFAULT_SAME_ERROR_LIMIT = 2
DEFAULT_UNCHANGED_RESULT_LIMIT = 3
DEFAULT_NO_PROGRESS_LIMIT = 3

#: 提醒文案（detail 会追加在括号中；总长控制在 ~300 字符内）
_NUDGES: Dict[str, str] = {
    SIGNAL_ABAB: (
        "检测到工具调用在两种操作间交替循环（ABAB）。请停止重复，重新评估目标，"
        "换一种策略或基于已有信息继续。"
    ),
    SIGNAL_SAME_ERROR: (
        "检测到相同的工具错误重复出现。请先修复报错原因，不要原样重试。"
    ),
    SIGNAL_UNCHANGED_RESULT: (
        "检测到相同的工具结果重复出现（结果没有变化）。请改变查询条件/参数，"
        "或基于已有信息继续推进。"
    ),
    SIGNAL_UNCHANGED_PROGRESS: (
        "最近几步没有产生新的信息或改动。请检查是否卡在重复操作上，"
        "尝试新方法或汇报当前进展。"
    ),
}


@dataclass(frozen=True)
class RunawayConfig:
    """守卫生效开关与阈值。"""

    enabled: bool = True
    window: int = DEFAULT_WINDOW
    same_error_limit: int = DEFAULT_SAME_ERROR_LIMIT
    unchanged_result_limit: int = DEFAULT_UNCHANGED_RESULT_LIMIT
    no_progress_limit: int = DEFAULT_NO_PROGRESS_LIMIT

    @classmethod
    def from_env(cls) -> RunawayConfig:
        raw = os.getenv("SAGE_RUNAWAY_GUARD", "1").strip().lower()
        enabled = raw not in ("0", "false", "off", "no")
        return cls(enabled=enabled)


@dataclass(frozen=True)
class RunawayVerdict:
    """一次信号命中：信号名 + 简短证据 + 注入用 system 提醒文本。"""

    signal: str
    detail: str
    nudge: str


def _tool_name(signature: str) -> str:
    """从 ``工具名:参数JSON`` 签名里取工具名（容错无冒号）。"""
    return signature.split(":", 1)[0] or signature


def _make_verdict(signal: str, detail: str) -> RunawayVerdict:
    return RunawayVerdict(
        signal=signal,
        detail=detail,
        nudge=f"{_NUDGES[signal]}（{detail}）",
    )


class RunawayGuard:
    """多信号 runaway 守卫（逐步喂 ``StepRecord``，返回**首次**触发的 verdicts）。

    - 每类信号全 run 至多返回一次（``notified_signals`` 可查）；
    - 判定基于滑动窗口（``window`` 个工具调用 / 结果 / 错误 digest）；
    - ``enabled=False`` 时 ``record_step`` 恒返回空元组且不更新状态。
    """

    def __init__(self, config: Optional[RunawayConfig] = None) -> None:
        self.config = config or RunawayConfig()
        window = max(4, int(self.config.window))
        self._flat_signatures: Deque[str] = deque(maxlen=window)
        self._result_digests: Deque[str] = deque(maxlen=window)
        self._error_digests: Deque[str] = deque(maxlen=window)
        self._unproductive_streak = 0
        self._notified: set = set()

    @classmethod
    def from_env(cls) -> RunawayGuard:
        return cls(RunawayConfig.from_env())

    @property
    def notified_signals(self) -> FrozenSet[str]:
        return frozenset(self._notified)

    def record_step(self, record: StepRecord) -> Tuple[RunawayVerdict, ...]:
        """记录一步（一次 LLM 响应 + 其工具结果）；返回本次首次触发的信号。"""
        if not self.config.enabled:
            return ()
        self._flat_signatures.extend(record.signatures)
        self._result_digests.extend(record.result_digests)
        self._error_digests.extend(record.error_hashes)
        if record.productive:
            self._unproductive_streak = 0
        else:
            self._unproductive_streak += 1

        verdicts = []
        for verdict in (
            self._check_abab(),
            self._check_same_error(),
            self._check_unchanged_result(),
            self._check_unchanged_progress(),
        ):
            if verdict is None or verdict.signal in self._notified:
                continue
            self._notified.add(verdict.signal)
            verdicts.append(verdict)
        return tuple(verdicts)

    # ------------------------------------------------------------------
    # 各信号判定（命中返回 verdict，否则 None；去重在 record_step 统一做）
    # ------------------------------------------------------------------

    def _check_abab(self) -> Optional[RunawayVerdict]:
        sigs = list(self._flat_signatures)
        if len(sigs) < 4:
            return None
        first, second, third, fourth = sigs[-4], sigs[-3], sigs[-2], sigs[-1]
        if first == third and second == fourth and first != second:
            # detail 仅展示工具名，避免把完整参数 JSON 塞进提醒
            return _make_verdict(
                SIGNAL_ABAB,
                f"{_tool_name(first)} ↔ {_tool_name(second)} 交替重复",
            )
        return None

    def _check_same_error(self) -> Optional[RunawayVerdict]:
        _dup, count = self._max_dup(self._error_digests)
        if count < max(2, int(self.config.same_error_limit)):
            return None
        return _make_verdict(SIGNAL_SAME_ERROR, f"相同错误重复出现 {count} 次")

    def _check_unchanged_result(self) -> Optional[RunawayVerdict]:
        _dup, count = self._max_dup(self._result_digests)
        if count < max(2, int(self.config.unchanged_result_limit)):
            return None
        return _make_verdict(SIGNAL_UNCHANGED_RESULT, f"相同结果重复出现 {count} 次")

    def _check_unchanged_progress(self) -> Optional[RunawayVerdict]:
        limit = max(2, int(self.config.no_progress_limit))
        if self._unproductive_streak < limit:
            return None
        return _make_verdict(
            SIGNAL_UNCHANGED_PROGRESS,
            f"连续 {self._unproductive_streak} 步无新进展",
        )

    @staticmethod
    def _max_dup(digests: Deque[str]) -> Tuple[Optional[str], int]:
        """返回窗口内出现次数最多的 digest 及其次数（空窗口 → (None, 0)）。"""
        if not digests:
            return None, 0
        counts: Dict[str, int] = {}
        for digest in digests:
            counts[digest] = counts.get(digest, 0) + 1
        best = max(counts.items(), key=lambda kv: kv[1])
        return best[0], best[1]


__all__ = [
    "RunawayConfig",
    "RunawayVerdict",
    "RunawayGuard",
    "SIGNAL_ABAB",
    "SIGNAL_SAME_ERROR",
    "SIGNAL_UNCHANGED_RESULT",
    "SIGNAL_UNCHANGED_PROGRESS",
    "DEFAULT_WINDOW",
    "DEFAULT_SAME_ERROR_LIMIT",
    "DEFAULT_UNCHANGED_RESULT_LIMIT",
    "DEFAULT_NO_PROGRESS_LIMIT",
]
