"""编辑感知验证证据账本（P2-V，第五轮对标批次 D）。

对标 hermes ``verification_evidence``：

- 记录本次 run 中的**代码编辑**与**验证命令**（测试 / 类型检查），判断
  「最后一次代码编辑之后是否有新鲜的通过验证证据」；
- verify-on-stop **只针对代码**（``.py`` / ``.ts`` / ``.go`` … 扩展名白名单），
  prose/文档（``.md`` / ``.txt`` / ``.docx`` …）编辑不触发提醒；
- 验证命令复用既有白名单：``TddGuard.is_test_command``（pytest / vitest /
  npm test / cargo test …）+ acceptance 探测名（tsc / mypy / ruff 等）；
- :func:`analyze_messages` 直接从 run 的消息序列（assistant tool_calls +
  tool 结果）重建账本 —— 不依赖具体执行路径（串行/并行/代理组一致）；
- :func:`build_verify_gate_reminder` 受 ``SAGE_VERIFY_ON_STOP`` 门控（默认开，
  ``0`` 关闭），只产出提醒文本，不硬阻断。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.chat.compaction_support import WRITE_TOOLS
from backend.orchestration.tdd_guard import TddGuard

logger = logging.getLogger(__name__)

#: 代码扩展名白名单（prose/文档不在其中 → 文档修改不触发 verify-on-stop）。
CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".pyw",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".vue",
        ".svelte",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".swift",
        ".m",
        ".mm",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".hh",
        ".cs",
        ".fs",
        ".rb",
        ".php",
        ".pl",
        ".pm",
        ".lua",
        ".r",
        ".jl",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".psm1",
        ".bat",
        ".cmd",
        ".sql",
        ".json",
        ".jsonc",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".graphql",
        ".gql",
        ".proto",
    }
)

#: 可执行验证命令的工具名（接受 acceptance 探测表 + 常见类型检查器）。
_VERIFY_BINARIES = frozenset(
    {
        "pytest",
        "py.test",
        "unittest",
        "vitest",
        "jest",
        "mocha",
        "tsc",
        "mypy",
        "pyright",
        "ruff",
        "eslint",
    }
)

#: npm/yarn/pnpm 脚本形式的验证命令（test / typecheck / lint；build 不算）。
_NPM_SCRIPT_VERIFY_RE = re.compile(
    r"^(npm|yarn|pnpm)\s+(run\s+)?(test|t|typecheck|lint)(?::\S+|\s+.*)?$"
)

#: shell 类工具名（执行 command 并返回 exit_code）。
COMMAND_TOOL_NAMES = frozenset(
    {"bash", "terminal", "run_shell", "execute_command", "shell"}
)


def is_code_path(path: Any) -> bool:
    """编辑路径是否属于代码文件（扩展名白名单；空/非字符串/prose → False）。"""
    if not isinstance(path, str) or not path.strip():
        return False
    clean = path.strip().split("?", 1)[0].split("#", 1)[0]
    suffix = PurePosixPath(clean.replace("\\", "/")).suffix.lower()
    return suffix in CODE_EXTENSIONS


def is_verification_command(command: Any) -> bool:
    """命令是否为验证类命令（测试 / 类型检查 / lint）。

    复用 ``TddGuard.is_test_command``（pytest/vitest/jest/npm test/
    cargo test/...，支持 ``&&`` / ``||`` / ``;`` / ``|`` 复合段），再补
    acceptance 探测的 tsc/mypy/ruff 与 ``npx <binary>`` 形式。
    """
    if not isinstance(command, str) or not command.strip():
        return False
    try:
        if TddGuard.is_test_command(command):
            return True
    except Exception:  # noqa: BLE001 — 识别失败按非验证命令处理
        logger.debug("TddGuard.is_test_command 失败", exc_info=True)
    segments = re.split(r"\s*(?:&&|\|\||;|\|)\s*", command)
    for raw_seg in segments:
        seg = raw_seg.strip()
        if not seg:
            continue
        if _NPM_SCRIPT_VERIFY_RE.match(seg):
            return True
        tokens = seg.split()
        if not tokens:
            continue
        # 跳过前导环境变量赋值（FOO=1 pytest）
        idx = 0
        while (
            idx < len(tokens)
            and "=" in tokens[idx]
            and not tokens[idx].startswith("-")
        ):
            idx += 1
        if idx >= len(tokens):
            continue
        head = tokens[idx].split("/")[-1]
        if head in _VERIFY_BINARIES:
            return True
        if head == "npx" and idx + 1 < len(tokens):
            nxt = tokens[idx + 1].split("/")[-1]
            if nxt in _VERIFY_BINARIES:
                return True
    return False


@dataclass
class VerificationRun:
    """一次验证命令运行（exit_code == 0 才算通过的新鲜证据）。"""

    command: str
    exit_code: Optional[int]
    passed: bool


@dataclass
class VerificationEvidenceLedger:
    """一次 run 的编辑/验证证据账本（按序事件流）。"""

    edits: List[str] = field(default_factory=list)
    verification_runs: List[VerificationRun] = field(default_factory=list)
    _events: List[Tuple[str, Any]] = field(default_factory=list, repr=False)

    def record_edit(self, path: Any) -> None:
        """记录一次文件编辑；仅代码路径进入证据事件流。"""
        if not isinstance(path, str) or not path.strip():
            return
        self.edits.append(path)
        if is_code_path(path):
            self._events.append(("code_edit", path))

    def record_edit_paths(self, paths: Iterable[Any]) -> None:
        for path in paths or ():
            self.record_edit(path)

    def record_verification(self, command: Any, exit_code: Optional[int]) -> None:
        """记录一次验证命令运行；非白名单命令忽略。"""
        if not is_verification_command(command):
            return
        try:
            code: Optional[int] = (
                int(exit_code) if exit_code is not None else None
            )
        except (TypeError, ValueError):
            code = None
        run = VerificationRun(command=str(command), exit_code=code, passed=code == 0)
        self.verification_runs.append(run)
        if run.passed:
            self._events.append(("verify_pass", run))

    @property
    def has_code_edits(self) -> bool:
        return any(kind == "code_edit" for kind, _ in self._events)

    @property
    def last_code_edit_path(self) -> Optional[str]:
        for kind, payload in reversed(self._events):
            if kind == "code_edit":
                return str(payload)
        return None

    def needs_verification(self) -> bool:
        """有代码编辑且最后一次代码编辑之后没有通过的验证证据。"""
        last_edit_idx = -1
        for idx, (kind, _) in enumerate(self._events):
            if kind == "code_edit":
                last_edit_idx = idx
        if last_edit_idx < 0:
            return False
        return not any(
            kind == "verify_pass" for kind, _ in self._events[last_edit_idx + 1 :]
        )


def _parse_args(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None
    return None


def _extract_edit_paths(name: str, args: Dict[str, Any]) -> List[str]:
    paths: List[str] = []
    if name == "apply_patch":
        patches = args.get("patches")
        if isinstance(patches, list):
            for item in patches:
                if not isinstance(item, dict):
                    continue
                fp = item.get("file_path") or item.get("path")
                if isinstance(fp, str) and fp:
                    paths.append(fp)
    path = args.get("path") or args.get("file_path")
    if isinstance(path, str) and path:
        paths.append(path)
    return paths


def _extract_command(name: str, args: Dict[str, Any]) -> Optional[str]:
    if name not in COMMAND_TOOL_NAMES:
        return None
    cmd = args.get("command") or args.get("cmd")
    if isinstance(cmd, str) and cmd.strip():
        return cmd
    return None


_EXIT_CODE_RE = re.compile(r'"exit_?[cC]ode"\s*:\s*(-?\d+)')


def _extract_exit_code(content: Any) -> Optional[int]:  # noqa: PLR0911 — 多形态内容解析早退可读
    """从 tool 结果内容（JSON 字符串/字典，可能被截断）取 exit_code。"""
    if isinstance(content, dict):
        data: Any = content
    elif isinstance(content, str):
        text = content.strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            match = _EXIT_CODE_RE.search(text)
            return int(match.group(1)) if match else None
    else:
        return None
    if not isinstance(data, dict):
        return None
    val = data.get("exit_code", data.get("exitCode"))
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _iter_tool_calls(msg: Any) -> List[Tuple[str, str, Any]]:
    """提取 assistant 消息中的 tool_calls：[(call_id, name, raw_arguments)]。"""
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return []
    calls = msg.get("tool_calls")
    if not isinstance(calls, list):
        return []
    out: List[Tuple[str, str, Any]] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue
        out.append((str(call.get("id") or ""), name, fn.get("arguments")))
    return out


def analyze_messages(messages: Sequence[Any]) -> VerificationEvidenceLedger:
    """从 run 消息序列重建验证证据账本（串行/并行/代理组同一口径）。

    解析规则（全 fail-open，畸形消息忽略）：
    - assistant tool_calls 中 ``WRITE_TOOLS``（write_file/edit_file/
      apply_patch/...）→ 记录编辑路径；
    - shell 类工具（bash/terminal/...）的 command 若命中验证白名单 →
      等其 tool 结果消息（按 ``tool_call_id`` 配对）取 ``exit_code`` 记录运行。
    """
    ledger = VerificationEvidenceLedger()
    pending: Dict[str, Tuple[str, str]] = {}
    for msg in messages or ():
        try:
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                for call_id, name, raw_args in _iter_tool_calls(msg):
                    args = _parse_args(raw_args) or {}
                    if name in WRITE_TOOLS:
                        ledger.record_edit_paths(_extract_edit_paths(name, args))
                    command = _extract_command(name, args)
                    if command is not None and call_id:
                        pending[call_id] = (name, command)
            elif isinstance(msg, dict) and msg.get("role") == "tool":
                call_id = str(msg.get("tool_call_id") or "")
                entry = pending.pop(call_id, None)
                if entry is None:
                    continue
                _, command = entry
                if is_verification_command(command):
                    ledger.record_verification(
                        command, _extract_exit_code(msg.get("content"))
                    )
        except Exception:  # noqa: BLE001 — 解析锦上添花，绝不打断主循环
            logger.debug("verification evidence 解析消息失败", exc_info=True)
    return ledger


def _verify_gate_enabled() -> bool:
    return os.environ.get("SAGE_VERIFY_ON_STOP", "1").strip().lower() not in (
        "0",
        "false",
        "off",
        "no",
    )


def build_verify_gate_reminder(
    ledger: Optional[VerificationEvidenceLedger],
) -> Optional[str]:
    """收尾闸门提醒：代码编辑后缺少新鲜验证证据时返回文本（否则 None）。

    受 ``SAGE_VERIFY_ON_STOP`` 门控（默认开，0 关闭）；只产出提醒不阻断。
    """
    if ledger is None or not _verify_gate_enabled():
        return None
    try:
        if not ledger.needs_verification():
            return None
        path = ledger.last_code_edit_path or "代码文件"
    except Exception:  # noqa: BLE001 — 闸门是增强，异常放行
        logger.debug("verification gate 计算失败", exc_info=True)
        return None
    return (
        f"收尾闸门：最后一次代码编辑（{path}）之后没有新鲜的验证证据"
        "（通过的测试 / 类型检查）。请先运行相关验证命令（如 pytest / tsc）"
        "确认修改有效，再给出最终结论；若本次改动仅涉及文档/说明文字，"
        "可忽略本提醒直接收尾。"
    )


__all__ = [
    "CODE_EXTENSIONS",
    "COMMAND_TOOL_NAMES",
    "VerificationEvidenceLedger",
    "VerificationRun",
    "analyze_messages",
    "build_verify_gate_reminder",
    "is_code_path",
    "is_verification_command",
]
