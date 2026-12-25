"""会话续接摘要（2026-12-25 第二轮 M6）。

真实会话实证（ba560f66）：用户每次说「继续」、或应用重启中断上一轮后，
模型对「上次做到哪、改了哪些文件、上一轮是否异常中断」一无所知，反复
重新探索工作区（`cat build_docx.py` 3 次、`find /home/fz` 7 次）。

本模块从 DB 派生一个有界、content-free 的 ``<resume-digest>`` 尾部块：

- **中断感知**：``capture_run_state`` 必须在 ``update_run_status("running")``
  （会清空 ``last_error``）之前调用；上一轮 failed（含「应用重启，运行中断」）
  时给出「未正常收尾 + 原因 + 已执行步数」；
- **最近修改的文件**：最近一轮 assistant ``tool_calls`` 中 write_file /
  edit_file / apply_patch 的目标路径（去重保序，最多 ``MAX_FILES`` 个）；
- **用户最近指令**：最后一条 content 非空的 user 消息（截 ``MAX_GOAL_CHARS``）。

强信号门控：**只有**「上一轮 interrupted/failed」或「最近一轮写过文件」才产出，
普通问答不注入（不给日常请求加噪声）。开关 ``SAGE_RESUME_DIGEST=0``；
任何异常返回 None（fail-open）。

对标：hermes 压缩摘要 anchor index（精确路径/错误）、openclaw summary
checkpoint、pi ``<modified-files>``。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Set

logger = logging.getLogger(__name__)

#: 摘要块总字符上限
MAX_DIGEST_CHARS = 800
#: 用户最近指令截断长度
MAX_GOAL_CHARS = 80
#: 最近修改文件最多列出个数
MAX_FILES = 6
#: 扫描最近多少条消息
SCAN_MESSAGES = 60
#: 会修改文件的工具（提取 path / file_path）
WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})
#: 关闭开关
ENV_ENABLED = "SAGE_RESUME_DIGEST"

_HEADING = "会话续接摘要（自动生成；用户说「继续」或中断后据此接着上次工作，无需重新探索）："


def _env_enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "1").strip().lower() not in (
        "0",
        "false",
        "off",
        "no",
    )


def capture_run_state(session_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """在 run_status 置 running（清 ``last_error``）**之前**捕获上一轮终态。

    仅当上一轮 ``run_status == "failed"`` 且带 ``last_error``（含应用重启
    中断「应用重启，运行中断」）时返回 ``{"run_status": "failed",
    "last_error": str}``；其它/无行/异常 → None（fail-open）。
    """
    if not session_id:
        return None
    try:
        from backend.data.session_repo import SessionRepository

        row = SessionRepository().get(str(session_id))
    except Exception:  # noqa: BLE001 — 捕获失败仅丢提示，不阻滞聊天
        logger.debug("resume_digest: 会话状态捕获失败", exc_info=True)
        return None
    if row is None:
        return None
    status = getattr(row, "run_status", None)
    last_err = getattr(row, "last_error", None)
    if status == "failed" and isinstance(last_err, str) and last_err.strip():
        return {"run_status": "failed", "last_error": last_err.strip()[:200]}
    return None


def _extract_write_paths(messages: Sequence[Any], limit: int = MAX_FILES) -> List[str]:
    """从 assistant 消息的 tool_calls 提取写操作目标文件路径（去重保序，取最近 limit 个）。"""
    paths: List[str] = []
    seen: Set[str] = set()
    for msg in messages:
        raw = getattr(msg, "tool_calls", None)
        if not raw:
            continue
        try:
            calls = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            continue
        if not isinstance(calls, list):
            continue
        for call in calls:
            if not isinstance(call, dict):
                continue
            if str(call.get("name") or "") not in WRITE_TOOLS:
                continue
            args = call.get("args")
            if not isinstance(args, dict):
                continue
            raw_path = args.get("path") or args.get("file_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            path = raw_path.strip()
            if path in seen:
                continue
            seen.add(path)
            paths.append(path)
    return paths[-limit:]


def build_resume_digest(
    session_id: Optional[str],
    run_state: Optional[Dict[str, Any]] = None,
    *,
    messages: Optional[Sequence[Any]] = None,
    max_chars: int = MAX_DIGEST_CHARS,
) -> Optional[str]:
    """构造 ``<resume-digest>`` 尾部块；无强信号/禁用/异常 → None。

    Args:
        session_id: 会话 id（查历史消息用）。
        run_state: ``capture_run_state`` 的结果（中断/失败态）；None 表示上轮正常。
        messages: 注入的消息列表（测试用）；None 时查 MessageRepository。
        max_chars: 块总字符上限。
    """
    if not _env_enabled():
        return None
    if not session_id and messages is None:
        return None
    try:
        if messages is None:
            from backend.data.session_repo import MessageRepository

            messages = MessageRepository().get_recent_messages(
                str(session_id), limit=SCAN_MESSAGES
            )
        msgs = list(messages or [])
        last_user_idx = -1
        goal = ""
        for idx in range(len(msgs) - 1, -1, -1):
            msg = msgs[idx]
            if getattr(msg, "role", None) != "user":
                continue
            content = getattr(msg, "content", None)
            if isinstance(content, str) and content.strip():
                last_user_idx = idx
                goal = " ".join(content.split())[:MAX_GOAL_CHARS]
                break
        turn_msgs = msgs[last_user_idx + 1 :] if last_user_idx >= 0 else msgs
        assistant_msgs = [
            m for m in turn_msgs if getattr(m, "role", None) == "assistant"
        ]
        modified = _extract_write_paths(assistant_msgs)
        steps = len(assistant_msgs)
    except Exception:  # noqa: BLE001 — 注入增强，异常按无摘要处理
        logger.debug("resume_digest 构建失败（按无摘要处理）", exc_info=True)
        return None

    if not run_state and not modified:
        return None

    lines: List[str] = []
    if goal:
        lines.append(f"- 用户最近指令：{goal}")
    if run_state:
        reason = str(run_state.get("last_error") or "").strip()[:120]
        line = f"- 上次运行：未正常收尾（原因：{reason}）"
        if steps > 0:
            line += f"，已执行 {steps} 步"
        lines.append(line)
    if modified:
        lines.append(
            "- 最近修改的文件："
            + "、".join(modified)
            + "（可用 read_file 复核现状，无需重新探索工作区）"
        )
    if not lines:
        return None
    block = (
        "<resume-digest>\n"
        f"{_HEADING}\n"
        + "\n".join(lines)
        + "\n</resume-digest>"
    )
    if len(block) > max_chars:
        suffix = "…</resume-digest>"
        block = block[: max(0, max_chars - len(suffix))] + suffix
    return block


__all__ = [
    "ENV_ENABLED",
    "MAX_DIGEST_CHARS",
    "MAX_FILES",
    "WRITE_TOOLS",
    "build_resume_digest",
    "capture_run_state",
]
