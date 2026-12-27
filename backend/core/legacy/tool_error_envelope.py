# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""类型化工具错误信封构建（2026-12-27，会话 0129a189 复盘 P0-4）。

从 ``agent.run_loop`` 串行工具结果序列化抽出的纯函数（守 agent.py 5331 行
架构棘轮）：``{"success": False, "error", "error_info"}``。

bash 超时类失败（``error_info.code == "timeout"`` 且 ``content.timed_out``）
额外透传超时前捕获的部分输出：
- 顶层 ``stdout/stderr/exit_code/truncated`` —— 与成功结果形状对齐，前端
  ``buildShellEvidence`` 直接可读（review M6）；
- ``content`` —— 完整部分输出 payload；
- ``display`` —— 结构化展示信封（normalize 后，可选）。

其余失败/非超时路径的信封形状与之前逐字节一致。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

#: 顶层提升字段（与 bash 成功结果 content 键一致）。
_PARTIAL_OUTPUT_KEYS = ("stdout", "stderr", "exit_code", "truncated")


def _safe_display(result: Any) -> Optional[Dict[str, Any]]:
    """display 信封规范化（fail-open：任何异常返回 None，不遮蔽错误本身）。"""
    try:
        from backend.tools.base import ToolResult, normalize_tool_display

        if isinstance(result, ToolResult):
            return normalize_tool_display(result.display)
    except Exception:  # noqa: BLE001 — 展示信封失败不遮蔽错误本身
        return None
    return None


def build_typed_error_envelope(
    result: Any,
    error_info: Dict[str, Any],
    failure_content: Optional[Any],
) -> Dict[str, Any]:
    """构建失败信封；超时类失败透传部分输出（见模块 docstring）。"""
    envelope: Dict[str, Any] = {
        "success": False,
        "error": getattr(result, "error", None) or "工具执行失败",
        "error_info": error_info,
    }
    if (
        error_info.get("code") == "timeout"
        and isinstance(failure_content, dict)
        and failure_content.get("timed_out")
    ):
        for key in _PARTIAL_OUTPUT_KEYS:
            if key in failure_content:
                envelope[key] = failure_content[key]
        envelope["content"] = failure_content
        display = _safe_display(result)
        if display is not None:
            envelope["display"] = display
    return envelope


__all__ = ["build_typed_error_envelope"]
