"""
Agent 状态机与事件流定义

用于 ReAct 循环:IDLE → THINKING → ACTING → OBSERVING → DONE/FAILED
事件流通过 FastAPI 流式响应(NDJSON)下发到前端。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional


class AgentState(str, Enum):
    """Agent 状态枚举。"""

    IDLE = "idle"
    THINKING = "thinking"
    # REASONING: 携带 LLM 思考/推理过程内容（reasoning_content）
    # 区别于 THINKING（仅表示"LLM 正在思考"阶段标记）
    REASONING = "reasoning"
    # 2026-11-02: 流式 reasoning 增量。适配器每吐一段 reasoning_content
    # 就立即下发一个 REASONING_DELTA,前端 ThinkingPanel 边收边显示;
    # 此前只在流收尾汇总成一条 REASONING,导致思考过程晚于正文出现。
    # 上游完全不发 delta 时仍以 REASONING 整段兜底。
    REASONING_DELTA = "reasoning_delta"
    ACTING = "acting"
    OBSERVING = "observing"
    # I4: 流式 LLM 响应时,每个 token chunk 推一个 CONTENT_DELTA 事件,
    # 前端 appendContent 累积,实现逐字流式
    CONTENT_DELTA = "content_delta"
    # 2026-12-15 (P2-O): 流式工具调用参数增量事件（ACTING 之前到达）。
    # 载荷 tool_call_delta = {index, id, name, arguments_delta}；前端据此渲染
    # 草稿工具卡（参数逐字追加），ACTING 到达后替换为正式卡。
    TOOL_CALL_DELTA = "tool_call_delta"
    # 2026-10-13: LLM 请求失败触发自动重试时推一个 RETRY 事件,携带重试
    # 次数/上限/原因/等待秒数,前端渲染"重试中"提示 —— 此前重试过程完全
    # 不可见,用户把正在退避等待误认为卡死。
    RETRY = "retry"
    # 2026-10-26: 重试退避等待期间每 5s 发一次心跳,只喂前端 watchdog,
    # 前端不渲染 UI。防止长退避(如 30s)期间 watchdog 误触发杀流。
    HEARTBEAT = "heartbeat"
    # M1 工具安全加固: 工具调用需要用户审批时,在执行前推一个
    # PERMISSION_REQUEST 事件(携带 permission_request 字段),前端渲染
    # 审批对话框并 POST /api/v1/permissions/{request_id}/answer。
    PERMISSION_REQUEST = "permission_request"
    # M2 part B: ask_user_question 工具向用户提问时,在等待应答前推一个
    # ASK_USER_QUESTION 事件(携带 user_question 字段),前端渲染
    # QuestionDialog 并 POST /api/v1/questions/{request_id}/answer。
    ASK_USER_QUESTION = "ask_user_question"
    # 2026-09 step-by-step: 每次工具调用迭代边界推一个 STEP_DONE 事件,
    # legacy_routes 收到后把当前累加的 reasoning/tool_calls/content 快照成
    # 一条 assistant 消息,并重置累加器准备下一步。
    STEP_DONE = "step_done"
    # 2026-10-31: 动态迭代预算检查点。run_loop 到达软预算且进度审计判定
    # "仍在推进"时自动提高上限,并推此事件让前端显示"已自动延长 N 次"。
    # 载荷: budget_info = {level, previous_budget, next_budget, extensions,
    # stuck_score, progress_signals, reasons}。
    ITERATION_CHECKPOINT = "iteration_checkpoint"
    # 2026-10-28 Plan Mode 增强 Phase 3: 自动确认点。
    # dispatcher 在 auto_confirm 步骤派发前推一个 AWAITING_STEP_CONFIRM 事件,
    # 前端渲染 StepConfirmDialog 并 POST /api/v1/orch/runs/{run_id}/step-confirm
    # （body: run_id / task_id / action: continue|skip|abort）。
    # 携带 step_confirm 字段（StepConfirmInfo 形态）。
    AWAITING_STEP_CONFIRM = "awaiting_step_confirm"
    # 2026-11-07: 插话暂存区 —— run_loop 在迭代边界排空 steering 队列后推送,
    # 携带被消费消息的 id 列表。前端据此把输入框上方的暂存 chip 移除并按 id
    # 落入聊天历史（与撤回竞态的去重依据）。
    STEER_CONSUMED = "steer_consumed"
    DONE = "done"
    FAILED = "failed"


@dataclass
class ToolCallRequest:
    """工具调用请求(LLM 发出)。"""

    id: str
    name: str
    arguments: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 OpenAI 工具调用格式。"""
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }


@dataclass
class ToolCallResult:
    """工具调用结果(前端展示用)。"""

    tool_call_id: str
    content: str
    is_error: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_call_id": self.tool_call_id,
            "role": "tool",
            "content": self.content,
        }


@dataclass
class AgentEvent:
    """Agent 事件,前端通过流式响应接收。"""

    state: AgentState
    iteration: int = 0
    # 2026-09 step-by-step: 当前事件所属的 step index（从 0 开始）。
    # STEP_DONE 事件携带该步的 step_index；其他事件与 iteration 对齐。
    # 默认 0 与单步行为兼容（只有 1 个 step 时 step_index=0）。
    step_index: int = 0
    content: Optional[str] = None
    reasoning: Optional[str] = None  # LLM 思考/推理过程内容
    tool_call: Optional[ToolCallRequest] = None
    tool_result: Optional[ToolCallResult] = None
    error: Optional[str] = None
    agent_id: Optional[str] = None  # 当前执行 agent 的 ID(供前端显示"当前处理 agent")
    # M1: state=PERMISSION_REQUEST 时携带审批请求快照(ApprovalRequest.to_dict),
    # 含 request_id / tool_name / args_summary / risk / message / created_at 字段
    permission_request: Optional[Dict[str, Any]] = None
    # M2 part B: state=ASK_USER_QUESTION 时携带提问快照(QuestionRequest.to_dict),
    # 含 request_id / question / header / options / multi_select / created_at 字段
    user_question: Optional[Dict[str, Any]] = None
    # B2 (对话阅读体验第二轮): 终稿 DONE 事件携带 LLM 的 finish_reason
    # (stop / length / tool_calls ...)。length = 触达输出上限被截断, 前端据此
    # 提示并提供"继续生成"; 同一值随终稿 assistant 行落库 (messages.finish_reason)。
    finish_reason: Optional[str] = None
    # C1 (对话阅读体验第二轮): 终稿 DONE 事件携带本次 LLM 调用的生成统计
    # 字段为输入输出 tokens、首字延迟、总耗时, 缺失项省略; 前端据此显示生成速度,
    # 同一值随终稿 assistant 行落库 (messages.generation_stats 列)。
    generation_stats: Optional[Dict[str, int]] = None
    # 2026-10-13: state=RETRY 时携带重试详情（attempt / max_attempts /
    # error_type / error_message / delay），前端据此渲染"重试中 (2/3) | 原因:
    # 请求超时 | 等待 2秒"。其他状态为 None。
    retry_info: Optional[Dict[str, Any]] = None
    # 2026-10-28 Plan Mode 增强 Phase 3: state=AWAITING_STEP_CONFIRM 时携带
    # 步骤确认信息（StepConfirmInfo 形态），供前端 StepConfirmDialog 渲染。
    # 包含 goal / stepId / impact / categories / previousOutput / nextStepPreview。
    step_confirm: Optional[Dict[str, Any]] = None
    # 2026-10-31 动态迭代预算: state=ITERATION_CHECKPOINT 时携带审计结果
    # （level / previous_budget / next_budget / extensions / stuck_score /
    # progress_signals / reasons），前端据此提示"已自动延长 N 次"。
    budget_info: Optional[Dict[str, Any]] = None
    # 2026-11-07: state=STEER_CONSUMED 时携带被消费的插话 id 列表,
    # 形态 {"ids": [...]}; 前端据此移除输入框上方的暂存 chip。
    steer_info: Optional[Dict[str, Any]] = None
    # 2026-12-15 (P2-O): state=TOOL_CALL_DELTA 时携带参数增量
    # （index / id / name / arguments_delta）。
    tool_call_delta: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        # finish_reason 只接受字符串: 测试替身 (MagicMock 响应) 等非 str 值归一为
        # None, 保证事件可 JSON 序列化、落库时 sqlite 可绑定。
        if not isinstance(self.finish_reason, str):
            self.finish_reason = None
        # P2-O：tool_call_delta 只接受 dict，其他值归一 None（保证可序列化）。
        if self.tool_call_delta is not None and not isinstance(self.tool_call_delta, dict):
            self.tool_call_delta = None
        # generation_stats 只接受 {str: int}: 非法值同样归一为 None。
        stats = self.generation_stats
        if stats is not None and not (
            isinstance(stats, dict)
            and all(isinstance(v, int) and not isinstance(v, bool) for v in stats.values())
        ):
            self.generation_stats = None

    @staticmethod
    def generation_stats_from(response: Any) -> Optional[Dict[str, int]]:
        """从 LLMResponse 提取终稿生成统计; tokens 为 0 视为上游没有返回用量。"""
        stats: Dict[str, int] = {}
        for key in ("input_tokens", "output_tokens", "first_token_ms", "latency_ms"):
            value = getattr(response, key, None)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                continue
            if value == 0 and key.endswith("_tokens"):
                continue
            stats[key] = value
        return stats or None

    @property
    def generation_stats_json(self) -> Optional[str]:
        """generation_stats 的 JSON 文本 (落库用); 没有统计时为 None。"""
        return json.dumps(self.generation_stats) if self.generation_stats else None

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 JSON 友好的字典。"""
        d: Dict[str, Any] = {
            "state": self.state.value,
            "iteration": self.iteration,
            "step_index": self.step_index,
        }
        if self.content is not None:
            d["content"] = self.content
        if self.reasoning is not None:
            d["reasoning"] = self.reasoning
        if self.tool_call is not None:
            d["tool_call"] = self.tool_call.to_dict()
        if self.tool_result is not None:
            # 2026-12-06：事件 wire 补 is_error（前端工具卡失败态判定用）。
            # ToolCallResult.to_dict 供 LLM 消息复用，保持原样不加键。
            _tr = self.tool_result.to_dict()
            _tr["is_error"] = bool(self.tool_result.is_error)
            d["tool_result"] = _tr
        if self.tool_call_delta is not None:
            d["tool_call_delta"] = self.tool_call_delta
        if self.error is not None:
            d["error"] = self.error
        if self.agent_id is not None:
            d["agent_id"] = self.agent_id
        if self.permission_request is not None:
            d["permission_request"] = self.permission_request
        if self.user_question is not None:
            d["user_question"] = self.user_question
        if self.finish_reason is not None:
            d["finish_reason"] = self.finish_reason
        if self.generation_stats:
            d["generation_stats"] = self.generation_stats
        if self.retry_info is not None:
            d["retry_info"] = self.retry_info
        if self.step_confirm is not None:
            d["step_confirm"] = self.step_confirm
        if self.budget_info is not None:
            d["budget_info"] = self.budget_info
        if self.steer_info is not None:
            d["steer_info"] = self.steer_info
        return d
