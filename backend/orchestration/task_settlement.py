"""任务结算状态机（M7，2026-12-26）。

会话 f62999e2 复盘：t1/t2/t4/t5 子代理 `report(status=failed)`、t3/t6/t7
`report(status=partial)`，但任务终态全部 ``done``（8/8 succeeded）——
级联失败 / 失败重规划提示全未触发。且无「空产出」判定。

参考实现：
- hermes-agent ``usable_summary``（空摘要 → failed "Subagent did not
  produce a response."）；
- opencode ``SubagentCompletion.NO_TEXT`` 哨兵；claw-code
  ``finished_pending_report``；openclaw collect 场景 schema 校验失败
  done → failed（``swarm-collector``）。

:func:`apply_task_settlement` 在子代理返回后确定任务终态：

1. 最新 ``report`` 状态为 ``failed`` → 任务 failed
   （``subagent_reported_failed: <summary>``）；
2. 输出为空 / 占位哨兵 → 任务 failed（``subagent_no_output: ...``）；
3. 声明了 ``output_schema`` 且输出不可解析/不符合 schema → 任务 failed
   （``subagent_output_schema_invalid: ...``）；
4. 其余 → done（保持旧行为）。
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Optional

__all__ = ["apply_task_settlement", "latest_report_status"]

_EMPTY_MARKERS = {
    "",
    "(empty)",
    "(no output)",
    "（空）",
    "无输出",
}
_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$", re.MULTILINE)
_ERROR_MAX_CHARS = 300


def latest_report_status(state: Any) -> str:
    """最新 report 汇报状态（无 report 返回 success）。"""
    reports = getattr(state, "reports", None) or []
    if not reports:
        return "success"
    latest = reports[-1]
    if not isinstance(latest, dict):
        return "success"
    return str(latest.get("status") or "success")


def _is_empty_output(content: Optional[str]) -> bool:
    return content is None or str(content).strip().lower() in _EMPTY_MARKERS


def _schema_errors(content: str, schema: dict) -> List[str]:
    text = _CODE_FENCE_RE.sub("", str(content).strip()).strip()
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        return [f"输出不是合法 JSON: {exc}"]
    try:
        from backend.tools.structured_output_tool import validate_against_schema

        return list(validate_against_schema(data, schema) or [])
    except Exception:  # noqa: BLE001 — 校验器异常不误伤任务
        return []


def apply_task_settlement(state: Any, content: Optional[str]) -> None:
    """按 report 状态 / 空产出 / output_schema 确定任务终态（mutate state）。"""
    if content is None and getattr(state, "output", None):
        # 兼容旧约定：runner/测试桩自行写 state.output 而不返回值
        content = state.output
    state.output = content
    report_status = latest_report_status(state)
    if report_status == "failed":
        reports = getattr(state, "reports", None) or []
        latest = reports[-1] if reports and isinstance(reports[-1], dict) else {}
        summary = str(latest.get("summary", "")).strip()
        state.status = "failed"
        state.error = (
            f"subagent_reported_failed: {summary}"[:_ERROR_MAX_CHARS]
            if summary
            else "subagent_reported_failed"
        )
        return
    if _is_empty_output(content):
        state.status = "failed"
        state.error = "subagent_no_output: 子代理未产出任何内容（空结果）"
        return
    schema = getattr(state, "output_schema", None)
    if isinstance(schema, dict):
        errors = _schema_errors(str(content), schema)
        if errors:
            state.status = "failed"
            state.error = (
                f"subagent_output_schema_invalid: {errors[:3]}"[:_ERROR_MAX_CHARS]
            )
            return
    state.status = "done"
    state.error = None
