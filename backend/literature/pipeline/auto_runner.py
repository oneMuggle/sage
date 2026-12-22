# ruff: noqa: UP006, UP007, UP035, UP045
"""LLM 步骤自动执行器（next_step 驱动，替代手工「在对话中执行」）。

对标 P2-1 ②：``next_step`` 返回的 ``llm_step`` 此前只能由主 agent 手工
spawn 子 agent 执行。本模块给出确定性驱动循环：

- ``LLM_STEP``   → ``prepare`` → ``build_stage_messages`` → ``llm_call`` →
  ``parse_stage_result`` → ``record``（五契约 + 校验器全部生效，不绕过内核）；
- ``COMMAND``    → ``commands.run_stage``（assemble / gates / export）；
- ``USER_STEP``  → 停止（``stopped_reason="user_step_required"``，范围确认必须
  由用户给出，绝不代答）；
- ``TERMINAL``   → 停止（``stopped_reason="terminal"``）。
- 降级（``RecordCode.DEGRADED`` / 命令摘要 ``degraded=True``）不中止：与导航器
  「降级后继续走到 export」一致（该步标 ``degraded=True`` 并继续）。

失败一律显式停止并记录原因（parse_error / request_id_mismatch /
record_rejected / command_failed / run_locked / llm_error / error），不静默重试。

同步的内核调用（next_step / prepare / record / run_stage / build_stage_messages）
经 ``loop.run_in_executor`` 丢线程池——``/auto`` 端点是 async，避免大 run 的
门禁/导出阻塞事件循环。

``llm_call`` 协议：``async callable(messages: List[Dict[str, str]]) -> str``。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import asyncio
import functools
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .commands import run_stage
from .navigator import next_step
from .step_models import (
    PipelineError,
    ProvenanceRequest,
    RecordCode,
    StepKind,
)
from .transactions import prepare, record

MAX_AUTO_STEPS = 8
DEFAULT_MAX_INPUT_CHARS = 8000

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")

_SYSTEM_TEMPLATE = (
    "你是文献调研流水线的阶段执行者，当前阶段：{stage}。\n"
    "只输出一个严格 JSON 对象（不要 markdown 代码块，不要额外解释）：\n"
    '{{"request_id": "{request_id}", "artifacts": {{...}}}}\n'
    "硬约束：\n"
    "1. request_id 必须逐字使用：{request_id}\n"
    "2. artifacts 的键只能是：{expected_outputs}\n"
    "3. 产物内容形状严格按下方提示词与输入文件要求\n"
    "request_id: {request_id}\n"
)


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def _read_text(path: Path, limit: int) -> str:
    """读文本并截断到 limit 字符（附截断标记）；读不到返回空串。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    if limit > 0 and len(text) > limit:
        return text[:limit] + f"\n…（已截断，原长 {len(text)} 字符）"
    return text


def build_stage_messages(
    run_dir: Path,
    stage: str,
    request: ProvenanceRequest,
    *,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
) -> List[Dict[str, str]]:
    """构造阶段执行的 messages：协议 system + prompt.md + 输入文件内容。"""
    rd = Path(run_dir)
    prompt_text = ""
    if request.prompt_path:
        prompt_text = _read_text(rd / request.prompt_path, 0)

    sections: List[str] = []
    if prompt_text.strip():
        sections.append("## 提示词\n\n" + prompt_text.strip())
    for entry in request.inputs:
        rel = str(entry.get("path") or "")
        if not rel:
            continue
        content = _read_text(rd / rel, max_input_chars)
        if not content.strip():
            continue
        sections.append(
            f"## 输入文件：{rel}\n\n```\n{content.strip()}\n```"
        )
    sections.append(
        f"## 输出要求\n\n严格 JSON：request_id={request.request_id}，"
        f"artifacts 键 ∈ {list(request.expected_outputs)}"
    )
    system = _SYSTEM_TEMPLATE.format(
        stage=stage,
        request_id=request.request_id,
        expected_outputs=", ".join(request.expected_outputs),
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def parse_stage_result(
    raw: str, request_id: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """解析 LLM 输出为 ``{"request_id", "artifacts"}`` 载荷。

    返回 ``(payload, error)``：成功时 error 为 None。

    - 缺 request_id → 补填当前 request_id（宽容）；
    - request_id 不一致 → error ``request_id_mismatch``（不静默改写）；
    - 非 JSON / 非对象 / artifacts 非对象 → error ``parse_error``。
    """
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        return None, f"parse_error: {exc}"
    if not isinstance(data, dict):
        return None, "parse_error: 输出 JSON 必须是对象"
    artifacts = data.get("artifacts")
    if artifacts is None:
        artifacts = {}
    if not isinstance(artifacts, dict):
        return None, "parse_error: artifacts 必须是对象"
    declared = str(data.get("request_id") or "")
    if declared and declared != request_id:
        return (
            None,
            f"request_id_mismatch: 期望 {request_id} 实际 {declared}",
        )
    return {"request_id": request_id, "artifacts": artifacts}, None


def _step_summary(
    stage: str, kind: str, code: str, ok: bool, **extra: Any
) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "stage": stage,
        "kind": kind,
        "code": code,
        "ok": bool(ok),
    }
    row.update(extra)
    return row


async def _in_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """把同步内核调用丢进默认线程池（避免 async 端点阻塞事件循环）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, functools.partial(fn, *args, **kwargs)
    )


async def run_auto(
    run_dir: Path,
    llm_call: Callable[[List[Dict[str, str]]], Any],
    *,
    max_steps: int = 4,
) -> Dict[str, Any]:
    """按 ``next_step`` 自动推进最多 ``max_steps`` 步。

    返回 ``{"steps": [...], "stopped_reason": str, "next": {...}}``；
    ``next`` 是停止时刻的导航器下一步（供调用方决策）。
    """
    if max_steps < 1 or max_steps > MAX_AUTO_STEPS:
        raise ValueError(f"max_steps 需在 1-{MAX_AUTO_STEPS} 之间")
    rd = Path(run_dir)
    steps: List[Dict[str, Any]] = []
    stopped_reason = "max_steps"

    for _ in range(max_steps):
        step = await _in_thread(next_step, rd)
        if step.kind == StepKind.TERMINAL:
            stopped_reason = "terminal"
            break
        if step.kind == StepKind.USER_STEP:
            stopped_reason = "user_step_required"
            break
        if step.kind == StepKind.COMMAND:
            try:
                summary = await _in_thread(run_stage, rd, step.stage)
            except PipelineError as exc:
                steps.append(_step_summary(
                    step.stage, "command", exc.code, False, error=exc.message,
                ))
                stopped_reason = (
                    "run_locked" if exc.code == "run_locked" else "command_failed"
                )
                break
            ok = bool(summary.get("ok"))
            degraded = bool(summary.get("degraded"))
            steps.append(_step_summary(
                step.stage,
                "command",
                "ok" if ok else ("degraded" if degraded else "failed"),
                ok or degraded,
                degraded=degraded,
            ))
            if not ok and not degraded:
                stopped_reason = "command_failed"
                break
            continue

        # LLM_STEP：prepare → llm → parse → record
        try:
            request = await _in_thread(prepare, rd, step.stage)
        except PipelineError as exc:
            steps.append(_step_summary(
                step.stage, "llm", exc.code, False, error=exc.message,
            ))
            stopped_reason = (
                "run_locked" if exc.code == "run_locked" else "error"
            )
            break

        messages = await _in_thread(build_stage_messages, rd, step.stage, request)
        try:
            raw = await llm_call(messages)
        except Exception as exc:  # noqa: BLE001 — LLM 失败显式记错，不击穿
            steps.append(_step_summary(
                step.stage, "llm", "llm_error", False, error=str(exc),
            ))
            stopped_reason = "llm_error"
            break

        payload, error = parse_stage_result(str(raw or ""), request.request_id)
        if error is not None or payload is None:
            code = "parse_error"
            if error and error.startswith("request_id_mismatch"):
                code = "request_id_mismatch"
            steps.append(_step_summary(
                step.stage, "llm", code, False, error=error or "",
            ))
            stopped_reason = code
            break

        try:
            outcome = await _in_thread(record, rd, step.stage, payload)
        except PipelineError as exc:
            steps.append(_step_summary(
                step.stage, "llm", exc.code, False, error=exc.message,
            ))
            stopped_reason = (
                "run_locked" if exc.code == "run_locked" else "error"
            )
            break

        degraded = outcome.code == RecordCode.DEGRADED
        steps.append(_step_summary(
            step.stage,
            "llm",
            outcome.code,
            outcome.ok or degraded,
            findings=[f.code for f in outcome.findings],
            degraded=degraded,
        ))
        if not outcome.ok and not degraded:
            stopped_reason = "record_rejected"
            break

    final_step = await _in_thread(next_step, rd)
    return {
        "steps": steps,
        "stopped_reason": stopped_reason,
        "next": final_step.to_dict(),
    }


__all__ = [
    "DEFAULT_MAX_INPUT_CHARS",
    "MAX_AUTO_STEPS",
    "build_stage_messages",
    "parse_stage_result",
    "run_auto",
]
