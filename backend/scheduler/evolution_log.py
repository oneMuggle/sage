"""统一进化日志写入器（P0-1 自进化可观测性）。

此前 6 个进化任务各自维护一份近重复的 ``INSERT INTO evolution_log`` SQL，
字段口径不一致：部分任务写 before/after_state、部分不写；``tokens_used``
列从无写入点；耗时与量化指标一律缺失 —— 导致进化日志只有一段自由文本，
无法跨任务比对。

本模块收敛为单一写入入口，统一补齐:

* ``duration_ms``  —— 单调时钟耗时（毫秒整数）
* ``metrics_json`` —— 该次执行的量化指标（JSON 文本）

best-effort 语义沿用既有先例（``evolution._write_evolution_log``）：日志是
旁路，写入失败只 warning，绝不让进化任务整体失败 —— 日志缺失可接受，
进化中断不可接受。
"""

from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: 当前运行的触发来源。执行器（SchedulerService）在 task.run() 期间设置，
#: 任务内部调用 record_evolution_log 不显式传 trigger_type 时读取它 ——
#: 手动触发的日志才能正确记为 manual，而不是一律 scheduled。
_CURRENT_TRIGGER: contextvars.ContextVar[str] = contextvars.ContextVar(
    "evolution_trigger_type", default="scheduled"
)

#: 当前触发的来源快照（与 trigger_type 并列）。执行器设置 ``source=...``，
#: 各任务再补自己的阈值字段 —— ``record_evolution_log`` 合并后写入
#: ``trigger_condition`` 列。历史日志自带"由哪种触发产生"的标签，
#: 不必靠 trigger_type 列反查。
_CURRENT_TRIGGER_CONDITION: contextvars.ContextVar[Optional[str]] = (
    contextvars.ContextVar("evolution_trigger_condition", default=None)
)


def set_evolution_trigger(trigger: str) -> contextvars.Token[str]:
    """设置当前线程/协程上下文的触发来源，返回供 reset 的 token。"""
    return _CURRENT_TRIGGER.set(trigger or "scheduled")


def reset_evolution_trigger(token: contextvars.Token[str]) -> None:
    _CURRENT_TRIGGER.reset(token)


def set_evolution_trigger_condition(
    condition: Optional[str],
) -> contextvars.Token[Optional[str]]:
    """设置当前触发的条件快照（``source=<trigger>[,...]`` 格式）。"""
    return _CURRENT_TRIGGER_CONDITION.set(condition)


def reset_evolution_trigger_condition(
    token: contextvars.Token[Optional[str]],
) -> None:
    _CURRENT_TRIGGER_CONDITION.reset(token)


def format_trigger_condition(**fields: Any) -> str:
    """生成稳定的 ``key=value,key=value`` 触发条件文本。

    自动带上当前上下文的 ``source=`` 前缀（手动 / 定时 / 补跑），
    使历史记录自带"这条记录由哪种触发方式产生"的快照。
    显式传入的 ``source=...`` 键优先覆盖上下文前缀，避免重复。
    """
    parts: list = []
    explicit_source = fields.get("source")
    if explicit_source is None:
        base = _CURRENT_TRIGGER_CONDITION.get()
        if base:
            parts.append(base)
    for key, value in fields.items():
        if value is None:
            continue
        parts.append(f"{key}={value}")
    return ",".join(parts)


# evolution_log.status 的取值域
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
#: 任务因没有可用 LLM 端点而跳过（与普通 skipped 区分，指向配置问题）
STATUS_SKIPPED_NO_LLM = "skipped_no_llm"

# metrics_json 序列化上限：超长指标截断，避免单行日志膨胀到不可读
_MAX_METRICS_CHARS = 4000


def elapsed_ms(started_at: float) -> int:
    """单调时钟耗时（毫秒）。

    用 ``time.monotonic()`` 而非 ``time.time()``：后者会被系统时钟调整
    （NTP 校正、手动改表）影响，可能算出负数或虚高的耗时。

    Args:
        started_at: ``time.monotonic()`` 的起点快照

    Returns:
        毫秒整数
    """
    return int((time.monotonic() - started_at) * 1000)


def _serialize_metrics(metrics: Optional[Dict[str, Any]]) -> Optional[str]:
    """把指标字典序列化为 JSON 文本。

    非 dict（含 None）一律视为无指标 —— 指标是可选增强，脏数据不该
    让整条日志写入失败。
    """
    if not isinstance(metrics, dict) or not metrics:
        return None
    try:
        text = json.dumps(metrics, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        logger.warning("进化日志指标序列化失败，已丢弃 metrics: %s", exc)
        return None
    if len(text) > _MAX_METRICS_CHARS:
        text = text[:_MAX_METRICS_CHARS] + "…(truncated)"
    return text


def _extract_total_tokens(response: Any) -> Optional[int]:
    """从 LLM 响应里取 ``total_tokens``；provider 未返回 usage 时返回 None。

    不臆造 —— 响应没有 usage 块（例如裸 dict mock、不支持 usage 的网关），
    调用方应记录 ``llm_calls`` 而非捏造一个 token 数。

    Args:
        response: ``LLMResponse`` 或等价的 dict（测试 fixture 风格）。

    Returns:
        int 表示本次响应报告消耗的总 token 数；无 usage 信息返回 None。
    """
    usage = None
    if isinstance(response, dict):
        usage = response.get("usage")
    else:
        usage = getattr(response, "usage", None)
    if not isinstance(usage, dict) or not usage:
        return None
    raw = usage.get("total_tokens")
<<<<<<< HEAD
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
=======
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):  # noqa: UP038
>>>>>>> origin/main
        return None
    return int(raw)


class LlmUsageTracker:
    """累计单次进化任务内的 LLM 调用次数与 token 消耗。

    ``tokens_used`` 三态语义（与 ``record_evolution_log`` 文档一致）：

    * ``0``   —— 本次执行未调用 LLM（纯规则路径）
    * ``int`` —— 调用了 LLM 且 provider 返回了 ``usage.total_tokens``
    * ``None`` —— 调用了 LLM 但 provider 未返回 usage（不臆造数字，
      调用次数改由 ``metrics["llm_calls"]`` 体现）

    用法：在任务 ``run_async`` 开头构造，LLM 调用后 ``.record(response)``；
    最终调用 ``.tokens_used`` 传入 ``record_evolution_log``，并把
    ``.metrics()`` 并入 ``metrics`` 字典。
    """

    def __init__(self) -> None:
        self.llm_calls = 0
        self._tokens: Optional[int] = None

    def record(self, response: Any) -> None:
        """记录一次 LLM 调用及其 usage（若响应里有）。"""
        self.llm_calls += 1
        total = _extract_total_tokens(response)
        if total is None:
            return
        self._tokens = (self._tokens or 0) + total

    @property
    def tokens_used(self) -> Optional[int]:
        if self.llm_calls == 0:
            return 0
        return self._tokens

    def metrics(self) -> Dict[str, int]:
        return {"llm_calls": self.llm_calls}


def record_evolution_log(
    db,
    *,
    evolution_type: str,
    description: str,
    status: str = STATUS_SUCCESS,
    error_message: Optional[str] = None,
    before_state: Optional[str] = None,
    after_state: Optional[str] = None,
    trigger_type: Optional[str] = None,
    trigger_condition: Optional[str] = None,
    tokens_used: Optional[int] = None,
    duration_ms: Optional[int] = None,
    metrics: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """写一条结构化进化日志。

    Args:
        db: Database 实例
        evolution_type: 进化任务类型（daily_summary / memory_pruning / ...）
        description: 人类可读描述
        status: success / failed / skipped
        error_message: 失败原因
        before_state: 变更前状态描述
        after_state: 变更后状态描述
        trigger_type: scheduled / manual / threshold；缺省读当前执行
            上下文（手动触发运行时由执行器置为 manual）
        trigger_condition: 触发条件描述（``key=value,key=value`` 稳定格式，
            记录本次执行的阈值快照 —— 调参后旧记录仍可辨识其所属配置）
        tokens_used: 本次执行的 LLM token 消耗；纯规则任务写 0，
            provider 未返回 usage 时写 None（不臆造），并用
            ``metrics["llm_calls"]`` 记录调用次数
        duration_ms: 任务耗时（毫秒）
        metrics: 量化指标（JSON 序列化后存入 metrics_json）

    Returns:
        写入成功返回日志 id；失败返回 None（不抛异常）
    """
    metrics_json = _serialize_metrics(metrics)
    log_id = str(uuid.uuid4())
    now_ts = int(time.time())
    resolved_trigger = trigger_type or _CURRENT_TRIGGER.get()
    resolved_condition = trigger_condition or _CURRENT_TRIGGER_CONDITION.get()
    try:
        conn = db.get_connection()
        conn.execute(
            """
            INSERT INTO evolution_log
            (id, evolution_type, description, status, error_message,
             before_state, after_state, trigger_type, trigger_condition,
             tokens_used, duration_ms, metrics_json, created_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log_id,
                evolution_type,
                description,
                status,
                error_message,
                before_state,
                after_state,
                resolved_trigger,
                resolved_condition,
                tokens_used,
                duration_ms,
                metrics_json,
                now_ts,
                now_ts if status == STATUS_SUCCESS else None,
            ),
        )
        conn.commit()
        return log_id
    except Exception as exc:  # noqa: BLE001 — best-effort：日志失败不阻断进化任务
        logger.warning(
            "写入 evolution_log 失败 (evolution_type=%s, status=%s): %s",
            evolution_type,
            status,
            exc,
        )
        return None
