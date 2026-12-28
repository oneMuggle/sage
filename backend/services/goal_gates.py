# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G8：确定性质量门禁执行器（对标 hermes ``GoalGate``）。

每轮在 LLM verifier / 审计**之前**执行用户配置的确定性命令（测试 /
lint / 构建）。门禁失败时，其退出码与输出尾部直接作为下一轮请求的
反馈注入（见 ``GoalService._round_request_text``），而不是让 LLM 去猜
"有没有做完"。

设计约束：
- **首个失败短路**：返回第一个失败门禁的结果，后续门禁不再执行。
- **永不抛错**：命令不存在、cwd 非法、超时等一律收口为失败结果，
  门禁执行器的 bug 不允许打断目标循环。
- **输出有界**：输出尾部截断到 ``MAX_OUTPUT_TAIL_CHARS``，防止把
  巨量日志塞进下一轮 prompt。
- **配置归一化**：最多 ``MAX_GATES`` 条，``max_attempts`` / ``timeout_s``
  夹紧到安全区间；空命令与畸形条目静默丢弃。

本模块不含状态；重试计数由 ``GoalService`` 按轮次账本推导（无状态）。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

#: 单个目标最多可配置的门禁条数。
MAX_GATES = 5
#: 同一门禁连续失败多少次后自动阻塞（可在单条配置里覆盖）。
DEFAULT_GATE_MAX_ATTEMPTS = 3
MAX_GATE_ATTEMPTS = 10
#: 单条门禁默认超时与上限（秒）。
DEFAULT_GATE_TIMEOUT_SECONDS = 120.0
MAX_GATE_TIMEOUT_SECONDS = 600.0
#: 失败输出保留的尾部字符数（注入下一轮 prompt）。
MAX_OUTPUT_TAIL_CHARS = 2000


@dataclass
class GateResult:
    """单条门禁的执行结果。"""

    command: str
    passed: bool
    exit_code: Optional[int] = None
    output_tail: str = ""
    timed_out: bool = False
    duration_s: float = 0.0
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（轮次账本 / API 序列化用）。"""
        return {
            "command": self.command,
            "passed": self.passed,
            "exit_code": self.exit_code,
            "output_tail": self.output_tail,
            "timed_out": self.timed_out,
            "duration_s": self.duration_s,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> GateResult:
        """从字典创建。"""
        return cls(
            command=data.get("command", ""),
            passed=bool(data.get("passed", False)),
            exit_code=data.get("exit_code"),
            output_tail=data.get("output_tail", ""),
            timed_out=bool(data.get("timed_out", False)),
            duration_s=float(data.get("duration_s", 0.0) or 0.0),
            description=data.get("description", ""),
        )


def gate_fingerprint(command: str) -> str:
    """门禁命令的稳定指纹（连续失败计数按此归并）。"""
    return hashlib.sha1(command.strip().encode("utf-8")).hexdigest()[:12]


def normalize_quality_gates(raw: Any) -> List[Dict[str, Any]]:
    """归一化用户提供的门禁配置。

    - 非列表 / 畸形条目 / 空命令 → 丢弃；
    - 最多保留 ``MAX_GATES`` 条；
    - ``max_attempts`` 夹紧到 ``[1, MAX_GATE_ATTEMPTS]``；
    - ``timeout_s`` 夹紧到 ``[0.1, MAX_GATE_TIMEOUT_SECONDS]``。
    """
    if not raw or not isinstance(raw, list):
        return []
    normalized: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        command = str(item.get("command") or "").strip()
        if not command:
            continue
        try:
            attempts = int(
                item.get("max_attempts", DEFAULT_GATE_MAX_ATTEMPTS)
            )
        except (TypeError, ValueError):
            attempts = DEFAULT_GATE_MAX_ATTEMPTS
        attempts = max(1, min(MAX_GATE_ATTEMPTS, attempts))
        try:
            timeout = float(
                item.get("timeout_s", DEFAULT_GATE_TIMEOUT_SECONDS)
            )
        except (TypeError, ValueError):
            timeout = DEFAULT_GATE_TIMEOUT_SECONDS
        timeout = max(0.1, min(MAX_GATE_TIMEOUT_SECONDS, timeout))
        entry: Dict[str, Any] = {
            "command": command,
            "max_attempts": attempts,
            "timeout_s": timeout,
        }
        description = item.get("description")
        if description:
            entry["description"] = str(description)
        # v56：门禁可选 cwd（默认由调用方解析目标会话工作区）。
        cwd = item.get("cwd")
        if isinstance(cwd, str) and cwd.strip():
            entry["cwd"] = cwd.strip()
        normalized.append(entry)
        if len(normalized) >= MAX_GATES:
            break
    return normalized


def gate_max_attempts_for(gates: List[Dict[str, Any]], command: str) -> int:
    """查命令对应的 max_attempts（未配置时用默认值）。"""
    for gate in gates or []:
        if gate.get("command") != command:
            continue
        try:
            return int(gate.get("max_attempts", DEFAULT_GATE_MAX_ATTEMPTS))
        except (TypeError, ValueError):
            return DEFAULT_GATE_MAX_ATTEMPTS
    return DEFAULT_GATE_MAX_ATTEMPTS


async def run_quality_gates(
    goal: Any, cwd: Optional[str] = None
) -> Optional[GateResult]:
    """执行目标的全部门禁；返回第一个失败结果，全部通过返回 None。

    未配置门禁或门禁全部通过 → ``None``。本函数永不抛错。
    """
    gates = normalize_quality_gates(getattr(goal, "quality_gates", None))
    if not gates:
        return None
    for gate in gates:
        result = await _run_one_gate(gate, cwd=cwd)
        if not result.passed:
            return result
    return None


async def _run_one_gate(
    gate: Dict[str, Any], cwd: Optional[str] = None
) -> GateResult:
    """执行单条门禁；任何异常收口为失败结果。

    v56：单条门禁的 ``cwd`` 优先于调用方给的默认 cwd。
    """
    command = gate["command"]
    description = gate.get("description", "")
    timeout = float(gate.get("timeout_s", DEFAULT_GATE_TIMEOUT_SECONDS))
    gate_cwd = gate.get("cwd") or cwd
    started = time.monotonic()

    def _failed(tail: str) -> GateResult:
        return GateResult(
            command=command,
            passed=False,
            exit_code=None,
            output_tail=tail[-MAX_OUTPUT_TAIL_CHARS:],
            duration_s=round(time.monotonic() - started, 3),
            description=description,
        )

    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=gate_cwd,
        )
    except Exception as exc:  # noqa: BLE001 — 门禁执行器绝不抛错
        return _failed(f"{type(exc).__name__}: {exc}")

    timed_out = False
    stdout = b""
    try:
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError:  # noqa: UP041 — py3.10 需 asyncio 别名
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            stdout, _ = await proc.communicate()

    text = (stdout or b"").decode("utf-8", errors="replace")
    duration = round(time.monotonic() - started, 3)
    if timed_out:
        text = f"[timeout after {timeout:g}s]\n{text}"
        return GateResult(
            command=command,
            passed=False,
            exit_code=None,
            output_tail=text[-MAX_OUTPUT_TAIL_CHARS:],
            timed_out=True,
            duration_s=duration,
            description=description,
        )
    exit_code = proc.returncode
    return GateResult(
        command=command,
        passed=exit_code == 0,
        exit_code=exit_code,
        output_tail=text[-MAX_OUTPUT_TAIL_CHARS:],
        duration_s=duration,
        description=description,
    )


__all__ = [
    "DEFAULT_GATE_MAX_ATTEMPTS",
    "DEFAULT_GATE_TIMEOUT_SECONDS",
    "GateResult",
    "MAX_GATES",
    "MAX_GATE_ATTEMPTS",
    "MAX_GATE_TIMEOUT_SECONDS",
    "MAX_OUTPUT_TAIL_CHARS",
    "gate_fingerprint",
    "gate_max_attempts_for",
    "normalize_quality_gates",
    "run_quality_gates",
]
