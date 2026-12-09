"""子进程执行共享原语（bash_tool 与 repl_tool 共用）。

三件事在两个工具里需求完全相同，因此收在一处：

- **输出走临时文件**：子进程 stdout/stderr 重定向到磁盘而非父进程 PIPE。
  PIPE 会无限缓冲——命令打印几个 GB 就撑爆后端内存；临时文件把父进程
  内存占用固定为一次读取的上限。
- **有界读取**：只读前 ``cap`` 字节（可从 ``offset`` 起，供后台增量轮询）。
- **杀进程组/进程树**：POSIX 下 ``os.killpg`` 连孙进程一起收；Windows 下
  ``taskkill.exe /PID /T /F`` 递归终止进程树，不可用时回退到 leader
  ``process.kill()``。POSIX 不能安全验证独立进程组时 fail closed。
  调用方必须以 ``start_new_session=True``（POSIX）或
  ``CREATE_NEW_PROCESS_GROUP``（Windows）启动进程。
"""

from __future__ import annotations

# Python 3.8 compatibility requires Optional annotations in this module.
# ruff: noqa: UP045
import contextlib
import locale
import logging
import os
import re
import select
import signal
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: 读取输出的共享最大上限，防止调用者请求一次性无界内存
MAX_OUTPUT_CAP_BYTES = 10 * 1024 * 1024

#: 文件偏移的共享最大上限，避免平台相关 seek 溢出
MAX_OUTPUT_OFFSET_BYTES = 2**63 - 1

#: 读输出时多读的字节数——超过上限 1 字节即判定截断
_OUTPUT_OVERREAD_MARGIN = 1

#: 杀进程组后回收子进程的宽限超时（秒）
_REAP_TIMEOUT_SECONDS = 5.0

# Windows 进程创建标志：POSIX Python 没有这个属性，但在 Windows 上它是
# ``subprocess.Popen`` 的 ``creationflags`` 参数之一。定义一个跨平台常量
# 让代码不必在每个使用处做 hasattr 检查；POSIX 上永远用不到（Windows 分支
# 由 ``os.name == "nt"`` 守门）。
_WINDOWS_CREATE_NEW_PROCESS_GROUP = getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)

#: 平台常量（模块级，便于单测 monkeypatch）。
_IS_WINDOWS = os.name == "nt"

#: Windows 存活探测缓存 TTL（秒）。
_WINDOWS_ALIVE_CACHE_TTL = 2.0

_windows_alive_cache: Dict[int, Tuple[float, bool]] = {}
_windows_alive_cache_lock = threading.Lock()


def _windows_process_alive(pid: int) -> bool:
    """Windows 下用 ``tasklist`` 探测 PID 是否存活（带 2s TTL 缓存）。

    tasklist 不可用/超时：fail-closed 视为已退出 —— 恢复路径宁可放弃
    一条记录，也不留下无法管理的"幽灵"会话。
    """
    now = time.monotonic()
    with _windows_alive_cache_lock:
        cached = _windows_alive_cache.get(pid)
        if cached is not None and now - cached[0] < _WINDOWS_ALIVE_CACHE_TTL:
            return cached[1]
    alive = False
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=(
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if _IS_WINDOWS else 0
            ), check=False,
        )
        output = (completed.stdout or "").lower()
        alive = f'"{int(pid)}"' in output
    except (OSError, subprocess.SubprocessError):
        logger.debug("tasklist 探测失败: pid=%s", pid, exc_info=True)
        alive = False
    with _windows_alive_cache_lock:
        _windows_alive_cache[pid] = (now, alive)
        if len(_windows_alive_cache) > 256:
            _windows_alive_cache.clear()
    return alive


def _read_linux_start_ticks(pid: int) -> Optional[str]:
    """读取 /proc/<pid>/stat 的 starttime（字段 22）并附带 boot_id。"""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as handle:
            boot_id = handle.read().strip()
    except OSError:
        boot_id = ""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8") as handle:
            stat_line = handle.read()
    except OSError:
        return None
    # comm (字段 2) 可能含空格/括号：以最后一个 ')' 为界切出后续字段。
    tail = stat_line.rpartition(")")[2].strip().split()
    # tail[0] = 字段 3 (state)；starttime 是字段 22 → tail[19]
    if len(tail) <= 19:
        return None
    return f"{boot_id}:{tail[19]}"


def _ps_start_token(pid: int) -> Optional[str]:
    """macOS/BSD 后备：ps -o lstart= 输出。"""
    try:
        completed = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        token = (completed.stdout or "").strip()
        return f"ps:{token}" if token else None
    except (OSError, subprocess.SubprocessError):
        return None


def _windows_start_token(pid: int) -> Optional[str]:
    """Windows：wmic 读取进程 CreationDate（Win7 可用）。"""
    try:
        completed = subprocess.run(
            [
                "wmic",
                "process",
                "where",
                f"ProcessId={int(pid)}",
                "get",
                "CreationDate",
                "/value",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=(
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if _IS_WINDOWS else 0
            ),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in (completed.stdout or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("creationdate="):
            value = stripped.split("=", 1)[1].strip()
            return f"wmic:{value}" if value else None
    return None


def process_start_token(pid: int) -> Optional[str]:
    """返回进程启动标识（用于跨重启校验 PID 复用）。

    - Linux：``<boot_id>:<starttime ticks>``（/proc/<pid>/stat 第 22 字段）
    - macOS/BSD：``ps:<lstart>``
    - Windows：``wmic:<CreationDate>``
    - 读取失败 → ``None``（恢复路径按 fail-closed 处理）
    """
    if _IS_WINDOWS:
        return _windows_start_token(pid)
    linux_token = _read_linux_start_ticks(pid)
    if linux_token is not None:
        return linux_token
    return _ps_start_token(pid)


def host_pid_alive(pid: int) -> bool:
    """探测宿主进程是否存活（信号免费）。

    - Windows：``_windows_process_alive``（tasklist + 2s TTL 缓存，fail-closed）
    - POSIX：``os.kill(pid, 0)``；``PermissionError`` 表示进程存在但无权
      探测 → 视为存活
    """
    if not pid:
        return False
    if _IS_WINDOWS:
        return _windows_process_alive(int(pid))
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def classify_process_fate(
    pid: Optional[int],
    expected_start_token: Optional[str],
    *,
    alive_probe: Optional[Callable[[int], bool]] = None,
    token_reader: Optional[Callable[[int], Optional[str]]] = None,
) -> str:
    """双因子（存活 + 启动令牌）判定持久化 pid 的当前归宿。

    返回 ``"running"`` / ``"reused"`` / ``"gone"``：

    - pid 为空或进程不存在 → ``"gone"``
    - 无基线 token、或当前进程的 token 读取失败 → ``"running"``
      （保守：宁可重挂到活进程也不误杀，与 hermes fail-closed 方向一致）
    - token 与基线不等 → ``"reused"``（PID 已被其他进程复用，绝不发信号）

    ``alive_probe`` / ``token_reader`` 仅用于测试注入。
    """
    if not pid:
        return "gone"
    probe = alive_probe or host_pid_alive
    if not probe(int(pid)):
        return "gone"
    if not expected_start_token:
        return "running"
    reader = token_reader or process_start_token
    current = reader(int(pid))
    if current is None:
        return "running"
    return "running" if current == expected_start_token else "reused"


@dataclass(frozen=True)
class VerifiedProcess:
    process: Any
    process_group_id: int


#: 重启后无法获得真实退出码时的哨兵值（Popen.returncode 语义：非 None = 已退出）。
UNKNOWN_EXIT_CODE = -1


@dataclass
class ResurrectedProcess:
    """后端重启后重新附着到存活后台进程的轻量句柄（Phase 2）。

    与 ``subprocess.Popen`` 的 ``poll()`` / ``wait()`` 接口对齐，供
    ``BashSession.status()`` / ``reap_process()`` 使用。由于重启后的进程
    不再是本进程的子进程，``waitid`` 不可用，因此通过 ``os.getpgid(pid)``
    校验进程组归属：

    - pgid 匹配 → 仍存活（``poll()`` 返回 ``None``）；
    - 进程不存在 / pgid 不匹配（PID 被复用）→ 视为已退出，
      ``returncode`` 置为 ``UNKNOWN_EXIT_CODE``（无法得知真实退出码）。
    """

    pid: int
    pgid: int
    start_token: Optional[str] = None
    returncode: Optional[int] = None

    def _alive(self) -> bool:
        if _IS_WINDOWS:
            # Windows 无 os.getpgid：tasklist 探测存活即可。
            return _windows_process_alive(self.pid)
        try:
            return os.getpgid(self.pid) == self.pgid
        except (ProcessLookupError, OSError):
            return False

    def poll(self) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        if not self._alive():
            # 进程不存在 / PID 被复用为其它进程组 —— 我们登记的进程已结束。
            self.returncode = UNKNOWN_EXIT_CODE
            return self.returncode
        if self.start_token is not None:
            # 2026-11-06 Phase 4：强校验进程启动标识，防 PID 复用误认。
            # 读取失败或与登记值不符 → fail-closed 视为已退出。
            current = process_start_token(self.pid)
            if current is None or current != self.start_token:
                self.returncode = UNKNOWN_EXIT_CODE
                return self.returncode
        return None

    def wait(self, timeout: Optional[float] = None) -> int:
        """仿 ``Popen.wait``：轮询到退出；超时抛 ``TimeoutExpired``。"""
        deadline = None if timeout is None else time.monotonic() + max(timeout, 0.0)
        while True:
            code = self.poll()
            if code is not None:
                return code
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.pid, timeout)
            time.sleep(0.05)


class ProcessGroupVerificationError(RuntimeError):  # noqa: N818
    def __init__(
        self,
        message: str,
        process: Any,
        process_group_id: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.process = process
        self.process_group_id = process_group_id
        self.running = process.poll() is None


def _build_process_env(
    extra_env: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, str]]:
    """构建子进程环境变量表。

    ``extra_env=None`` → 返回 ``None``（Popen 继承父进程环境，零开销）。
    ``extra_env`` 非空 → 拷贝父进程 ``os.environ`` 并合并覆盖项。
    不修改 ``os.environ`` 本身。
    """
    if not extra_env:
        return None
    env = dict(os.environ)
    env.update(extra_env)
    return env


def spawn_verified(
    argv: Sequence[str],
    *,
    cwd: Optional[str] = None,
    stdin: Any = subprocess.DEVNULL,
    stdout: Any = None,
    stderr: Any = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> VerifiedProcess:
    """Start a process with a verifiable, dedicated process group.

    POSIX: ``start_new_session=True`` + ``getpgid`` 验证 leader == group。
    Windows: ``CREATE_NEW_PROCESS_GROUP`` 建立独立进程组，无 getpgid 可验证，
    直接以进程 PID 作为 group id 返回（与 ``taskkill /T`` 树终止语义对齐）。

    ``extra_env`` 非空时合并到子进程环境变量（覆盖同名父进程变量），
    用于注入编码设置（``PYTHONUTF8=1``、``LANG=C.UTF-8``）等。
    """
    if os.name == "nt":
        # Windows 没有 os.killpg / os.getpgid，但 CREATE_NEW_PROCESS_GROUP
        # 让子进程脱离父进程控制台组，配合 taskkill /T 实现树终止。
        process = subprocess.Popen(
            list(argv),
            cwd=cwd,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            creationflags=_WINDOWS_CREATE_NEW_PROCESS_GROUP,
            env=_build_process_env(extra_env),
        )
        return VerifiedProcess(process, process.pid)
    if not hasattr(os, "waitid"):
        raise RuntimeError("平台不支持安全进程组回收")
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        env=_build_process_env(extra_env),
    )
    try:
        process_group_id = os.getpgid(process.pid)
    except (OSError, ProcessLookupError) as exc:
        raise ProcessGroupVerificationError(
            "进程组无法安全验证", process
        ) from exc
    if process_group_id != process.pid:
        raise ProcessGroupVerificationError(
            "进程未使用独立进程组", process, process_group_id
        )
    return VerifiedProcess(process, process_group_id)


def _validate_max_bytes(max_bytes: int) -> None:
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if max_bytes > MAX_OUTPUT_CAP_BYTES:
        raise ValueError(
            f"max_bytes exceeds maximum of {MAX_OUTPUT_CAP_BYTES} bytes"
        )


class BoundedOutputCollector:
    """后台消费一个 PIPE，并将最多 ``max_bytes`` 写入临时文件。

    POSIX 管道使用非阻塞读取，因此停止请求不会把线程永久卡在 ``read``；达到
    上限后仍继续消费并丢弃后续数据，避免子进程因 PIPE 背压永久卡住。
    ``overflowed`` 和 ``output_lost`` 是可观察的生命周期状态。
    """

    def __init__(self, stream: Any, path: str, max_bytes: int) -> None:
        _validate_max_bytes(max_bytes)
        self._stream = stream
        self.path = path
        self.max_bytes = max_bytes
        self.bytes_written = 0
        self.overflowed = False
        self.output_lost = False
        self._stop_event = threading.Event()
        self._nonblocking_fd: Optional[int] = None
        self._thread = threading.Thread(target=self._collect, daemon=True)
        self._prepare_nonblocking_stream()

    def _prepare_nonblocking_stream(self) -> None:
        if os.name == "nt":
            return
        try:
            fd = self._stream.fileno()
            os.set_blocking(fd, False)
        except (AttributeError, OSError, ValueError):
            return
        self._nonblocking_fd = fd

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: Optional[float] = None) -> bool:
        """请求停止 collector，并返回线程是否已结束。"""
        self._stop_event.set()
        if self._thread.ident is None:
            self._close_stream()
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            self.output_lost = True
            self._close_stream()
            self._thread.join(0.1)
        return not self._thread.is_alive()

    def finish(self, timeout: Optional[float] = None) -> bool:
        """等待输入流自然结束；超时后强制停止并返回完成状态。"""
        if self._thread.ident is None:
            self._close_stream()
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            return self.stop(timeout=0.1)
        return True

    def close(self) -> None:
        """关闭 collector 持有的输入流，适用于尚未启动的线程。"""
        self._stop_event.set()
        self._close_stream()

    def abort(self, timeout: Optional[float] = None) -> bool:
        """停止 collector 并关闭其输入流，适用于启动回滚。"""
        stopped = self.stop(timeout=timeout)
        self._close_stream()
        return stopped

    def join(self, timeout: Optional[float] = None) -> None:
        self._thread.join(timeout)

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _close_stream(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._stream.close()

    def _read_chunk(self) -> Optional[bytes]:
        if self._nonblocking_fd is not None:
            try:
                ready, _, _ = select.select([self._nonblocking_fd], [], [], 0.1)
            except (OSError, ValueError) as exc:
                if self._stop_event.is_set():
                    return b""
                raise exc
            if not ready:
                return None
            try:
                return os.read(self._nonblocking_fd, 64 * 1024)
            except BlockingIOError:
                return None
        return self._read_windows_or_blocking()

    def _read_windows_or_blocking(self) -> Optional[bytes]:
        """Poll Windows anonymous pipes; retain a fallback for file-like tests."""
        try:
            fd = self._stream.fileno()
        except (AttributeError, OSError, ValueError):
            return bytes(self._stream.read(64 * 1024))
        if os.name != "nt":
            return bytes(self._stream.read(64 * 1024))
        try:
            import ctypes  # noqa: PLC0415
            import msvcrt  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            available = wintypes.DWORD()
            handle = msvcrt.get_osfhandle(fd)  # type: ignore[attr-defined]
            ok = ctypes.windll.kernel32.PeekNamedPipe(  # type: ignore[attr-defined]
                wintypes.HANDLE(handle), None, 0, None,
                ctypes.byref(available), None,
            )
            if not ok:
                error = ctypes.windll.kernel32.GetLastError()  # type: ignore[attr-defined]
                if error == 109:  # ERROR_BROKEN_PIPE
                    return b""
                raise OSError(error, "PeekNamedPipe failed")
            if available.value == 0:
                time.sleep(0.05)
                return None
            return os.read(fd, min(available.value, 64 * 1024))
        except ImportError:
            return bytes(self._stream.read(64 * 1024))

    def _open_output(self) -> Any:
        """Open the owned output file without following symlinks.

        The descriptor, rather than the pathname, remains the collector's
        output ownership after this point.  Comparing the initial and opened
        inode also rejects a replacement race for an existing file.
        """
        try:
            expected = Path(self.path).lstat()
        except FileNotFoundError:
            expected = None
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        # ``os.O_NONBLOCK`` is POSIX-only (missing on Windows). The collector
        # never blocks on writes — output is a regular file, not a PIPE — so
        # we simply skip it there.  See :func:`read_capped_output` for the
        # matching read-side guard.
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        if expected is None:
            flags |= os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self.path, flags, 0o600)
        try:
            actual = os.fstat(fd)
            if not stat.S_ISREG(actual.st_mode):
                raise OSError("output path is not a regular file")
            if expected is not None and (
                actual.st_dev != expected.st_dev or actual.st_ino != expected.st_ino
            ):
                raise OSError("output file changed while opening")
            return os.fdopen(fd, "ab")
        except Exception:
            os.close(fd)
            raise

    def _collect(self) -> None:
        try:
            with self._open_output() as output:
                while not self._stop_event.is_set():
                    chunk = self._read_chunk()
                    if chunk is None:
                        continue
                    if not chunk:
                        return
                    remaining = self.max_bytes - self.bytes_written
                    if remaining > 0:
                        output.write(chunk[:remaining])
                        output.flush()
                        self.bytes_written += min(len(chunk), remaining)
                    if len(chunk) > remaining:
                        self.overflowed = True
        except Exception as exc:  # noqa: BLE001 — collector must expose lost output
            self.output_lost = True
            logger.warning(
                "输出 collector 失败（文件摘要=%s，错误类型=%s）",
                os.path.basename(self.path),
                type(exc).__name__,
            )
        finally:
            self._close_stream()


def start_bounded_output_collectors(
    stdout: Any,
    stderr: Any,
    stdout_path: str,
    stderr_path: str,
    max_bytes: int = MAX_OUTPUT_CAP_BYTES,
) -> Tuple[BoundedOutputCollector, BoundedOutputCollector]:
    """启动 stdout/stderr 有界 collector；调用方把返回对象随会话保存并 join。"""
    _validate_max_bytes(max_bytes)
    collectors = []
    try:
        collectors.append(BoundedOutputCollector(stdout, stdout_path, max_bytes))
        collectors.append(BoundedOutputCollector(stderr, stderr_path, max_bytes))
        for collector in collectors:
            collector.start()
    except Exception:
        # Construction may fail before the second collector is appended.  Close
        # both streams explicitly, including the stream belonging to that
        # unconstructed collector.
        for collector in collectors:
            try:
                stopped = collector.abort(timeout=0.5)
                if not stopped:
                    collector.output_lost = True
            except Exception:
                with contextlib.suppress(Exception):
                    collector.close()
                collector.output_lost = True
        for stream in (stdout, stderr):
            with contextlib.suppress(Exception):
                stream.close()
        raise
    return collectors[0], collectors[1]


def make_temp_output_file(prefix: str = "sage_") -> str:
    """建一个承接子进程输出的空临时文件，返回路径（调用方负责删除）。"""
    with tempfile.NamedTemporaryFile(prefix=prefix, suffix=".out", delete=False) as handle:
        return handle.name


#: U7 (round4 批次 E): ANSI/VT 转义序列三类（ECMA-48）：
#: - OSC ``ESC ] ... BEL/ST``（窗口标题、超链接）—— 优先匹配，跨任意内容
#: - CSI ``ESC [ 参数 中间 final``（颜色、光标）
#: - 其余两字符转义与带 intermediate 字节的序列（字符集选择 ``ESC ( B`` 等）
#: 子进程（ls --color、pytest、构建工具）在管道下仍可能输出着色转义码，
#: LLM 与前端渲染都会被污染，读取时统一剥离。
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\[[0-9;?]*[ -/]*[@-~]"
    r"|[@-Z\\-_]"
    r"|[ -/]*[0-:@-~]"
    r")"
)


def strip_ansi(text: str) -> str:
    """剥离 ANSI/VT 转义序列（CSI / OSC / 单字符），纯函数。"""
    return _ANSI_ESCAPE_RE.sub("", text)


def _decode_output(raw: bytes) -> str:
    """解码子进程输出为文本。

    优先 UTF-8；若解码结果含 ``U+FFFD`` 替换字符（表明原始字节不是合法 UTF-8，
    常见于 Windows 中文系统 GBK/CP936 输出），则 fallback 到系统首选编码重试。
    两次都失败则最终用 ``errors="replace"`` 容错。
    """
    text = raw.decode("utf-8", errors="replace")
    if "�" not in text:
        return text
    fallback = locale.getpreferredencoding(do_setlocale=False)
    if fallback and fallback.lower() not in ("utf-8", "utf8"):
        try:
            fallback_text = raw.decode(fallback, errors="replace")
            if "�" not in fallback_text:
                return fallback_text
        except (UnicodeDecodeError, LookupError):
            pass
    return text


def read_capped_output(file_path: str, cap: int, offset: int = 0) -> Tuple[str, bool, int]:
    """从 ``offset`` 起读至多 ``cap`` 字节；返回 ``(文本, 是否截断, 新偏移)``。

    父进程内存占用恒定 ≤ ``cap`` + margin——子进程打印多少都不全量读。
    ``offset`` 支持后台 shell 的增量轮询：调用方存下返回的新偏移，下次
    从那里继续。返回文本已剥离 ANSI 转义（U7）；偏移始终按原始字节计，
    strip 不影响增量续读正确性。

    读取失败（文件被删、权限变更等）返回说明文本而非抛异常——本函数常在
    清理路径调用，不允许崩。
    """
    if isinstance(cap, bool) or not isinstance(cap, int):
        raise ValueError("cap must be an integer")
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("offset must be an integer")
    if cap < 0 or offset < 0:
        raise ValueError("cap and offset must be non-negative")
    if cap > MAX_OUTPUT_CAP_BYTES:
        raise ValueError(f"cap exceeds maximum of {MAX_OUTPUT_CAP_BYTES} bytes")
    if offset > MAX_OUTPUT_OFFSET_BYTES:
        raise ValueError(
            f"offset exceeds maximum of {MAX_OUTPUT_OFFSET_BYTES} bytes"
        )

    fd = None
    try:
        try:
            expected = Path(file_path).lstat()
        except FileNotFoundError:
            expected = None
        except OSError as exc:
            return f"[读取子进程输出失败: {exc}]", False, offset
        flags = os.O_RDONLY
        # ``os.O_NONBLOCK`` is POSIX-only (missing on Windows). Without it
        # Windows falls back to blocking reads on regular files, which is fine
        # for our use case (capped read at offset, not PIPE polling).  See
        # :meth:`BoundedOutputCollector._open_output` for the matching
        # write-side guard.
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(file_path, flags)
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise OSError("输出路径不是普通文件")
        if expected is not None and (
            file_stat.st_dev != expected.st_dev or file_stat.st_ino != expected.st_ino
        ):
            raise OSError("输出文件在打开前后发生变化")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            handle.seek(offset)
            raw = handle.read(cap + _OUTPUT_OVERREAD_MARGIN)
    except (OSError, OverflowError) as exc:
        return f"[读取子进程输出失败: {exc}]", False, offset
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
    if len(raw) <= cap:
        return strip_ansi(_decode_output(raw)), False, offset + len(raw)
    capped = strip_ansi(_decode_output(raw[:cap]))
    cap_kib = cap // 1024
    return (
        f"{capped}\n...[输出超过 {cap_kib} KiB 上限，已截断]",
        True,
        offset + cap,
    )


def reap_process(
    process: Any,
    timeout: float = _REAP_TIMEOUT_SECONDS,
) -> bool:
    """等待进程退出而不读取 stdout/stderr，并报告是否已回收。"""
    try:
        process.wait(timeout=timeout)
    except Exception:  # noqa: BLE001 — cleanup must remain retryable
        logger.debug("子进程等待失败", exc_info=True)
    return process.poll() is not None


def _waitid_exit_result(
    process: Any, timeout: float
) -> Any:
    if os.name == "nt" or not hasattr(os, "waitid"):
        return None
    try:
        waitid = os.waitid
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    except AttributeError:
        return None
    deadline = time.monotonic() + max(timeout, 0.0)
    while True:
        try:
            result = waitid(os.P_PID, process.pid, flags)
        except (ChildProcessError, OSError):
            return None
        if result is not None and getattr(result, "si_pid", 0) == process.pid:
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))


def observe_process_exit(
    process: Any, timeout: float
) -> Optional[bool]:
    """用 ``waitid(WNOWAIT)`` 观察退出而不回收；不可用时返回 ``None``。"""
    result = _waitid_exit_result(process, timeout)
    return None if result is None else result is not False


def observe_process_exit_code(
    process: Any, timeout: float = 0.0
) -> Optional[int]:
    """返回已观察到的退出码，同时保留 leader 为 unreaped 状态。"""
    result = _waitid_exit_result(process, timeout)
    if result is None or result is False:
        return None
    status = int(getattr(result, "si_status", 0))
    return status if getattr(result, "si_code", 0) == getattr(os, "CLD_EXITED", 1) else -status


def kill_process_tree(  # noqa: PLR0917
    process: Any,
    reap: bool = True,
    process_group_id: Optional[int] = None,
    kill_exited_group: bool = False,
    leader_exit_observed: bool = False,
) -> bool:
    """终止安全归属的进程组/进程，并报告进程是否已回收。

    POSIX: ``process_group_id`` 必须是在 ``Popen`` 后捕获的、且确认等于进程
    PID 的独立组；不能在父进程退出后再依赖 ``getpgid`` 查找。缺少独立组或
    无法安全验证时 fail closed，绝不退化为只杀 leader。

    Windows: 无 ``os.killpg``，改用 ``taskkill.exe /PID <pid> /T /F`` 递归
    终止进程树；``taskkill.exe`` 不可用（受限制环境或路径缺失）时回退到
    ``process.kill()`` 终止 leader，避免后台会话泄漏。
    """
    if leader_exit_observed and not kill_exited_group:
        raise ValueError("leader_exit_observed requires kill_exited_group")
    if leader_exit_observed:
        process_running = False
    else:
        observed_exit = observe_process_exit(process, 0.0)
        if observed_exit is True:
            process_running = False
        elif observed_exit is False:
            process_running = True
        else:
            process_running = not isinstance(process.poll(), int)
    killed = not process_running
    should_signal = process_running or (kill_exited_group and leader_exit_observed)
    if should_signal:
        if os.name == "nt":
            # Windows: taskkill.exe /T 递归终止进程树；失败回退到 leader kill。
            killed = _windows_kill_process_tree(
                process, leader_exit_observed=leader_exit_observed,
            )
        elif process_group_id is None or process_group_id != process.pid:
            # POSIX: 只有启动后捕获并验证的独立组才允许发信号。任何不确定性
            # （包括缺少 waitid 的 exited leader、或组验证失败）均 fail closed。
            return False
        else:
            try:
                os.killpg(process_group_id, signal.SIGKILL)
                killed = True
            except ProcessLookupError:
                if process_running:
                    killed = False
            except Exception:  # noqa: BLE001 — caller retains ownership on failure
                logger.debug("子进程组终止失败", exc_info=True)
                killed = False
    if reap:
        return reap_process(process)
    return killed


def _windows_kill_process_tree(process: Any, *, leader_exit_observed: bool = False) -> bool:
    """Windows: ``taskkill.exe /T`` 递归终止，失败回退到 leader ``kill()``。

    ``leader_exit_observed=True`` 表示调用方已确认 leader 进程退出（例如
    ``process.wait()`` 成功返回）。此时 taskkill 找不到进程属正常现象，
    不再回退到 ``process.kill()`` ——— 后者会对已退出进程抛出
    ``ProcessLookupError``，误将成功状态记为失败。
    """
    pid = process.pid
    taskkill_argv = ["taskkill.exe", "/PID", str(pid), "/T", "/F"]
    try:
        result = subprocess.run(
            taskkill_argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_REAP_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            raise OSError(f"taskkill exited with code {result.returncode}")
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        if leader_exit_observed:
            # Leader 已退出，taskkill 找不到进程属正常，不再尝试 process.kill()
            # ——已退出进程无法再被 kill，回退只会引入 ProcessLookupError。
            # 残留子进程由下次 _retry_pending_cleanups 兜底清理。
            logger.debug("taskkill 失败但 leader 已退出，视为成功: %s", exc)
            return True
        # taskkill.exe 缺失 / 超时 / 拒绝 —— 退化为杀 leader，避免泄漏。
        logger.debug("taskkill 失败，回退到 leader kill: %s", exc)
        try:
            process.kill()
            return True
        except OSError:
            # ProcessLookupError 是 OSError 子类，Python 3.3+ 起合并到一个 except
            logger.debug("leader kill 也失败", exc_info=True)
            return False


def _unlink_owned(path: str, identity: Optional[Tuple[int, int]]) -> bool:
    """Only unlink a path when it still names the originally owned regular file."""
    if identity is None:
        return False
    try:
        current = os.lstat(path)
        if not stat.S_ISREG(current.st_mode):
            return False
        if (current.st_dev, current.st_ino) != identity:
            return False
        os.unlink(path)
        return True
    except FileNotFoundError:
        # The originally owned file may have been removed externally; deletion
        # is already complete and therefore idempotently successful.
        return True
    except OSError:
        return False


def file_identity(path: str) -> Optional[Tuple[int, int]]:
    try:
        current = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(current.st_mode):
        return None
    return current.st_dev, current.st_ino


def unlink_owned(path: str, identity: Optional[Tuple[int, int]]) -> bool:
    return _unlink_owned(path, identity)


def unlink_quietly(path: str) -> None:
    """删除临时文件；失败不抛出，但记录非敏感 basename 便于观测。"""
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("临时输出文件清理失败: %s", os.path.basename(path))


__all__ = [
    "make_temp_output_file",
    "file_identity",
    "unlink_owned",
    "spawn_verified",
    "VerifiedProcess",
    "ProcessGroupVerificationError",
    "read_capped_output",
    "reap_process",
    "observe_process_exit",
    "observe_process_exit_code",
    "kill_process_tree",
    "unlink_quietly",
    "BoundedOutputCollector",
    "start_bounded_output_collectors",
    "MAX_OUTPUT_CAP_BYTES",
    "MAX_OUTPUT_OFFSET_BYTES",
]
