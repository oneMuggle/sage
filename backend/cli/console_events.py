# ruff: noqa: T201, PLR0911
"""终端渲染层：把 chat 流的 NDJSON 事件渲染成终端文本。

设计约束：

- 纯函数 + 一个 ``EventRenderer``，不依赖 FastAPI / rich / prompt_toolkit；
- 审批与提问事件不直接打印，而是返回 :class:`RenderAction` 交给 REPL 交互；
- 模型输出先剥离 ANSI/CSI/OSC 控制序列再写终端，防止 prompt-injection
  驱动的终端转义攻击；
- 非 TTY / ``NO_COLOR`` 自动关闭着色。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, TextIO

from backend.cli.console_markdown import MarkdownRenderer

#: CSI / OSC / DCS 等 ANSI 转义序列（含 8-bit C1 引导的变体由 _CONTROL_RE 兜底）
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-_])"
)

#: C0/C1 控制字符（保留 \n 与 \t）
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

#: 后端 AgentState 的全部取值（契约测试锁定与 backend.core.legacy.agent_state 一致）。
KNOWN_STATES = frozenset(
    {
        "idle",
        "thinking",
        "reasoning",
        "reasoning_delta",
        "acting",
        "observing",
        "content_delta",
        "tool_call_delta",
        "retry",
        "heartbeat",
        "permission_request",
        "ask_user_question",
        "step_done",
        "iteration_checkpoint",
        "awaiting_step_confirm",
        "steer_consumed",
        "done",
        "failed",
    }
)

_ANSI_RESET = "\x1b[0m"
_ANSI_DIM = "\x1b[2m"
_ANSI_CYAN = "\x1b[36m"
_ANSI_YELLOW = "\x1b[33m"
_ANSI_RED = "\x1b[31m"

_ARGS_SUMMARY_CHARS = 120
_TOOL_RESULT_CHARS = 2000


def sanitize_terminal_text(text: Any) -> str:
    """剥离 ANSI/控制序列，保留换行与制表符。"""
    if text is None:
        return ""
    cleaned = _ANSI_ESCAPE_RE.sub("", str(text))
    return _CONTROL_RE.sub("", cleaned)


@dataclass(frozen=True)
class RenderAction:
    """需要 REPL 接管的交互动作（审批 / 提问）。"""

    kind: str
    payload: Dict[str, Any]


def _supports_color(out: TextIO) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(out, "isatty", None)
    try:
        return bool(isatty and isatty())
    except Exception:  # noqa: BLE001 — 非标准流（测试/StringIO）按无色处理
        return False


def _paint(text: str, code: str, *, enabled: bool) -> str:
    return f"{code}{text}{_ANSI_RESET}" if enabled else text


def _summarize_args(raw: Optional[str]) -> str:
    text = " ".join(sanitize_terminal_text(raw or "").split())
    if len(text) > _ARGS_SUMMARY_CHARS:
        return text[: _ARGS_SUMMARY_CHARS - 3] + "..."
    return text


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message") or error.get("type")
        if message:
            return sanitize_terminal_text(message)
    return sanitize_terminal_text(error)


class EventRenderer:
    """把单个流事件渲染到 ``out``；交互类事件返回 :class:`RenderAction`。"""

    def __init__(
        self,
        out: TextIO,
        *,
        color: Optional[bool] = None,
        verbose: bool = False,
        max_tool_chars: int = _TOOL_RESULT_CHARS,
        markdown: bool = False,
    ) -> None:
        self.out = out
        self.color = _supports_color(out) if color is None else color
        self.verbose = verbose
        self.max_tool_chars = max_tool_chars
        self.markdown = markdown
        self._md: Optional[MarkdownRenderer] = (
            MarkdownRenderer(color=self.color) if markdown else None
        )
        self._needs_newline = False

    # ── 输出辅助 ─────────────────────────────────────────────────────────

    def _write(self, text: str) -> None:
        self.out.write(text)
        self.out.flush()

    def _break_line(self) -> None:
        if self._needs_newline:
            self._write("\n")
            self._needs_newline = False

    def _line(self, text: str) -> None:
        self._flush_markdown()
        self._break_line()
        self._write(text + "\n")

    def _flush_markdown(self) -> None:
        if self._md is None:
            return
        rendered = self._md.flush()
        if rendered:
            self._write(rendered)
            self._needs_newline = False

    def set_markdown(self, enabled: bool) -> None:
        """运行时开启/关闭 Markdown；关闭前先把残余行刷出。"""
        if enabled == self.markdown:
            return
        if not enabled:
            self._flush_markdown()
        self.markdown = enabled
        self._md = MarkdownRenderer(color=self.color) if enabled else None

    def flush(self) -> None:
        """把 Markdown 行缓冲刷到输出（流结束/外部提示前调用）。"""
        self._flush_markdown()

    # ── 主入口 ───────────────────────────────────────────────────────────

    def render(self, event: Dict[str, Any]) -> Optional[RenderAction]:
        """渲染一个事件；审批/提问事件返回动作，其余返回 None。"""
        if not isinstance(event, dict):
            return None
        state = event.get("state") or event.get("type") or ""

        if state == "content_delta":
            content = sanitize_terminal_text(event.get("content"))
            if not content:
                return None
            if self._md is not None:
                rendered = self._md.feed(content)
                if rendered:
                    self._write(rendered)
                    self._needs_newline = False
            else:
                self._write(content)
                self._needs_newline = True
            return None

        if state == "reasoning_delta":
            if self.verbose:
                self._flush_markdown()
                text = sanitize_terminal_text(event.get("reasoning"))
                if text:
                    self._write(_paint(text, _ANSI_DIM, enabled=self.color))
                    self._needs_newline = True
            return None

        if state in ("thinking", "acting", "observing", "idle", "tool_call_delta"):
            # P2-O: tool_call_delta（参数增量）逐块到达 —— 即使 verbose 也静默，
            # 避免原始参数增量刷屏；正式工具调用由 tool_call/acting 渲染。
            return None

        if state == "retry":
            info = event.get("retry_info") or {}
            attempt = info.get("attempt")
            limit = info.get("max_attempts") or info.get("limit")
            reason = sanitize_terminal_text(info.get("reason") or "")
            parts = ["[重试]"]
            if attempt is not None and limit is not None:
                parts.append(f"{attempt}/{limit}")
            if reason:
                parts.append(reason)
            self._line(_paint(" ".join(parts), _ANSI_YELLOW, enabled=self.color))
            return None

        if state == "heartbeat":
            return None

        if state == "tool_call":
            call = event.get("tool_call") or {}
            function = call.get("function") or {}
            name = sanitize_terminal_text(function.get("name") or "tool")
            args = _summarize_args(function.get("arguments"))
            text = f"→ {name}({args})" if args else f"→ {name}()"
            self._line(_paint(text, _ANSI_CYAN, enabled=self.color))
            return None

        if state == "tool_result":
            result = event.get("tool_result") or {}
            content = sanitize_terminal_text(result.get("content"))
            if len(content) > self.max_tool_chars:
                extra = len(content) - self.max_tool_chars
                content = content[: self.max_tool_chars] + f"\n…(+{extra} chars)"
            mark = "✗" if result.get("is_error") else "←"
            code = _ANSI_RED if result.get("is_error") else _ANSI_DIM
            self._line(_paint(f"{mark} {content}", code, enabled=self.color))
            return None

        if state == "permission_request":
            self._flush_markdown()
            payload = event.get("permission_request") or {}
            return RenderAction("permission", dict(payload))

        if state == "ask_user_question":
            self._flush_markdown()
            payload = event.get("user_question") or {}
            return RenderAction("question", dict(payload))

        if state == "step_done":
            index = event.get("step_index")
            suffix = f" {index}" if index is not None else ""
            self._line(_paint(f"--- step{suffix} ---", _ANSI_DIM, enabled=self.color))
            return None

        if state == "iteration_checkpoint":
            info = event.get("budget_info") or {}
            extensions = info.get("extensions")
            if extensions is not None:
                self._line(f"[预算] 已自动延长 {extensions} 次")
            return None

        if state == "done":
            self._render_done(event)
            return None

        if state == "failed":
            message = _error_text(event.get("error")) or "未知错误"
            self._line(_paint(f"[失败] {message}", _ANSI_RED, enabled=self.color))
            return None

        if state in ("awaiting_step_confirm", "steer_consumed"):
            if self.verbose:
                self._line(f"[event] {state}")
            return None

        if self.verbose:
            self._line(f"[event] {state}")
        return None

    def _render_done(self, event: Dict[str, Any]) -> None:
        self._flush_markdown()
        self._break_line()
        parts = ["完成"]
        stats = event.get("generation_stats") or {}
        tokens = stats.get("total_tokens") or stats.get("tokens")
        elapsed_ms = stats.get("elapsed_ms") or stats.get("total_ms")
        if tokens:
            parts.append(f"{tokens} tokens")
        if elapsed_ms:
            with contextlib.suppress(TypeError, ValueError):
                parts.append(f"{float(elapsed_ms) / 1000.0:.1f}s")
        if event.get("finish_reason") == "length":
            parts.append("输出被截断")
        footer = " · ".join(parts)
        self._write(_paint(f"[{footer}]", _ANSI_DIM, enabled=self.color) + "\n")


def format_event_json(event: Dict[str, Any]) -> str:
    """``--json`` 模式的单行 NDJSON 输出。"""
    return json.dumps(event, ensure_ascii=False)
