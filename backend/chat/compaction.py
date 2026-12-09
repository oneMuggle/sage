"""
会话上下文压缩（M4 Session Engineering）

移植自 claw-code 的 conversation-engineering 模式
（rust/crates/runtime/src/compact.rs）:

- ``estimate_session_tokens``  → ``estimate_messages_tokens``
- ``should_compact``           → ``should_compact``（阈值 + 消息数地板）
- ``get_compact_continuation_message`` → ``continuation_message``
- ``Session::fork``            → ``backend/data/session_repo.py:fork_session``

本模块对数据库保持**纯净**：所有函数只接收消息列表（``session_repo.Message``
对象或 ``{"role", "content"}`` dict），返回新列表；落盘由调用方（API 路由层）
负责，这样压缩逻辑可以被单测完整覆盖而不触碰 SQLite。
"""

from __future__ import annotations

import logging
import os
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from backend.chat.compaction_breaker import (
    CompactionCircuitBreaker,
    circuit_breaker,
    classify_failure,
)
from backend.chat.compaction_floor import (
    build_compaction_floor,
    floor_summary_content,
    strip_compaction_floor,
)
from backend.chat.compaction_plan import plan_compaction_cut
from backend.chat.compaction_support import (
    MessageLike,
    append_file_operations,
    msg_content,
    post_compaction_validate,
    render_summary_message,
    render_summary_transcript,
    strip_file_operations,
    summary_messages_for_compaction,
)
from backend.chat.context_budget_model import (
    DEFAULT_COMPACT_THRESHOLD_TOKENS,
    derive_compact_threshold,
    resolve_history_budget,
)
from backend.chat.credential_redaction import redact_secrets
from backend.chat.summary_audit import audit_with_repair
from backend.chat.token_estimator import (
    estimate_messages_tokens as _estimate_messages_tokens,
)
from backend.chat.tool_pairing import find_balanced_cut

logger = logging.getLogger(__name__)

# ---- 常量 -----------------------------------------------------------------

#: 默认 token 阈值由 ``backend.chat.context_budget_model`` 提供（P1-5），
#: settings key ``compact_threshold_tokens`` / env ``SAGE_COMPACT_THRESHOLD``
#: 仍为显式覆盖（见 :func:`get_compact_threshold`）。

#: 消息数地板：少于此数量的会话永不压缩（短对话压缩只会丢信息）
MIN_COMPACT_MESSAGE_COUNT = 12

#: compact_messages 默认保留的最近消息条数
DEFAULT_KEEP_RECENT = 6

#: P1: 前缀复用压缩的最大输入估算（超过则退回字符串采样路径，
#: 避免摘要请求自身超出模型窗口）
DEFAULT_PREFIX_COMPACT_MAX_INPUT_TOKENS = 60_000
ENV_PREFIX_COMPACT_MAX_INPUT_TOKENS = "SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS"

#: 续接消息前缀（claw-code continuation-message 模式）
#: M3: 增加定向引导，帮助 LLM 快速定位当前工作状态
CONTINUATION_PREFIX = (
    "[上下文已压缩] 此前对话摘要如下。请基于摘要继续工作，不要重复已完成的任务。"
)

#: settings KV 白名单 key（见 backend/data/settings_repo.py:KEYS）
SETTINGS_KEY = "compact_threshold_tokens"

#: env 覆盖开关
ENV_THRESHOLD_KEY = "SAGE_COMPACT_THRESHOLD"

#: v7 P0-1: 摘要 prompt 的 transcript 总字符上限。对标 hermes-agent
#: ``MAX_TRANSCRIPT_CHARS`` 与 deepseek-harness compaction-basic 的输入预算。
#: 160k 字符 ≈ 45k token（中英混合），足够保留长对话关键信息同时避免
#: 摘要请求本身超窗口。env ``SAGE_MAX_SUMMARY_TRANSCRIPT_CHARS`` 可覆盖。
DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS = 160_000

#: env 覆盖键
ENV_MAX_SUMMARY_TRANSCRIPT_CHARS = "SAGE_MAX_SUMMARY_TRANSCRIPT_CHARS"

#: 分层采样配比（v7 P0-1）：最近 50% 预算、早期 10%、中间 25%
#: 剩余 15% 留给省略标记和指令前缀。对标 pi/openclaw 的"保头保尾采中间"。
_SAMPLE_RECENT_RATIO = 0.50
_SAMPLE_EARLY_RATIO = 0.10
_SAMPLE_MIDDLE_RATIO = 0.25

#: 省略标记模板
_OMISSION_MARKER_TEMPLATE = "[... 已省略 {count} 条历史消息 ...]"

#: P1-A: 中间段预算中预留给老 user 消息的比例（其余做均匀采样）
_SAMPLE_MIDDLE_USER_RATIO = 0.50
#: P1-A: 单行按预算裁剪的最小可用预算（低于此值直接丢弃）
_MIN_FITTED_LINE_BUDGET = 80
#: 采样时识别真实用户行的前缀（``render_summary_message`` 的输出格式）
_USER_LINE_PREFIX = "[user]:"


def _fit_line_to_budget(line: str, budget: int) -> Optional[str]:
    """把单行装进预算：装不下时保留头部 60% + 尾部 40%。

    工具结果/长消息的关键信息常在尾部（traceback、exit code、结论），
    所以裁剪保留一个像样的尾部而不是只留开头。
    """
    if budget <= 0:
        return None
    if len(line) <= budget:
        return line
    if budget < _MIN_FITTED_LINE_BUDGET:
        return None
    marker = "…"
    usable = budget - len(marker)
    head = max(1, int(usable * 0.6))
    tail = usable - head
    if tail <= 0:
        return line[:usable] + marker
    return line[:head] + marker + line[-tail:]


def sample_messages_for_summary(
    messages: Sequence[MessageLike],
    max_chars: int = DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
) -> Tuple[List[str], int]:
    """从消息列表中分层采样，生成摘要 transcript 行列表（v7 P0-1）。

    策略：按预算 ``max_chars`` 分三段采样 ——
    - 最近 50%：保留尾部消息（最新上下文最重要）
    - 早期 10%：保留头部消息（初始目标/决策）
    - 中间 25%：均匀采样中间段（避免长对话中间信息完全丢失）
    - 剩余 15%：留给省略标记

    每条消息格式化为 ``"[{role}]: {content}"``，content 超 800 字符时
    截断为 head 500 + tail 200（与原 ``build_compaction_prompt`` 口径一致）。

    Args:
        messages: 消息序列（dict 或 session_repo.Message）
        max_chars: transcript 总字符上限

    Returns:
        (格式化后的行列表, 被省略的消息条数)
    """
    import os

    # env 覆盖
    raw = os.environ.get(ENV_MAX_SUMMARY_TRANSCRIPT_CHARS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                max_chars = value
        except ValueError:
            pass

    if not messages:
        return [], 0

    # 先格式化所有消息（含工具调用/结果，每条截断至 800 chars）
    formatted: List[str] = []
    for msg in messages:
        formatted.extend(render_summary_message(msg))

    # 计算总字符，若未超限则全保留
    total_chars = sum(len(line) for line in formatted)
    if total_chars <= max_chars:
        return formatted, 0

    n = len(formatted)
    # 三段采样索引
    recent_budget = int(max_chars * _SAMPLE_RECENT_RATIO)
    early_budget = int(max_chars * _SAMPLE_EARLY_RATIO)
    middle_budget = int(max_chars * _SAMPLE_MIDDLE_RATIO)

    # 最近段：从尾部向前取，直到耗尽预算（装不下时按预算裁剪单行）
    recent_lines: List[str] = []
    recent_chars = 0
    for i in range(n - 1, -1, -1):
        fitted = _fit_line_to_budget(formatted[i], recent_budget - recent_chars)
        if fitted is None:
            break
        recent_lines.append(fitted)
        recent_chars += len(fitted)
    recent_lines.reverse()
    recent_start = n - len(recent_lines)

    # 早期段：从头部向后取（同样支持单行裁剪）
    early_lines: List[str] = []
    early_chars = 0
    early_end = 0
    for i in range(n):
        if i >= recent_start:
            break
        fitted = _fit_line_to_budget(formatted[i], early_budget - early_chars)
        if fitted is None:
            break
        early_lines.append(fitted)
        early_chars += len(fitted)
        early_end = i + 1

    # 中间段（P1-A）：先保留老 user 消息，再用剩余预算均匀采样其余行
    middle_entries: List[Tuple[int, str]] = []
    middle_chars = 0
    middle_start = early_end
    middle_end = recent_start
    if middle_start < middle_end and middle_budget > 0:
        used_indices: set = set()
        user_budget = int(middle_budget * _SAMPLE_MIDDLE_USER_RATIO)
        user_chars = 0
        for i in range(middle_start, middle_end):
            line = formatted[i]
            if not line.startswith(_USER_LINE_PREFIX):
                continue
            fitted = _fit_line_to_budget(line, user_budget - user_chars)
            if fitted is None:
                continue
            middle_entries.append((i, fitted))
            user_chars += len(fitted)
            used_indices.add(i)
        remaining_budget = middle_budget - user_chars
        if remaining_budget > 0:
            span = middle_end - middle_start
            step = max(1, span * 200 // remaining_budget)
            for i in range(middle_start, middle_end, step):
                if i in used_indices:
                    continue
                fitted = _fit_line_to_budget(
                    formatted[i], remaining_budget - middle_chars
                )
                if fitted is None:
                    continue
                middle_entries.append((i, fitted))
                middle_chars += len(fitted)
        middle_entries.sort(key=lambda item: item[0])
        middle_lines = [line for _index, line in middle_entries]
    else:
        middle_lines = []

    # 合并三段
    result = early_lines + middle_lines + recent_lines

    # 计算被省略的消息数
    kept_count = len(early_lines) + len(middle_lines) + len(recent_lines)
    omitted = n - kept_count

    # 插入省略标记
    if omitted > 0:
        marker = _OMISSION_MARKER_TEMPLATE.format(count=omitted)
        # 在早期段后、中间段前插入一个标记
        insert_pos = len(early_lines)
        result.insert(insert_pos, marker)

    return result, omitted

#: M6: 压缩指令（追加到对话前缀后，provider 对前缀 KV cache 可复用）
#: H4: 7 节结构化摘要（借鉴 ZCode 9 节 + deepseek-harness 7 节）
COMPACTION_INSTRUCTION_ZH = (
    "请将上述对话历史压缩为一份结构化摘要，作为后续对话的上下文续接。\n"
    "要求：\n"
    "1. 用中文输出，控制在 600 字以内；\n"
    "2. 严格按以下七个小节组织，缺失的小节写'无'：\n"
    "   ## 目标\n"
    "   （用户想达成的总体目标）\n"
    "   ## 决策\n"
    "   （对话中已确定的方案与取舍）\n"
    "   ## 涉及文件与代码\n"
    "   （修改/创建的文件路径、关键函数名、重要代码片段）\n"
    "   ## 错误与修复\n"
    "   （遇到的问题及已采用的解决方案，避免重复踩坑）\n"
    "   ## 关键事实\n"
    "   （后续对话必须记住的数据、路径、名称、约束）\n"
    "   ## 待办事项\n"
    "   （尚未完成、需要继续跟进的事项）\n"
    "   ## 当前状态与下一步\n"
    "   （当前工作进度、下一步具体操作）\n"
    "3. 只输出摘要本身，不要寒暄、不要重复原文。"
)

#: M1: 增量摘要指令（prefix 变体）。旧摘要已在对话前缀首位，
#: 此处只声明"增量更新、不要嵌套"的合并语义，不重复内联摘要正文
#: ——保持与前一次请求的 KV cache 前缀完全一致。
COMPACTION_INSTRUCTION_INCREMENTAL_ZH = (
    "请将上述对话历史压缩为一份结构化摘要，作为后续对话的上下文续接。\n"
    "对话开头若已有此前的压缩摘要，请在保留其有效信息的基础上增量更新"
    "（删除已失效内容，补充新信息），不要把旧摘要原样嵌套进去。\n"
    "要求：\n"
    "1. 用中文输出，控制在 400 字以内；\n"
    "2. 严格按以下四个小节组织，缺失的小节写'无'：\n"
    "   ## 目标\n"
    "   （用户想达成的总体目标）\n"
    "   ## 决策\n"
    "   （对话中已确定的方案与取舍）\n"
    "   ## 关键事实\n"
    "   （后续对话必须记住的数据、路径、名称、约束）\n"
    "   ## 待办事项\n"
    "   （尚未完成、需要继续跟进的事项）\n"
    "3. 只输出摘要本身，不要寒暄、不要重复原文。"
)

#: M3: focus-topic 引导指令（v6）。压缩时优先保留与当前用户关注主题相关的信息。
#: 放在 transcript **之后** —— 固定指令前缀才能命中 provider KV cache。
FOCUS_INSTRUCTION_TEMPLATE = (
    "【优先保留】当前用户关注主题为「{topic}」，"
    "压缩时请优先保留与该主题相关的决策、代码和上下文。\n\n"
)

#: compact_messages 接受的消息元素类型（session_repo.Message 对象或裸 dict）
class CompactionError(RuntimeError):
    """压缩失败（LLM 调用失败 / 摘要为空等）。

    调用方捕获后自行决定降级策略：
    - 手动路由 → 502 + DB 不动
    - 自动压缩 → log + 继续未压缩的聊天（压缩失败永不阻塞对话）
    """


# ── H3: 压缩熔断器（P0 抽取到独立模块，加冷却半开）─────────────────────────
# 公开路径保持可用：backend.chat.compaction.circuit_breaker 仍可导入。


# ---- 核心 API ---------------------------------------------------------------


def estimate_messages_tokens(messages: Sequence[MessageLike]) -> int:
    """估算消息列表的总 token 数。

    委托全仓统一口径 ``backend.chat.token_estimator.estimate_messages_tokens``
    ——校准后的中英混合估算（中文 0.7 tok/字，英文 3.5 字符/tok），并计入
    assistant 的 tool_calls 参数。与 WorkingMemory / ContextPipeline 同口径。
    """
    return _estimate_messages_tokens(messages)


def get_compact_threshold(default: int = DEFAULT_COMPACT_THRESHOLD_TOKENS) -> int:
    """读取压缩阈值，优先级：env > settings KV > default。

    任何一层解析失败（非整数 / DB 不可用）都静默降级到下一层，
    保证阈值读取本身永不抛错。
    """
    env_raw = os.environ.get(ENV_THRESHOLD_KEY)
    if env_raw:
        try:
            return int(env_raw.strip())
        except ValueError:
            logger.warning(
                "env %s=%r 不是合法整数，回退 settings/default", ENV_THRESHOLD_KEY, env_raw
            )
    try:
        # 延迟导入避免模块级循环依赖（settings_repo → database）
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get(SETTINGS_KEY)
        if raw is not None and raw.strip():
            return int(raw.strip())
    except (ValueError, TypeError):
        logger.warning("settings %s 不是合法整数，回退 default", SETTINGS_KEY)
    except Exception as exc:  # DB 未初始化等极端场景
        logger.warning("读取 settings %s 失败: %s，回退 default", SETTINGS_KEY, exc)
    return default


def default_compact_threshold(
    context_window: Optional[int] = None,
    max_output_tokens: Optional[int] = None,
    tools_tokens: int = 0,
) -> int:
    """读取"无显式覆盖时"的压缩阈值（RT3，round7 口径统一）。

    优先级：显式覆盖（env/settings）> 窗口派生 > 旧口径 18k（≤ 窗口）。
    """
    if os.environ.get(ENV_THRESHOLD_KEY):
        return get_compact_threshold()
    try:
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get(SETTINGS_KEY)
        if raw is not None and raw.strip():
            return get_compact_threshold()
    except Exception:  # noqa: BLE001 — DB 不可用时按无覆盖处理
        logger.debug("compaction threshold settings lookup skipped", exc_info=True)
    derived = derive_compact_threshold(context_window, max_output_tokens, tools_tokens)
    if derived > 0:
        return derived
    fallback = resolve_history_budget(None)
    return min(fallback, context_window) if context_window else fallback


def resolve_prefix_compact_max_input_tokens() -> int:
    """P1: 前缀复用压缩的输入上限（env > 默认 60000）。"""
    raw = os.environ.get(ENV_PREFIX_COMPACT_MAX_INPUT_TOKENS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            logger.warning(
                "env %s=%r 不是合法整数，回退默认 %d",
                ENV_PREFIX_COMPACT_MAX_INPUT_TOKENS,
                raw,
                DEFAULT_PREFIX_COMPACT_MAX_INPUT_TOKENS,
            )
    return DEFAULT_PREFIX_COMPACT_MAX_INPUT_TOKENS


def should_compact(
    messages: Sequence[MessageLike],
    threshold: Optional[int] = None,
) -> bool:
    """判断消息列表是否值得压缩。

    两个条件必须同时满足：
    1. 消息数 >= ``MIN_COMPACT_MESSAGE_COUNT``（地板，保护短对话）
    2. 估算 token 数 >= 阈值（``threshold`` 缺省时走
       ``default_compact_threshold``：显式覆盖优先，否则取历史截断预算）
    """
    if len(messages) < MIN_COMPACT_MESSAGE_COUNT:
        return False
    effective_threshold = (
        threshold if threshold is not None else default_compact_threshold()
    )
    return estimate_messages_tokens(messages) >= effective_threshold


#: 固定摘要指令前缀（KV cache 复用关键：此段在所有摘要调用中完全相同，
#: provider 可缓存该前缀的 KV，只对 transcript 部分重新编码）。
#: 参考 deepseek-harness compaction-basic/src/summarizer.ts 的
#: COMPACTION_INSTRUCTION 策略——固定指令 + 对话前缀 → cache hit。
#: H4: 7 节结构化摘要（借鉴 ZCode 9 节 + deepseek-harness 7 节）
_COMPACTION_SYSTEM_PREFIX = """请将以下对话历史压缩为一份结构化摘要，作为后续对话的上下文续接。

要求：
1. 用中文输出，控制在 600 字以内；
2. 严格按以下七个小节组织，缺失的小节写"无"：
   ## 目标
   （用户想达成的总体目标）
   ## 决策
   （对话中已确定的方案与取舍）
   ## 涉及文件与代码
   （修改/创建的文件路径、关键函数名、重要代码片段）
   ## 错误与修复
   （遇到的问题及已采用的解决方案，避免重复踩坑）
   ## 关键事实
   （后续对话必须记住的数据、路径、名称、约束）
   ## 待办事项
   （尚未完成、需要继续跟进的事项）
   ## 当前状态与下一步
   （当前工作进度、下一步具体操作）
3. 只输出摘要本身，不要寒暄、不要重复原文。

对话历史：
"""

#: M1: 增量摘要更新指令前缀（参考 pi UPDATE_SUMMARIZATION_PROMPT）。
#: 当已有上次摘要时，在其基础上增量更新而非全量重新生成，降低 40-60% token 成本。
_INCREMENTAL_SUMMARY_PREFIX = """请将以下对话历史压缩为一份结构化摘要，作为后续对话的上下文续接。

<previous-summary>
{previous_summary}
</previous-summary>

上方是上次压缩生成的摘要。请基于它进行**增量更新**：
1. 保留仍有效的信息，删除已被覆盖或不再相关的内容；
2. 补充新对话中出现的关键信息；
3. 用中文输出，控制在 400 字以内；
4. 严格按以下四个小节组织，缺失的小节写"无"：
   ## 目标
   ## 决策
   ## 关键事实
   ## 待办事项
5. 只输出更新后的摘要本身，不要寒暄。

对话历史：
"""


def build_compaction_prompt(
    messages: Sequence[MessageLike],
    previous_summary: Optional[str] = None,
    focus_topic: Optional[str] = None,
    max_transcript_chars: Optional[int] = None,
) -> str:
    """构造让 LLM 生成结构化摘要的 prompt（M2：KV cache 复用优化）。

    Prompt 结构：
    1. 固定指令前缀（``_COMPACTION_SYSTEM_PREFIX``，所有调用完全相同
       → provider 可对该前缀做 KV cache 命中）
    2. 对话 transcript（按 role 分段，v7 P0-1 起经 ``sample_messages_for_summary``
       分层采样，总字符受 ``max_transcript_chars`` 约束）
    3. focus 指令（v6，可选）—— 放在 transcript 之后，保持前缀稳定
    4. 尾部输出锚点（"摘要:"）

    四段式摘要格式（目标 / 决策 / 关键事实 / 待办）与 scheduler/evolution.py
    保持一致。

    M1: 新增 ``previous_summary`` 参数。有值时使用增量摘要前缀，
    将旧摘要作为 ``<previous-summary>`` 传入，LLM 增量更新而非全量重新生成。

    M3(v6): 新增 ``focus_topic`` 参数。给定非空时在 transcript 之后追加
    focus 指令，引导 LLM 优先保留该主题相关的信息。

    v7 P0-1: 新增 ``max_transcript_chars`` 参数。给定非空时委托
    ``sample_messages_for_summary`` 做分层采样，摘要请求输入有界。
    """
    if max_transcript_chars is not None:
        transcript_lines, omitted = sample_messages_for_summary(
            messages, max_chars=max_transcript_chars
        )
        if omitted > 0:
            logger.info(
                "摘要输入有界化：采样 %d/%d 条消息，省略 %d 条",
                len(transcript_lines),
                len(messages),
                omitted,
            )
        transcript = "\n".join(transcript_lines)
    else:
        # P0-5: transcript 含 assistant tool_calls 与工具结果（按条封顶）
        transcript = render_summary_transcript(messages)

    focus_block = ""
    # P0: 摘要输入同样脱敏——凭证不应进入 LLM 输出并被持久化。
    transcript = redact_secrets(transcript)
    if focus_topic and focus_topic.strip():
        focus_block = FOCUS_INSTRUCTION_TEMPLATE.format(topic=focus_topic.strip())

    # M1 增量摘要路径
    if previous_summary:
        prefix = _INCREMENTAL_SUMMARY_PREFIX.format(
            previous_summary=redact_secrets(previous_summary)
        )
        return prefix + f"{transcript}\n\n" + focus_block + "摘要:"

    return (
        _COMPACTION_SYSTEM_PREFIX
        + f"{transcript}\n\n"
        + focus_block
        + "摘要:"
    )


def continuation_message(digest: str) -> str:
    """生成替换旧消息的续接内容（claw-code continuation-message 模式）。

    M3: 末尾加定向提示，引导 LLM 参考"当前状态与下一步"节，
    减少压缩后 LLM 迷失方向或重复已完成任务的概率。
    """
    return (
        f"{CONTINUATION_PREFIX}\n\n"
        f"{digest.strip()}\n\n"
        f"当前任务请参见上方摘要的「当前状态与下一步」节。"
    )


def extract_previous_summary(messages: Sequence[MessageLike]) -> Optional[str]:
    """提取消息列表中已有的压缩摘要正文（M2：扁平化合并防通胀）。

    多次压缩时，被摘要掉的旧摘要会出现在 ``to_summarize`` 前缀里。若不处理，
    LLM 会把旧摘要当作普通素材再包一层，产生"摘要的摘要"递归膨胀
    （对标 claw-codes 的扁平化合并：把前次摘要的 highlights 平铺，
    不嵌套在 "Previously compacted context" 下）。

    抽出旧摘要后交给增量摘要路径（``previous_summary``），让 LLM 在其基础上
    合并而非重写。

    Args:
        messages: 消息序列（通常是被摘要的前缀段）

    Returns:
        摘要正文（不含 ``CONTINUATION_PREFIX``）；没有则 ``None``。
    """
    for msg in messages:
        content = msg_content(msg)
        if content.startswith(CONTINUATION_PREFIX):
            # P0: 旧 floor 是机器元数据，必须与文件操作标签一起剥离，
            # 否则增量压缩会把上一代 floor 当素材再次包进新摘要。
            return strip_compaction_floor(
                strip_file_operations(content[len(CONTINUATION_PREFIX) :])
            )
    return None


def _validate_summary_smaller(
    summary_text: str,
    shadowed_messages: Sequence[MessageLike],
) -> None:
    """P1-3: 校验摘要 token 数小于被替换消息的 token 数。

    压缩的目的是省 token，如果摘要反而更大，说明 LLM 生成的摘要不够精炼，
    继续压缩只会浪费上下文窗口。此时应放弃本次压缩并记 warning。

    以 ``CompactionError`` 表达失败，与本模块既有的错误契约一致——
    调用方（producer / 路由层）统一 try/except，压缩失败只记日志、
    绝不阻塞聊天。**不能**改成"返回原消息 + removed_count=0"：
    调用方会无条件持久化，removed_count=0 会把全部消息重复插入。

    Args:
        summary_text: LLM 生成的摘要文本（已含续接前缀）
        shadowed_messages: 被摘要替换的原始消息列表

    Raises:
        CompactionError: 摘要 token 数 >= 被替换消息 token 数。
    """
    summary_tokens = estimate_messages_tokens(
        [{"role": "assistant", "content": summary_text}]
    )
    shadowed_tokens = estimate_messages_tokens(shadowed_messages)

    if summary_tokens >= shadowed_tokens:
        logger.warning(
            "P1-3 摘要验证失败：summary=%d tokens >= shadowed=%d tokens，放弃压缩",
            summary_tokens,
            shadowed_tokens,
        )
        raise CompactionError(
            f"摘要不比被替换内容小：summary={summary_tokens} tokens "
            f">= shadowed={shadowed_tokens} tokens"
        )


def build_summary_message(
    digest: str,
    shadowed_messages: Sequence[MessageLike],
    include_floor: bool = True,
) -> Dict[str, Any]:
    """把 LLM 摘要正文包装成续接消息（M5 文件操作元数据 + P1-3 校验）。

    抽出为公开函数，让预计算压缩（``backend.chat.prepared_compaction``）
    能复用同一条"摘要正文 → 续接消息"路径，避免两处逻辑漂移。

    P1: ``include_floor=True`` 时附加确定性底座（用户原话/关键标识符/
    最近回复）。floor 只是增强：若它会让摘要超限（P1-3 校验失败），
    自动跳过而不放弃整次压缩。

    Args:
        digest: LLM 生成的摘要正文（不含续接前缀）
        shadowed_messages: 被摘要替换的原始消息列表
        include_floor: 是否附加模型无关的确定性底座

    Returns:
        ``{"role": "assistant", "content": <续接摘要>}``

    Raises:
        CompactionError: P1-3 校验发现摘要不比被替换内容小。
    """
    # P0: 摘要落库前统一脱敏（用户可能把凭证粘进对话，摘要会被持久化重放）。
    digest_text = redact_secrets(str(digest))
    summary_content = append_file_operations(
        continuation_message(digest_text), shadowed_messages
    )
    _validate_summary_smaller(summary_content, shadowed_messages)
    if include_floor:
        floor = build_compaction_floor(shadowed_messages)
        if floor:
            candidate = f"{summary_content}\n\n{floor}"
            try:
                _validate_summary_smaller(candidate, shadowed_messages)
            except CompactionError:
                logger.debug("floor 附录会使摘要超限，跳过（保留原摘要）")
            else:
                summary_content = candidate
    return {"role": "assistant", "content": summary_content}


def split_for_compaction(
    messages: Sequence[MessageLike],
    keep_recent: int,
    keep_recent_tokens: Optional[int] = None,
) -> Tuple[List[MessageLike], List[MessageLike]]:
    """按 tool 配对平衡点切分消息，返回 ``(待摘要段, 保留段)``。

    朴素切分（``messages[:total-keep_recent]``）可能把一组工具往返劈开：
    配对的 assistant 被摘要掉、tool 结果留在保留段——上游 API 收到这种
    上下文会直接 400。这里优先用 :func:`find_balanced_cut` 求解切割点，
    找不到平衡点时退回朴素切分，再由 :func:`post_compaction_validate` 兜底。

    P1: ``keep_recent_tokens`` 给定后，先按 token 预算从尾部规划保留区
    （``plan_compaction_cut``，含最近 user/assistant 锚点），再按配对平衡
    回退。``keep_recent`` 仍是消息条数地板。

    ``removed_count`` 语义不变（= 切点下标），DB 落盘层仍可用它做前缀
    定位。

    Args:
        messages: 完整消息列表
        keep_recent: 期望保留的最近消息条数（地板）
        keep_recent_tokens: 期望保留的最近上下文 token 预算（可选）

    Returns:
        ``(to_summarize, kept)`` 两个列表。
    """
    naive_cut = plan_compaction_cut(messages, keep_recent, keep_recent_tokens)
    cut = find_balanced_cut(list(messages), naive_cut) if naive_cut > 0 else 0
    if cut <= 0:
        cut = naive_cut
    return list(messages[:cut]), list(messages[cut:])


async def compact_messages(
    messages: Sequence[MessageLike],
    llm_chat_callable: Callable[[str], Awaitable[str]],
    keep_recent: int = DEFAULT_KEEP_RECENT,
    previous_summary: Optional[str] = None,
    focus_topic: Optional[str] = None,
    keep_recent_tokens: Optional[int] = None,
) -> Tuple[List[MessageLike], int]:
    """压缩消息列表：摘要 旧消息 → 续接消息 + 保留最近消息。

    对数据库保持纯净：入参是消息序列，返回新消息列表，调用方负责落盘。

    Args:
        messages: 完整消息列表（按时间升序）
        llm_chat_callable: ``async (prompt) -> digest_text``，通常是
            ``LLMClient.complete`` 或测试替身
        keep_recent: 保留最近 N 条不压缩
        previous_summary: M1/M2。上次压缩生成的摘要正文。给定后走增量更新
            路径（在旧摘要基础上合并，而非全量重写）。缺省时从
            ``messages`` 的被摘要前缀中自动检测。
        focus_topic: M3(v6)。当前用户关注主题。非空时在摘要 prompt 中追加
            focus 指令，引导 LLM 优先保留该主题相关的信息。

    Returns:
        ``(new_messages, removed_count)``。``new_messages`` 的第一条是
        role=assistant 的续接摘要消息（dict），其余是原样保留的最近消息
        （保持传入的元素类型不变）。

    Raises:
        CompactionError: 没有可压缩的消息、LLM 调用失败、摘要为空，
            或 P1-3 校验发现摘要不比被替换内容小。
            绝不返回半成品——失败时调用方应整体跳过。
            熔断器打开时（连续失败 >= MAX_FAILURES）也抛此异常，
            消息为 ``"circuit_breaker_open"``。
    """
    if keep_recent < 0:
        raise CompactionError(f"keep_recent must be >= 0, got {keep_recent}")

    # H3: 熔断器打开时跳过 LLM，调用方降级到 mechanical_compact
    if circuit_breaker.is_open():
        raise CompactionError(
            f"circuit_breaker_open: 连续 {circuit_breaker.failure_count} 次失败，"
            "跳过 LLM 调用"
        )

    total = len(messages)
    if total <= keep_recent:
        raise CompactionError(
            f"nothing to compact: {total} messages <= keep_recent={keep_recent}"
        )

    to_summarize, kept = split_for_compaction(
        messages, keep_recent, keep_recent_tokens
    )
    if not to_summarize:
        raise CompactionError("nothing to compact: 锚点保护后无可摘要前缀")
    removed_count = len(to_summarize)

    # M2: 已有压缩摘要时抽出它，走增量合并路径，避免"摘要的摘要"膨胀。
    # 注意 removed_count 语义不变（= 被移除前缀长度），旧摘要仍然被替换。
    if previous_summary is None:
        previous_summary = extract_previous_summary(to_summarize)

    prompt = build_compaction_prompt(
        to_summarize,
        previous_summary=previous_summary,
        focus_topic=focus_topic,
        max_transcript_chars=DEFAULT_MAX_SUMMARY_TRANSCRIPT_CHARS,
    )
    try:
        digest = await llm_chat_callable(prompt)
    except CompactionError as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise
    except Exception as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise CompactionError(f"LLM 摘要调用失败: {exc}") from exc

    if not digest or not str(digest).strip():
        circuit_breaker.record_failure()
        raise CompactionError("LLM 返回空摘要，放弃压缩")

    # P1-A: 质量审计 + 一次纠错重试（fail-open，不阻断压缩）。
    digest = await audit_with_repair(
        str(digest),
        to_summarize,
        incremental=bool(previous_summary),
        repair_call=lambda instruction: llm_chat_callable(
            prompt + "\n\n" + instruction
        ),
    )

    # M5: 附上文件操作元数据；P1-3: 摘要必须比被替换的消息小，否则放弃压缩
    try:
        summary_msg = build_summary_message(str(digest), to_summarize)
    except CompactionError as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise

    circuit_breaker.record_success()
    new_messages = [summary_msg] + kept

    # M4: 压缩后健康验证 —— 不健康则整体放弃，绝不返回半成品
    probe = post_compaction_validate(new_messages)
    if not probe.healthy:
        raise CompactionError(f"压缩后健康验证失败：{probe.reason}")

    return new_messages, removed_count


async def compact_messages_with_prefix(
    messages: Sequence[MessageLike],
    llm_client: Any,
    keep_recent: int = DEFAULT_KEEP_RECENT,
    previous_summary: Optional[str] = None,
    focus_topic: Optional[str] = None,
    keep_recent_tokens: Optional[int] = None,
) -> Tuple[List[MessageLike], int]:
    """M6: 复用对话前缀 KV cache 的压缩。

    与 :func:`compact_messages` 的区别：不再把对话嵌入单一 prompt 字符串
    （provider 必须重新编码整段文本），而是把原始消息原样作为前缀发送，
    末尾追加压缩指令，让 provider 的 KV cache 命中前缀。

    对长对话（>10K tokens）压缩调用的延迟和成本可降低 30-50%。

    M1/M2: 检测到前缀中已有压缩摘要时改用增量指令，声明"在旧摘要基础上合并"
    而不是让 LLM 把旧摘要当普通素材再包一层。

    Args:
        messages: 完整消息列表（按时间升序）
        llm_client: ``LLMClient`` 实例（需提供 ``chat(messages)`` 接口）
        keep_recent: 保留最近 N 条不压缩
        previous_summary: 上次压缩生成的摘要正文。缺省时从被摘要前缀中自动检测。
        focus_topic: M3(v6)。当前用户关注主题。非空时在压缩指令中追加
            focus 指令，引导 LLM 优先保留该主题相关的信息。

    Returns:
        ``(new_messages, removed_count)``。

    Raises:
        CompactionError: 没有可压缩的消息、LLM 调用失败、摘要为空，
            或 P1-3 校验发现摘要不比被替换内容小。
            熔断器打开时也抛此异常（消息为 ``"circuit_breaker_open"``）。
    """
    # H3: 熔断器打开时跳过 LLM
    if circuit_breaker.is_open():
        raise CompactionError(
            f"circuit_breaker_open: 连续 {circuit_breaker.failure_count} 次失败，"
            "跳过 LLM 调用"
        )

    total = len(messages)
    if total <= keep_recent:
        raise CompactionError(
            f"nothing to compact: {total} messages <= keep_recent={keep_recent}"
        )

    to_summarize, kept = split_for_compaction(
        messages, keep_recent, keep_recent_tokens
    )
    if not to_summarize:
        raise CompactionError("nothing to compact: 锚点保护后无可摘要前缀")
    removed_count = len(to_summarize)

    # M2: 已有压缩摘要 → 增量合并路径
    if previous_summary is None:
        previous_summary = extract_previous_summary(to_summarize)

    instruction_text = (
        COMPACTION_INSTRUCTION_INCREMENTAL_ZH
        if previous_summary
        else COMPACTION_INSTRUCTION_ZH
    )
    # M3(v6): focus 指令追加在压缩指令尾部 —— 指令消息本身不进 KV cache 前缀，
    # 变化不影响原始消息前缀的命中率。
    if focus_topic and focus_topic.strip():
        instruction_text += FOCUS_INSTRUCTION_TEMPLATE.format(topic=focus_topic.strip())
    instruction_msg = {"role": "user", "content": instruction_text}
    summary_messages = summary_messages_for_compaction(to_summarize) + [instruction_msg]

    try:
        response = await llm_client.chat(summary_messages)
        digest = response.content
    except CompactionError as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise
    except Exception as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise CompactionError(f"LLM 摘要调用失败: {exc}") from exc

    if not digest or not str(digest).strip():
        circuit_breaker.record_failure()
        raise CompactionError("LLM 返回空摘要，放弃压缩")

    # P1-A: 质量审计 + 一次纠错重试（chat 路径：保留前缀消息以命中缓存）。
    digest = await audit_with_repair(
        str(digest),
        to_summarize,
        incremental=bool(previous_summary),
        repair_call=lambda instruction: _repair_via_chat(
            llm_client, summary_messages, digest, instruction
        ),
    )

    # M5: 附上文件操作元数据；P1-3: 摘要必须比被替换的消息小，否则放弃压缩
    try:
        summary_msg = build_summary_message(str(digest), to_summarize)
    except CompactionError as exc:
        circuit_breaker.record_failure(classify_failure(exc))
        raise

    circuit_breaker.record_success()
    new_messages = [summary_msg] + kept

    # M4: 压缩后健康验证 —— 不健康则整体放弃，绝不返回半成品
    probe = post_compaction_validate(new_messages)
    if not probe.healthy:
        raise CompactionError(f"压缩后健康验证失败：{probe.reason}")

    return new_messages, removed_count


async def _repair_via_chat(
    llm_client: Any,
    summary_messages: List[Dict[str, Any]],
    draft: str,
    instruction: str,
) -> str:
    """用 chat 接口做一次纠错重试（保留原前缀消息以命中缓存）。"""
    messages = list(summary_messages) + [
        {"role": "assistant", "content": str(draft)},
        {"role": "user", "content": instruction},
    ]
    response = await llm_client.chat(messages)
    return response.content


# ── M8: 压缩失败降级 ─────────────────────────────────────────────────────────


def mechanical_compact(
    messages: Sequence[MessageLike],
    retain_count: int = DEFAULT_KEEP_RECENT,
) -> Tuple[List[MessageLike], int]:
    """零 LLM 调用的机械压缩（M8 降级路径）。

    保留最近 ``retain_count`` 条消息，其余丢弃。注入一条续接说明
    替代被丢弃的前缀。

    Args:
        messages: 完整消息列表
        retain_count: 保留最近 N 条

    Returns:
        ``(new_messages, removed_count)``
    """
    total = len(messages)
    if total <= retain_count:
        return list(messages), 0

    retained = list(messages[total - retain_count :])
    removed_count = total - retain_count

    notice = {
        "role": "assistant",
        "content": "[上下文已机械截断：前序对话已省略，仅保留最近对话]",
    }
    return [notice] + retained, removed_count


def compact_floor_only(
    messages: Sequence[MessageLike],
    keep_recent: int = DEFAULT_KEEP_RECENT,
    keep_recent_tokens: Optional[int] = None,
) -> Tuple[List[MessageLike], int]:
    """零 LLM 的确定性降级压缩（P1 fail-open 最后一级）。

    用 ``<compaction-floor>``（用户原话/标识符/最近回复）替换被摘要前缀，
    比 ``mechanical_compact`` 的纯丢弃保留更多可继续工作的信息。
    健康校验失败时退回机械截断，永不抛错（except nothing-to-compact）。

    Returns:
        ``(new_messages, removed_count)``
    """
    to_summarize, kept = split_for_compaction(
        messages, keep_recent, keep_recent_tokens
    )
    if not to_summarize:
        raise CompactionError("nothing to compact")
    # P0: LLM 不可用时携带上一份摘要正文，多代降级不丢历史 prose。
    previous_summary = extract_previous_summary(to_summarize)
    summary_msg = {
        "role": "assistant",
        "content": floor_summary_content(
            to_summarize, previous_summary=previous_summary
        ),
    }
    new_messages = [summary_msg] + kept
    probe = post_compaction_validate(new_messages)
    if not probe.healthy:
        logger.warning(
            "确定性底座压缩后健康验证失败(%s)，退回机械截断", probe.reason
        )
        return mechanical_compact(messages, retain_count=keep_recent)
    return new_messages, len(to_summarize)


async def compact_with_fallback(
    messages: Sequence[MessageLike],
    llm_chat_callable: Callable[[str], Awaitable[str]],
    keep_recent: int = DEFAULT_KEEP_RECENT,
    keep_recent_tokens: Optional[int] = None,
) -> Tuple[List[MessageLike], int, bool]:
    """带降级的压缩（M8，优先级 P2）。

    先尝试 LLM 摘要；失败时降级到机械截断，永不抛错。

    Returns:
        ``(new_messages, removed_count, used_llm)``。
        ``used_llm=True`` 表示走了 LLM 摘要；
        ``False`` 表示降级到机械截断。
    """
    try:
        result, removed = await compact_messages(
            messages,
            llm_chat_callable,
            keep_recent=keep_recent,
            keep_recent_tokens=keep_recent_tokens,
        )
        return result, removed, True
    except CompactionError as exc:
        logger.warning(
            "LLM compaction failed, falling back to deterministic floor: %s", exc
        )
        result, removed = compact_floor_only(
            messages,
            keep_recent=keep_recent,
            keep_recent_tokens=keep_recent_tokens,
        )
        return result, removed, False



__all__ = [
    "CompactionCircuitBreaker",
    "CompactionError",
    "COMPACTION_INSTRUCTION_ZH",
    "COMPACTION_INSTRUCTION_INCREMENTAL_ZH",
    "CONTINUATION_PREFIX",
    "DEFAULT_COMPACT_THRESHOLD_TOKENS",
    "DEFAULT_KEEP_RECENT",
    "ENV_THRESHOLD_KEY",
    "FOCUS_INSTRUCTION_TEMPLATE",
    "MessageLike",
    "MIN_COMPACT_MESSAGE_COUNT",
    "SETTINGS_KEY",
    "build_compaction_prompt",
    "build_summary_message",
    "circuit_breaker",
    "compact_messages",
    "compact_messages_with_prefix",
    "compact_floor_only",
    "compact_with_fallback",
    "continuation_message",
    "default_compact_threshold",
    "estimate_messages_tokens",
    "extract_previous_summary",
    "get_compact_threshold",
    "mechanical_compact",
    "resolve_prefix_compact_max_input_tokens",
    "should_compact",
    "split_for_compaction",
]
