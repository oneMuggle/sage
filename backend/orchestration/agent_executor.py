"""AgentExecutor 接缝：编排子任务执行器的可插拔契约（round5 P2 长尾，2026-12-19）。

``LaneExecutor`` 的 ``agent_runner`` 契约是 ``async (task, agent_id) -> dict``
（返回 ``{"status": "succeeded", "output": ...}``；失败 raise）。本模块把这条
隐式 callable 契约显式化为 ``AgentExecutor`` Protocol，并提供可插拔实现：

- ``CallableAgentExecutor`` —— 适配既有 callable runner（SubagentRunner 等）；
- ``ExternalCommandAgentExecutor`` —— 把子任务交给外部命令 / harness 执行
  （借鉴 openclaw Agents API 的可插拔 agent runtime 接缝）：stdin 一行为 JSON
  请求，stdout 为 JSON 结果（``{"status": "succeeded", "output": ...}``，
  失败可给 ``{"status": "failed", "error": "..."}``）；无 shell 解释（
  ``create_subprocess_exec``），超时/用户中断杀整个进程组；stdout/stderr 有界
  读取（1MB / 64KB，超限即杀进程报错）；子进程 env 剔除
  ``SAGE_LOCAL_AUTH_TOKEN``；
- ``SeamAgentRunner`` / ``wrap_agent_runner`` —— 逐任务按
  ``task.parameters["agent_executor"]`` → 环境变量 ``SAGE_AGENT_EXECUTOR``
  （``inprocess`` 默认 / ``external``）路由；``inprocess`` 原样走传入 runner
  （默认行为逐字不变），``external`` 需要 ``SAGE_AGENT_EXECUTOR_CMD``。

接线点：``ChatDispatcher._run_subagent_impl`` 与
``orchestration_router._execute_plan_lanes`` 的 ``agent_runner`` 均经
``wrap_agent_runner(...)`` 包装。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shlex
import signal
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Tuple, runtime_checkable

logger = logging.getLogger(__name__)

#: 执行器名（``SAGE_AGENT_EXECUTOR`` / ``task.parameters["agent_executor"]``）
EXECUTOR_INPROCESS = "inprocess"
EXECUTOR_EXTERNAL = "external"
VALID_EXECUTORS = (EXECUTOR_INPROCESS, EXECUTOR_EXTERNAL)

ENV_AGENT_EXECUTOR = "SAGE_AGENT_EXECUTOR"
ENV_AGENT_EXECUTOR_CMD = "SAGE_AGENT_EXECUTOR_CMD"
ENV_AGENT_EXECUTOR_TIMEOUT = "SAGE_AGENT_EXECUTOR_TIMEOUT"

#: 外部执行器默认 / 下限 / 上限超时（秒）。
DEFAULT_EXTERNAL_TIMEOUT_S = 300.0
MIN_EXTERNAL_TIMEOUT_S = 5.0
MAX_EXTERNAL_TIMEOUT_S = 3600.0
#: 外部结果 / 错误摘要截断上限（字符）。
MAX_EXTERNAL_OUTPUT_CHARS = 200_000
MAX_EXTERNAL_STDERR_CHARS = 2_000
#: 子进程管道原始读取上限（字节）：stdout 1MB / stderr 64KB —— 超限即杀进程
#: 并报错（防止失控子进程把全部输出读进后端内存）。
MAX_EXTERNAL_STDOUT_BYTES = 1_000_000
MAX_EXTERNAL_STDERR_BYTES = 64_000
#: 终止进程后等待收尾的宽限（秒）。
_TERMINATE_GRACE_S = 2.0

#: 外部请求 parameters 白名单（不把 fact_context / history 等大块上下文透出）。
_EXTERNAL_REQUEST_PARAMETER_KEYS = (
    "scratch_dir",
    "workspace_dir",
    "retry_hint",
    "output_schema",
)
#: 不传给外部子进程的敏感环境变量（子进程无需访问本地后端）。
_CHILD_ENV_DROP_KEYS = ("SAGE_LOCAL_AUTH_TOKEN",)


@runtime_checkable
class AgentExecutor(Protocol):
    """编排子任务执行器契约（与 LaneExecutor 的 agent_runner 同形）。"""

    async def execute(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        """执行一个编排子任务，返回 ``{"status": "succeeded", "output": ...}``。"""
        ...


class CallableAgentExecutor:
    """把既有 agent_runner callable 适配为 ``AgentExecutor``（本身也可直接当 callable 用）。"""

    def __init__(self, runner: Callable) -> None:
        self._runner = runner

    async def execute(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        return await self._runner(task, agent_id)

    async def __call__(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        return await self.execute(task, agent_id)


def parse_external_command(raw: Optional[str]) -> Tuple[str, ...]:
    """解析外部执行器命令：JSON 字符串数组或 shlex 词法（不走 shell 解释）。

    Windows 上 shlex 非 POSIX 模式不清除反斜杠（路径保留），但引号不会剥除 ——
    含空格引号的命令建议显式用 JSON 数组形式。

    Raises:
        ValueError: 未配置 / 非法命令（带 ``external_agent_command_*`` 前缀）。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            "external_agent_command_missing: 未配置外部执行器命令"
            f"（{ENV_AGENT_EXECUTOR_CMD}）"
        )
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"external_agent_command_invalid: 命令 JSON 解析失败: {exc}"
            ) from exc
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(part, str) and part.strip() for part in parsed)
        ):
            raise ValueError(
                "external_agent_command_invalid: 命令必须是字符串数组"
            )
        return tuple(parsed)
    parts = shlex.split(text, posix=(os.name != "nt"))
    if not parts:
        raise ValueError("external_agent_command_invalid: 命令为空")
    return tuple(parts)


def _parse_timeout(raw: Optional[str]) -> float:
    if raw is None or not str(raw).strip():
        return DEFAULT_EXTERNAL_TIMEOUT_S
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_EXTERNAL_TIMEOUT_S
    if math.isnan(value):
        return DEFAULT_EXTERNAL_TIMEOUT_S
    return max(MIN_EXTERNAL_TIMEOUT_S, min(MAX_EXTERNAL_TIMEOUT_S, value))


@dataclass(frozen=True)
class ExternalExecutorConfig:
    """外部命令执行器配置（命令 + 超时）。"""

    command: Tuple[str, ...]
    timeout_seconds: float = DEFAULT_EXTERNAL_TIMEOUT_S

    @classmethod
    def from_env(
        cls, env: Optional[Mapping[str, str]] = None
    ) -> ExternalExecutorConfig:
        source = env if env is not None else os.environ
        command = parse_external_command(source.get(ENV_AGENT_EXECUTOR_CMD))
        return cls(
            command=command,
            timeout_seconds=_parse_timeout(source.get(ENV_AGENT_EXECUTOR_TIMEOUT)),
        )


def build_external_request(task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
    """构造外部执行器 stdin JSON 请求（显式白名单字段）。"""
    raw_params = getattr(task, "parameters", None)
    params = raw_params if isinstance(raw_params, dict) else {}
    selected: Dict[str, Any] = {}
    for key in _EXTERNAL_REQUEST_PARAMETER_KEYS:
        if key in params and params[key] is not None:
            selected[key] = params[key]
    description = getattr(task, "description", "") or ""
    goal = params.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        goal = str(description)
    return {
        "task_id": str(getattr(task, "task_id", "") or ""),
        "name": str(getattr(task, "name", "") or ""),
        "description": str(description),
        "task_type": str(getattr(task, "task_type", "general") or "general"),
        "agent_id": agent_id,
        "goal": goal,
        "parameters": selected,
    }


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _child_env(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    source = env if env is not None else os.environ
    return {k: v for k, v in source.items() if k not in _CHILD_ENV_DROP_KEYS}


def _serialized_output_too_large(output: Any) -> bool:
    """非字符串 JSON 输出按序列化字符数检查是否超过上限。"""
    try:
        serialized = json.dumps(output, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return False
    return len(serialized) > MAX_EXTERNAL_OUTPUT_CHARS


class _OutputLimitError(Exception):
    """内部信号：子进程管道输出超过原始读取上限（不向外暴露）。"""


async def _read_bounded(stream: Any, limit: int, label: str) -> bytes:
    """有界读取子进程管道：超过 ``limit`` 字节立即抛错（不继续排空）。"""
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise _OutputLimitError(
                f"{label} 输出超过上限（{limit} 字节），已终止"
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _write_stdin(stream: Any, payload: bytes) -> None:
    """把请求写入子进程 stdin 后关闭（子进程提前退出时静默忽略）。"""
    try:
        stream.write(payload)
        await stream.drain()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            stream.close()


def parse_external_response(
    stdout_text: str, returncode: int, stderr_text: str
) -> Dict[str, Any]:
    """把外部执行器输出规范化为 LaneExecutor 结果 dict；失败一律 raise RuntimeError。

    协议：
    - 退出码非 0 → 失败（stderr 优先，截断 2000）；
    - 退出码 0 + stdout 为 JSON 对象：``{"status": "succeeded", "output": ...}``
      （``status == "failed"`` 或非空 ``error`` → 失败；空白 ``error`` 视为缺省）；
      无 ``output`` 键时以去掉 ``status`` 的其余字段作为 output；
    - 退出码 0 + stdout 为其他 JSON 值 → 该值即 output；
    - 退出码 0 + 非 JSON 文本 → 整段文本即 output（截断 200k）。
    output 为空（None / "" / 空容器）视为未产出结果（失败，``0``/``False`` 仍有效）；
    字符串 output 截断 200k 字符，非字符串 output 序列化后超 200k 字符则拒绝。
    """
    stdout_trimmed = (stdout_text or "").strip()
    stderr_trimmed = (stderr_text or "").strip()
    if returncode != 0:
        detail = stderr_trimmed or stdout_trimmed or "no output"
        raise RuntimeError(
            f"external_agent_failed: 外部执行器退出码 {returncode}: "
            f"{_truncate(detail, MAX_EXTERNAL_STDERR_CHARS)}"
        )
    if not stdout_trimmed:
        raise RuntimeError("external_agent_failed: 外部执行器没有输出")
    parsed: Any = None
    is_json = False
    try:
        parsed = json.loads(stdout_trimmed)
        is_json = True
    except (json.JSONDecodeError, ValueError):
        is_json = False
    if is_json and isinstance(parsed, dict):
        error = parsed.get("error")
        if parsed.get("status") == "failed" or (
            isinstance(error, str) and error.strip()
        ):
            reason = (
                error
                if isinstance(error, str) and error.strip()
                else "外部执行器报告失败"
            )
            raise RuntimeError(
                f"external_agent_failed: {_truncate(str(reason), MAX_EXTERNAL_STDERR_CHARS)}"
            )
        if "output" in parsed:
            output: Any = parsed.get("output")
        else:
            output = {
                k: v
                for k, v in parsed.items()
                if k != "status"
                and not (k == "error" and isinstance(v, str) and not v.strip())
            }
    elif is_json:
        output = parsed
    else:
        output = _truncate(stdout_trimmed, MAX_EXTERNAL_OUTPUT_CHARS)
        return {"status": "succeeded", "output": output}
    if output is None or output == "" or output == {} or output == []:
        raise RuntimeError("external_agent_failed: 外部执行器未产出结果（output 为空）")
    if isinstance(output, str):
        output = _truncate(output, MAX_EXTERNAL_OUTPUT_CHARS)
    elif _serialized_output_too_large(output):
        raise RuntimeError(
            "external_agent_output_too_large: 外部执行器输出超过 "
            f"{MAX_EXTERNAL_OUTPUT_CHARS} 字符"
        )
    return {"status": "succeeded", "output": output}


class ExternalCommandAgentExecutor:
    """外部命令执行器：每个子任务 spawn 一次外部命令（opt-in）。"""

    def __init__(
        self,
        config: ExternalExecutorConfig,
        interrupt_event: Optional[asyncio.Event] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._config = config
        self._interrupt_event = interrupt_event
        self._env = env

    async def execute(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        request = build_external_request(task, agent_id)
        payload = (
            json.dumps(request, ensure_ascii=False, default=str).encode("utf-8")
            + b"\n"
        )
        spawn_kwargs: Dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": _child_env(self._env),
        }
        if os.name == "posix":
            # 独立进程组：超时/中断可整组终止（孙进程一并收口）。
            spawn_kwargs["start_new_session"] = True
        else:
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            if creationflags:
                spawn_kwargs["creationflags"] = creationflags
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._config.command, **spawn_kwargs
            )
        except OSError as exc:
            raise RuntimeError(
                f"external_agent_spawn_failed: 无法启动外部执行器: {exc}"
            ) from exc

        async def _collect() -> Tuple[bytes, bytes, int]:
            feed_task = asyncio.ensure_future(_write_stdin(proc.stdin, payload))
            out_task = asyncio.ensure_future(
                _read_bounded(proc.stdout, MAX_EXTERNAL_STDOUT_BYTES, "stdout")
            )
            err_task = asyncio.ensure_future(
                _read_bounded(proc.stderr, MAX_EXTERNAL_STDERR_BYTES, "stderr")
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.gather(out_task, err_task)
                returncode = await proc.wait()
                return (
                    stdout_bytes,
                    stderr_bytes,
                    int(returncode if returncode is not None else 0),
                )
            finally:
                # 任一 reader 抛 _OutputLimitError 提前退出时，兄弟 reader 与
                # 喂 stdin 任务都要取消并回收（防 pending task / 未取异常告警）。
                for pending_task in (feed_task, out_task, err_task):
                    pending_task.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.gather(
                        feed_task,
                        out_task,
                        err_task,
                        return_exceptions=True,
                    )

        main = asyncio.ensure_future(_collect())
        interrupt_waiter: Optional[asyncio.Future] = None
        if self._interrupt_event is not None:
            interrupt_waiter = asyncio.ensure_future(self._interrupt_event.wait())
        wait_set = {main}
        if interrupt_waiter is not None:
            wait_set.add(interrupt_waiter)
        terminate_needed = False
        try:
            done, _pending = await asyncio.wait(
                wait_set,
                timeout=self._config.timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if main in done:
                try:
                    stdout_bytes, stderr_bytes, returncode = main.result()
                except _OutputLimitError as exc:
                    # 输出超限时子进程可能已退出但孙进程仍持管道 —— 必须杀组。
                    terminate_needed = True
                    raise RuntimeError(
                        f"external_agent_output_limit: 外部执行器{exc}"
                    ) from exc
                return parse_external_response(
                    stdout_bytes.decode("utf-8", errors="replace"),
                    returncode,
                    stderr_bytes.decode("utf-8", errors="replace"),
                )
            if interrupt_waiter is not None and interrupt_waiter in done:
                raise RuntimeError("subtask interrupted by user")
            raise RuntimeError(
                "external_agent_timeout: 外部执行器超时"
                f"（{self._config.timeout_seconds:g} 秒）"
            )
        finally:
            if interrupt_waiter is not None:
                interrupt_waiter.cancel()
            if terminate_needed or not main.done() or proc.returncode is None:
                await self._terminate(proc, main)
            else:
                with contextlib.suppress(Exception):
                    await proc.wait()

    @staticmethod
    async def _terminate(proc: Any, main_task: asyncio.Future) -> None:
        if os.name == "posix":
            # 无条件尝试整组终止：直接子进程可能已退出但孙进程仍持有
            # stdout/stderr 管道（getpgid 失败时忽略）。
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        elif os.name == "nt":
            with contextlib.suppress(Exception):
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/F",
                    "/T",
                    "/PID",
                    str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=2.0)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                asyncio.shield(main_task), timeout=_TERMINATE_GRACE_S
            )
        if not main_task.done():
            main_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await main_task
        # 已杀进程后把残余管道读到 EOF：否则暂停的 reader 不触发
        # pipe_connection_lost → transport._try_finish 不来，Python 3.11 下
        # proc.wait() 会永久挂起（退出 waiter 只在 connection_lost 中解析）。
        await ExternalCommandAgentExecutor._drain_pipes(proc, _TERMINATE_GRACE_S)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=_TERMINATE_GRACE_S)

    @staticmethod
    async def _drain_pipes(proc: Any, timeout: float) -> None:
        """把残余 stdout/stderr 读到 EOF（已杀进程后触发管道收尾，有界）。"""

        async def _drain(stream: Any) -> None:
            if stream is None:
                return
            try:
                while True:
                    chunk = await stream.read(65536)
                    if not chunk:
                        break
            except Exception:  # noqa: BLE001 — 收尾尽力而为
                return

        drain_tasks = [
            asyncio.ensure_future(_drain(proc.stdout)),
            asyncio.ensure_future(_drain(proc.stderr)),
        ]
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                asyncio.gather(*drain_tasks, return_exceptions=True),
                timeout=timeout,
            )
        for drain_task in drain_tasks:
            if not drain_task.done():
                drain_task.cancel()


def resolve_executor_name(
    task: Any = None, env: Optional[Mapping[str, str]] = None
) -> str:
    """解析本次任务选用的执行器名：task.parameters > env > 默认 ``inprocess``。"""
    candidates: list = []
    params = getattr(task, "parameters", None)
    if isinstance(params, dict):
        candidates.append(params.get("agent_executor"))
    source = env if env is not None else os.environ
    candidates.append(source.get(ENV_AGENT_EXECUTOR))
    for raw in candidates:
        if isinstance(raw, str) and raw.strip().lower() in VALID_EXECUTORS:
            return raw.strip().lower()
    return EXECUTOR_INPROCESS


class SeamAgentRunner:
    """按 AgentExecutor 接缝路由的 agent_runner（与 LaneExecutor 同契约 callable）。

    ``inprocess``（默认）→ 传入的默认 runner 原样执行（行为零变化）；
    ``external`` → ``ExternalCommandAgentExecutor``（缺 ``SAGE_AGENT_EXECUTOR_CMD``
    时该次调用 raise，由 lane 失败/重试收口）。
    """

    def __init__(
        self,
        default_runner: Callable,
        interrupt_event: Optional[asyncio.Event] = None,
    ) -> None:
        self._default_runner = default_runner
        self._interrupt_event = interrupt_event

    async def execute(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        if resolve_executor_name(task) == EXECUTOR_EXTERNAL:
            config = ExternalExecutorConfig.from_env()
            executor = ExternalCommandAgentExecutor(
                config, interrupt_event=self._interrupt_event
            )
            return await executor.execute(task, agent_id)
        return await self._default_runner(task, agent_id)

    async def __call__(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        return await self.execute(task, agent_id)


def wrap_agent_runner(
    default_runner: Any, interrupt_event: Optional[asyncio.Event] = None
) -> Any:
    """把默认 runner 包装为接缝路由 callable；不可调用对象原样返回。"""
    if not callable(default_runner):
        return default_runner
    return SeamAgentRunner(default_runner, interrupt_event=interrupt_event)
