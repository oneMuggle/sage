"""bash 工具 —— 执行 shell 命令（对齐 Claude Code Bash tool）。

与被它取代的 ``TerminalTool`` 的关键差别：**不在工具内做危险命令拦截**。
旧实现拒绝一切含 shell 操作符（``| && ; > $()``）的命令，把安全性换成了
几乎不可用——``ls | head`` 这种命令都跑不了。

危险判定现在只有一处来源：``backend.tools.bash_validation.validate_bash``
的三档风险 + ``PermissionEnforcer`` 的模式矩阵与审批闸口。那条链比旧的
子串黑名单更严——DESTRUCTIVE 命令即使在 ``full_access`` 模式、即使有
显式 allow 规则也强制走用户确认。

其余设计要点：

- 输出走临时文件并只读前 30 KiB（父进程内存有界，见 ``subprocess_util``）
- ``start_new_session=True`` + 超时杀进程组（连孙进程）
- shell 由 ``shell_resolver`` 探测；Windows 无 bash 时降级 PowerShell 并
  在结果里标注，让模型知道 bash 语法可能不适用
- **cwd 无状态**：每次调用可传，不跨调用记忆。工具实例可能被主 agent 与
  ``AgentTool`` 派生的子代理共享，持久化 cwd 会让一方 ``cd`` 静默改变另一方
  的视角，且该状态不出现在审批摘要里。模型要切目录直接写 ``cd x && ...``。
- 命令非零退出仍 ``success=True``：模型需要看到 stderr 自行纠错，把编译
  失败当成工具故障会让它无法诊断。
- **后台会话上限 32**：超出后 ``bash(run_in_background=true)`` 返回明确错误
  并提示 ``kill_shell``；绝不静默丢弃 spawn 请求。
- **后台进程登记失败必须回收**：预检查 + 注册之间存在并发竞态，注册失败
  时由 ``_run_background`` 显式 ``kill_process_tree + unlink_owned``，
  避免孤儿进程与泄漏临时文件。
"""

from __future__ import annotations

import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.domain.risk import RiskClass

from ._workspace_scan import (
    record_workspace_changes,
    resolve_workspace_root,
    snapshot_workspace,
)
from .base import BaseTool, ToolPolicy, ToolResult, ToolSchema
from .bash_config import BashConfig, load_bash_config
from .bash_session import (
    STATUS_RUNNING,
    SessionLimitExceeded,
    get_registry,
)
from .shell_resolver import ShellSpec, build_shell_fallback_note, resolve_shell
from .subprocess_util import (
    VerifiedProcess,
    file_identity,
    kill_process_tree,
    make_temp_output_file,
    read_capped_output,
    spawn_verified,
    unlink_owned,
    unlink_quietly,
)

logger = logging.getLogger(__name__)

BASH_DEFAULT_TIMEOUT_SECONDS = 120.0
BASH_MIN_TIMEOUT_SECONDS = 1.0
BASH_MAX_TIMEOUT_SECONDS = 600.0

#: stdout / stderr 各自的输出截断上限（30 KiB）
BASH_MAX_OUTPUT_BYTES = 30 * 1024

_TEMP_PREFIX = "sage_bash_"


def clamp_bash_timeout(value: float) -> float:
    """把超时夹到 ``[BASH_MIN, BASH_MAX]`` 区间。"""
    return min(max(float(value), BASH_MIN_TIMEOUT_SECONDS), BASH_MAX_TIMEOUT_SECONDS)


#: 命令位置的内嵌 `timeout` 词元（2026-12-27，会话 0129a189 复盘 P0-4：命令内
#: `timeout 180` > 外层默认 120 → 硬杀 + 120s 白等 + 零部分输出）。仅命令位
#: 命中（行首/换行/; & | ( 之后），避免 `grep timeout 900` 误抬外层超时。
_INNER_TIMEOUT_TOKEN_RE = re.compile(r"(?:^|[;&|(\n])\s*timeout(?=\s)")
_INNER_TIMEOUT_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd]?)$")
_QUOTED_SEGMENT_RE = re.compile(r'"[^"]*"|\'[^\']*\'')
_TIMEOUT_OPTIONS_WITH_ARG = ("-s", "--signal", "-k", "--kill-after")
_TIMEOUT_UNIT_SECONDS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
INNER_TIMEOUT_GRACE_SECONDS = 5.0


def extend_timeout_for_inner_timeout(
    command: str, timeout: float, max_timeout: float
) -> float:
    """命令内嵌 ``timeout [OPTIONS] N CMD`` 的 N（按 N+宽限）超过外层超时时，
    把外层抬到 ``min(N+宽限, max_timeout)``（只抬不降）。

    仅在未显式传 ``timeout`` 参数时由 ``execute`` 调用（显式参数不被覆盖）。
    解析：先剔除引号段（``grep "timeout 900"`` 不得误抬 5 倍）；仅命令位
    ``timeout``；支持 s/m/h/d 单位与 ``-s/-k`` 选项参数；遇到 COMMAND 词元即止。
    解析不到返回原值（超时 hint 兜底引导模型改用 timeout 参数）。
    """
    if not command:
        return timeout
    scan = _QUOTED_SEGMENT_RE.sub(" ", command)
    durations: List[float] = []
    for match in _INNER_TIMEOUT_TOKEN_RE.finditer(scan):
        numbers: List[float] = []
        tokens = scan[match.end() :].split()
        idx = 0
        while idx < len(tokens) and idx < 10:
            token = tokens[idx]
            if token.startswith("-"):
                idx += 2 if token in _TIMEOUT_OPTIONS_WITH_ARG else 1
                continue
            duration_match = _INNER_TIMEOUT_DURATION_RE.match(token)
            if duration_match:
                numbers.append(
                    float(duration_match.group(1))
                    * _TIMEOUT_UNIT_SECONDS[duration_match.group(2)]
                )
                idx += 1
                continue
            break  # 遇到 COMMAND 词元即止
        if numbers:
            durations.append(max(numbers))
    if not durations:
        return timeout
    inner = max(durations)
    if inner < 1:
        return timeout
    proposed = inner + INNER_TIMEOUT_GRACE_SECONDS
    if proposed <= timeout:
        return timeout
    return min(proposed, float(max_timeout))


class BashTool(BaseTool):
    """在 shell 中执行命令（同步或后台）。"""

    risk = RiskClass.EXEC

    # 同步执行可长至 BASH_MAX_TIMEOUT_SECONDS（600s），必须在 executor
    # 线程中运行，否则阻塞 asyncio 事件循环（见 BaseTool.is_blocking）。
    is_blocking = True

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        config: Optional[BashConfig] = None,
    ) -> None:
        # config=None → 读 preferences KV（无配置时 = 模块常量，行为同硬编码时代）。
        # 先于 super()：schema 惰性构建时已需读 cfg 的超时值。
        self._cfg = config if config is not None else load_bash_config()
        super().__init__(policy=policy)

    def _clamp_timeout(self, value: float) -> float:
        """把超时夹到 ``[BASH_MIN, cfg.timeout_max]`` 区间（上限可配置）。"""
        return min(max(float(value), BASH_MIN_TIMEOUT_SECONDS), self._cfg.timeout_max)

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="bash",
            description=(
                "在 shell 中执行命令并返回 stdout/stderr/exit_code。"
                "支持完整 shell 语法：管道 |、串联 && ||、重定向 > >>、命令替换 $()。"
                "需要切换目录时写 `cd <dir> && <command>`（cwd 参数不跨调用保留）。"
                f"默认超时 {self._cfg.timeout_default:.0f} 秒"
                f"（上限 {self._cfg.timeout_max:.0f}）。"
                f"需要更久时传 timeout 参数；命令内 `timeout N` 在未显式传 timeout "
                f"时会自动按 N+{INNER_TIMEOUT_GRACE_SECONDS:g} 秒放宽外层超时"
                f"（封顶 {self._cfg.timeout_max:.0f} 秒）。"
                "长时间运行的命令（开发服务器、watch 模式）设 run_in_background=true，"
                "用 bash_output 读取输出、kill_shell 结束。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的 shell 命令"},
                    "cwd": {
                        "type": "string",
                        "description": "工作目录（可选，默认工作区根目录；不跨调用保留）",
                    },
                    "timeout": {
                        "type": "number",
                        "description": (
                            f"超时秒数（默认 {self._cfg.timeout_default:.0f}，"
                            f"上限 {self._cfg.timeout_max:.0f}；后台执行时忽略）"
                        ),
                    },
                    "run_in_background": {
                        "type": "boolean",
                        "description": "true 则立即返回 shell_id，不等待命令结束",
                    },
                },
                "required": ["command"],
            },
        )

    def execute(
        self,
        command: str = "",
        cwd: Optional[str] = None,
        timeout: Optional[float] = None,
        run_in_background: bool = False,
        **kwargs: Any,
    ) -> ToolResult:
        """执行命令。

        ``timeout=None``（省略）时用配置的默认超时（``cfg.timeout_default``）；
        显式传入的值夹到 ``[BASH_MIN, cfg.timeout_max]``。

        Returns:
            同步：``content`` 含 ``exit_code`` / ``stdout`` / ``stderr`` /
            ``duration_seconds`` / ``truncated`` / ``shell`` / ``cwd``。
            命令非零退出仍 ``success=True``；超时或启动失败 ``success=False``。
            后台：``content`` 含 ``shell_id`` / ``command`` / ``status="running"``。
        """
        if kwargs:
            names = ", ".join(sorted(kwargs))
            return ToolResult(
                success=False,
                error=(
                    f"未知参数: {names}"
                    "（合法参数: command, cwd, timeout, run_in_background）"
                ),
            )
        if not isinstance(command, str) or not command.strip():
            return ToolResult(success=False, error="command 不能为空")
        if timeout is None:
            timeout = self._cfg.timeout_default
            # 2026-12-27: 命令内嵌 `timeout N` 且 N ≥ 默认超时 → 外层抬到 N+宽限
            # （只抬不降；显式传 timeout 参数时不被覆盖）。
            timeout = extend_timeout_for_inner_timeout(
                command, timeout, self._cfg.timeout_max
            )
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):  # noqa: UP038 — py3.8 不支持 X | Y isinstance
            return ToolResult(success=False, error="timeout 必须是数字")

        resolved_cwd, rejection = self._resolve_cwd(cwd)
        if rejection is not None:
            return rejection

        shell = resolve_shell()
        if run_in_background:
            return self._run_background(command, resolved_cwd, shell)
        # 命令可能直接写文件（不经过 write_file），执行前后 diff 工作区补记产物。
        # 后台命令在 execute() 返回时尚未结束，无意义，故只扫前台。
        workspace_root = resolve_workspace_root(self._policy)
        before_snapshot = (
            snapshot_workspace(workspace_root) if workspace_root is not None else None
        )
        result = self._run_foreground(command, resolved_cwd, shell, self._clamp_timeout(timeout))
        if result.success:
            record_workspace_changes(workspace_root, before_snapshot)
        return result

    def _resolve_cwd(self, cwd: Optional[str]) -> Tuple[Optional[str], Optional[ToolResult]]:
        """确定工作目录；越界返回拒绝结果。

        显式传入的 cwd 走 workspace 守卫；未传时用 ``policy.workspace_root``
        （已在边界内，无需再校验），未绑定 workspace 则返回 ``None``
        让 ``Popen`` 继承进程 cwd。
        """
        if cwd is None:
            return self._policy.workspace_root, None
        guard = self._enforce_workspace(cwd)
        if guard is not None:
            return None, guard
        return cwd, None

    def _decorate(self, content: Dict[str, Any], shell: ShellSpec, cwd: Optional[str]) -> Dict[str, Any]:
        """给结果补上执行环境元数据。"""
        import os

        content["shell"] = shell.kind
        if (os.getenv("SAGE_BASH_EXEC_BACKEND") or "").strip().lower() == "docker":
            content["exec_backend"] = "docker"
        content["cwd"] = cwd or str(Path.cwd())
        if shell.is_fallback:
            note = build_shell_fallback_note()
            content["shell_fallback"] = note
            # 环境降级事实进 per-session 观察缓冲，轮末记忆蒸馏读取（PR 环境记忆化）。
            # best-effort：记录失败不影响工具结果。
            try:
                from backend.tools.context import current_tool_context
                from backend.tools.env_probe import record_observation

                ctx = current_tool_context()
                record_observation(
                    getattr(ctx, "session_id", None) if ctx is not None else None, note
                )
            except Exception:  # noqa: BLE001
                pass
        # Sage Python runtime hint (non-secret). When Electron propagates
        # SAGE_RUNTIME_PYTHON, the LLM can use this path explicitly instead
        # of guessing `python3` on PATH.
        try:
            from backend.tools.skill_runtime_context import get_runtime_context

            rt = get_runtime_context()
            if rt.get("python_path"):
                content["sage_python"] = rt["python_path"]
        except Exception:  # noqa: BLE001
            pass
        return content

    @staticmethod
    def _docker_maybe_wrap(
        command: str, cwd: Optional[str], shell: ShellSpec
    ) -> Tuple[Optional[List[str]], Optional[str]]:
        """docker 沙箱执行后端（Round 13, 对标 hermes terminal backends）。

        ``SAGE_BASH_EXEC_BACKEND=docker`` 时把命令包装进一次性容器：
        文件系统/进程/网络与宿主隔离（workspace 目录挂载为 /workspace）。
        local（默认）/未知值 → 返回 (None, cwd) 走既有宿主路径。

        Returns:
            (docker argv, spawn cwd) —— argv 非 None 时 cwd 恒为 None
            （容器内工作目录由 -w /workspace 指定）。
        """
        import os

        backend = (os.getenv("SAGE_BASH_EXEC_BACKEND") or "").strip().lower()
        if backend != "docker":
            return None, cwd
        image = (os.getenv("SAGE_BASH_DOCKER_IMAGE") or "").strip() or "python:3.11-slim"
        argv: List[str] = ["docker", "run", "--rm"]
        if cwd:
            argv += ["-v", f"{cwd}:/workspace", "-w", "/workspace"]
        argv += [image, shell.executable, *shell.args_prefix, command]
        return argv, None

    def _spawn(
        self, command: str, cwd: Optional[str], shell: ShellSpec
    ) -> Tuple[VerifiedProcess, str, str]:
        """启动子进程，输出重定向到临时文件。

        返回 ``(VerifiedProcess, stdout 路径, stderr 路径)`` —— 进程组 ID
        已被 spawn_verified 验证 ``pgid == pid``，调用方把它传给
        ``kill_process_tree`` 才能正确终止孙进程。
        临时文件的所有权与生命周期由调用方负责：成功路径走 ``unlink_quietly``
        （前景）/ ``registry.register`` 后由 ``terminate`` 清理（后台）；
        启动失败由 ``finally`` 内显式 ``unlink_quietly`` 回收。
        """
        stdout_path = make_temp_output_file(prefix=_TEMP_PREFIX)
        stderr_path = make_temp_output_file(prefix=_TEMP_PREFIX)
        # 刻意不用 with：句柄要跨越 Popen 存活，启动后立即关闭（子进程已继承 fd）
        out_handle = open(stdout_path, "wb")  # noqa: SIM115
        err_handle = open(stderr_path, "wb")  # noqa: SIM115
        # 注入编码环境变量：让子进程输出 UTF-8，避免 Windows 中文系统
        # GBK/CP936 输出在 read_capped_output 中被错误解码为乱码。
        extra_env: Dict[str, str] = {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
        if shell.kind != "powershell":
            # bash/sh 尊重 LANG/LC_ALL；PowerShell 不尊重这些变量，
            # 其编码由命令前缀 [Console]::OutputEncoding 控制（见下方）。
            extra_env["LANG"] = "C.UTF-8"
            extra_env["LC_ALL"] = "C.UTF-8"
        else:
            # PowerShell 不尊重 LANG/LC_ALL 环境变量。
            # 在命令前注入 [Console]::OutputEncoding 使输出为 UTF-8，
            # 避免中文 Windows 系统默认 GBK 输出导致乱码。
            command = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command
        try:
            # Round 13: docker 沙箱执行后端 —— SAGE_BASH_EXEC_BACKEND=docker
            # 时命令在容器内执行（文件系统/进程/网络与宿主隔离）。
            docker_argv, spawn_cwd = self._docker_maybe_wrap(command, cwd, shell)
            if docker_argv is not None:
                verified = spawn_verified(
                    docker_argv, cwd=spawn_cwd, stdout=out_handle, stderr=err_handle,
                    extra_env=extra_env,
                )
            else:
                verified = spawn_verified(
                    [shell.executable, *shell.args_prefix, command],
                    cwd=cwd,
                    stdout=out_handle,
                    stderr=err_handle,
                    extra_env=extra_env,
                )
        except Exception:
            unlink_quietly(stdout_path)
            unlink_quietly(stderr_path)
            raise
        finally:
            out_handle.close()
            err_handle.close()
        return verified, stdout_path, stderr_path

    def _run_foreground(
        self, command: str, cwd: Optional[str], shell: ShellSpec, timeout: float
    ) -> ToolResult:
        started = time.monotonic()
        try:
            verified, stdout_path, stderr_path = self._spawn(command, cwd, shell)
        except Exception as exc:
            return ToolResult(success=False, error=f"shell 子进程启动失败: {exc}")
        process = verified.process
        process_group_id = verified.process_group_id

        try:
            timed_out = False
            try:
                # stdout/stderr 都重定向到文件 → communicate 返回 (None, None)，
                # 只借它做"等待 + 超时"语义；退出码走 process.returncode
                process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                # 必须传已验证的进程组 ID；否则 kill_process_tree 拒绝信号并返回 False。
                kill_process_tree(
                    process, reap=True, process_group_id=process_group_id
                )

            duration = time.monotonic() - started
            if timed_out:
                # 2026-12-27: 超时也带回已捕获的部分输出 + 可操作 hint
                # （会话 0129a189：120s 白等且零部分输出，模型无从继续）。
                partial: Dict[str, Any] = {}
                p_out_trunc = p_err_trunc = False
                try:
                    partial["stdout"], p_out_trunc, _ = read_capped_output(
                        stdout_path, cap=self._cfg.output_cap
                    )
                    partial["stderr"], p_err_trunc, _ = read_capped_output(
                        stderr_path, cap=self._cfg.output_cap
                    )
                except Exception:  # noqa: BLE001 — 读部分输出失败不遮蔽超时本身
                    p_out_trunc = p_err_trunc = False
                hint = (
                    f"命令执行超时（{timeout:g} 秒），子进程组已被终止。"
                    "如需更久请传 timeout 参数"
                    f"（上限 {self._cfg.timeout_max:g} 秒），或用 run_in_background=true "
                    "后台执行（bash_output 读输出、kill_shell 结束）。"
                    f"命令内 `timeout N` 仅在未显式传 timeout 时按 "
                    f"N+{INNER_TIMEOUT_GRACE_SECONDS:g} 秒自动放宽外层"
                    f"（封顶 {self._cfg.timeout_max:g} 秒），仍超时多为 N 超上限或未解析到。"
                    "已返回超时前捕获的部分输出（stdout/stderr 见 content）。"
                )
                return ToolResult(
                    success=False,
                    error=hint,
                    content=self._decorate(
                        {
                            "timed_out": True,
                            "exit_code": None,
                            "stdout": partial.get("stdout", ""),
                            "stderr": partial.get("stderr", ""),
                            "duration_seconds": round(duration, 3),
                            "truncated": p_out_trunc or p_err_trunc,
                        },
                        shell,
                        cwd,
                    ),
                    display={
                        "kind": "terminal",
                        "summary": f"timeout after {timeout:g}s",
                        "details": {"timed_out": True},
                    },
                    error_info={"code": "timeout", "retryable": True},
                )

            stdout, out_truncated, _ = read_capped_output(stdout_path, cap=self._cfg.output_cap)
            stderr, err_truncated, _ = read_capped_output(stderr_path, cap=self._cfg.output_cap)
            content: Dict[str, Any] = {
                "exit_code": process.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "duration_seconds": round(duration, 3),
                "truncated": out_truncated or err_truncated,
            }
            # TDD 审计：记录测试命令的运行结果（red/green 证据来源）。
            self._observe_call(
                "bash", {"command": command, "exit_code": process.returncode}
            )
            # D-3 (round5 批次 D): 测试命令非零退出 → 解析失败用例清单回喂,
            # 让模型拿到确定性失败列表而不是在截断文本里盲找。
            if process.returncode not in (0, None):
                from backend.tools.test_output_parser import parse_test_failures

                test_failures = parse_test_failures(stdout, stderr)
                if test_failures is not None:
                    content["test_failures"] = test_failures
            if shell.is_fallback:
                # 环境经验采集：fallback 下「失败→重试成功」命令对进观察缓冲，
                # 轮末随记忆蒸馏固化为 environment 事实。best-effort。
                try:
                    from backend.tools.context import current_tool_context
                    from backend.tools.env_probe import note_command_result

                    ctx = current_tool_context()
                    note_command_result(
                        getattr(ctx, "session_id", None) if ctx is not None else None,
                        command,
                        process.returncode,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return ToolResult(
                success=True,
                content=self._decorate(content, shell, cwd),
                display={
                    "kind": "terminal",
                    "summary": (
                        f"exit {process.returncode}"
                        if process.returncode is not None
                        else "exit ?"
                    ),
                    "details": {
                        "exit_code": process.returncode,
                        "duration_seconds": round(duration, 3),
                    },
                },
            )
        finally:
            unlink_quietly(stdout_path)
            unlink_quietly(stderr_path)

    def _run_background(
        self, command: str, cwd: Optional[str], shell: ShellSpec
    ) -> ToolResult:
        """启动后台 shell 并登记，立即返回 shell_id。

        后台进程**不受 timeout 约束**——这正是它存在的理由（开发服务器、
        watch 模式）。生命周期由 ``bash_output`` / ``kill_shell`` 管理。
        """
        registry = get_registry()
        # 双保险第一道：工具按配置上限预检查（registry 自身还有一道，兜并发竞态）
        if registry.count() >= self._cfg.max_sessions:
            return ToolResult(
                success=False,
                error=(
                    f"后台 shell 数已达上限 {self._cfg.max_sessions}，"
                    "请先用 kill_shell 结束不需要的会话"
                ),
            )
        try:
            verified, stdout_path, stderr_path = self._spawn(command, cwd, shell)
        except Exception as exc:
            return ToolResult(success=False, error=f"shell 子进程启动失败: {exc}")
        process = verified.process
        process_group_id = verified.process_group_id

        try:
            # 记录 owner 会话：会话删除时由 BashSessionRegistry 级联终止。
            from backend.tools.context import current_tool_context

            _ctx = current_tool_context()
            _owner_session_id = (
                (_ctx.session_id or None) if _ctx is not None else None
            )
        except Exception:  # noqa: BLE001 — 上下文缺失不影响启动
            _owner_session_id = None

        try:
            session = registry.register(
                verified,
                command,
                stdout_path,
                stderr_path,
                owner_session_id=_owner_session_id,
            )
        except SessionLimitExceeded as exc:
            # 预检查与注册之间存在竞态窗口（并发 spawn）：注册失败时必须回收
            # 已起的进程 + 临时文件，否则留下孤儿进程 + 泄漏的临时文件。
            self._cleanup_failed_background(
                process, process_group_id, stdout_path, stderr_path
            )
            return ToolResult(success=False, error=str(exc))

        # 2026-11-06 Phase 1: 后台任务完成时推 OS 通知（用户切走后仍可感知）。
        # 自动唤醒由 wake_on_background 工具按需追加。
        try:
            from backend.tools.context import current_tool_context

            ctx = current_tool_context()
            session_id = (ctx.session_id or None) if ctx is not None else None
        except Exception:  # noqa: BLE001 — 上下文缺失不影响启动
            session_id = None
        registry.register_exit_notification(session.shell_id, session_id=session_id)

        return ToolResult(
            success=True,
            content=self._decorate(
                {
                    "shell_id": session.shell_id,
                    "command": command,
                    "status": STATUS_RUNNING,
                },
                shell,
                cwd,
            ),
        )

    @staticmethod
    def _cleanup_failed_background(
        process: subprocess.Popen[bytes],
        process_group_id: int,
        stdout_path: str,
        stderr_path: str,
    ) -> None:
        """注册失败的孤儿回收：杀进程组 + 用 identity 删除临时文件。"""
        stdout_identity = file_identity(stdout_path)
        stderr_identity = file_identity(stderr_path)
        kill_process_tree(
            process,
            reap=False,
            process_group_id=process_group_id,
        )
        unlink_owned(stdout_path, stdout_identity)
        unlink_owned(stderr_path, stderr_identity)


class BashOutputTool(BaseTool):
    """读取后台 shell 自上次读取以来的新增输出。"""

    risk = RiskClass.READ

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        config: Optional[BashConfig] = None,
    ) -> None:
        self._cfg = config if config is not None else load_bash_config()
        super().__init__(policy=policy)

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="bash_output",
            description=(
                "读取后台 shell（bash 工具 run_in_background=true 启动）的新增输出。"
                "每次调用只返回上次读取之后的增量，并报告 status "
                "（running / exited）与 exit_code。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "shell_id": {
                        "type": "string",
                        "description": "bash 后台执行返回的 shell_id",
                    },
                },
                "required": ["shell_id"],
            },
        )

    def execute(self, shell_id: str = "", **kwargs: Any) -> ToolResult:
        if kwargs:
            names = ", ".join(sorted(kwargs))
            return ToolResult(success=False, error=f"未知参数: {names}（合法参数: shell_id）")
        if not isinstance(shell_id, str) or not shell_id.strip():
            return ToolResult(success=False, error="shell_id 不能为空")

        payload = get_registry().read_increment(shell_id, cap=self._cfg.output_cap)
        if payload is None:
            return ToolResult(
                success=False,
                error=f"未知 shell_id: {shell_id}（会话不存在或已被 kill_shell 结束）",
            )
        # G-1 (round5 批次 G): 后台测试进程非零退出 → 同前台挂 test_failures
        if payload.get("exit_code") not in (0, None):
            from backend.tools.test_output_parser import parse_test_failures

            test_failures = parse_test_failures(
                str(payload.get("stdout", "")), str(payload.get("stderr", ""))
            )
            if test_failures is not None:
                payload["test_failures"] = test_failures
        # TDD 审计：后台 shell 结束时补记测试命令结果（red/green 证据来源）。
        session = get_registry().get(shell_id)
        if session is not None:
            self._observe_call(
                "bash",
                {
                    "command": session.command,
                    "exit_code": payload.get("exit_code"),
                },
            )
        return ToolResult(success=True, content=payload)


class KillShellTool(BaseTool):
    """终止后台 shell 并清理其资源。"""

    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        config: Optional[BashConfig] = None,
    ) -> None:
        self._cfg = config if config is not None else load_bash_config()
        super().__init__(policy=policy)

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="kill_shell",
            description=(
                "终止后台 shell（bash 工具 run_in_background=true 启动）"
                "并返回其残余输出。已结束的会话调用此工具等价于收尾清理。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "shell_id": {
                        "type": "string",
                        "description": "bash 后台执行返回的 shell_id",
                    },
                },
                "required": ["shell_id"],
            },
        )

    def execute(self, shell_id: str = "", **kwargs: Any) -> ToolResult:
        if kwargs:
            names = ", ".join(sorted(kwargs))
            return ToolResult(success=False, error=f"未知参数: {names}（合法参数: shell_id）")
        if not isinstance(shell_id, str) or not shell_id.strip():
            return ToolResult(success=False, error="shell_id 不能为空")

        payload = get_registry().terminate(shell_id, cap=self._cfg.output_cap)
        if payload is None:
            return ToolResult(
                success=False,
                error=f"未知 shell_id: {shell_id}（会话不存在或已被 kill_shell 结束）",
            )
        # H-4 (round5 批次 H): 被终止的后台测试进程——残余输出往往正是
        # 失败信息最全的时刻，同 G-1 挂 test_failures
        if payload.get("exit_code") not in (0, None):
            from backend.tools.test_output_parser import parse_test_failures

            test_failures = parse_test_failures(
                str(payload.get("stdout", "")), str(payload.get("stderr", ""))
            )
            if test_failures is not None:
                payload["test_failures"] = test_failures
        return ToolResult(success=True, content=payload)


__all__ = [
    "BASH_DEFAULT_TIMEOUT_SECONDS",
    "BASH_MIN_TIMEOUT_SECONDS",
    "BASH_MAX_TIMEOUT_SECONDS",
    "BASH_MAX_OUTPUT_BYTES",
    "BashTool",
    "BashOutputTool",
    "KillShellTool",
    "clamp_bash_timeout",
]
