# ruff: noqa: UP006, UP007, UP035
# release/win7（Python 3.8）兼容：保留 typing 注解写法
"""项目指令冻结窗口 + 偏差公告（P2-D，对标 minimax/ZCode 指令公告）。

背景：项目指令文件（SAGE.md / CLAUDE.md / AGENTS.md + ``~/.sage/SAGE.md``，
经 ``project_context_cascade`` 渲染）位于**头部 system**，且此前每轮重新
渲染。用户在会话中编辑任一级指令文件 → 头部前缀逐字节变化 → Anthropic /
OpenAI 系 prompt cache 整段失效（缓存顺序 tools → system → messages）。

做法（与 P1-7 技能目录窗口同构）：一个"窗口" = 会话首轮 → 下一次 LLM
压缩。窗口内头部指令块**逐字节冻结**；文件的实际变化以 ``<project-
instructions-update>`` 公告追加到尾部易变区，携带变化文件的新内容（截断
到上限）并声明取代系统提示中的旧版本。压缩替换历史后窗口结束，下一轮
重新冻结，新内容并入头部本体。

注意与 minimax/ZCode 的形态差异：sage 的尾部 system 是**每轮临时装配、
不进历史**（``build_request_messages(trailing_system=...)``），因此纯
delta 公告不安全 —— 模型下一轮拿不到上一轮公告。正确形态是"头部冻结
基线 + 尾部每轮重算完整偏差"。

失败语义
--------
指令发现（``discover_project_context_cascade``）本身永不抛异常；本模块
全部纯函数 / 内存操作。任何异常由调用方 fail-open 退回既有行为。
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from backend.chat.announcement_render import (
    clip,
    neutralize_literals,
)

logger = logging.getLogger(__name__)

#: 公告标签（外层来源标记区间，``context_sources.SOURCE_MARKERS`` 登记）
NOTICE_TAG = "<project-instructions-update>"
CLOSE_TAG = "</" + NOTICE_TAG[1:]
#: 公告字符硬上限：超限先丢内容正文，再退化为路径骨架
NOTICE_MAX_CHARS = 2400
#: 公告里单个文件新内容的字符上限（超出加省略号）
MAX_FILE_CONTENT_CHARS = 700
#: 公告里最多列出的变化文件数（其余只报数量）
MAX_DEVIATION_ENTRIES = 6
#: 每会话窗口上限（防内存无界增长）
MAX_SESSIONS = 512
#: 会话键长度上限（``session_id`` 客户端可控 → 防内存放大）
MAX_SESSION_KEY_CHARS = 128

__all__ = [
    "CLOSE_TAG",
    "FrozenInstructions",
    "InstructionDeviation",
    "InstructionEntry",
    "InstructionWindows",
    "MAX_DEVIATION_ENTRIES",
    "MAX_FILE_CONTENT_CHARS",
    "MAX_SESSIONS",
    "NOTICE_MAX_CHARS",
    "NOTICE_TAG",
    "compute_instruction_deviation",
    "instruction_windows",
    "instructions_from_cascade",
    "render_instruction_notice",
    "reset_instruction_windows",
]


@dataclass(frozen=True)
class InstructionEntry:
    """一个被收集的指令文件（内容为发现层已按单文件预算截断后的文本）。"""

    path: str
    source: str = ""
    content: str = ""
    truncated: bool = False


@dataclass(frozen=True)
class FrozenInstructions:
    """窗口内的冻结基线：条目 + 已渲染的头部块（逐字节稳定）。"""

    entries: Tuple[InstructionEntry, ...]
    block: str


@dataclass(frozen=True)
class InstructionDeviation:
    """活体文件相对冻结基线的差异。"""

    status: str  # "changed" / "added" / "removed"
    path: str
    source: str = ""
    content: str = ""  # changed/added：当前内容；removed：空


def instructions_from_cascade(cascade: object) -> List[InstructionEntry]:
    """从 ``ProjectContextCascade`` / ``ProjectContext`` 提取条目。

    - 级联路径：``global_entries``（用户级 ~/.sage/SAGE.md 在前）→ 各层
      ``entries``（父 → 子）；
    - fallback 路径（链上无注册项目）：直接取 ``fallback.entries``
      （上行发现的条目形状相同）。

    全部用 ``getattr`` 读字段：发现层是鸭子类型端口，本模块不导入它，
    避免把聊天请求依赖拉进叶子模块。
    """
    entries: List[InstructionEntry] = []
    fallback = getattr(cascade, "fallback", None)
    if fallback is not None:
        source_entries = list(getattr(fallback, "entries", []) or [])
    else:
        source_entries = list(getattr(cascade, "global_entries", []) or [])
        for layer in getattr(cascade, "layers", []) or []:
            source_entries.extend(list(getattr(layer, "entries", []) or []))
    for entry in source_entries:
        entries.append(
            InstructionEntry(
                path=str(getattr(entry, "path", "") or ""),
                source=str(getattr(entry, "source", "") or ""),
                content=str(getattr(entry, "content", "") or ""),
                truncated=bool(getattr(entry, "truncated", False)),
            )
        )
    return entries


def compute_instruction_deviation(
    frozen: Sequence[InstructionEntry], live: Sequence[InstructionEntry]
) -> List[InstructionDeviation]:
    """按 path 对齐冻结基线与活体条目，返回变化列表。

    顺序固定为 已更新 → 新增 → 已移除（组内保持输入顺序），渲染层据此
    分节输出，调用方无需再排序。
    """
    frozen_by_path = {entry.path: entry for entry in frozen}
    live_by_path = {entry.path: entry for entry in live}
    changed: List[InstructionDeviation] = []
    added: List[InstructionDeviation] = []
    removed: List[InstructionDeviation] = []
    for entry in live:
        shown = frozen_by_path.get(entry.path)
        if shown is None:
            added.append(
                InstructionDeviation(
                    status="added",
                    path=entry.path,
                    source=entry.source,
                    content=entry.content,
                )
            )
        elif shown.content != entry.content or shown.source != entry.source:
            changed.append(
                InstructionDeviation(
                    status="changed",
                    path=entry.path,
                    source=entry.source,
                    content=entry.content,
                )
            )
    for entry in frozen:
        if entry.path not in live_by_path:
            removed.append(
                InstructionDeviation(
                    status="removed", path=entry.path, source=entry.source
                )
            )
    return changed + added + removed


def _clean_content(text: str) -> str:
    """指令内容清洗：保留换行 / 制表，其余控制字符剔除。"""
    return neutralize_literals(
        clip(text or "", MAX_FILE_CONTENT_CHARS),
        (NOTICE_TAG, CLOSE_TAG),
        keep_newlines=True,
    )


def _clean_path(path: str) -> str:
    return neutralize_literals(path or "", (NOTICE_TAG, CLOSE_TAG))


def _render_items(
    deviations: Sequence[InstructionDeviation], with_content: bool
) -> List[str]:
    lines: List[str] = []
    for deviation in deviations:
        path = _clean_path(deviation.path)
        if with_content and deviation.status != "removed" and deviation.content:
            lines.append(f"- {path}（以下为当前完整内容）：")
            lines.append(_clean_content(deviation.content))
        else:
            lines.append(f"- {path}")
    return lines


def render_instruction_notice(deviation: Sequence[InstructionDeviation]) -> str:
    """渲染 ``<project-instructions-update>`` 公告；无偏差返回空串。

    结构：外层公告标签包住 ``<system-reminder>``（与技能公告同嵌套，兼容
    ``context_sources`` 的区间解析）。超预算时先丢内容正文（只留路径），
    再退化为骨架公告，返回值字符数永不超 ``NOTICE_MAX_CHARS``。
    """
    if not deviation:
        return ""
    shown = list(deviation[:MAX_DEVIATION_ENTRIES])
    omitted = len(deviation) - len(shown)
    changed = [d for d in shown if d.status == "changed"]
    added = [d for d in shown if d.status == "added"]
    removed = [d for d in shown if d.status == "removed"]

    def _build(with_content: bool) -> str:
        body: List[str] = []
        if changed:
            body.append("已更新（以本公告为准，取代系统提示中的旧版本）：")
            body.extend(_render_items(changed, with_content))
        if added:
            body.append("新增（此前不在系统提示中）：")
            body.extend(_render_items(added, with_content))
        if removed:
            body.append("已移除（不再生效，除非后续公告恢复）：")
            body.extend(_render_items(removed, False))
        if omitted > 0:
            body.append(f"（另有 {omitted} 个文件变化未列出）")
        if not with_content:
            body.append("（变化内容未展开，完整内容将在下一次压缩后并入系统提示）")
        header = [
            NOTICE_TAG,
            "<system-reminder>",
            "项目指令文件在会话进行中发生变化。以下为当前完整偏差；本公告"
            "取代此前所有指令更新公告，未提及的指令文件与系统提示一致。",
        ]
        footer = ["</system-reminder>", CLOSE_TAG]
        return "\n".join(header + body + footer)

    text = _build(True)
    if len(text) <= NOTICE_MAX_CHARS:
        return text
    text = _build(False)
    if len(text) <= NOTICE_MAX_CHARS:
        return text
    skeleton = "\n".join(
        [
            NOTICE_TAG,
            "<system-reminder>",
            "项目指令文件在会话进行中发生变化。本公告取代此前所有指令更新"
            "公告；偏差条目过多，此处仅作提示，完整内容将在下一次压缩后"
            "并入系统提示。",
            "</system-reminder>",
            CLOSE_TAG,
        ]
    )
    return skeleton if len(skeleton) <= NOTICE_MAX_CHARS else ""


class _Window:
    __slots__ = ("entries", "block", "scope_key")

    def __init__(
        self,
        entries: Tuple[InstructionEntry, ...],
        block: str,
        scope_key: object,
    ) -> None:
        self.entries = entries
        self.block = block
        self.scope_key = scope_key


class InstructionWindows:
    """逐会话项目指令冻结窗口（进程内、有界 LRU、线程安全）。"""

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self._lock = threading.Lock()
        self._windows: OrderedDict[str, _Window] = OrderedDict()
        self._max_sessions = max(1, int(max_sessions))

    def freeze(
        self,
        session_id: Optional[str],
        entries: Optional[Sequence[InstructionEntry]],
        block: str,
        scope_key: object = None,
    ) -> FrozenInstructions:
        """返回本窗口的冻结基线。

        Args:
            entries: 活体条目（发现层输出）。
            block: 活体渲染块（``cascade.render()``）；窗口内返回首轮版本。
            scope_key: **作用域键** = 归一化 workspace 路径。切换工作区
                （作用域变化）时以活体重冻，防跨工作区沿用旧指令。

        语义：

        - 无 ``session_id`` / 超长会话键：原样返回活体快照（不缓存）；
        - 已有窗口且作用域未变：返回冻结快照（头部字节不变）；
        - 作用域变化 / 无窗口：以活体建立新基线。
        """
        snapshot = tuple(entries or ())
        live = FrozenInstructions(entries=snapshot, block=block or "")
        if not session_id:
            return live
        if len(session_id) > MAX_SESSION_KEY_CHARS:
            logger.debug("会话键过长，跳过指令冻结: len=%d", len(session_id))
            return live
        with self._lock:
            window = self._windows.get(session_id)
            if window is not None and window.scope_key == scope_key:
                self._windows.move_to_end(session_id)
                return FrozenInstructions(entries=window.entries, block=window.block)
            self._windows[session_id] = _Window(snapshot, live.block, scope_key)
            self._windows.move_to_end(session_id)
            while len(self._windows) > self._max_sessions:
                self._windows.popitem(last=False)
            return live

    def peek(
        self, session_id: Optional[str], scope_key: object = None
    ) -> Optional[FrozenInstructions]:
        """只读读取既有冻结基线；无窗口（或作用域不符）返回 ``None``。

        **不**改变窗口状态（不新建、不 LRU 触碰、不结束）。
        """
        if not session_id or len(session_id) > MAX_SESSION_KEY_CHARS:
            return None
        with self._lock:
            window = self._windows.get(session_id)
            if window is None or window.scope_key != scope_key:
                return None
            return FrozenInstructions(entries=window.entries, block=window.block)

    def end(self, session_id: Optional[str]) -> None:
        """结束该会话的冻结窗口（下一次 freeze 重新建基线）。"""
        if not session_id:
            return
        with self._lock:
            self._windows.pop(session_id, None)

    def clear(self) -> None:
        with self._lock:
            self._windows.clear()


_singleton_lock = threading.Lock()
_singleton: Optional[InstructionWindows] = None


def instruction_windows() -> InstructionWindows:
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:
                _singleton = InstructionWindows()
    return _singleton


def reset_instruction_windows() -> None:
    """测试 / 诊断用：清空并重置进程级单例。"""
    global _singleton
    with _singleton_lock:
        if _singleton is not None:
            _singleton.clear()
        _singleton = None
