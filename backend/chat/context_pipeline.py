"""统一上下文编排器 (M1，上下文管理优化方案)。

将分散在 ``core/legacy``、``application/services``、``chat`` 三处的 5 个压缩
层整合为单一编排入口，明确触发条件和优先级，消除层间方向冲突。

参考架构
--------
``deepseek-harness`` 的 Compaction Engine：threshold + retain 策略，
Phase 1 (Tool Result Pruner, model-free) → Phase 2 (LLM Summarizer) 的两阶段
设计。本模块对标其思想，适配 sage 的 5 层渐进式压缩：

1. ``inject_budget``    ---- system prompt 内各注入块按优先级截断（零 LLM 调用）
2. ``microcompact``     ---- 旧工具结果替换为哨兵（零 LLM 调用）
3. ``first_aid``        ---- overflow 时的就地机械压缩（零 LLM 调用）
4. ``sliding_window``   ---- 保留最近 N 条，超长截断内容（零 LLM 调用）
5. ``llm_compact``      ---- LLM 摘要（有 LLM 调用，失败降级到 step 4）

每步完成后检查 ``pressure = current_tokens / effective_window``（优先用
``budget_tokens``，否则用模型窗口），低于 ``threshold_ratio`` 即停止，
避免不必要的压缩。窗口与预算都未知时不做压力门控，只跑确定性压缩层。

对标文件
--------
- ``deepseek-harness/packages/compaction/compaction/src/index.ts`` (compact)
- ``backend/core/legacy/context_first_aid.py`` (Layer 1.5)
- ``backend/core/legacy/context_microcompact.py`` (Layer 1)
- ``backend/chat/compaction.py`` (LLM 摘要)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from backend.chat.compaction_events import (
    CompactionEvent,
    CompactionEventKind,
    CompactionOutcome,
    CompactionTrigger,
    safe_record_compaction_event,
)
from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.token_meter import estimator_for
from backend.chat.tool_pairing import find_balanced_cut
from backend.model_catalog.context import (
    DEFAULT_COMPACT_RETAIN_RATIO,
    DEFAULT_COMPACT_THRESHOLD_RATIO,
    CompactPolicy,
)

logger = logging.getLogger(__name__)


# ── 默认参数 ─────────────────────────────────────────────────────────────────

#: 触发压缩的压力阈值（80% 窗口占用）
DEFAULT_THRESHOLD_RATIO = DEFAULT_COMPACT_THRESHOLD_RATIO

#: 保留最近上下文比例（16%）
DEFAULT_RETAIN_RATIO = DEFAULT_COMPACT_RETAIN_RATIO

#: 第一层（inject_budget）后压力仍高于此值才继续下一层
_BUDGET_EFFECTIVE_THRESHOLD = 0.6

#: P2-A: 缓存温热时 tail_demotion 的最低压力门槛（窗口占比）。低于它时
#: 宁可保留前缀命中，也不为小回收改写 tail；冷缓存 / 压力高时照旧执行。
_WARM_TAIL_DEMOTION_PRESSURE = 0.85

#: P2-E: 缓存温热时 image_demotion 的最低压力门槛。图片 part 改写会打断
#: 缓存前缀，暖缓存下只在压力足够高时才做（冷缓存按层触发线执行）。
_WARM_IMAGE_DEMOTION_PRESSURE = 0.85

#: sliding_window 默认保留的最近消息条数
DEFAULT_KEEP_RECENT = 6

#: provider usage 与估算偏差超过此阈值时切换到 provider 实报
_PROVIDER_USAGE_DEVIATION_THRESHOLD = 0.15


# ── 工具函数 ─────────────────────────────────────────────────────────────────


def _resolve_token_count(
    estimated: int,
    provider_usage: Optional[Dict[str, Any]],
) -> Tuple[int, str]:
    """Provider 实报优先（偏差 >15% 时切换）。

    当 provider 报告的 prompt_tokens 与估算值偏差超过 15% 时，采用 provider 值，
    因为 provider 实报更准确（考虑了 cache、reasoning 等估算无法覆盖的因素）。

    Args:
        estimated: 估算 token 数
        provider_usage: provider 返回的 usage 字典，含 prompt_tokens 字段

    Returns:
        (token_count, source): source 为 "estimate" 或 "provider_usage"
    """
    if not provider_usage:
        return estimated, "estimate"
    provider_tokens = provider_usage.get("prompt_tokens", 0)
    if not isinstance(provider_tokens, int) or provider_tokens <= 0:
        return estimated, "estimate"
    # 偏差 > 15% 时采用 provider 值
    deviation = abs(provider_tokens - estimated) / max(estimated, 1)
    if deviation > _PROVIDER_USAGE_DEVIATION_THRESHOLD:
        logger.info(
            "provider usage override: estimated=%d, provider=%d, deviation=%.2f",
            estimated,
            provider_tokens,
            deviation,
        )
        return provider_tokens, "provider_usage"
    return estimated, "estimate"


# ── 数据类 ───────────────────────────────────────────────────────────────────


@dataclass
class CompressionReport:
    """压缩报告（诊断 / 日志用）。

    ``layer_savings`` 记录各层的 **token 节省量**（不是消息条数）。
    """

    initial_tokens: int = 0
    final_tokens: int = 0
    context_window: int = 0
    budget_tokens: int = 0
    layers_applied: List[str] = field(default_factory=list)
    layer_savings: Dict[str, int] = field(default_factory=dict)
    #: P2(v34): 本次压缩耗时（毫秒），用于遥测
    duration_ms: int = 0

    @property
    def _window(self) -> int:
        """压力计算的分母：优先用预算额度，否则用模型窗口。"""
        return self.budget_tokens or self.context_window

    @property
    def total_saved(self) -> int:
        return max(0, self.initial_tokens - self.final_tokens)

    @property
    def pressure_before(self) -> float:
        window = self._window
        if window <= 0:
            return 0.0
        return self.initial_tokens / window

    @property
    def pressure_after(self) -> float:
        window = self._window
        if window <= 0:
            return 0.0
        return self.final_tokens / window


# ── 核心编排器 ────────────────────────────────────────────────────────────────


class ContextPipeline:
    """统一上下文编排器。

    用法::

        pipeline = ContextPipeline(context_window=32000)
        messages, report = pipeline.prepare(messages)

    或显式控制 LLM 摘要::

        messages, report = await pipeline.prepare_async(
            messages,
            llm_chat=my_llm_callable,
        )
    """

    def __init__(
        self,
        *,
        context_window: int = 0,
        budget_tokens: int = 0,
        threshold_ratio: float = DEFAULT_THRESHOLD_RATIO,
        retain_ratio: float = DEFAULT_RETAIN_RATIO,
        keep_recent: int = DEFAULT_KEEP_RECENT,
        policy: Optional[CompactPolicy] = None,
        compaction_guard: Any = None,
        session_id: Optional[str] = None,
        calibration_key: Optional[str] = None,
    ):
        """初始化编排器。

        Args:
            context_window: 模型上下文窗口大小（token 数）。0 表示未知。
            budget_tokens: 消息列表实际可用的 token 额度（已扣除输出预留
                与缓冲）。给定后压力按此额度计算 —— 与调用方的预算门控
                同口径，避免"pipeline 觉得没满、调用方觉得超了"的分歧。
                0 表示沿用 ``context_window``。
            threshold_ratio: 触发压缩的压力阈值（0.0-1.0）。默认 0.8 表示
                当占用超过 80% 窗口时触发。
            retain_ratio: LLM 摘要时保留最近上下文的比例。默认 0.16。
            keep_recent: sliding_window 保留的最近消息条数。
            policy: Per-model 策略覆盖（v2 新增）。给定且非 None 时，
                其 ``threshold_ratio`` / ``retain_ratio`` 覆盖上面的同名
                入参。用于按模型窗口大小做精细化调优
                （见 ``backend.model_catalog.context.MODEL_COMPACT_POLICIES``）。
            compaction_guard: M3。``CompactionGuard`` 实例（来自
                ``backend.chat.compaction``）。用于在 LLM 摘要层加冷却期，
                防止"压缩→生成→再压缩"的 rapid refill 死循环。
                缺省新建一个（跨调用共享需由调用方传入同一实例）。
            session_id: M4。当前会话 id。给定且本次压缩真的省了 token 时，
                会往 ``compaction_events`` 表写一条 content-free 遥测事件
                （机械压缩层）。None 表示不记事件。
            calibration_key: EMA 估算校准的隔离键（通常是
                ``"provider:model"``）。None 沿用默认
                ``session_estimator``；给定后按模型隔离校准比例，避免
                小窗口模型污染大窗口模型。
        """
        self.context_window = context_window
        self.budget_tokens = budget_tokens
        self.threshold_ratio = policy.threshold_ratio if policy else threshold_ratio
        self.retain_ratio = policy.retain_ratio if policy else retain_ratio
        self.keep_recent = keep_recent
        self.policy = policy
        self.session_id = session_id
        self.calibration_key = calibration_key
        if compaction_guard is None:
            from backend.chat.compaction_guard import CompactionGuard

            compaction_guard = CompactionGuard()
        self.compaction_guard = compaction_guard

    # ── 压力计算 ──────────────────────────────────────────────────────────

    @property
    def _effective_window(self) -> int:
        """压力计算的分母：优先用预算额度，否则用模型窗口。"""
        return self.budget_tokens or self.context_window

    def _pressure(self, tokens: int) -> float:
        """计算当前压力（占用比例）。"""
        window = self._effective_window
        if window <= 0:
            return 0.0
        return tokens / window

    def _should_stop(self, tokens: int) -> bool:
        """压力低于阈值时停止进一步压缩。"""
        if self._effective_window <= 0:
            return False
        return self._pressure(tokens) < self.threshold_ratio

    def _should_run_tail_demotion(
        self, cache_warm: bool, current_tokens: int
    ) -> bool:
        """P2-A: 暖缓存时跳过"小回收"性质的 tail_demotion。

        tail_demotion 会改写 tail 中的旧工具结果，破坏 prompt cache 前缀。
        上一轮响应仍在缓存 TTL 内、且压力未达 85% 窗口时跳过；冷缓存或
        窗口未知时保持旧行为（总是执行）。
        """
        if not cache_warm or self._effective_window <= 0:
            return True
        return self._pressure(current_tokens) >= _WARM_TAIL_DEMOTION_PRESSURE

    def _should_run_image_demotion(
        self, cache_warm: bool, current_tokens: int
    ) -> bool:
        """P2-E: 选择性图片卸载的门控。

        - 配置关闭 / 窗口未知 → False（窗口未知时无法判断压力，避免意外
          丢图）；
        - 冷缓存：压力 ≥ ``SAGE_IMAGE_DEMOTION_THRESHOLD``（默认 0.70）；
        - 暖缓存：压力 ≥ max(触发线, 0.85) —— 图片 part 改写会打断缓存
          前缀，暖缓存下只在压力足够高时才做。
        """
        from backend.chat.image_demotion import resolve_image_demotion_config

        enabled, _keep_recent, trigger_ratio = resolve_image_demotion_config()
        if not enabled or self._effective_window <= 0:
            return False
        pressure = self._pressure(current_tokens)
        if cache_warm:
            return pressure >= max(trigger_ratio, _WARM_IMAGE_DEMOTION_PRESSURE)
        return pressure >= trigger_ratio

    # ── 各层实现 ──────────────────────────────────────────────────────────

    def _layer_inject_budget(
        self,
        messages: List[Dict[str, Any]],
        system_content: str,
        dynamic_parts: List[str],
        window: Optional[int],
        query: Optional[str] = None,
    ) -> Tuple[str, List[str], int]:
        """Layer 0: 注入上下文预算。

        委托给 ``backend.chat.context_budget.apply_context_budget``。
        返回 (新 system_content, 新 dynamic_parts, 节省 token)。
        """
        from backend.chat.context_budget import apply_context_budget

        before_tokens = estimate_messages_tokens(
            [{"role": "system", "content": system_content}]
            + [{"role": "system", "content": p} for p in dynamic_parts]
        )
        new_system, new_parts, _report = apply_context_budget(
            system_content, dynamic_parts, window, query
        )
        after_tokens = estimate_messages_tokens(
            [{"role": "system", "content": new_system}]
            + [{"role": "system", "content": p} for p in new_parts]
        )
        saved = max(0, before_tokens - after_tokens)
        return new_system, new_parts, saved

    def _layer_microcompact(
        self, messages: List[Dict[str, Any]]
    ) -> Tuple[int, int]:
        """Layer 1: 微压缩（旧工具结果替换为哨兵）。

<<<<<<< HEAD
        委托给 ``backend.core.legacy.context_microcompact.micro_compact``。
        """
        from backend.core.legacy.context_microcompact import micro_compact

        return micro_compact(messages)
=======
        委托给 ``backend.core.legacy.context_microcompact.micro_compact``（M4: 传 session_id 落 spill）。
        """
        from backend.core.legacy.context_microcompact import micro_compact

        return micro_compact(messages, session_id=self.session_id)
>>>>>>> origin/main

    def _layer_first_aid(
        self, messages: List[Dict[str, Any]]
    ) -> Tuple[int, int]:
        """Layer 1.5: 就地机械压缩（保头尾截断）。

        委托给 ``backend.core.legacy.context_first_aid.first_aid_compact``。
        """
        from backend.core.legacy.context_first_aid import first_aid_compact

        return first_aid_compact(messages)

    def _layer_image_demotion(
        self, messages: List[Dict[str, Any]]
    ) -> Tuple[int, int]:
        """Layer 1.4: 选择性图片卸载（P2-E）。

        保留最新 ``keep_recent`` 张图片，其余替换为文本占位；只改
        content parts，不增删消息 / 不动工具配对（保结构）。
        """
        from backend.chat.image_demotion import (
            demote_stale_images,
            resolve_image_demotion_config,
        )

        _enabled, keep_recent, _trigger = resolve_image_demotion_config()
        before = estimate_messages_tokens(messages)
        demoted = demote_stale_images(messages, keep_recent=keep_recent)
        if demoted <= 0:
            return before, before
        after = estimate_messages_tokens(messages)
        return before, after

    def _layer_tail_demotion(
        self, messages: List[Dict[str, Any]]
    ) -> Tuple[int, int]:
        """Layer 1.6: Tail 工具结果降级（M2）。

        对 tail 区（保留的最近 ``keep_recent`` 条消息）中超过 6 轮的旧工具
        结果替换为单行恢复提示，保留前 80 字符预览。
        """
        from backend.chat.tail_demotion import demote_stale_tail_tools

        tail_start = max(0, len(messages) - self.keep_recent)

        before_tokens = estimate_messages_tokens(messages)
        demoted, _saved = demote_stale_tail_tools(messages, tail_start)
        messages[:] = demoted
        after_tokens = estimate_messages_tokens(messages)
        return before_tokens, after_tokens

    def _layer_sliding_window(
        self, messages: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Layer 2: 滑动窗口（保留最近 N 条，tool-pairing 安全）。

        使用 M2 的 ``find_balanced_cut`` 确保切割点不在未完成的
        tool_call 序列中间。开头的 system 消息（系统提示词）始终保留 ——
        丢掉它会让模型失去角色设定。
        """
        leading: List[Dict[str, Any]] = []
        body = messages
        for idx, msg in enumerate(messages):
            if msg.get("role") == "system":
                leading.append(msg)
                body = messages[idx + 1 :]
            else:
                break

        n = len(body)
        if n <= self.keep_recent:
            return messages, 0

        # 期望保留的位置：从尾部数 keep_recent 条
        min_keep_from = n - self.keep_recent
        # 向前找 tool-pairing 平衡点
        actual_cut = find_balanced_cut(body, min_keep_from)

        if actual_cut <= 0:
            return messages, 0

        retained = body[actual_cut:]
        omitted = actual_cut

        # 注入一条续接说明
        notice = {
            "role": "user",
            "content": "[上下文已截断：早期消息已省略，保留最近对话]",
        }
        return leading + [notice] + retained, omitted

    async def _layer_llm_compact(
        self,
        messages: List[Dict[str, Any]],
        llm_chat: Callable[[str], Awaitable[str]],
        llm_client: Any = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Layer 3: LLM 摘要（失败降级到机械截断）。

        委托给 ``backend.chat.compaction.compact_messages``，失败时
        降级到 :meth:`_layer_sliding_window`。

        当传入 ``llm_client``（M6）时，优先使用
        ``compact_messages_with_prefix``——复用对话前缀的 KV cache，
        降低压缩调用的延迟和成本。
        """
        from backend.chat.compaction import (
            CompactionError,
            compact_messages,
            compact_messages_with_prefix,
        )

        compact_fn = (
            compact_messages_with_prefix if llm_client is not None else compact_messages
        )
        compact_arg = llm_client if llm_client is not None else llm_chat

        try:
            return await compact_fn(
                messages, compact_arg, keep_recent=self.keep_recent
            )
        except CompactionError as exc:
            logger.warning("LLM 摘要失败，降级到滑动窗口: %s", exc)
            return self._layer_sliding_window(messages)

    # ── 溢出恢复（v2） ────────────────────────────────────────────────────

    def overflow_recovery(
        self,
        messages: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """上下文溢出恢复：provider 报 context_length_exceeded 后调用。

        与 :meth:`prepare` 的渐进式压缩不同，这条路径是**事后补救**：
        消息已经装不进窗口了，所以直接走最激进的路线 —— 工具结果大幅剪枝
        + shadow 掉最旧的一批消息。

        对标 deepseek-harness compaction-basic 的 overflow recovery：
        绕过常规阈值，剪枝后做一次最大化平衡头部缩减。

        Args:
            messages: 溢出时的完整消息列表

        Returns:
            ``(压缩后消息列表, 恢复报告)``
        """
        from backend.chat.overflow_recovery import compact_for_overflow

        window = self._effective_window or self.context_window
        result, report = compact_for_overflow(messages, window)
        logger.warning(
            "ContextPipeline.overflow_recovery: %d → %d tokens, "
            "shadowed %d messages, pressure %.2f → %.2f",
            estimate_messages_tokens(messages),
            report["final_tokens"],
            report["shadowed_messages"],
            estimate_messages_tokens(messages) / window if window else 0.0,
            report["pressure_after"],
        )
        return result, report

    # ── 主入口 ────────────────────────────────────────────────────────────

    def prepare(
        self,
        messages: List[Dict[str, Any]],
        *,
        system_content: str = "",
        dynamic_parts: Optional[List[str]] = None,
        query: Optional[str] = None,
        preserve_structure: bool = False,
        provider_usage: Optional[Dict[str, Any]] = None,
        record_event: bool = True,
        cache_warm: bool = False,
    ) -> Tuple[List[Dict[str, Any]], CompressionReport]:
        """同步压缩（Layer 0-2，无 LLM 调用）。

        在 :meth:`_prepare_layers` 之外包一层，用于在压缩真的发生后记一条
        content-free 遥测事件（M4）。

        Args:
            messages: 完整消息列表（按时间升序）
            system_content: 基础系统提示词
            dynamic_parts: 动态注入块（记忆、技能等）
            query: 本轮用户输入（用于相关度截断）
            preserve_structure: True 时只做**保结构**的原地压缩
                （microcompact / first_aid），不执行 sliding_window ——
                消息条数与顺序保持不变。run_loop 迭代边界用它，
                因为删消息会破坏 tool_call ↔ tool 配对与系统提示词。
            provider_usage: provider 返回的 usage 字典（含 prompt_tokens）。
                偏差 >15% 时切换到 provider 实报，更准确。
            record_event: 是否在本方法返回前写压缩遥测事件。调用方若在
                ``prepare`` 之后还有最终准入等额外压缩（如 agent 的
                final admission），传 False 并在全部压缩完成后调用
                :meth:`record_report` 记一条合并事件，避免同回合双事件。

        Returns:
            ``(compressed_messages, report)``
        """
        _started = time.monotonic()
        messages, report = self._prepare_layers(
            messages,
            system_content=system_content,
            dynamic_parts=dynamic_parts,
            query=query,
            preserve_structure=preserve_structure,
            provider_usage=provider_usage,
            cache_warm=cache_warm,
        )
        report.duration_ms = int((time.monotonic() - _started) * 1000)
        if record_event:
            self._record_event(report)
        return messages, report

    def record_report(self, report: CompressionReport) -> None:
        """把调用方最终确定的压缩报告记为一条 content-free 遥测事件。

        供 ``prepare(record_event=False)`` 的调用方在额外压缩（如最终准入
        阶梯）完成后统一记账，保证一个回合只有一条事件。
        """
        self._record_event(report)

    def _prepare_layers(
        self,
        messages: List[Dict[str, Any]],
        *,
        system_content: str = "",
        dynamic_parts: Optional[List[str]] = None,
        query: Optional[str] = None,
        preserve_structure: bool = False,
        provider_usage: Optional[Dict[str, Any]] = None,
        cache_warm: bool = False,
    ) -> Tuple[List[Dict[str, Any]], CompressionReport]:
        """执行 Layer 0-2 的机械压缩（不做遥测，不做 LLM 摘要）。

        Args:
            messages: 完整消息列表（按时间升序）
            system_content: 基础系统提示词
            dynamic_parts: 动态注入块（记忆、技能等）
            query: 本轮用户输入（用于相关度截断）
            preserve_structure: True 时只做保结构原地压缩
            provider_usage: provider 返回的 usage 字典（含 prompt_tokens）

        Returns:
            ``(compressed_messages, report)``
        """
        dynamic_parts = dynamic_parts or []
        # Provider usage 优先（偏差 >15% 时切换）
        estimated_initial = estimate_messages_tokens(messages)
        # H1: 用 provider 实报校准 RunningEstimator（EMA，按模型隔离）
        estimator = estimator_for(self.calibration_key)
        if provider_usage:
            provider_tokens = provider_usage.get("prompt_tokens", 0)
            if isinstance(provider_tokens, int) and provider_tokens > 0:
                estimator.anchor(estimated_initial, provider_tokens)
        corrected_initial = estimator.corrected_estimate(estimated_initial)
        initial_tokens, token_source = _resolve_token_count(
            corrected_initial, provider_usage
        )
        if token_source == "provider_usage":
            logger.debug("using provider usage for initial token count: %d", initial_tokens)

        report = CompressionReport(
            initial_tokens=initial_tokens,
            context_window=self.context_window,
            budget_tokens=self.budget_tokens,
        )

        # Layer 0: inject_budget
        if system_content or dynamic_parts:
            new_system, new_parts, saved = self._layer_inject_budget(
                messages, system_content, dynamic_parts, self.context_window, query
            )
            if saved > 0:
                report.layers_applied.append("inject_budget")
                report.layer_savings["inject_budget"] = saved
                system_content, dynamic_parts = new_system, new_parts

        # 压力检查：inject_budget 后已足够则停止。
        # 窗口/预算未知时不做门控 —— 继续走确定性压缩层。
        # 扣除 inject_budget 节省量（provider usage 优先）
        current_tokens = initial_tokens - report.layer_savings.get("inject_budget", 0)
        if (
            self._effective_window > 0
            and self._pressure(current_tokens) < _BUDGET_EFFECTIVE_THRESHOLD
        ):
            report.final_tokens = current_tokens
            return messages, report

        # Layer 1.4: image_demotion（P2-E；P2-F 起各层门控统一用维度化
        # estimate_messages_tokens 的 current_tokens，层返回值不参与压力判断）。
        # 放在 microcompact 之前：其层返回值是纯文本口径，媒体密集消息会被
        # 误判低压力；必须在 first_aid 之前；保结构（preserve_structure 同样执行）。
        if self._should_run_image_demotion(cache_warm, current_tokens):
            self._layer_image_demotion(messages)
            after = estimate_messages_tokens(messages)
            if after < current_tokens:
                report.layers_applied.append("image_demotion")
                report.layer_savings["image_demotion"] = current_tokens - after
            current_tokens = after

        # Layer 1: microcompact
        self._layer_microcompact(messages)
        after = estimate_messages_tokens(messages)
        if after < current_tokens:
            report.layers_applied.append("microcompact")
            report.layer_savings["microcompact"] = current_tokens - after
        current_tokens = after

        if self._should_stop(current_tokens):
            report.final_tokens = current_tokens
            return messages, report

        # Layer 1.5: first_aid
        self._layer_first_aid(messages)
        after = estimate_messages_tokens(messages)
        if after < current_tokens:
            report.layers_applied.append("first_aid")
            report.layer_savings["first_aid"] = current_tokens - after
        current_tokens = after

        if self._should_stop(current_tokens):
            report.final_tokens = current_tokens
            return messages, report

        # Layer 1.6: tail_demotion（M2）
        # P2-A: 暖缓存 + 压力 <85% 窗口时跳过（小回收不值得打断前缀命中）。
        if self._should_run_tail_demotion(cache_warm, current_tokens):
            self._layer_tail_demotion(messages)
            after = estimate_messages_tokens(messages)
            if after < current_tokens:
                report.layers_applied.append("tail_demotion")
                report.layer_savings["tail_demotion"] = current_tokens - after
            current_tokens = after

        if self._should_stop(current_tokens):
            report.final_tokens = current_tokens
            return messages, report

        # Layer 2: sliding_window
        if not preserve_structure:
            before_tokens = current_tokens
            messages, omitted = self._layer_sliding_window(messages)
            if omitted > 0:
                after = estimate_messages_tokens(messages)
                report.layers_applied.append("sliding_window")
                report.layer_savings["sliding_window"] = max(0, before_tokens - after)
                current_tokens = after

        report.final_tokens = current_tokens
        return messages, report

    async def prepare_async(
        self,
        messages: List[Dict[str, Any]],
        llm_chat: Callable[[str], Awaitable[str]],
        *,
        system_content: str = "",
        dynamic_parts: Optional[List[str]] = None,
        query: Optional[str] = None,
        preserve_structure: bool = False,
        llm_client: Any = None,
        provider_usage: Optional[Dict[str, Any]] = None,
        cache_warm: bool = False,
    ) -> Tuple[List[Dict[str, Any]], CompressionReport]:
        """异步压缩（Layer 0-3，含 LLM 摘要）。

        适用于会话历史压缩（持久化前）。LLM 摘要失败时降级到
        sliding_window。

        Args:
            messages: 完整消息列表
            llm_chat: ``async (prompt) -> digest_text``
            system_content: 基础系统提示词
            dynamic_parts: 动态注入块
            query: 本轮用户输入
            preserve_structure: 透传给 :meth:`prepare`
            llm_client: M6。传入 ``LLMClient`` 实例后，Layer 3 改用
                ``compact_messages_with_prefix`` 复用对话前缀的 KV cache。
                不传则走原有 ``compact_messages`` 行为。
            provider_usage: provider 返回的 usage 字典（含 prompt_tokens）。
                偏差 >15% 时切换到 provider 实报，更准确。

        Returns:
            ``(compressed_messages, report)``
        """
        _started = time.monotonic()
        # 先做同步层
        messages, report = self._prepare_layers(
            messages,
            system_content=system_content,
            dynamic_parts=dynamic_parts,
            query=query,
            preserve_structure=preserve_structure,
            provider_usage=provider_usage,
            cache_warm=cache_warm,
        )

        # 压力仍高则尝试 LLM 摘要
        if not self._should_stop(report.final_tokens):
            # M3: 冷却期内跳过 LLM 摘要层 —— 防止"压缩→生成→再压缩"死循环。
            # 只跳 LLM 层，前面的 microcompact / first_aid / sliding_window
            # 已跑完，上下文照样收缩。
            skip_reason = self.compaction_guard.should_skip()
            if skip_reason:
                logger.warning("LLM 摘要层跳过：%s", skip_reason)
            else:
                before_tokens = report.final_tokens
                messages, omitted = await self._layer_llm_compact(
                    messages, llm_chat, llm_client=llm_client
                )
                report.final_tokens = estimate_messages_tokens(messages)
                if omitted > 0:
                    report.layers_applied.append("llm_compact")
                    report.layer_savings["llm_compact"] = max(
                        0, before_tokens - report.final_tokens
                    )
                    self.compaction_guard.record()
                    if self.compaction_guard.is_looping():
                        logger.warning(
                            "近期 LLM 压缩次数过多（疑似 rapid refill 死循环），"
                            "建议开启新会话"
                        )

        report.duration_ms = int((time.monotonic() - _started) * 1000)
        self._record_event(report)
        return messages, report

    def _record_event(self, report: CompressionReport) -> None:
        """把本次压缩记成一条 content-free 遥测事件（M4）。

        只在**真的压了**（``layers_applied`` 非空）且 ``session_id`` 已知时
        写入 —— 没有会话归属的全局机械压缩不产生噪音。
        """
        if not self.session_id or not report.layers_applied:
            return
        kind = (
            CompactionEventKind.SUMMARY
            if "llm_compact" in report.layers_applied
            else CompactionEventKind.MECHANICAL
        )
        safe_record_compaction_event(
            CompactionEvent(
                kind=kind,
                trigger=CompactionTrigger.TURN_THRESHOLD,
                outcome=CompactionOutcome.COMMITTED,
                tokens_before=report.initial_tokens,
                tokens_after=report.final_tokens,
                layers_applied=tuple(report.layers_applied),
                timestamp=time.time(),
                session_id=self.session_id,
                duration_ms=report.duration_ms,
                layer_savings=dict(report.layer_savings),
            )
        )
        # P1-7：技能目录冻结窗口的结束由 safe_record_compaction_event 统一
        # 处理（COMMITTED 的 SUMMARY/PREPARED 事件）—— 放在那里才能覆盖生产
        # 压缩路径（backend/api/chat_session_lifecycle.py），挂在 pipeline
        # 这一处会漏掉它。


__all__ = [
    "CompactPolicy",
    "CompressionReport",
    "ContextPipeline",
    "DEFAULT_KEEP_RECENT",
    "DEFAULT_RETAIN_RATIO",
    "DEFAULT_THRESHOLD_RATIO",
]
