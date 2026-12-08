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

import hashlib
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.chat.compaction import estimate_messages_tokens
from backend.chat.compaction_support import msg_content, msg_field, msg_role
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


#: 模块级默认单例。key 为 None 的调用方（旧行为）使用它。
session_estimator = RunningEstimator()

#: 按 key（如 "provider:model"）隔离的估算器注册表。避免小窗口模型的
#: EMA 校准比例污染大窗口模型——provider usage 的偏差比与模型窗口强相关。
#: 键数量受模型数量约束；锁保护后台线程首次创建的竞态。
_estimators: Dict[str, RunningEstimator] = {}
_estimators_lock = threading.Lock()


def estimator_for(key: Optional[str]) -> RunningEstimator:
    """取按模型/路由隔离的估算器。

    - ``key`` 为空（None/""）→ 返回默认 :data:`session_estimator`，保持
      旧调用方与测试的语义不变。
    - 否则按 key 惰性创建并缓存，调用方通常在每次 run 传入
      ``f"{provider}:{model}"``。
    """
    if not key:
        return session_estimator
    with _estimators_lock:
        estimator = _estimators.get(key)
        if estimator is None:
            estimator = RunningEstimator()
            _estimators[key] = estimator
    return estimator


def reset_estimators() -> None:
    """重置默认实例与全部注册实例（测试用）。"""
    session_estimator.reset()
    with _estimators_lock:
        for estimator in _estimators.values():
            estimator.reset()
        _estimators.clear()


def _message_fingerprint(message: Any) -> str:
    """消息内容指纹（role + content + tool_call_id），用于锚点前缀校验。"""
    digest = hashlib.sha256()
    digest.update(str(msg_role(message)).encode("utf-8"))
    digest.update(b"\x00")
    digest.update(str(msg_content(message)).encode("utf-8"))
    digest.update(b"\x00")
    digest.update(str(msg_field(message, "tool_call_id") or "").encode("utf-8"))
    return digest.hexdigest()


def _prefix_fingerprint(messages: List[Dict[str, Any]]) -> str:
    """整段前缀的逐条指纹（用于锚点严格匹配，替代"末条指纹回溯搜索"）。"""
    digest = hashlib.sha256()
    for message in messages:
        digest.update(_message_fingerprint(message).encode("ascii"))
        digest.update(b"\x01")
    return digest.hexdigest()


class UsageAnchor:
    """P0: provider usage 锚点（hermes ``usage_anchor.py`` 强化版）。

    记录上次成功请求的 ``prompt_tokens``、``completion_tokens``、消息条数
    ``base_count`` 与整段前缀指纹。下次估算时只有"前缀逐条未变"才使用锚点
    （固定 ``base_count`` 定位，不再在列表里回溯搜索末条指纹）；预测下一次
    prompt 大小 = ``prompt_tokens + completion_tokens + 新增轮次估算``——
    completion 近似本次响应进入下一次 prompt 的 token，delta 的首条
    assistant 正是该响应本身，已计入 completion，需要跳过。

    ``model_key``（如 ``"provider:model"``）可选：capture 与查询都给出且
    不一致时锚点失效，避免模型切换后沿用旧校准。
    """

    def __init__(self) -> None:
        self._prompt_tokens: Optional[int] = None
        self._completion_tokens: int = 0
        self._base_count: int = 0
        self._prefix_fingerprint: Optional[str] = None
        self._model_key: Optional[str] = None
        self._valid = False

    def capture(
        self,
        messages: List[Dict[str, Any]],
        provider_usage: Optional[Dict[str, Any]],
        *,
        model_key: Optional[str] = None,
    ) -> None:
        if not provider_usage or not messages:
            return
        prompt_tokens = provider_usage.get("prompt_tokens")
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            return
        completion = provider_usage.get("completion_tokens")
        self._prompt_tokens = prompt_tokens
        self._completion_tokens = (
            completion if isinstance(completion, int) and completion > 0 else 0
        )
        self._base_count = len(messages)
        self._prefix_fingerprint = _prefix_fingerprint(messages)
        self._model_key = model_key or None
        self._valid = True

    def total_request_tokens(
        self,
        messages: List[Dict[str, Any]],
        *,
        model_key: Optional[str] = None,
    ) -> Optional[int]:
        if (
            not self._valid
            or self._prompt_tokens is None
            or self._prefix_fingerprint is None
        ):
            return None
        if model_key and self._model_key and model_key != self._model_key:
            return None
        if len(messages) < self._base_count:
            return None
        if (
            _prefix_fingerprint(messages[: self._base_count])
            != self._prefix_fingerprint
        ):
            return None
        delta = list(messages[self._base_count :])
        if delta and msg_role(delta[0]) == "assistant":
            delta = delta[1:]
        return (
            self._prompt_tokens
            + self._completion_tokens
            + estimate_messages_tokens(delta)
        )

    def reset(self) -> None:
        self._prompt_tokens = None
        self._completion_tokens = 0
        self._base_count = 0
        self._prefix_fingerprint = None
        self._model_key = None
        self._valid = False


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
    "UsageAnchor",
    "estimator_for",
    "measure_request_messages",
    "reset_estimators",
    "session_estimator",
]
