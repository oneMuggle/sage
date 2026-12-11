# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""M4(v6)：压缩事件遥测（Compaction Events）。

每次上下文压缩发出一条**无内容**（content-free）事件，写入 SQLite
``compaction_events`` 表，支持事后分析压缩频率、触发原因与成功率。

content-free 的含义
------------------
事件只含：压缩类型（kind）、触发原因（trigger）、结果（outcome）、压缩
前后 token 量、生效的压缩层名、会话 id —— **不含任何消息正文、摘要或
用户输入**。遥测因此可以长期保留而不泄漏对话内容。

时间口径
--------
``CompactionEvent.timestamp`` 是**秒级** float Unix 时间戳（``time.time()``）；
落库转成**毫秒**整数（``created_at``），与 ``sessions.created_at`` 等既有
列同口径。

失败语义
--------
写事件是旁路：``record_compaction_event`` 落库失败会抛异常，由调用方
决定是否吞掉 —— 遥测失败绝不能影响压缩本身。``safe_record_compaction_event``
是"绝不抛错"的旁路版本，供压缩主路径直接使用。``get_compaction_stats``
对"表还没建"宽容（返回空统计），便于在未跑迁移的库上安全调用。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class CompactionEventKind(str, Enum):
    """压缩类型 —— "这次压缩是怎么做的"。"""

    #: LLM 摘要压缩（同步路径）
    SUMMARY = "summary"
    #: 预计算摘要 splice（M1 命中，跳过了 LLM 调用）
    PREPARED = "prepared"
    #: 机械压缩（microcompact / first_aid / sliding_window 等零 LLM 层）
    MECHANICAL = "mechanical"
    #: 工具结果降级（M2 tail demotion）
    PRUNE_TOOLS = "prune_tools"
    #: 溢出恢复（provider 报 context_length_exceeded 后的事后补救）
    OVERFLOW = "overflow"


class CompactionTrigger(str, Enum):
    """触发原因 —— "为什么压缩了"。"""

    #: 上下文压力超阈值
    TURN_THRESHOLD = "turn_threshold"
    #: provider 报溢出
    OVERFLOW = "overflow"
    #: 用户手动触发
    MANUAL = "manual"
    #: 命中预计算摘要
    PREPARED_SPLICE = "prepared_splice"


class CompactionOutcome(str, Enum):
    """压缩结果 —— "压成功没有"。"""

    #: 压缩结果已落盘
    COMMITTED = "committed"
    #: 中途放弃（校验未通过等），上下文保持原样
    ABORTED = "aborted"
    #: 压缩过程报错
    FAILED = "failed"
    #: 压根没压（无 LLM 配置、冷却期跳过等）
    SKIPPED = "skipped"


@dataclass(frozen=True)
class CompactionEvent:
    """一条压缩事件。

    Attributes:
        kind: 压缩类型。
        trigger: 触发原因。
        outcome: 压缩结果。
        tokens_before: 压缩前 token 估算。
        tokens_after: 压缩后 token 估算。
        layers_applied: 生效的压缩层名（有序）。
        timestamp: 秒级 Unix 时间戳。
        session_id: 会话 id。None 表示与具体会话无关的全局事件。
    """

    kind: CompactionEventKind
    trigger: CompactionTrigger
    outcome: CompactionOutcome
    tokens_before: int = 0
    tokens_after: int = 0
    layers_applied: Tuple[str, ...] = field(default_factory=tuple)
    timestamp: float = 0.0
    session_id: Optional[str] = None
    #: P2(v34): 压缩耗时（毫秒）
    duration_ms: int = 0
    #: P2(v34): 失败异常类名（仅 FAILED 事件；content-free）
    failure_class: str = ""
    #: P2(v34): 各压缩层节省的 token（层名 → token 数）
    layer_savings: Dict[str, int] = field(default_factory=dict)

    @property
    def tokens_saved(self) -> int:
        """节省的 token 数（不小于 0）。"""
        return max(0, self.tokens_before - self.tokens_after)


def _db_connection() -> Any:
    """取共享 SQLite 连接（延迟导入，避免 chat 层 import 期拉起 DB）。"""
    from backend.data.database import get_database

    return get_database().get_connection()


def record_compaction_event(event: CompactionEvent) -> None:
    """把一条压缩事件写入 ``compaction_events`` 表。

    Args:
        event: 待记录的事件。

    Raises:
        sqlite3.Error: 落库失败时抛出。**调用方必须自行 try/except** ——
            遥测是旁路，失败不得影响压缩本身。
    """
    from backend.data.database import _SQLITE_LOCK

    created_at_ms = int((event.timestamp or time.time()) * 1000)
    layers_json = json.dumps(list(event.layers_applied), ensure_ascii=False)
    layer_savings_json = json.dumps(
        dict(event.layer_savings or {}), ensure_ascii=False
    )
    with _SQLITE_LOCK:
        conn = _db_connection()
        conn.execute(
            """
            INSERT INTO compaction_events (
                id, session_id, kind, trigger_kind, outcome,
                tokens_before, tokens_after, layers_applied, created_at,
                duration_ms, failure_class, layer_savings
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                event.session_id,
                event.kind.value,
                event.trigger.value,
                event.outcome.value,
                max(0, int(event.tokens_before)),
                max(0, int(event.tokens_after)),
                layers_json,
                created_at_ms,
                max(0, int(event.duration_ms)),
                str(event.failure_class or ""),
                layer_savings_json,
            ),
        )
        conn.commit()


def _end_freeze_windows(event: CompactionEvent) -> None:
    """压缩成功后结束该会话的头部冻结窗口（P1-7 技能目录 / P2-D 项目指令）。

    窗口语义是"会话首轮 → 下一次 LLM 压缩"：压缩替换历史，模型对技能
    可用性 / 项目指令的记忆随之失效，下一轮重新冻结，新内容才并入
    头部本体。

    挂在 ``safe_record_compaction_event`` 而不是各个调用点上：真正的生产
    压缩路径（``backend.api.chat_session_lifecycle``）与 pipeline 路径都经过
    这个函数，挂在任一调用点上都会漏掉另一条。

    与落库成败无关 —— 压缩已经发生（COMMITTED）就应结束窗口；遥测写失败
    不代表压缩没发生。
    """
    if event.outcome != CompactionOutcome.COMMITTED:
        return
    if event.kind not in (CompactionEventKind.SUMMARY, CompactionEventKind.PREPARED):
        return
    if not event.session_id:
        return
    try:
        from backend.chat.skill_catalog_window import skill_catalog_windows

        skill_catalog_windows().end(event.session_id)
    except Exception as exc:  # noqa: BLE001 — 窗口清理绝不阻断压缩
        logger.debug("技能冻结窗口结束失败: %s", exc)
    try:
        from backend.chat.instruction_window import instruction_windows

        instruction_windows().end(event.session_id)
    except Exception as exc:  # noqa: BLE001 — 窗口清理绝不阻断压缩
        logger.debug("指令冻结窗口结束失败: %s", exc)


def safe_record_compaction_event(event: CompactionEvent) -> bool:
    """记录事件但**绝不抛错** —— 供压缩主路径使用的旁路写入。

    同时在压缩**已提交**时结束该会话的头部冻结窗口（P1-7 技能目录 /
    P2-D 项目指令），与落库成败无关。

    Returns:
        True 表示已落盘；False 表示落库失败（已记 warning）。
    """
    try:
        record_compaction_event(event)
        recorded = True
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.warning("记录压缩事件失败(忽略): %s", exc)
        recorded = False
    _end_freeze_windows(event)
    return recorded


def _empty_stats(days: int) -> Dict[str, Any]:
    """空统计的骨架（字段与有数据时完全一致）。"""
    return {
        "window_days": days,
        "total_events": 0,
        "outcomes": {},
        "kinds": {},
        "triggers": {},
        "success_rate": 0.0,
        "avg_tokens_before": 0,
        "avg_tokens_after": 0,
        "avg_tokens_saved": 0,
        "avg_savings_ratio": 0.0,
        # P2(v34): 遥测扩展
        "avg_duration_ms": 0,
        "failure_classes": {},
    }


def get_compaction_stats(
    session_id: Optional[str] = None,
    days: int = 7,
) -> Dict[str, Any]:
    """统计近 N 天的压缩行为。

    Args:
        session_id: 只统计该会话的事件。None 表示统计全部会话。
        days: 时间窗口（天）。<=0 视为不限时间。

    Returns:
        含总量、按 outcome/kind/trigger 的分组计数、成功率与平均节省量的
        字典。表还没建（未跑迁移）时返回同形状的空统计，不抛错。
    """
    days = max(0, int(days))
    stats = _empty_stats(days)
    try:
        conn = _db_connection()
        params: List[Any] = []
        where = []
        if days > 0:
            where.append("created_at >= ?")
            params.append(int((time.time() - days * 86400) * 1000))
        if session_id:
            where.append("session_id = ?")
            params.append(session_id)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = conn.execute(
            "SELECT kind, trigger_kind, outcome, tokens_before, tokens_after,"
            " duration_ms, failure_class "
            f"FROM compaction_events{clause}",
            params,
        ).fetchall()
    except sqlite3.Error as exc:
        # 表不存在（未跑迁移）或结构不匹配 —— 返回空统计而不是让调用方炸掉。
        logger.debug("读取压缩统计失败(返回空): %s", exc)
        return stats

    if not rows:
        return stats

    total = len(rows)
    before_sum = 0
    after_sum = 0
    saved_sum = 0
    ratio_sum = 0.0
    duration_sum = 0
    failure_classes: Dict[str, int] = {}
    for row in rows:
        before = int(row["tokens_before"] or 0)
        after = int(row["tokens_after"] or 0)
        before_sum += before
        after_sum += after
        saved_sum += max(0, before - after)
        if before > 0:
            ratio_sum += max(0, before - after) / before
        duration_sum += max(0, int(row["duration_ms"] or 0))
        failure_class = str(row["failure_class"] or "")
        if failure_class:
            failure_classes[failure_class] = (
                failure_classes.get(failure_class, 0) + 1
            )
        kind = str(row["kind"])
        trigger = str(row["trigger_kind"])
        outcome = str(row["outcome"])
        stats["kinds"][kind] = stats["kinds"].get(kind, 0) + 1
        stats["triggers"][trigger] = stats["triggers"].get(trigger, 0) + 1
        stats["outcomes"][outcome] = stats["outcomes"].get(outcome, 0) + 1

    committed = stats["outcomes"].get(CompactionOutcome.COMMITTED.value, 0)
    stats["total_events"] = total
    stats["success_rate"] = committed / total if total else 0.0
    stats["avg_tokens_before"] = before_sum // total
    stats["avg_tokens_after"] = after_sum // total
    stats["avg_tokens_saved"] = saved_sum // total
    stats["avg_savings_ratio"] = ratio_sum / total if total else 0.0
    stats["avg_duration_ms"] = duration_sum // total
    stats["failure_classes"] = failure_classes
    return stats


__all__ = [
    "CompactionEvent",
    "CompactionEventKind",
    "CompactionOutcome",
    "CompactionTrigger",
    "get_compaction_stats",
    "record_compaction_event",
    "safe_record_compaction_event",
]
