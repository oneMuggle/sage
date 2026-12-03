# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""上下文压力计量（DSH 对标 R4，TM1）。

对标 deepseek-harness 的 token-meter：对**已装配**的请求消息做确定性
估算，输出 total / by_role / budget / pressure——回答"当前请求用了多少
上下文、各部分占多少、离窗口上限还有多远"。

口径纪律：估算复用 ``compaction.estimate_messages_tokens``（与
WorkingMemory / 压缩阈值同源），本轮**不引入新估算口径、不改任何预算
阈值行为**——纯计量，无副作用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.chat.compaction import estimate_messages_tokens
from backend.chat.history_context import history_token_budget

#: H1: EMA 平滑系数（单次锚定权重 0.2，历史权重 0.8）
_EMA_ALPHA: float = 0.2

#: H1: 单次锚定接受的最大偏差比（防止极端异常值把校准带飞）
_MAX_ANCHOR_RATIO: float = 2.0


class RunningEstimator:
    """H1: 跨请求 EMA 校准器。

    维护一个 ``_correction_ratio``，每次 provider 返回实际 ``prompt_tokens``
    时用 EMA 更新：

        ratio = provider_tokens / estimated_tokens
        _correction_ratio = (1 - alpha) * _correction_ratio + alpha * ratio

    后续估算乘以 ``_correction_ratio`` 校正。

    用法::

        estimator = RunningEstimator()
        # 每次请求后：
        estimator.anchor(estimated=1000, provider_tokens=1200)
        # 后续估算：
        corrected = estimator.corrected_estimate(raw_estimate=1000)
        # corrected ≈ 1000 * 1.2 = 1200

    测试用 :meth:`reset` 清零（模块级单例跨测试用例会积累状态）。
    """

    def __init__(self, alpha: float = _EMA_ALPHA) -> None:
        self._alpha = alpha
        self._correction_ratio: float = 1.0
        self._anchor_count: int = 0

    def anchor(self, estimated: int, provider_tokens: int) -> None:
        """用 provider 实际值校准偏差比。

        Args:
            estimated: 本次请求的启发式估算值
            provider_tokens: provider 返回的实际 prompt_tokens

        忽略：estimated <= 0、provider_tokens <= 0、
        偏差比超过 ``_MAX_ANCHOR_RATIO`` 的异常值。
        """
        if estimated <= 0 or provider_tokens <= 0:
            return
        ratio = provider_tokens / estimated
        if ratio > _MAX_ANCHOR_RATIO or ratio < 1.0 / _MAX_ANCHOR_RATIO:
            return
        self._correction_ratio = (
            (1.0 - self._alpha) * self._correction_ratio + self._alpha * ratio
        )
        self._anchor_count += 1

    def corrected_estimate(self, raw_estimate: int) -> int:
        """返回校正后的估算值。"""
        return int(raw_estimate * self._correction_ratio)

    @property
    def correction_ratio(self) -> float:
        """当前校正值（1.0 表示无偏差）。"""
        return self._correction_ratio

    @property
    def anchor_count(self) -> int:
        """已接受的锚定次数（诊断用）。"""
        return self._anchor_count

    def reset(self) -> None:
        """测试用：重置校准状态。"""
        self._correction_ratio = 1.0
        self._anchor_count = 0


#: 模块级单例。每次请求后调用 anchor() 校准，prepare() 中读取校正值。
session_estimator = RunningEstimator()


@dataclass
class ContextPressure:
    """一次请求的上下文水位快照。"""

    total_tokens: int
    budget_tokens: int
    pressure: float
    by_role: Dict[str, int] = field(default_factory=dict)
    #: 与 budget 同源的口径说明（防两条预算线漂移时误读）
    estimator: str = "estimate_messages_tokens"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_tokens": self.total_tokens,
            "budget_tokens": self.budget_tokens,
            "pressure": round(self.pressure, 4),
            "by_role": dict(self.by_role),
            "estimator": self.estimator,
        }


def measure_request_messages(
    messages: List[Dict[str, Any]],
    effective_window: Optional[int] = None,
) -> ContextPressure:
    """计量已装配请求消息的上下文水位（纯函数）。

    Args:
        messages: ``build_request_messages[_from_events]`` 的产出
            （``[system, attachments?, *history, trailing_system?, user]``）。
        effective_window: catalog 解析的模型窗口；None 时 budget 走
            ``history_token_budget`` 的 env/settings 回退链（与截断同源）。

    Returns:
        :class:`ContextPressure`。``pressure = total / budget`` 封顶 1.0；
        budget ≤ 0（极端小窗口/配置错误）时恒 1.0，让上层"接近满"的
        语义 fail-safe。
    """
    total = 0
    by_role: Dict[str, int] = {}
    for msg in messages:
        cost = estimate_messages_tokens([msg])
        total += cost
        role = str(msg.get("role") or "unknown")
        by_role[role] = by_role.get(role, 0) + cost

    budget = history_token_budget(effective_window)
    pressure = 1.0 if budget <= 0 else min(1.0, total / budget)
    return ContextPressure(
        total_tokens=total,
        budget_tokens=budget,
        pressure=pressure,
        by_role=by_role,
    )


__all__ = [
    "ContextPressure",
    "RunningEstimator",
    "measure_request_messages",
    "session_estimator",
]
