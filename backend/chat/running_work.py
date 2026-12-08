# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""压缩续接消息的"运行中工作"清单（P0，对标 opencode <subagents>/<background-work>）。

压缩会把"启动了哪些后台任务"的历史细节摘要掉；若续接消息不携带运行中
工作清单，模型会重复派发任务或漏收结果。本模块从 JobRegistry 读取 owner
的活跃快照，渲染成有界、content-free 的 ``<running-work>`` 块。

best-effort：任何异常返回空串，绝不影响压缩主链。
"""

from __future__ import annotations

from typing import Any, List, Optional

#: 块内最大列出条数
RUNNING_WORK_MAX_ITEMS = 8
#: 块正文字符上限（超出截断并标注未列出条数）
RUNNING_WORK_MAX_CHARS = 800
#: 单条 label 的字符上限
RUNNING_WORK_MAX_LABEL_CHARS = 80

#: 视为"仍在运行"的状态集合（JobStatus 是 str 枚举，取 value 比较）
_ACTIVE_STATUSES = frozenset(("pending", "running", "stopping"))

_HEADING = "## 压缩时仍在运行的后台工作（此列表比摘要更新；任务完成时会另行通知）"


def _list_jobs(owner_session_id: str) -> List[Any]:
    """读取 owner 的作业快照（独立函数便于测试替换）。"""
    from backend.services.job_registry import get_job_registry

    return get_job_registry().list_jobs(owner_session_id)


def _enum_value(value: Any) -> str:
    """str 枚举取 value；普通值转字符串。"""
    return str(getattr(value, "value", value) or "")


def _single_line(text: Any, limit: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def _started_timestamp(job: Any) -> float:
    """快照启动时间 → 可排序浮点数（datetime/数值/缺失都兼容）。"""
    started = getattr(job, "started_at", None)
    if hasattr(started, "timestamp"):
        try:
            return float(started.timestamp())
        except (TypeError, ValueError):
            return 0.0
    try:
        return float(started or 0)
    except (TypeError, ValueError):
        return 0.0


def render_running_work(owner_session_id: Optional[str]) -> str:
    """渲染 ``<running-work>`` 块；无活跃作业或异常时返回空串。

    Args:
        owner_session_id: 会话 id（JobRegistry 的 owner 维度）。

    Returns:
        结构化块文本；无内容返回 ``""``（调用方据此跳过注入）。
    """
    if not owner_session_id:
        return ""
    try:
        jobs = _list_jobs(owner_session_id) or []
    except Exception:  # noqa: BLE001 — best-effort，绝不阻断压缩
        return ""
    active = []
    for job in jobs:
        status = _enum_value(getattr(job, "status", ""))
        if status not in _ACTIVE_STATUSES:
            continue
        active.append((_started_timestamp(job), job))
    active.sort(key=lambda item: item[0], reverse=True)

    lines: List[str] = []
    omitted = 0
    used = len(_HEADING)
    for index, (_started, job) in enumerate(active):
        if len(lines) >= RUNNING_WORK_MAX_ITEMS:
            omitted = len(active) - index
            break
        kind = _enum_value(getattr(job, "kind", "")) or "job"
        label = _single_line(
            getattr(job, "label", ""), RUNNING_WORK_MAX_LABEL_CHARS
        ) or "（无标题）"
        status = _enum_value(getattr(job, "status", ""))
        line = "- {}: {}（{}）".format(kind, label, status)
        if used + len(line) + 1 > RUNNING_WORK_MAX_CHARS:
            omitted = len(active) - index
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ""
    body = [_HEADING] + lines
    if omitted:
        body.append("- （另有 {} 条未列出）".format(omitted))
    return "<running-work>\n" + "\n".join(body) + "\n</running-work>"


__all__ = [
    "RUNNING_WORK_MAX_CHARS",
    "RUNNING_WORK_MAX_ITEMS",
    "RUNNING_WORK_MAX_LABEL_CHARS",
    "render_running_work",
]
