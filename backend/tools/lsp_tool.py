# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容，保留 typing 注解
"""lsp 工具 —— LSP 只读语义导航（P5-T1；对标 deepseek-harness tool-lsp / lsp-stdio）。

一个只读工具、四个操作：goToDefinition / findReferences /
goToImplementation / hover。按文件扩展名选一个 stdio 语言服务器（内置
默认表 + ``SAGE_LSP_SERVERS`` env JSON 逐扩展覆盖；``none``/空 = 禁用）。

- 每次调用起一个一次性语言服务器进程：initialize → initialized →
  textDocument/didOpen（真实文件原文）→ 查询 → shutdown/exit；
- stdout 读线程 + 队列等待响应（平台无关，不依赖 select）；
- 发送经独立写线程 + 队列（大 didOpen 不会阻塞调用方，超时覆盖全流程）；
- 超时/结束时杀**进程树**并 wait 回收（POSIX start_new_session + killpg；
  Windows CREATE_NEW_PROCESS_GROUP + taskkill /T）；
- 结果归一化到 1-based 坐标 + 位置帽 / 渲染文本帽（hover 正文同帽）；
- 错误经 ``ToolResult.error_info.code`` 区分：``lsp_invalid_args`` /
  ``lsp_unavailable`` / ``lsp_file_error`` / ``lsp_timeout`` /
  ``lsp_server_error``。

``is_blocking = True``：execute 阻塞在子进程 I/O 与队列等待上（最长约
2×SAGE_LSP_TIMEOUT 秒），必须由分发层放进线程池，不能冻结事件循环。

定位：文本检索（grep_search / symbol_search）足够时不用 lsp；同义名、
重载、跨文件引用等需要精确答案时用它。READ 级，workspace 边界与
symbol_search 同口径。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.domain.risk import RiskClass

from .base import BaseTool, ToolResult, ToolSchema
from .lsp_protocol import (
    LSP_OPERATIONS,
    LspProtocolError,
    encode_message,
    format_locations,
    normalize_hover,
    normalize_locations,
    path_to_uri,
    read_message,
    to_lsp_position,
)

logger = logging.getLogger(__name__)

#: 语言服务器配置覆盖（JSON：{".ext": {"command": [...], "language_id": "..."}}）
ENV_LSP_SERVERS = "SAGE_LSP_SERVERS"
#: 单次调用超时（秒）
ENV_LSP_TIMEOUT = "SAGE_LSP_TIMEOUT"
DEFAULT_LSP_TIMEOUT_S = 20.0
#: 位置结果上限（超出部分计入 omitted）
DEFAULT_MAX_LOCATIONS = 100
#: 渲染文本 / hover 文本上限（字符）
MAX_RESULT_CHARS = 16_000
#: 允许送入 didOpen 的源文件字数上限（防御超大文件）
MAX_DOCUMENT_CHARS = 2_000_000
#: 源文件字节粗筛上限（2M 字符 UTF-8 最坏 4 字节/字符；先 stat 再决定读不读）
_MAX_DOCUMENT_BYTES = MAX_DOCUMENT_CHARS * 4
#: stderr 诊断尾保留字节
_STDERR_TAIL_BYTES = 2048
#: 关闭握手（shutdown/exit）等待上限（秒）
_CLOSE_HANDSHAKE_TIMEOUT_S = 0.5
#: kill 后 wait 回收上限（秒）
_WAIT_AFTER_KILL_S = 5.0

#: 扩展名 → 内置语言服务器（可用 SAGE_LSP_SERVERS 覆盖/禁用）
DEFAULT_LSP_SERVERS: Dict[str, Dict[str, Any]] = {
    ".py": {"command": ["pyright-langserver", "--stdio"], "language_id": "python"},
    ".pyi": {"command": ["pyright-langserver", "--stdio"], "language_id": "python"},
    ".ts": {
        "command": ["typescript-language-server", "--stdio"],
        "language_id": "typescript",
    },
    ".tsx": {
        "command": ["typescript-language-server", "--stdio"],
        "language_id": "typescriptreact",
    },
    ".js": {
        "command": ["typescript-language-server", "--stdio"],
        "language_id": "javascript",
    },
    ".jsx": {
        "command": ["typescript-language-server", "--stdio"],
        "language_id": "javascriptreact",
    },
    ".go": {"command": ["gopls"], "language_id": "go"},
    ".rs": {"command": ["rust-analyzer"], "language_id": "rust"},
}

_OPERATION_METHODS = {
    "goToDefinition": "textDocument/definition",
    "findReferences": "textDocument/references",
    "goToImplementation": "textDocument/implementation",
}


def _env_servers_override() -> Optional[Dict[str, Dict[str, Any]]]:  # noqa: PLR0911 — 逐级失败回落默认表的早返回链
    """解析 SAGE_LSP_SERVERS：None=未设置/无效（用默认表）；{}=显式禁用；dict=覆盖表。"""
    raw = os.environ.get(ENV_LSP_SERVERS)
    if raw is None:
        return None
    text = raw.strip()
    if text.lower() in ("none", "off", "0", "false"):
        return {}
    if not text:
        # 空串（脚本里统一 export 的常见形态）按未设置处理，不静默禁用全部
        return None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        logger.warning("%s 不是合法 JSON，忽略覆盖", ENV_LSP_SERVERS)
        return None
    if not isinstance(parsed, dict):
        logger.warning("%s 必须是 JSON 对象，忽略覆盖", ENV_LSP_SERVERS)
        return None
    servers: Dict[str, Dict[str, Any]] = {}
    for ext, spec in parsed.items():
        if not isinstance(spec, dict):
            continue
        command = spec.get("command")
        if isinstance(command, str):
            command = [command]
        if not isinstance(command, list) or not command:
            continue
        servers[str(ext).lower()] = {
            "command": [str(part) for part in command],
            "language_id": str(spec.get("language_id") or "plaintext"),
        }
    if parsed and not servers:
        # review L11：有内容但无一条有效 → 告警并回落默认表，不静默禁用全部
        logger.warning(
            "%s 无有效条目（需 {ext: {command: [...]}}），忽略覆盖",
            ENV_LSP_SERVERS,
        )
        return None
    return servers


def resolve_lsp_server(suffix: str) -> Optional[Tuple[List[str], str]]:
    """扩展名（含点）→ ``(command argv, languageId)``；未配置/禁用 → None。"""
    key = (suffix or "").lower()
    if not key:
        return None
    override = _env_servers_override()
    if override is not None and not override:
        return None
    table = dict(DEFAULT_LSP_SERVERS)
    if override:
        table.update(override)
    spec = table.get(key)
    if not isinstance(spec, dict):
        return None
    command = [str(part) for part in (spec.get("command") or [])]
    if not command:
        return None
    return command, str(spec.get("language_id") or "plaintext")


def resolve_lsp_timeout() -> float:
    raw = os.environ.get(ENV_LSP_TIMEOUT, "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
        logger.warning(
            "Invalid %s=%r, falling back to %.1fs",
            ENV_LSP_TIMEOUT,
            raw,
            DEFAULT_LSP_TIMEOUT_S,
        )
    return DEFAULT_LSP_TIMEOUT_S


def server_command_available(
    command: Sequence[str], cwd: Optional[str] = None
) -> bool:
    """语言服务器命令是否可执行（含路径分隔符时按 cwd 查文件，其余查 PATH）。"""
    if not command:
        return False
    head = str(command[0])
    if os.sep in head or (os.altsep and os.altsep in head):
        path = Path(head)
        if not path.is_absolute() and cwd:
            # review L12：Popen 以 workspace 为 cwd，相对路径命令要按同一 cwd 解析
            path = Path(cwd) / path
        return path.is_file()
    return shutil.which(head) is not None


class LspTimeoutError(Exception):
    """等待语言服务器响应超时。"""


class LspServerExitedError(Exception):
    """语言服务器进程提前退出 / 管道断裂。"""

    def __init__(self, stderr_tail: str = "") -> None:
        super().__init__("LSP server exited")
        self.stderr_tail = stderr_tail


class LspServerError(Exception):
    """语言服务器返回 JSON-RPC error 响应。"""

    def __init__(self, code: Any, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _kill_process_tree(proc: Any) -> None:
    """终止语言服务器进程树并回收（review M6：防孙进程孤儿/僵尸）。"""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001 — 进程树终止失败回落单进程 kill
        logger.debug("lsp process tree kill failed", exc_info=True)
    try:
        proc.kill()
    except Exception:  # noqa: BLE001 — 进程可能已自行退出
        logger.debug("lsp kill failed", exc_info=True)
    try:
        proc.wait(timeout=_WAIT_AFTER_KILL_S)
    except Exception:  # noqa: BLE001 — 回收等待超时不再阻塞调用
        logger.debug("lsp wait failed", exc_info=True)


class _LspSession:
    """一次性 stdio 语言服务器会话（读/写线程 + 队列，平台无关超时）。"""

    def __init__(self, command: Sequence[str], cwd: str, timeout: float) -> None:
        self._timeout = max(0.1, float(timeout))
        self._next_id = 0
        self._messages: Any = queue.Queue()
        self._writes: Any = queue.Queue()
        self._stderr_tail = bytearray()
        self._reader_error: Optional[BaseException] = None
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": cwd,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            popen_kwargs["start_new_session"] = True
        self._proc = subprocess.Popen(list(command), **popen_kwargs)
        self._writer = threading.Thread(target=self._write_loop, daemon=True)
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._writer.start()
        self._reader.start()
        self._err_reader.start()

    def _write_loop(self) -> None:
        # review M7: 独立写线程——大 didOpen 写满管道时阻塞的是本线程，
        # 调用方的 request 超时照常生效，不会被 stdin.write 永久挂住。
        stdin = self._proc.stdin
        try:
            while True:
                payload = self._writes.get()
                if payload is None:
                    break
                if stdin is None:
                    break
                stdin.write(payload)
                stdin.flush()
        except Exception as exc:  # noqa: BLE001 — 写线程异常以 EOF 唤醒等待方
            self._reader_error = self._reader_error or exc
            logger.debug("lsp writer stopped: %s", exc)
            self._messages.put(None)

    def _read_stdout(self) -> None:
        try:
            while True:
                message = read_message(self._proc.stdout)
                if message is None:
                    break
                self._messages.put(message)
        except Exception as exc:  # noqa: BLE001 — 读线程异常记录后以 EOF 结束等待
            # review L16：异常对象留给 request 区分 LspProtocolError 与普通退出
            self._reader_error = exc
            logger.debug("lsp stdout reader stopped: %s", exc)
        finally:
            try:
                # review M9：进程退出后先给 stderr 读线程一点时间排干再发 EOF 哨兵
                self._err_reader.join(timeout=1.0)
            except Exception:  # noqa: BLE001 — 汇合失败不影响 EOF 通知
                logger.debug("lsp stderr join failed", exc_info=True)
            self._messages.put(None)

    def _read_stderr(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        read1 = getattr(stream, "read1", None)
        try:
            while True:
                # review M9: read1 有数据即返回（read 要攒满 1024 字节才返回，
                # 进程存活期间短 traceback 会滞留）。
                chunk = read1(1024) if read1 is not None else stream.read(1024)
                if not chunk:
                    break
                self._stderr_tail.extend(chunk)
                if len(self._stderr_tail) > _STDERR_TAIL_BYTES:
                    del self._stderr_tail[
                        : len(self._stderr_tail) - _STDERR_TAIL_BYTES
                    ]
        except Exception as exc:  # noqa: BLE001 — stderr 只是诊断尾，读失败不影响协议面
            logger.debug("lsp stderr reader stopped: %s", exc)

    def stderr_tail(self) -> str:
        return self._stderr_tail.decode("utf-8", "replace").strip()

    def _send(self, message: Dict[str, Any]) -> None:
        self._writes.put(encode_message(message))

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: Any = None) -> Any:
        self._next_id += 1
        msg_id = self._next_id
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        # review M7: deadline 在发送前开始计——整个 request 都受超时约束
        deadline = time.monotonic() + self._timeout
        self._send(payload)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LspTimeoutError(method)
            try:
                message = self._messages.get(timeout=remaining)
            except queue.Empty:
                raise LspTimeoutError(method) from None
            if message is None:
                error = self._reader_error
                if isinstance(error, LspProtocolError):
                    raise error
                raise LspServerExitedError(self.stderr_tail())
            if not isinstance(message, dict):
                continue  # read_message 已校验 dict；防御性跳过
            if "method" in message and "id" in message:
                # 服务端发起的请求（如 window/workDoneProgress/create）：回 null 防对端挂起
                self._send({"jsonrpc": "2.0", "id": message["id"], "result": None})
                continue
            if message.get("id") != msg_id:
                continue  # 通知或过期响应
            if message.get("error") is not None:
                err = message["error"] if isinstance(message["error"], dict) else {}
                raise LspServerError(
                    err.get("code"), str(err.get("message") or "server error")
                )
            return message.get("result")

    def close(self) -> None:
        try:
            if self._proc.poll() is None:
                self._timeout = min(self._timeout, _CLOSE_HANDSHAKE_TIMEOUT_S)
                try:
                    self.request("shutdown")
                    self.notify("exit")
                    self._proc.wait(timeout=0.5)
                except Exception:  # noqa: BLE001 — 关闭握手尽力而为，随后必杀进程树
                    logger.debug("lsp shutdown handshake failed", exc_info=True)
        finally:
            self._writes.put(None)
            _kill_process_tree(self._proc)
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:  # noqa: BLE001 — 流关闭失败不影响调用结果
                    logger.debug("lsp stream close failed", exc_info=True)


def _invalid_args(message: str) -> ToolResult:
    return ToolResult(
        success=False,
        error=message,
        error_info={"code": "lsp_invalid_args", "message": message},
    )


def _unavailable(suffix: str) -> ToolResult:
    message = (
        "没有为扩展名 {} 配置语言服务器；可用 symbol_search / grep_search 替代，"
        "或通过 SAGE_LSP_SERVERS 配置".format(suffix or "<无扩展名>")
    )
    return ToolResult(
        success=False,
        error=message,
        error_info={"code": "lsp_unavailable", "message": message},
    )


def _display_path(target: Path, root: Path) -> str:
    try:
        return str(target.relative_to(root))
    except ValueError:
        return str(target)


class LspTool(BaseTool):
    """语言服务器只读语义导航（定义/引用/实现/hover）。"""

    risk = RiskClass.READ
    # review H1: 阻塞在子进程 I/O + 队列等待（最长约 2×timeout 秒），必须走
    # 线程池分发，不能冻结 FastAPI 事件循环（web_tool/download_tool 同约定）。
    is_blocking = True

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="lsp",
            description=(
                "用语言服务器做精确代码导航。operation 四选一：goToDefinition / "
                "findReferences / goToImplementation / hover。line 与 character "
                "是 1 起始坐标（第 1 行第 1 列 = 1, 1），指向符号处。"
                "findReferences 恒含声明处。需要本机安装语言服务器"
                "（python: pyright-langserver；ts/js: typescript-language-server；"
                "go: gopls；rust: rust-analyzer；可用 SAGE_LSP_SERVERS 覆盖）；"
                "文本检索足够时改用 grep_search / symbol_search 更快。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": list(LSP_OPERATIONS),
                        "description": (
                            "goToDefinition / findReferences / "
                            "goToImplementation / hover"
                        ),
                    },
                    "file_path": {
                        "type": "string",
                        "description": "要查询的源文件（相对工作区或绝对路径）",
                    },
                    "line": {
                        "type": "integer",
                        "description": "光标所在行（1 起始）",
                    },
                    "character": {
                        "type": "integer",
                        "description": "光标所在列（1 起始）",
                    },
                },
                "required": ["operation", "file_path", "line", "character"],
            },
        )

    def execute(  # noqa: PLR0911 — 逐参数校验的早返回链，合并会牺牲可读性
        self,
        operation: str = "",
        file_path: str = "",
        line: Any = 0,
        character: Any = 0,
        **kwargs: Any,
    ) -> ToolResult:
        if kwargs:
            return _invalid_args(
                f"未知参数: {', '.join(sorted(kwargs))}"
                "（合法参数: operation, file_path, line, character）"
            )
        op = str(operation or "").strip()
        if op not in LSP_OPERATIONS:
            return _invalid_args(
                "operation 必须是 {} 之一".format(" / ".join(LSP_OPERATIONS))
            )
        try:
            line_i = int(line)
            char_i = int(character)
        except (TypeError, ValueError):
            return _invalid_args("line 与 character 必须是整数（1 起始）")
        if line_i < 1 or char_i < 1:
            return _invalid_args(
                "line 与 character 是 1 起始坐标（第 1 行第 1 列 = 1, 1）"
            )
        if not isinstance(file_path, str) or not file_path.strip():
            return _invalid_args("file_path 不能为空")
        root = self._policy.workspace_root
        if not root:
            return ToolResult(
                success=False,
                error="lsp 需要绑定工作区（workspace）",
                error_info={"code": "lsp_unavailable", "message": "workspace required"},
            )
        root_path = Path(root).resolve()
        target = Path(file_path.strip())
        if not target.is_absolute():
            target = root_path / target
        target = target.resolve()
        guard = self._enforce_workspace(str(target))
        if guard is not None:
            return guard
        if not target.is_file():
            return ToolResult(
                success=False,
                error=f"文件不存在: {target}",
                error_info={"code": "lsp_file_error", "message": "file not found"},
            )
        try:
            # review M5: 先 stat 粗筛再读——几十 MB 的大文件不先整份载入内存
            if target.stat().st_size > _MAX_DOCUMENT_BYTES:
                return ToolResult(
                    success=False,
                    error=(
                        f"文件过大（超过 {_MAX_DOCUMENT_BYTES} 字节）；改用 "
                        "symbol_search / grep_search"
                    ),
                    error_info={"code": "lsp_file_error", "message": "file too large"},
                )
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return ToolResult(
                success=False,
                error=f"读取文件失败: {exc}",
                error_info={"code": "lsp_file_error", "message": str(exc)},
            )
        if len(text) > MAX_DOCUMENT_CHARS:
            return ToolResult(
                success=False,
                error=(
                    f"文件过大（{len(text)} 字符 > 上限 {MAX_DOCUMENT_CHARS}）；"
                    "改用 symbol_search / grep_search"
                ),
                error_info={"code": "lsp_file_error", "message": "file too large"},
            )
        server = resolve_lsp_server(target.suffix)
        if server is None:
            return _unavailable(target.suffix)
        command, language_id = server
        if not server_command_available(command, cwd=str(root_path)):
            return ToolResult(
                success=False,
                error=(
                    f"未找到语言服务器命令 {command[0]}（请安装，或设置 "
                    "SAGE_LSP_SERVERS；也可改用 symbol_search / grep_search）"
                ),
                error_info={
                    "code": "lsp_unavailable",
                    "message": "language server not installed",
                },
            )
        uri = path_to_uri(str(target))
        display = _display_path(target, root_path)
        try:
            session = _LspSession(
                command, cwd=str(root_path), timeout=resolve_lsp_timeout()
            )
        except (OSError, ValueError) as exc:
            return ToolResult(
                success=False,
                error=f"语言服务器启动失败: {exc}",
                error_info={"code": "lsp_unavailable", "message": str(exc)},
            )
        try:
            session.request(
                "initialize",
                {
                    "processId": os.getpid(),
                    "rootUri": path_to_uri(str(root_path)),
                    "capabilities": {},
                },
            )
            session.notify("initialized", {})
            session.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": language_id,
                        "version": 1,
                        "text": text,
                    }
                },
            )
            position = to_lsp_position(line_i, char_i)
            if op == "hover":
                raw = session.request(
                    "textDocument/hover",
                    {"textDocument": {"uri": uri}, "position": position},
                )
                hover = normalize_hover(raw)
                content: Dict[str, Any] = {
                    "operation": op,
                    "file": display,
                    "line": line_i,
                    "character": char_i,
                    "hover": hover,
                }
                if hover is None:
                    content["rendered"] = ""
                    content["note"] = "该位置没有 hover 信息"
                else:
                    rendered = hover["contents"]
                    if len(rendered) > MAX_RESULT_CHARS:
                        # review M4: hover 正文与 rendered 同步截断（原实现
                        # content["hover"]["contents"] 可绕过上限直通上下文）
                        rendered = rendered[:MAX_RESULT_CHARS] + "\n…[已截断]"
                        hover["contents"] = rendered
                    content["rendered"] = rendered
                return ToolResult(success=True, content=content)
            params: Dict[str, Any] = {
                "textDocument": {"uri": uri},
                "position": position,
            }
            if op == "findReferences":
                params["context"] = {"includeDeclaration": True}
            raw = session.request(_OPERATION_METHODS[op], params)
            locations = normalize_locations(raw)
            omitted = max(0, len(locations) - DEFAULT_MAX_LOCATIONS)
            capped = locations[:DEFAULT_MAX_LOCATIONS]
            rendered = format_locations(capped, str(root_path))
            if len(rendered) > MAX_RESULT_CHARS:
                rendered = rendered[:MAX_RESULT_CHARS] + "\n…[已截断]"
            content = {
                "operation": op,
                "file": display,
                "line": line_i,
                "character": char_i,
                "locations": capped,
                "rendered": rendered,
            }
            if omitted:
                content["omitted"] = omitted
            if not capped:
                content["note"] = "该位置没有找到结果（可换一个位于符号上的行列坐标）"
            return ToolResult(success=True, content=content)
        except LspTimeoutError as exc:
            return ToolResult(
                success=False,
                error=(
                    f"语言服务器查询超时（{exc}）；可重试，或改用 symbol_search / "
                    "grep_search"
                ),
                error_info={"code": "lsp_timeout", "message": "language server timeout"},
            )
        except LspServerExitedError as exc:
            tail = exc.stderr_tail.strip()
            detail = "语言服务器提前退出" + (": " + tail if tail else "")
            return ToolResult(
                success=False,
                error=detail,
                error_info={"code": "lsp_server_error", "message": detail},
            )
        except LspServerError as exc:
            detail = f"语言服务器返回错误 {exc.code}: {exc.message}"
            return ToolResult(
                success=False,
                error=detail,
                error_info={"code": "lsp_server_error", "message": detail},
            )
        except LspProtocolError as exc:
            detail = f"LSP 协议错误: {exc}"
            return ToolResult(
                success=False,
                error=detail,
                error_info={"code": "lsp_server_error", "message": detail},
            )
        except OSError as exc:
            detail = f"与语言服务器通信失败: {exc}"
            return ToolResult(
                success=False,
                error=detail,
                error_info={"code": "lsp_server_error", "message": detail},
            )
        finally:
            try:
                session.close()
            except Exception:  # noqa: BLE001 — 清理失败不影响本次查询结果
                logger.debug("lsp session close failed", exc_info=True)


__all__ = [
    "DEFAULT_LSP_SERVERS",
    "DEFAULT_LSP_TIMEOUT_S",
    "DEFAULT_MAX_LOCATIONS",
    "ENV_LSP_SERVERS",
    "ENV_LSP_TIMEOUT",
    "MAX_DOCUMENT_CHARS",
    "MAX_RESULT_CHARS",
    "LspServerError",
    "LspServerExitedError",
    "LspTimeoutError",
    "LspTool",
    "resolve_lsp_server",
    "resolve_lsp_timeout",
    "server_command_available",
]
