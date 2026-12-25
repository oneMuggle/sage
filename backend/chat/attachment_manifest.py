"""会话历史附件清单（2026-12-25，agent 会话优化 M2.3）。

背景：粘贴/上传附件目前只在其所在的那一轮作为 dynamic_context 注入
（``<attached_document>``），下一轮（用户说「继续」）正文即从上下文消失，
模型既不知道附件的原始文件路径，也没有轻量入口重新读取 —— 逼着模型
把大段文本从上下文重新生成写盘（真实会话里出现过 91 次 ``cat >> … <<EOF``
转写 6 万字的极端情况）。

本模块给出**跨轮常驻**的 ``<session_attachments>`` 清单：扫描会话最近的
user 消息 ``client_meta.attachments_status``（status=ok 的条目），经
``MediaStore.resolve_path`` 附上原始文件绝对路径，渲染成有界尾部块。
模型之后可用 ``read_file(path, offset, limit)`` 分页读取附件原文，或
``parse_document(media_id=…)`` 解析。

对标 claw-code ``resolve_attachment``（把附件解析为 canonical 绝对路径
交给模型）。

安全/降级约定：

- fail-open：查询/解析任何异常 → 返回 None（等同无清单）；
- 有界：条目数（``MAX_ITEMS``）与总字符（``MAX_CHARS``）双上限；
- 开关：``SAGE_SESSION_ATTACHMENTS=0`` 关闭注入。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Iterable, List, Optional, Sequence, Set

logger = logging.getLogger(__name__)

#: 清单最多列出的附件条目数
MAX_ITEMS = 10
#: 清单块总字符上限（超出截断并标注未列出条数）
MAX_CHARS = 1200
#: 扫描最近多少条消息
SCAN_MESSAGES = 200

_HEADING = (
    "本会话历史附件（原始文件可直接读取，无需重抄内容；"
    "用 read_file(path, offset, limit) 分页读取）："
)


def _env_enabled(name: str) -> bool:
    """环境开关（默认开；0/false/off/no 关闭）。"""
    return os.environ.get(name, "1").strip().lower() not in ("0", "false", "off", "no")


def _parse_client_meta(raw: Any) -> Optional[dict]:
    """client_meta 可能是 JSON 字符串或已解析 dict；非法 → None。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _collect_entries(
    messages: Sequence[Any],
    store: Any,
    exclude_ids: Set[str],
    max_items: int,
) -> List[str]:
    """从消息（新→旧）收集附件行；按 media_id 去重，保留最新一条。"""
    lines: List[str] = []
    seen: Set[str] = set()
    for msg in reversed(list(messages)):
        if len(lines) >= max_items:
            break
        role = getattr(msg, "role", None)
        if role is None and isinstance(msg, dict):
            role = msg.get("role")
        if role != "user":
            continue
        raw_meta = getattr(msg, "client_meta", None)
        if raw_meta is None and isinstance(msg, dict):
            raw_meta = msg.get("client_meta")
        meta = _parse_client_meta(raw_meta)
        if not meta:
            continue
        statuses = meta.get("attachments_status")
        if not isinstance(statuses, list):
            continue
        for entry in statuses:
            if len(lines) >= max_items:
                break
            if not isinstance(entry, dict):
                continue
            if entry.get("status") != "ok":
                continue
            media_id = str(entry.get("media_id") or "").strip()
            if not media_id or media_id in seen or media_id in exclude_ids:
                continue
            seen.add(media_id)
            filename = str(entry.get("filename") or media_id).strip()
            parts = [f"- {filename} id={media_id}"]
            chars = entry.get("chars")
            if isinstance(chars, int) and chars > 0:
                parts.append(f"chars={chars}")
            try:
                path = store.resolve_path(media_id)
            except Exception:  # noqa: BLE001 — 单条路径解析失败不影响其它条目
                path = None
            if path is not None:
                parts.append(f"path={path}")
            lines.append(" ".join(parts))
    return lines


def build_session_attachment_block(
    session_id: Optional[str],
    *,
    exclude_ids: Optional[Iterable[str]] = None,
    max_items: int = MAX_ITEMS,
    max_chars: int = MAX_CHARS,
    store: Any = None,
    messages: Optional[Sequence[Any]] = None,
) -> Optional[str]:
    """构造 ``<session_attachments>`` 尾部块；无可用附件/禁用/异常 → None。

    Args:
        session_id: 会话 id（查询历史附件用）。
        exclude_ids: 本轮已内联注入的 media_id（避免重复列出）。
        max_items / max_chars: 条目数与总字符上限。
        store: 注入的 MediaStore（测试用）；None 时按默认根现建。
        messages: 注入的消息列表（测试用）；None 时查 MessageRepository。
    """
    if not _env_enabled("SAGE_SESSION_ATTACHMENTS"):
        return None
    if messages is None and not session_id:
        return None
    try:
        if messages is None:
            from backend.data.session_repo import MessageRepository

            messages = MessageRepository().get_recent_messages(
                str(session_id), limit=SCAN_MESSAGES
            )
        if store is None:
            from backend.services.multimodal.media_store import MediaStore

            store = MediaStore()
        exclude = {str(x) for x in (exclude_ids or ()) if x}
        lines = _collect_entries(messages, store, exclude, max_items)
    except Exception:  # noqa: BLE001 — 注入是增强，任何异常等同无清单
        logger.debug("session attachment manifest 构建失败（按无清单处理）", exc_info=True)
        return None
    if not lines:
        return None
    body = "\n".join(lines)
    block = (
        "<session_attachments>\n"
        f"{_HEADING}\n"
        f"{body}\n"
        "</session_attachments>"
    )
    if len(block) > max_chars:
        suffix = "…</session_attachments>"
        block = block[: max(0, max_chars - len(suffix))] + suffix
    return block


__all__ = [
    "MAX_CHARS",
    "MAX_ITEMS",
    "build_session_attachment_block",
]
