"""上下文压缩的支撑层：消息字段读取、压缩后健康校验、文件操作追踪。

从 ``backend/chat/compaction.py`` 拆出，使主模块保持在架构棘轮 800 行以内。
本模块无 LLM 调用、无持久化，只提供纯函数与不可变数据类。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

#: 压缩管线接受的消息元素类型（session_repo.Message 对象或裸 dict）
MessageLike = Any


# ---- 消息字段读取 ------------------------------------------------------------


def msg_role(message: MessageLike) -> str:
    """统一读取 dict / Message 对象的 role 字段。"""
    if isinstance(message, dict):
        return str(message.get("role") or "unknown")
    return str(getattr(message, "role", None) or "unknown")


def msg_content(message: MessageLike) -> str:
    """统一读取 dict / Message 对象的 content 字段。"""
    if isinstance(message, dict):
        return str(message.get("content") or "")
    return str(getattr(message, "content", None) or "")


def msg_field(msg: MessageLike, name: str) -> Any:
    """统一读取 dict / Message 对象的任意字段。"""
    if isinstance(msg, dict):
        return msg.get(name)
    return getattr(msg, name, None)


def _tool_calls_list(msg: MessageLike) -> List[Any]:
    """读取 ``tool_calls`` 并归一化为 list。

    消息有两种形状：裸 dict（内存中 tool_calls 已是 list）与持久化
    ``session_repo.Message`` 行（tool_calls 是 JSON 字符串，见
    ``session_repo.Message.tool_calls: Optional[str]``）。直接迭代字符串
    会按字符循环、``isinstance(call, dict)`` 恒假——生产自动压缩链路读的
    正是 repo 行，曾因此静默跳过全部工具调用。解析失败/非 list 一律返回
    空列表（元数据提取是锦上添花，不能因格式异常抛错）。
    """
    raw = msg_field(msg, "tool_calls")
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return []
        return data if isinstance(data, list) else []
    return []


# ── M4: 压缩后健康验证（参考 claw-codes run_session_health_probe）─────────────


@dataclass(frozen=True)
class HealthProbe:
    """压缩后健康验证结果。

    对标 claw-codes ``run_session_health_probe``：压缩可能让会话进入不一致
    状态（例如保留段以孤立 tool 消息开头——配对的 assistant 已被摘要掉）。
    压缩后立即验证，异常则拒绝继续，避免把损坏的上下文喂给模型。
    """

    healthy: bool
    reason: str = ""


def post_compaction_validate(messages: Sequence[MessageLike]) -> HealthProbe:
    """压缩后校验消息列表是否处于可用状态（M4）。

    三项检查：

    1. **非空**：压缩后不能什么都不剩；
    2. **首条角色合法**：首条应是 system（系统提示词）或 assistant（续接摘要）；
    3. **tool 配对完整**：每个 ``role="tool"`` 消息的 ``tool_call_id``
       都能在其之前找到对应的 assistant ``tool_calls``。

    第 3 项最关键：保留段若以孤立 tool 消息开头，说明配对的 assistant
    已被摘要掉，模型会看到无法解析的 tool 结果。

    注意 assistant 侧"有 tool_call 却没有 tool 结果"是**正常**的
    （模型刚发起调用、结果尚未回来），不算异常。

    Args:
        messages: 压缩后的消息列表

    Returns:
        HealthProbe（``healthy=True`` 表示可用）
    """
    if not messages:
        return HealthProbe(False, "压缩后消息列表为空")

    first_role = msg_role(messages[0])
    if first_role not in ("system", "assistant"):
        return HealthProbe(False, f"首条消息角色异常：{first_role}")

    seen_call_ids: Set[str] = set()
    pending_ids: Set[str] = set()
    anonymous_pending = 0
    orphan_count = 0
    for msg in messages:
        role = msg_role(msg)
        if role == "assistant":
            for call in _tool_calls_list(msg):
                if not isinstance(call, dict):
                    continue
                call_id = call.get("id")
                if isinstance(call_id, str) and call_id:
                    seen_call_ids.add(call_id)
                    pending_ids.add(call_id)
                else:
                    anonymous_pending += 1
        elif role == "tool":
            call_id = msg_field(msg, "tool_call_id")
            if isinstance(call_id, str) and call_id:
                if call_id in pending_ids:
                    pending_ids.discard(call_id)
                elif call_id not in seen_call_ids:
                    # 调用从未出现 —— 配对的 assistant 已被摘要掉
                    orphan_count += 1
            elif anonymous_pending > 0:
                anonymous_pending -= 1
            elif pending_ids:
                # 无 id 的结果配对到任一未决调用
                pending_ids.pop()
            else:
                orphan_count += 1

    if orphan_count:
        return HealthProbe(
            False,
            f"存在孤立 tool 消息（配对的 assistant 已被摘要）：{orphan_count} 条",
        )

    return HealthProbe(True, "ok")


# ── M5: 文件操作元数据追踪（参考 pi FileOperations）─────────────────────────

#: 读取类工具名（结果可通过重新 read 获得）
READ_TOOLS = frozenset({"read_file", "view", "read"})

#: 修改类工具名（结果已落到文件系统，需重新 read 才知道最终内容）
WRITE_TOOLS = frozenset(
    {"write_file", "edit_file", "apply_patch", "create_file", "patch_file"}
)

#: skill 工具名（与 ``backend.tools.skill_tool.SKILL_TOOL_NAME`` 一致；
#: 此处不 import tools 层，避免 chat → tools 的依赖倒置）
SKILL_TOOL_NAME = "skill"
#: 技能调用账本上限（与 hermes ``_MAX_PRUNED_SKILL_MARKERS`` 同量级）
SKILL_LEDGER_MAX_NAMES = 10
#: 账本里单条技能名的字符上限（防一条超长名吃掉整个预算）
SKILL_LEDGER_MAX_NAME_CHARS = 60


@dataclass(frozen=True)
class FileOperations:
    """被摘要消息中涉及的文件操作（参考 pi ``FileOperations``）。

    压缩后上下文仍保留"哪些文件被读过 / 改过"，模型可据此按需重新读取，
    不必依赖已丢失的原始 tool 结果。
    """

    read_files: Tuple[str, ...] = ()
    modified_files: Tuple[str, ...] = ()


def _parse_arguments(arguments: Any) -> Optional[Dict[str, Any]]:
    """把 tool_call 的 ``arguments`` 解析为 dict（JSON 字符串或已解析 dict）。

    解析失败一律返回 None——参数提取是锦上添花，不能因格式异常抛错。
    """
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            data = json.loads(arguments)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None
    return None


def _extract_path_argument(arguments: Any) -> Optional[str]:
    """从 tool_call 的 ``arguments`` 中取路径参数。

    ``arguments`` 可能是 JSON 字符串（OpenAI 兼容格式）或已解析的 dict。
    解析失败一律返回 None——路径提取是锦上添花，不能因格式异常抛错。
    """
    data = _parse_arguments(arguments)
    if data is None:
        return None
    path = data.get("path")
    if isinstance(path, str) and path:
        return path
    return None


def _extract_patch_paths(arguments: Any) -> List[str]:
    """从 ``apply_patch`` 的 ``patches`` 参数中取全部 ``file_path``。"""
    data = _parse_arguments(arguments)
    if data is None:
        return []
    patches = data.get("patches")
    if not isinstance(patches, list):
        return []
    paths: List[str] = []
    for item in patches:
        if not isinstance(item, dict):
            continue
        file_path = item.get("file_path")
        if isinstance(file_path, str) and file_path:
            paths.append(file_path)
    return paths


def extract_file_operations(messages: Sequence[MessageLike]) -> FileOperations:
    """从 assistant 的 tool_calls 中提取文件操作路径（M5）。

    对标 pi 的 ``FileOperations`` 追踪：压缩后上下文保留"读过哪些文件、
    改过哪些文件"，模型据此可按需重新读取。

    Args:
        messages: 消息序列（通常是被摘要的前缀段）

    Returns:
        FileOperations。两个列表均去重且保持首次出现顺序。
    """
    read_files: List[str] = []
    modified_files: List[str] = []

    for msg in messages:
        if msg_role(msg) != "assistant":
            continue
        for call in _tool_calls_list(msg):
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if not isinstance(name, str):
                continue
            arguments = function.get("arguments")
            if name in READ_TOOLS:
                path = _extract_path_argument(arguments)
                if path and path not in read_files:
                    read_files.append(path)
            elif name in WRITE_TOOLS:
                if name == "apply_patch":
                    paths = _extract_patch_paths(arguments)
                else:
                    single = _extract_path_argument(arguments)
                    paths = [single] if single else []
                for path in paths:
                    if path not in modified_files:
                        modified_files.append(path)

    return FileOperations(
        read_files=tuple(read_files),
        modified_files=tuple(modified_files),
    )


def _clean_skill_name(raw: str) -> str:
    """技能名净化：折叠空白（含换行/制表）、裁剪长度（带省略号，
    避免两个超长且同前缀的名字塌缩成同一条去重键）。"""
    cleaned = " ".join(raw.split())
    if len(cleaned) <= SKILL_LEDGER_MAX_NAME_CHARS:
        return cleaned
    return cleaned[: SKILL_LEDGER_MAX_NAME_CHARS - 1] + "…"


def extract_skill_invocations(messages: Sequence[MessageLike]) -> Tuple[str, ...]:
    """从 assistant 的 tool_calls 中提取 skill 工具调用过的技能名（P1-10）。

    对标 hermes ``_collect_ghosted_skill_names`` 的保留侧：技能正文会随
    压缩摘要消失，但"这段历史加载过技能 X"必须保留——模型据此可压缩后
    按名用 skill 工具重新加载。去重 + 首见顺序，上限
    ``SKILL_LEDGER_MAX_NAMES``；参数解析兼容 JSON 字符串与 dict，解析失败
    静默跳过（账本是锦上添花，绝不因此抛错）。

    Args:
        messages: 消息序列（通常是被摘要的前缀段）

    Returns:
        技能名元组（首见顺序、去重、有上限）。
    """
    names: List[str] = []
    for msg in messages:
        if msg_role(msg) != "assistant":
            continue
        for call in _tool_calls_list(msg):
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            if function.get("name") != SKILL_TOOL_NAME:
                continue
            data = _parse_arguments(function.get("arguments"))
            raw = data.get("skill") if data is not None else None
            if not isinstance(raw, str):
                continue
            name = _clean_skill_name(raw)
            if name and name not in names:
                names.append(name)
                if len(names) >= SKILL_LEDGER_MAX_NAMES:
                    return tuple(names)
    return tuple(names)


def format_file_operations(ops: FileOperations) -> str:
    """把文件操作渲染成摘要末尾的标签块（M5）。

    格式对齐 pi 的 ``<read-files>`` / ``<modified-files>`` 标签::

        <read-files>
        src/a.py
        </read-files>
        （文件内容在压缩前已被摘要，可能已过期；继续编辑前请重新读取核实）
        <modified-files>
        src/b.py
        </modified-files>

    P0: 读文件清单后追加"重读"提示（对标 ZCode post-compaction reminders
    的简化子集）——清单只证明"读过"，原文已随压缩消失，模型继续编辑前
    必须重新 read 才能看到最新内容。

    Args:
        ops: FileOperations

    Returns:
        标签块文本；无任何文件操作时返回空串。
    """
    blocks: List[str] = []
    if ops.read_files:
        blocks.append(
            "<read-files>\n"
            + "\n".join(ops.read_files)
            + "\n</read-files>\n"
            + _RE_READ_HINT
        )
    if ops.modified_files:
        blocks.append(
            "<modified-files>\n" + "\n".join(ops.modified_files) + "\n</modified-files>"
        )
    return "\n".join(blocks)


#: 摘要正文中文件操作标签块的起始标记。
_FILE_OPS_MARKERS = ("<read-files>", "<modified-files>")

#: 读文件清单后的"重读"提示（P0）：清单在、原文已随摘要消失。
_RE_READ_HINT = "（文件内容在压缩前已被摘要，可能已过期；继续编辑前请重新读取核实）"


def strip_file_operations(text: str) -> str:
    """从摘要正文中剥离文件操作标签块（M5）。

    标签块是本轮压缩追加的机器可读元数据，不是 LLM 生成的摘要内容。
    下一轮增量压缩时若把它当成旧摘要素材，会一层层嵌套——所以提取
    旧摘要时先剥掉。

    Args:
        text: 摘要正文（可能含标签块）

    Returns:
        去掉标签块后的摘要正文。
    """
    for marker in _FILE_OPS_MARKERS:
        index = text.find(marker)
        if index != -1:
            text = text[:index]
    return text.strip()


def append_file_operations(summary_content: str, messages: Sequence[MessageLike]) -> str:
    """把文件操作标签块追加到摘要末尾（M5）。

    Args:
        summary_content: 已含续接前缀的摘要正文
        messages: 被摘要的消息段（从中提取文件操作）

    Returns:
        追加标签块后的摘要正文；无文件操作时原样返回。
    """
    block = format_file_operations(extract_file_operations(messages))
    if not block:
        return summary_content
    return f"{summary_content}\n\n{block}"


# ── P0-5: 摘要 transcript 的工具上下文 ──────────────────────────────────────

#: 摘要 transcript 的单条消息截断上限（保头尾）
SUMMARY_MESSAGE_CAP_CHARS = 800
SUMMARY_MESSAGE_HEAD_CHARS = 500
SUMMARY_MESSAGE_TAIL_CHARS = 200
#: 工具调用参数与工具结果的截断上限
SUMMARY_TOOL_ARGS_CAP_CHARS = 300
SUMMARY_TOOL_RESULT_CAP_CHARS = 400


def _truncate_summary_text(text: str, cap: int, head: int, tail: int) -> str:
    if len(text) <= cap:
        return text
    return text[:head] + "\n...[truncated]...\n" + (text[-tail:] if tail else "")


def render_summary_message(msg: MessageLike) -> List[str]:
    """渲染单条消息的摘要 transcript 行（含工具调用与工具结果，按条封顶）。"""
    role = msg_role(msg)
    content = _truncate_summary_text(
        msg_content(msg),
        SUMMARY_MESSAGE_CAP_CHARS,
        SUMMARY_MESSAGE_HEAD_CHARS,
        SUMMARY_MESSAGE_TAIL_CHARS,
    )
    lines: List[str] = []
    if role == "assistant":
        for call in _tool_calls_list(msg):
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = str(function.get("name") or "tool")
            args = str(function.get("arguments") or "")
            if len(args) > SUMMARY_TOOL_ARGS_CAP_CHARS:
                args = args[:SUMMARY_TOOL_ARGS_CAP_CHARS] + "..."
            lines.append(f"[tool_call:{name}]: {args}")
    elif role == "tool" and len(content) > SUMMARY_TOOL_RESULT_CAP_CHARS:
        content = content[:SUMMARY_TOOL_RESULT_CAP_CHARS] + "...[truncated]"
    lines.append(f"[{role}]: {content}")
    return lines


def render_summary_transcript(messages: Sequence[MessageLike]) -> str:
    """渲染摘要用 transcript：包含 assistant tool_calls 与 tool 结果（封顶）。

    此前只渲染 role+content，工具调用与工具结果在压缩后完全丢失，
    模型下一轮无法知晓上一轮做过什么。这里把工具名、参数摘要和结果
    头段一并带给摘要模型，帮助其保留任务连续性。
    """
    lines: List[str] = []
    for msg in messages:
        lines.extend(render_summary_message(msg))
    return "\n".join(lines)


def summary_messages_for_compaction(
    messages: Sequence[MessageLike],
) -> List[Dict[str, Any]]:
    """把消息转成带 tool_calls / tool_call_id 的摘要请求消息（P0-5）。

    保留工具配对字段是 OpenAI 兼容 API 的硬性要求：role=tool 的消息
    必须能对应到前一条 assistant 的 tool_call，否则摘要请求本身会 400。
    """
    rendered: List[Dict[str, Any]] = []
    for msg in messages:
        item: Dict[str, Any] = {"role": msg_role(msg), "content": msg_content(msg)}
        tool_calls = msg_field(msg, "tool_calls")
        if tool_calls:
            item["tool_calls"] = tool_calls
        tool_call_id = msg_field(msg, "tool_call_id")
        if tool_call_id:
            item["tool_call_id"] = tool_call_id
        rendered.append(item)
    return rendered


__all__ = [
    "FileOperations",
    "HealthProbe",
    "MessageLike",
    "READ_TOOLS",
    "SKILL_LEDGER_MAX_NAME_CHARS",
    "SKILL_LEDGER_MAX_NAMES",
    "SKILL_TOOL_NAME",
    "SUMMARY_MESSAGE_CAP_CHARS",
    "SUMMARY_MESSAGE_HEAD_CHARS",
    "SUMMARY_MESSAGE_TAIL_CHARS",
    "SUMMARY_TOOL_ARGS_CAP_CHARS",
    "SUMMARY_TOOL_RESULT_CAP_CHARS",
    "WRITE_TOOLS",
    "append_file_operations",
    "extract_file_operations",
    "extract_skill_invocations",
    "format_file_operations",
    "msg_content",
    "msg_field",
    "msg_role",
    "post_compaction_validate",
    "render_summary_message",
    "render_summary_transcript",
    "strip_file_operations",
    "summary_messages_for_compaction",
]
