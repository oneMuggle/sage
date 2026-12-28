"""
闲时自主目标执行系统 — 数据模型定义

该模块定义了自主目标系统的核心数据结构：
- Goal: 用户定义的目标
- Checkpoint: 可验证的检查点
- ExecutionRound: 执行轮次记录
- TimeWindow: 时间窗口配置
- ExecutionBudget: 执行预算配置
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from backend.domain.execution_conditions import (
    ExecutionCondition,
    TriggerMode,
)
from backend.domain.time_utils import LOCAL_TIMEZONE, ensure_utc, utc_now


class GoalStatus(str, Enum):
    """目标状态"""
    PENDING = "pending"          # 等待执行
    RUNNING = "running"          # 执行中
    WAITING = "waiting"          # 显式等待（屏障见 Goal.wait_on，不计轮预算）
    PAUSED = "paused"            # 暂停（用户手动或预算暂停）
    BLOCKED = "blocked"          # 被阻塞（附原因码，不自动续轮）
    DISARMED = "disarmed"        # 解除自动续轮（状态保留，不自动执行）
    #: G12：LLM 配额/限流（非普通失败）——到达 recoverable_at 后自动回 PENDING，
    #: 不计入同因失败熔断。
    USAGE_LIMITED = "usage_limited"
    #: v56：完成判定满足但 require_acceptance=true —— 等用户验收（accept → COMPLETED，
    #: reject(feedback) → PENDING 并把反馈注入下一轮）。
    AWAITING_ACCEPTANCE = "awaiting_acceptance"
    COMPLETED = "completed"      # 已完成
    FAILED = "failed"            # 失败
    CANCELLED = "cancelled"      # 已取消


@dataclass
class BlockReason:
    """目标被阻塞的原因。"""
    code: str       # "no-progress" | "round-limit" | "dependency-missing" | "user-request"
    detail: str     # 人类可读描述

    def to_dict(self) -> Dict[str, str]:
        return {"code": self.code, "detail": self.detail}

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, str]]) -> Optional[BlockReason]:
        if data is None:
            return None
        return cls(code=data["code"], detail=data.get("detail", ""))


class GoalReasonCode:
    """关闭式暂停/阻塞原因目录（机器可路由，v36）。

    前端与诊断按 code 分支，不再解析自然语言 ``last_error``。
    """

    NO_PROGRESS = "no-progress"
    SAME_ERROR = "same-error"
    STOP_ON_FAILURE = "stop-on-failure"
    ROUND_LIMIT = "round-limit"
    TIME_BUDGET = "time-budget"
    TOKEN_BUDGET = "token-budget"
    RESTART = "restart"
    VERIFIER_IMPOSSIBLE = "verifier-impossible"
    USAGE_LIMITED = "usage-limited"
    USER_REQUEST = "user-request"
    #: 动态执行条件在轮次边界失效，目标回到 pending 等待下次调度。
    CONDITION_UNMET = "condition-unmet"
    #: G8：确定性质量门禁连续失败达上限，目标自动阻塞。
    GATE_FAILED = "gate-failed"
    #: G9：目标显式进入等待（wait_on 屏障）。
    WAIT = "wait"
    #: v56：长轮落在时间窗外，暂停等窗口（不再是"无原因暂停"）。
    OUT_OF_WINDOW = "out-of-window"


class PricingTier(str, Enum):
    """定价等级"""
    PEAK = "peak"                # 高峰 1.0x
    STANDARD = "standard"        # 平峰 0.7x
    OFF_PEAK = "off_peak"        # 闲时 0.5x
    DYNAMIC = "dynamic"          # 动态定价


class CheckpointType(str, Enum):
    """检查点类型"""
    FILE = "file"                # 文件检查（存在、行数、内容匹配）
    COMMAND = "command"          # 命令执行检查（测试通过、覆盖率达标）
    CODE = "code"                # 代码质量检查（无 lint 错误、无循环依赖）
    CUSTOM = "custom"            # 用户自定义检查


class DegradationLevel(str, Enum):
    """降级等级"""
    NONE = "none"                            # 无降级
    MODEL_DOWNGRADE = "model_downgrade"      # 降级模型
    TASK_SIMPLIFY = "task_simplify"          # 简化任务
    STOPPED = "stopped"                      # 已停止


@dataclass
class TimeWindow:
    """时间窗口配置"""
    off_peak_start: str = "22:00"          # 闲时开始时间 (HH:MM)
    off_peak_end: str = "06:00"            # 闲时结束时间 (HH:MM)
    weekends_off_peak: bool = True         # 周末是否全天闲时
    holidays: List[str] = field(default_factory=list)  # 节假日列表 (YYYY-MM-DD)
    min_pricing_tier: PricingTier = PricingTier.OFF_PEAK  # 最低定价等级要求
    timezone: str = LOCAL_TIMEZONE         # 时区: 'local' | IANA (默认本地)

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于 JSON 存储）"""
        return {
            "off_peak_start": self.off_peak_start,
            "off_peak_end": self.off_peak_end,
            "weekends_off_peak": self.weekends_off_peak,
            "holidays": self.holidays,
            "min_pricing_tier": self.min_pricing_tier.value,
            "timezone": self.timezone,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TimeWindow:
        """从字典创建"""
        return cls(
            off_peak_start=data.get("off_peak_start", "22:00"),
            off_peak_end=data.get("off_peak_end", "06:00"),
            weekends_off_peak=data.get("weekends_off_peak", True),
            holidays=data.get("holidays", []),
            min_pricing_tier=PricingTier(data.get("min_pricing_tier", "off_peak")),
            timezone=data.get("timezone", LOCAL_TIMEZONE),
        )


@dataclass
class GoalContract:
    """完成契约（v56，对标 hermes Completion Contract 五字段）。

    契约同时进入 Planner 的每轮请求与 verifier 判定 prompt：用户与 AI 在
    立项前敲定的"做什么 / 怎么验 / 什么不能做 / 边界在哪 / 何时止损"。
    所有字段可空；全空时序列化为 None（不落库噪音）。
    """

    outcome: str = ""
    verification: str = ""
    constraints: str = ""
    boundaries: str = ""
    stop_when: str = ""

    def is_empty(self) -> bool:
        return not any(
            value.strip()
            for value in (
                self.outcome,
                self.verification,
                self.constraints,
                self.boundaries,
                self.stop_when,
            )
        )

    def to_dict(self) -> Dict[str, str]:
        return {
            "outcome": self.outcome,
            "verification": self.verification,
            "constraints": self.constraints,
            "boundaries": self.boundaries,
            "stop_when": self.stop_when,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> Optional[GoalContract]:
        if not isinstance(data, dict):
            return None
        contract = cls(
            outcome=str(data.get("outcome") or ""),
            verification=str(data.get("verification") or ""),
            constraints=str(data.get("constraints") or ""),
            boundaries=str(data.get("boundaries") or ""),
            stop_when=str(data.get("stop_when") or ""),
        )
        return None if contract.is_empty() else contract


@dataclass
class ExecutionBudget:
    """执行预算"""
    max_rounds: int = 10                   # 最大轮次
    max_hours: float = 8.0                 # 最大执行时间（小时）
    max_tokens: int = 1_000_000            # 最大 token 消耗
    stop_on_failure: bool = False          # 失败时是否立即停止

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "max_rounds": self.max_rounds,
            "max_hours": self.max_hours,
            "max_tokens": self.max_tokens,
            "stop_on_failure": self.stop_on_failure,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ExecutionBudget:
        """从字典创建"""
        return cls(
            max_rounds=data.get("max_rounds", 10),
            max_hours=data.get("max_hours", 8.0),
            max_tokens=data.get("max_tokens", 1_000_000),
            stop_on_failure=data.get("stop_on_failure", False),
        )


@dataclass
class Checkpoint:
    """检查点"""
    id: str                                # 检查点唯一 ID
    type: CheckpointType                   # 检查点类型
    description: str                       # 描述（如"测试覆盖率 >= 80%"）
    verification_command: Optional[str] = None  # 验证命令（如 pytest --cov=...）
    file_path: Optional[str] = None        # 文件路径（文件检查用）
    expected_pattern: Optional[str] = None # 期望模式（正则表达式或字面量）
    verified: bool = False                 # 是否已验证
    verified_at: Optional[datetime] = None # 验证时间
    #: G13：加权里程碑聚合权重（默认等权 1.0；非正/非法值按 1.0 处理）。
    weight: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "id": self.id,
            "type": self.type.value,
            "description": self.description,
            "verification_command": self.verification_command,
            "file_path": self.file_path,
            "expected_pattern": self.expected_pattern,
            "verified": self.verified,
            "verified_at": self.verified_at.isoformat() if self.verified_at else None,
            "weight": self.weight,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Checkpoint:
        """从字典创建"""
        verified_at = None
        if data.get("verified_at"):
            verified_at = ensure_utc(datetime.fromisoformat(data["verified_at"]))

        try:
            weight = float(data.get("weight", 1.0))
        except (TypeError, ValueError):
            weight = 1.0
        if not (weight > 0 and weight < float("inf")):
            weight = 1.0  # 非正 / NaN / inf 一律按等权（domain 层禁 import math）

        return cls(
            id=data["id"],
            type=CheckpointType(data["type"]),
            description=data["description"],
            verification_command=data.get("verification_command"),
            file_path=data.get("file_path"),
            expected_pattern=data.get("expected_pattern"),
            verified=data.get("verified", False),
            verified_at=verified_at,
            weight=weight,
        )


@dataclass
class ExecutionRound:
    """执行轮次"""
    round_number: int                      # 轮次编号
    started_at: datetime                   # 开始时间
    completed_at: Optional[datetime] = None  # 完成时间
    tasks_executed: int = 0                # 执行的任务数
    tasks_succeeded: int = 0               # 成功的任务数
    tasks_failed: int = 0                  # 失败的任务数
    tokens_used: int = 0                   # 消耗的 token 数
    checkpoints_verified: int = 0          # 验证的检查点数
    degradation_level: DegradationLevel = DegradationLevel.NONE  # 降级等级
    error_message: Optional[str] = None    # 错误信息
    llm_review: Optional[str] = None       # LLM 审查意见
    #: G6：本轮回复/结果指纹与是否产生真实工具动作（双 no-progress 计数器）。
    reply_fingerprint: Optional[str] = None
    tool_activity: bool = True
    #: G7：verifier 生命周期（每轮审计结果可回看）。
    verifier_source: Optional[str] = None
    verifier_confidence: Optional[float] = None
    verifier_verdict: Optional[str] = None
    next_action: Optional[str] = None
    gap_fingerprint: Optional[str] = None
    #: G8：本轮确定性质量门禁失败详情（通过或无门禁为 None）。
    gate_failure: Optional[Dict[str, Any]] = None
    #: G12：本轮因 LLM 配额/限流提前终止的标记
    #: （``{"recoverable_at": iso}``）；普通轮为 None。此类轮不计入
    #: 同因失败熔断，由执行循环把目标收口为 USAGE_LIMITED。
    usage_limited: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "round_number": self.round_number,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "tasks_executed": self.tasks_executed,
            "tasks_succeeded": self.tasks_succeeded,
            "tasks_failed": self.tasks_failed,
            "tokens_used": self.tokens_used,
            "checkpoints_verified": self.checkpoints_verified,
            "degradation_level": self.degradation_level.value,
            "error_message": self.error_message,
            "llm_review": self.llm_review,
            "reply_fingerprint": self.reply_fingerprint,
            "tool_activity": self.tool_activity,
            "verifier_source": self.verifier_source,
            "verifier_confidence": self.verifier_confidence,
            "verifier_verdict": self.verifier_verdict,
            "next_action": self.next_action,
            "gap_fingerprint": self.gap_fingerprint,
            "gate_failure": self.gate_failure,
            "usage_limited": self.usage_limited,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ExecutionRound:
        """从字典创建"""
        return cls(
            round_number=data["round_number"],
            started_at=ensure_utc(datetime.fromisoformat(data["started_at"])),
            completed_at=ensure_utc(datetime.fromisoformat(data["completed_at"])) if data.get("completed_at") else None,
            tasks_executed=data.get("tasks_executed", 0),
            tasks_succeeded=data.get("tasks_succeeded", 0),
            tasks_failed=data.get("tasks_failed", 0),
            tokens_used=data.get("tokens_used", 0),
            checkpoints_verified=data.get("checkpoints_verified", 0),
            degradation_level=DegradationLevel(data.get("degradation_level", "none")),
            error_message=data.get("error_message"),
            llm_review=data.get("llm_review"),
            reply_fingerprint=data.get("reply_fingerprint"),
            tool_activity=bool(data.get("tool_activity", True)),
            verifier_source=data.get("verifier_source"),
            verifier_confidence=data.get("verifier_confidence"),
            verifier_verdict=data.get("verifier_verdict"),
            next_action=data.get("next_action"),
            gap_fingerprint=data.get("gap_fingerprint"),
            gate_failure=data.get("gate_failure"),
            usage_limited=data.get("usage_limited"),
        )


@dataclass
class Goal:
    """自主目标"""
    id: str                                # 目标唯一 ID
    name: str                              # 目标名称
    description: str                       # 目标描述
    status: GoalStatus = GoalStatus.PENDING  # 状态
    session_id: Optional[str] = None       # 关联的聊天会话 ID

    # 配置
    time_window: TimeWindow = field(default_factory=TimeWindow)
    budget: ExecutionBudget = field(default_factory=ExecutionBudget)

    # 检查点
    checkpoints: List[Checkpoint] = field(default_factory=list)

    # 执行历史
    rounds: List[ExecutionRound] = field(default_factory=list)
    current_round: int = 0                 # 当前轮次

    # 元数据
    created_at: datetime = field(default_factory=utc_now)
    started_at: Optional[datetime] = None  # 开始执行时间
    completed_at: Optional[datetime] = None  # 完成时间
    total_tokens_used: int = 0             # 总 token 消耗
    completion_percentage: float = 0.0     # 完成百分比

    # 降级与错误
    degradation_level: DegradationLevel = DegradationLevel.NONE
    last_error: Optional[str] = None       # 最后错误信息
    #: 被阻塞时的原因（``BlockReason.to_dict()`` 形态）；非 BLOCKED 态为 None。
    block_reason: Optional[Dict[str, str]] = None

    # 触发模式与执行条件（闲时延迟执行）
    trigger_mode: TriggerMode = TriggerMode.IMMEDIATE  # 立即/条件触发
    execution_conditions: List[ExecutionCondition] = field(default_factory=list)

    #: v36：写回 CAS 版本（每次持久化状态变更 +1）。
    revision: int = 1
    #: v36：执行进程世代（重启后 RUNNING 目标不自动续跑）。
    boot_id: Optional[str] = None
    #: v36：PAUSED/BLOCKED 的机器可读原因（``GoalReasonCode``）。
    status_reason: Optional[Dict[str, str]] = None

    #: G9：WAITING 相位的等待屏障（``{"kind": ..., "since": iso, ...}``）；
    #: 非 WAITING 态为 None。等待不消耗轮预算。
    wait_on: Optional[Dict[str, Any]] = None
    #: G8：确定性质量门禁配置（每轮在 LLM 审计前执行）。
    quality_gates: List[Dict[str, Any]] = field(default_factory=list)

    #: G12：USAGE_LIMITED 状态的可恢复时刻；到期后调度器自动回 PENDING。
    recoverable_at: Optional[datetime] = None
    #: G13：完成度最后变化时间（长期不涨触发进度提醒）。
    progress_updated_at: Optional[datetime] = None
    #: G13：上次进度提醒时间（提醒去抖，避免重复打扰）。
    progress_reminded_at: Optional[datetime] = None
    #: G14：Ralph fresh-context 模式 —— 每轮只用不可变 objective +
    #: 上一轮结构化 handoff 组 prompt，不延续会话上下文。
    fresh_context: bool = False

    #: v56：完成契约五字段（outcome/verification/constraints/boundaries/stop_when）。
    contract: Optional[GoalContract] = None
    #: v56：完成判定满足后进入 AWAITING_ACCEPTANCE 等用户验收
    #: （False = 存量自动完成行为）。
    require_acceptance: bool = False
    #: v56：待验收时生成的确定性交付摘要（markdown）。
    delivery_summary: Optional[str] = None
    #: v56：最近一次验收驳回反馈（注入下一轮请求，消费后清空）。
    acceptance_feedback: Optional[str] = None
    #: v56：已确认目标定义的指纹（契约/检查点/门禁/描述/预算/时窗）。
    approved_digest: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "status": self.status.value,
            "session_id": self.session_id,
            "time_window": self.time_window.to_dict(),
            "budget": self.budget.to_dict(),
            "checkpoints": [c.to_dict() for c in self.checkpoints],
            "rounds": [r.to_dict() for r in self.rounds],
            "current_round": self.current_round,
            "created_at": self.created_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "total_tokens_used": self.total_tokens_used,
            "completion_percentage": self.completion_percentage,
            "degradation_level": self.degradation_level.value,
            "last_error": self.last_error,
            "block_reason": self.block_reason,
            "trigger_mode": self.trigger_mode.value,
            "execution_conditions": [c.to_dict() for c in self.execution_conditions],
            "revision": self.revision,
            "boot_id": self.boot_id,
            "status_reason": self.status_reason,
            "wait_on": self.wait_on,
            "quality_gates": list(self.quality_gates),
            "recoverable_at": (
                self.recoverable_at.isoformat() if self.recoverable_at else None
            ),
            "progress_updated_at": (
                self.progress_updated_at.isoformat()
                if self.progress_updated_at
                else None
            ),
            "progress_reminded_at": (
                self.progress_reminded_at.isoformat()
                if self.progress_reminded_at
                else None
            ),
            "fresh_context": self.fresh_context,
            "contract": self.contract.to_dict() if self.contract else None,
            "require_acceptance": self.require_acceptance,
            "delivery_summary": self.delivery_summary,
            "acceptance_feedback": self.acceptance_feedback,
            "approved_digest": self.approved_digest,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Goal:
        """从字典创建"""
        return cls(
            id=data["id"],
            name=data["name"],
            description=data["description"],
            status=GoalStatus(data.get("status", "pending")),
            session_id=data.get("session_id"),
            time_window=TimeWindow.from_dict(data.get("time_window", {})),
            budget=ExecutionBudget.from_dict(data.get("budget", {})),
            checkpoints=[Checkpoint.from_dict(c) for c in data.get("checkpoints", [])],
            rounds=[ExecutionRound.from_dict(r) for r in data.get("rounds", [])],
            current_round=data.get("current_round", 0),
            created_at=ensure_utc(datetime.fromisoformat(data["created_at"])) if data.get("created_at") else utc_now(),
            started_at=ensure_utc(datetime.fromisoformat(data["started_at"])) if data.get("started_at") else None,
            completed_at=ensure_utc(datetime.fromisoformat(data["completed_at"])) if data.get("completed_at") else None,
            total_tokens_used=data.get("total_tokens_used", 0),
            completion_percentage=data.get("completion_percentage", 0.0),
            degradation_level=DegradationLevel(data.get("degradation_level", "none")),
            last_error=data.get("last_error"),
            block_reason=data.get("block_reason"),
            trigger_mode=TriggerMode(data.get("trigger_mode", "immediate")),
            execution_conditions=[
                ExecutionCondition.from_dict(c)
                for c in data.get("execution_conditions", [])
            ],
            revision=int(data.get("revision", 1) or 1),
            boot_id=data.get("boot_id"),
            status_reason=data.get("status_reason"),
            wait_on=data.get("wait_on"),
            quality_gates=list(data.get("quality_gates") or []),
            recoverable_at=(
                ensure_utc(datetime.fromisoformat(data["recoverable_at"]))
                if data.get("recoverable_at")
                else None
            ),
            progress_updated_at=(
                ensure_utc(datetime.fromisoformat(data["progress_updated_at"]))
                if data.get("progress_updated_at")
                else None
            ),
            progress_reminded_at=(
                ensure_utc(datetime.fromisoformat(data["progress_reminded_at"]))
                if data.get("progress_reminded_at")
                else None
            ),
            fresh_context=bool(data.get("fresh_context", False)),
            contract=GoalContract.from_dict(data.get("contract")),
            require_acceptance=bool(data.get("require_acceptance", False)),
            delivery_summary=data.get("delivery_summary"),
            acceptance_feedback=data.get("acceptance_feedback"),
            approved_digest=data.get("approved_digest"),
        )


def compute_approved_digest(goal: Goal) -> str:
    """已确认目标定义的稳定指纹（v56）。

    覆盖：名称/描述/契约/检查点定义（不含 verified 状态）/质量门禁/预算/
    时窗/触发模式/条件/fresh_context。轮次推进不改这些字段，因此目标运行
    期间 digest 恒定；用户编辑任一字段即变化（P1 计划漂移护栏的基线）。
    """
    payload = {
        "name": goal.name,
        "description": goal.description,
        "contract": goal.contract.to_dict() if goal.contract else None,
        "checkpoints": [
            {
                "type": c.type.value,
                "description": c.description,
                "verification_command": c.verification_command,
                "file_path": c.file_path,
                "expected_pattern": c.expected_pattern,
                "weight": c.weight,
            }
            for c in goal.checkpoints
        ],
        "quality_gates": goal.quality_gates,
        "budget": goal.budget.to_dict(),
        "time_window": goal.time_window.to_dict(),
        "trigger_mode": goal.trigger_mode.value,
        "execution_conditions": [c.to_dict() for c in goal.execution_conditions],
        "fresh_context": bool(goal.fresh_context),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
