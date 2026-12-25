"""上下文微压缩（microcompact）—— run_loop 迭代边界的廉价压缩层。

``run_loop`` 迭代之间历史只增不减，而工具结果往往是其中最占地的部分：
一次 ``read_file`` 可返回大段文件内容，``web_fetch`` 可返回整页 HTML，且这些
结果在后续每一轮迭代都会被重复发送。与 :func:`context_first_aid.first_aid_compact`
的分工——

- 本模块**只处理白名单工具的旧结果**，动作是清空内容换成哨兵串（省得最多、
  最便宜、无 LLM 调用），代价是这部分信息不可恢复；
- ``first_aid_compact`` 覆盖全部早期消息，动作是保头尾截断（保 400 字符），
  可恢复的信息多于本模块但省得少。

两者串联使用：先 micro（省得多就停），不够再 first_aid。

**第三级不在此模块**：LLM 摘要由 ``backend/chat/compaction.py``（context
pipeline 的 llm_compact 层）承担。本模块只做零 LLM 的机械压缩，避免给每次
迭代边界增加 LLM 往返（成本远高于前两级）。超预算的兜底仍由既有的溢出急救环
（``_MAX_FIRST_AID_ATTEMPTS``）承担。

**结构不变量**：本模块**绝不增删消息**。被清空的条目保持 ``role="tool"``、
``tool_call_id`` 原样，仅 ``content`` 变为哨兵串——assistant(tool_calls) ↔
tool 的配对因此不断裂，与 ``first_aid_compact`` docstring 承诺的不变量一致。

对标 ZCode ``core/src/compact/microcompact.ts``（KEEP_RECENT_TOOL_RESULTS /
MIN_TOKEN_SAVINGS / 哨兵串三个机制）。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.core.legacy.context_first_aid import _estimate_text_tokens, estimate_messages_tokens

logger = logging.getLogger(__name__)

#: 可被清空旧结果的工具白名单。筛选标准：该工具的输出可以被重新获取——
#: 重新读文件、重跑命令、再抓一次网页。工具名取自 ``backend.domain.tool_names``
#: （内置工具名单一来源，历史上出现过 terminal→bash、file_read→read_file 的漂移）。
MICROCOMPACTABLE_TOOLS = frozenset(
    {
        # 文件读写与目录：结果可重新 read / ls 拿到
        "read_file",
        "write_file",
        "edit_file",
        "list_dir",
        # shell：命令输出可重跑复现
        "bash",
        "bash_output",
        # 网络抓取：可重新请求
        "web_search",
        "web_fetch",
        "http_download",
    }
)

#: 保留原样的最近 N **组**工具结果——按 assistant tool_calls 块分组。
#: 同一轮工具调用的结果一起保留或清除，避免同批次部分被清、部分保留的割裂。
#: 当 assistant 每轮只调用一个工具时，行为与旧版 KEEP_RECENT_TOOL_RESULTS 等价；
#: 并行调用多工具时，自动保留更多条目（5 组 × K 条/组）。
KEEP_RECENT_TOOL_GROUPS = 5

#: 预计节省不足此 token 数则不动手。改写历史本身有成本（重写消息列表、
#: 丢弃已算好的估算），省两三个 token 不值当，还会引发逐轮抖动。
MIN_TOKEN_SAVINGS = 256

#: 清空后的占位内容。必须是非空短串：content 为空串时，部分 OpenAI 兼容
#: 实现会拒绝该条 tool 消息。
CLEARED_SENTINEL = "[旧工具结果已清除]"

<<<<<<< HEAD
=======
#: 2026-12-25 M4: 已清空哨兵前缀（判定「是否已清空」用 —— 带 spill 指针的
#: 哨兵形如 ``[旧工具结果已清除，完整内容见 spill://…（可用 read_spill 分页读回）]``；
#: 未提供 session_id 时仍写裸 ``CLEARED_SENTINEL``）。
CLEARED_SENTINEL_PREFIX = "[旧工具结果已清除"

>>>>>>> origin/main
#: P2: 旧读取结果已被后续写入覆盖时的占位内容（Trident supersede）。
#: 该文件的最新内容一定来自后续读取或写入结果，旧读取可确定性淘汰。
SUPERSEDED_SENTINEL = "[旧工具结果已过期：该文件后续被修改]"

#: P2: 重复工具结果折叠后的占位内容（保留最新副本）。
DEDUPED_SENTINEL = "[重复工具结果已折叠：与后续结果相同]"

#: 去重显式开关（默认关闭；1/true/on/yes 开启）。也可用参数覆盖。
ENV_MICROCOMPACT_DEDUPE = "SAGE_MICROCOMPACT_DEDUPE"

#: 参与去重的最小内容长度（太短的结果去重收益低）。
_MIN_DEDUP_CHARS = 200

#: 会覆盖文件内容的工具（用于判定旧读取是否已过期）。
_WRITE_TOOLS = frozenset(
    {"write_file", "edit_file", "apply_patch", "create_file", "patch_file"}
)

#: 空闲时间触发阈值（分钟）。超过此时间未收到新请求时，首次请求触发 microcompact
#: 即使 token pressure 未达到阈值。对标 ZCode idleThresholdMinutes = 60。
MICROCOMPACT_IDLE_THRESHOLD_MINUTES = 60


def _tool_name_index(messages: List[Dict[str, Any]]) -> Dict[str, str]:
    """建立 ``tool_call_id → 工具名`` 索引。

    run_loop 追加 tool 消息时只写 ``role`` / ``tool_call_id`` / ``content``，
    不带 ``name``，所以工具名要从配对的 assistant.tool_calls 反查。反查
    不到时保守跳过——宁可不压缩，也不误清白名单外的结果。
    """
    index: Dict[str, str] = {}
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id")
            function = call.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if isinstance(call_id, str) and isinstance(name, str):
                index[call_id] = name
    return index


def _tool_name_of(msg: Dict[str, Any], name_index: Dict[str, str]) -> str:
    """取 tool 消息记录的工具名：先看自带 ``name``，否则按 id 反查。"""
    name = msg.get("name")
    if isinstance(name, str) and name:
        return name
    call_id = msg.get("tool_call_id")
    return name_index.get(call_id, "") if isinstance(call_id, str) else ""


def _tool_result_groups(
    messages: List[Dict[str, Any]],
) -> List[List[int]]:
    """将 tool 消息按 assistant tool_calls 块分组。

    每个 assistant tool_calls 块后面的连续 tool 消息为一组。
    返回每个组的 **消息索引列表**。

    P1-2 组语义：同一轮工具调用的结果一起保留或清除，避免割裂。

    边界情况：
    - 没有 assistant tool_calls 前驱的孤立 tool 消息，每条自成一组
      （退化为逐条保护，兼容旧测试与异常数据结构）。
    - 非 tool / 非 assistant 消息（user 等）会打断分组。
    """
    groups: List[List[int]] = []
    current: List[int] = []
    after_assistant = False
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "")
        if role == "assistant" and msg.get("tool_calls"):
            if current:
                groups.append(current)
                current = []
            after_assistant = True
        elif role == "tool":
            if after_assistant:
                current.append(i)
            else:
                # 孤立 tool 消息：自成一组（退化为逐条）
                if current:
                    groups.append(current)
                    current = []
                groups.append([i])
        else:
            if current:
                groups.append(current)
                current = []
            after_assistant = False
    if current:
        groups.append(current)
    return groups


def _resolve_trigger(
    *,
    last_completed_at_ms: Optional[int],
    now_ms: Optional[int],
) -> Optional[str]:
    """决定触发类型。

    时间触发优先于 token pressure 触发（pressure 由调用方检查）。

    Args:
        last_completed_at_ms: 上次助手完成时间戳（毫秒）
        now_ms: 当前时间戳（毫秒），默认 time.time() * 1000

    Returns:
        "time_based" | None
    """
    if last_completed_at_ms is not None:
        elapsed_ms = (now_ms or int(time.time() * 1000)) - last_completed_at_ms
        if elapsed_ms > MICROCOMPACT_IDLE_THRESHOLD_MINUTES * 60_000:
            return "time_based"
    return None


def _has_media_content(content: Any) -> bool:
    """检测是否包含受保护的媒体块（image/video/file）。

    ZCode 有 hasMediaToolResultContent，sage 对标。
    """
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                block_type = block.get("type", "")
                if block_type in ("image", "video", "file"):
                    return True
    return False


def _is_error_result(msg: Dict[str, Any]) -> bool:
    """检测是否为错误结果。

    错误结果默认保留（clear_error_results=False），因为用户可能需要看错误信息。
    """
    # OpenAI: msg.is_error 字段
    if msg.get("is_error"):
        return True
    # 内容包含错误标志
    content = str(msg.get("content") or "")
    return content.startswith("Error:") or content.startswith("错误:")


def _call_name(call: Any) -> str:
    """读取 tool_call 的函数名（非法结构返回空串）。"""
    if not isinstance(call, dict):
        return ""
    function = call.get("function")
    name = function.get("name") if isinstance(function, dict) else None
    return name if isinstance(name, str) else ""


def _call_paths(call: Any) -> List[str]:  # noqa: PLR0911 — 多重结构守卫早返回
    """提取 tool_call 涉及的文件路径（JSON 解析失败返回空列表）。"""
    if not isinstance(call, dict):
        return []
    function = call.get("function")
    if not isinstance(function, dict):
        return []
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            data = json.loads(arguments)
        except (ValueError, TypeError):
            return []
    elif isinstance(arguments, dict):
        data = arguments
    else:
        return []
    if not isinstance(data, dict):
        return []
    if _call_name(call) == "apply_patch":
        patches = data.get("patches")
        if not isinstance(patches, list):
            return []
        paths = []
        for item in patches:
            if not isinstance(item, dict):
                continue
            file_path = item.get("file_path")
            if isinstance(file_path, str) and file_path:
                paths.append(file_path)
        return paths
    path = data.get("path")
    return [path] if isinstance(path, str) and path else []


def _stale_read_indexes(messages: List[Dict[str, Any]]) -> Set[int]:
    """P2: 被后续写操作覆盖的 ``read_file`` 结果下标（Trident supersede）。

    只处理单路径的 ``read_file``；写工具取全部路径（apply_patch 展开）。
    路径精确字符串比较，解析失败一律跳过——宁可不淘汰，也不误伤。
    """
    tool_index: Dict[str, int] = {}
    for index, msg in enumerate(messages):
        if isinstance(msg, dict) and msg.get("role") == "tool":
            call_id = msg.get("tool_call_id")
            if isinstance(call_id, str):
                tool_index[call_id] = index

    writes_so_far: Dict[str, int] = {}
    reads: List[Tuple[str, str, int]] = []  # (call_id, path, writes_at_read)
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            name = _call_name(call)
            paths = _call_paths(call)
            if name in _WRITE_TOOLS:
                for path in paths:
                    writes_so_far[path] = writes_so_far.get(path, 0) + 1
            elif name == "read_file" and paths:
                call_id = call.get("id") if isinstance(call, dict) else None
                if isinstance(call_id, str):
                    reads.append(
                        (call_id, paths[0], writes_so_far.get(paths[0], 0))
                    )

    stale: Set[int] = set()
    for call_id, path, writes_at_read in reads:
        if writes_so_far.get(path, 0) <= writes_at_read:
            continue
        index = tool_index.get(call_id)
        if index is not None:
            stale.add(index)
    return stale


def _resolve_dedupe_enabled(explicit: Optional[bool]) -> bool:
    """去重开关：显式参数优先，否则读 env（默认关闭）。"""
    if explicit is not None:
        return bool(explicit)
    raw = os.environ.get(ENV_MICROCOMPACT_DEDUPE, "").strip().lower()
    return raw in ("1", "true", "on", "yes")


def _duplicate_result_indexes(messages: List[Dict[str, Any]]) -> Set[int]:
    """P2: 重复工具结果下标（保留最新副本，旧副本折叠）。

    仅白名单工具、非哨兵、非媒体、非错误、长度 ≥ ``_MIN_DEDUP_CHARS``。
    去重是显式开关的功能（默认关闭），避免与"最近组保护"语义冲突。
    """
    name_index = _tool_name_index(messages)
    seen: Dict[Tuple[str, str], int] = {}
    duplicate: Set[int] = set()
    for index, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        tool_name = _tool_name_of(msg, name_index)
        if tool_name not in MICROCOMPACTABLE_TOOLS:
            continue
        content = msg.get("content")
        if not isinstance(content, str) or len(content) < _MIN_DEDUP_CHARS:
            continue
<<<<<<< HEAD
        if content in (
            CLEARED_SENTINEL,
=======
        if isinstance(content, str) and content.startswith(CLEARED_SENTINEL_PREFIX):
            continue
        if content in (
>>>>>>> origin/main
            SUPERSEDED_SENTINEL,
            DEDUPED_SENTINEL,
        ):
            continue
        if _has_media_content(content) or _is_error_result(msg):
            continue
        key = (tool_name, content)
        if key in seen:
            duplicate.add(seen[key])
        seen[key] = index
    return duplicate


def _clearable_indexes(
    messages: List[Dict[str, Any]],
    *,
    clear_error_results: bool = False,
) -> List[int]:
    """可清空的 tool 消息下标（已排除最近 N 组、已清空的、媒体块、错误结果）。

    P1-2 组语义：保护最近 ``KEEP_RECENT_TOOL_GROUPS`` 组（按 assistant tool_calls
    块分组）中的所有 tool 消息，而非最近 N 条独立结果。
    """
    name_index = _tool_name_index(messages)
    candidates = []
    for index, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        if _tool_name_of(msg, name_index) not in MICROCOMPACTABLE_TOOLS:
            continue
<<<<<<< HEAD
        if msg.get("content") == CLEARED_SENTINEL:
=======
        _content = msg.get("content")
        if isinstance(_content, str) and _content.startswith(CLEARED_SENTINEL_PREFIX):
>>>>>>> origin/main
            continue
        # P0-4: 媒体保护
        if _has_media_content(msg.get("content")):
            continue
        # P1-1: 错误结果保护
        if not clear_error_results and _is_error_result(msg):
            continue
        candidates.append(index)
    # P1-2: 按组保护最近 N 组
    groups = _tool_result_groups(messages)
    protected_groups = groups[-KEEP_RECENT_TOOL_GROUPS:]
    protected: Set[int] = set()
    for group in protected_groups:
        protected.update(group)
    return [index for index in candidates if index not in protected]


def _stale_indexes_filtered(
    messages: List[Dict[str, Any]],
    *,
    clear_error_results: bool,
) -> Set[int]:
    """stale-read 候选，仍排除已清空、媒体块与（默认）错误结果。"""
    result: Set[int] = set()
    for index in _stale_read_indexes(messages):
        msg = messages[index]
<<<<<<< HEAD
        if msg.get("content") in (CLEARED_SENTINEL, SUPERSEDED_SENTINEL):
=======
        _content = msg.get("content")
        if _content == SUPERSEDED_SENTINEL or (
            isinstance(_content, str) and _content.startswith(CLEARED_SENTINEL_PREFIX)
        ):
>>>>>>> origin/main
            continue
        if _has_media_content(msg.get("content")):
            continue
        if not clear_error_results and _is_error_result(msg):
            continue
        result.add(index)
    return result


def _clear_plan(
    messages: List[Dict[str, Any]],
    *,
    clear_error_results: bool = False,
    dedupe_duplicates: bool = False,
) -> Dict[int, str]:
    """合并确定性候选：generic 清理 + stale-read 淘汰 + 可选重复结果折叠。

    stale 候选覆盖 generic 哨兵——过期的读取结果用"已过期"语义更准确，
    且不受最近组保护限制（正确性优先）。dedupe 仅在显式开启时参与，
    不覆盖 stale 判定；同样不受最近组保护限制（旧副本在未来仍有最新副本）。
    """
    plan: Dict[int, str] = {
        index: CLEARED_SENTINEL
        for index in _clearable_indexes(
            messages, clear_error_results=clear_error_results
        )
    }
    for index in _stale_indexes_filtered(
        messages, clear_error_results=clear_error_results
    ):
        plan[index] = SUPERSEDED_SENTINEL
    if dedupe_duplicates:
        for index in _duplicate_result_indexes(messages):
            if plan.get(index) != SUPERSEDED_SENTINEL:
                plan[index] = DEDUPED_SENTINEL
    return plan


def _total_estimate(messages: List[Dict[str, Any]]) -> int:
    """消息列表的总 token 估算（复用 first_aid 的口径，保证两层可比）。"""
    return estimate_messages_tokens(messages)


def estimate_savings(
    messages: List[Dict[str, Any]],
    *,
    clear_error_results: bool = False,
    dedupe_duplicates: Optional[bool] = None,
) -> int:
    """估算清空白名单旧结果 + stale-read 淘汰（+ 可选去重）的节省量。

    供调用方在真正动手前预判收益，避免无谓的历史改写。
    """
    dedupe_enabled = _resolve_dedupe_enabled(dedupe_duplicates)
    saved = 0
    for index, sentinel in _clear_plan(
        messages,
        clear_error_results=clear_error_results,
        dedupe_duplicates=dedupe_enabled,
    ).items():
        content = str(messages[index].get("content") or "")
        saved += _estimate_text_tokens(content) - _estimate_text_tokens(sentinel)
    return max(0, saved)


def _init_spill_store(session_id: Optional[str]) -> Any:
    """M4: 给定时按需创建 SpillStore；失败返回 None（退化到裸哨兵）。"""
    if not session_id:
        return None
    try:
        from backend.chat.spill import SpillStore

        return SpillStore()
    except Exception:  # noqa: BLE001 — spill 不可用不影响压缩主链
        return None


def _spill_sentinel(
    spill_store: Any, session_id: str, content: str, tool_name: str
) -> str:
    """M4: 清空前把原文写入 SpillStore，返回带 locator 的哨兵；失败回退裸哨兵。"""
    if not content:
        return CLEARED_SENTINEL
    try:
        ref = spill_store.save(session_id, content, suggested_name=tool_name)
    except Exception:  # noqa: BLE001 — 落盘失败回退裸哨兵
        return CLEARED_SENTINEL
    return (
        f"{CLEARED_SENTINEL_PREFIX}，完整内容见 {ref.locator}"
        "（可用 read_spill 分页读回）]"
    )


def micro_compact(
    messages: List[Dict[str, Any]],
    min_token_savings: int = MIN_TOKEN_SAVINGS,
    *,
    last_completed_at_ms: Optional[int] = None,
    now_ms: Optional[int] = None,
    clear_error_results: bool = False,
    dedupe_duplicates: Optional[bool] = None,
<<<<<<< HEAD
=======
    session_id: Optional[str] = None,
>>>>>>> origin/main
) -> Tuple[int, int]:
    """就地清空白名单工具的旧结果，返回 (压缩前 token 估算, 压缩后估算)。

    行为约定：

    - 只动 ``role="tool"`` 且工具名在白名单内的条目；
    - P1-2: 保留最近 ``KEEP_RECENT_TOOL_GROUPS`` **组**工具结果（按 assistant
      tool_calls 块分组），同一轮工具调用的结果一起保留或清除；
    - P0-3: 空闲 >60min 后首次请求触发（即使 token pressure 未达阈值）；
    - P0-4: 保护 image/video/file 媒体块不被清除；
    - P1-1: 错误结果默认保留（clear_error_results=False）；
    - P2: ``dedupe_duplicates``（或 env ``SAGE_MICROCOMPACT_DEDUPE``）开启后，
      相同内容的旧副本折叠为哨兵、保留最新副本；默认关闭；
    - 预计节省不足 ``min_token_savings`` 时**不动手**（时间触发时忽略此阈值；
      stale/去重属确定性优化，不受该阈值限制），两个返回值都等于当前总量
      —— 调用方据此可判断"这轮没省到东西"并降级到下一层；
    - 绝不增删消息，``tool_call_id`` 与条目顺序原样保留。

    绝不抛错：单条消息写入失败（非法结构等）跳过该条继续——它跑在
    run_loop 的迭代边界，失败不应中断整轮对话。

    Args:
        messages: 消息列表（就地修改）
        min_token_savings: 最小节省 token 数（时间触发时忽略）
        last_completed_at_ms: 上次助手完成时间戳（毫秒），用于时间触发
        now_ms: 当前时间戳（毫秒），默认 time.time() * 1000
        clear_error_results: 是否清除错误结果（默认 False，保留错误）
        dedupe_duplicates: 重复工具结果折叠开关；None = 读 env（默认关闭）
    """
    if not messages:
        return (0, 0)

    # P0-3: 时间触发检查
    trigger = _resolve_trigger(
        last_completed_at_ms=last_completed_at_ms,
        now_ms=now_ms,
    )
    is_time_based = trigger == "time_based"

    dedupe_enabled = _resolve_dedupe_enabled(dedupe_duplicates)
    plan = _clear_plan(
        messages,
        clear_error_results=clear_error_results,
        dedupe_duplicates=dedupe_enabled,
    )
    if not plan:
        total = _total_estimate(messages)
        return (total, total)

    before = _total_estimate(messages)
    stale_indexes = {
        index for index, sentinel in plan.items() if sentinel == SUPERSEDED_SENTINEL
    }
    dedupe_indexes = {
        index for index, sentinel in plan.items() if sentinel == DEDUPED_SENTINEL
    }
    generic_indexes = {
        index for index, sentinel in plan.items() if sentinel == CLEARED_SENTINEL
    }
    stale_savings = sum(
        max(
            0,
            _estimate_text_tokens(str(messages[index].get("content") or ""))
            - _estimate_text_tokens(SUPERSEDED_SENTINEL),
        )
        for index in stale_indexes
    )
    dedupe_savings = sum(
        max(
            0,
            _estimate_text_tokens(str(messages[index].get("content") or ""))
            - _estimate_text_tokens(DEDUPED_SENTINEL),
        )
        for index in dedupe_indexes
    )
    generic_savings = sum(
        max(
            0,
            _estimate_text_tokens(str(messages[index].get("content") or ""))
            - _estimate_text_tokens(CLEARED_SENTINEL),
        )
        for index in generic_indexes
    )

    # 时间触发时忽略 min_token_savings 阈值（P0-3）。
    # stale / dedupe 是确定性优化，不受阈值限制（<256 token 也做）。
    if (
        not is_time_based
        and not stale_indexes
        and not dedupe_indexes
        and generic_savings < min_token_savings
    ):
        logger.debug(
            "microcompact 跳过：预计节省 %d token < 阈值 %d（%d 条可清空）",
            generic_savings,
            min_token_savings,
            len(generic_indexes),
        )
        return (before, before)

    apply_generic = is_time_based or generic_savings >= min_token_savings
    cleared = 0
    stale_cleared = 0
    dedupe_cleared = 0
    for index in stale_indexes:
        try:
            messages[index]["content"] = SUPERSEDED_SENTINEL
            stale_cleared += 1
        except Exception as exc:  # noqa: BLE001 — 压缩路径绝不因单条消息失败
            logger.debug("microcompact 跳过第 %d 条消息: %s", index, exc)
    for index in dedupe_indexes:
        try:
            messages[index]["content"] = DEDUPED_SENTINEL
            dedupe_cleared += 1
        except Exception as exc:  # noqa: BLE001 — 压缩路径绝不因单条消息失败
            logger.debug("microcompact 跳过第 %d 条消息: %s", index, exc)
    if apply_generic:
<<<<<<< HEAD
        for index in generic_indexes:
            try:
                messages[index]["content"] = CLEARED_SENTINEL
=======
        spill_store = _init_spill_store(session_id)
        name_index = _tool_name_index(messages) if spill_store is not None else {}
        for index in generic_indexes:
            try:
                sentinel = CLEARED_SENTINEL
                if spill_store is not None:
                    sentinel = _spill_sentinel(
                        spill_store,
                        session_id,
                        str(messages[index].get("content") or ""),
                        _tool_name_of(messages[index], name_index) or "tool",
                    )
                messages[index]["content"] = sentinel
>>>>>>> origin/main
                cleared += 1
            except Exception as exc:  # noqa: BLE001 — 压缩路径绝不因单条消息失败
                logger.debug("microcompact 跳过第 %d 条消息: %s", index, exc)

    if cleared or stale_cleared or dedupe_cleared:
        trigger_label = "（时间触发）" if is_time_based else ""
        total_savings = (
            stale_savings
            + dedupe_savings
            + (generic_savings if apply_generic else 0)
        )
        logger.info(
            "microcompact 清空 %d 条旧工具结果（stale %d / dedupe %d）%s，"
            "预计节省 %d token",
            cleared + stale_cleared + dedupe_cleared,
            stale_cleared,
            dedupe_cleared,
            trigger_label,
            total_savings,
        )

    # 少数条目写入失败时 before - savings 不再等于实际值，重测更稳。
    return (before, _total_estimate(messages))
