"""
测试 AgentState 状态机的取值、字符串继承与枚举成员。

注:`AgentState` 当前为简单 `str, Enum`,未提供 `initial()` / `can_transition_to()`。
该测试聚焦于:
- 枚举值与字符串互转(用于 NDJSON 流式响应)
- 完整状态机覆盖(确保新增状态不会漏测)
- AgentEvent / ToolCallRequest / ToolCallResult 的序列化路径
"""

import pytest

from backend.core.legacy.agent_state import (
    AgentEvent,
    AgentState,
    ToolCallRequest,
    ToolCallResult,
)

pytestmark = pytest.mark.unit


# ---------------------- 枚举值 & 字符串继承 ----------------------


def test_agent_state_enum_has_eighteen_states():
    """状态机应有 18 个状态:IDLE/THINKING/REASONING/REASONING_DELTA/ACTING/OBSERVING/
    CONTENT_DELTA/TOOL_CALL_DELTA/RETRY/HEARTBEAT/PERMISSION_REQUEST/ASK_USER_QUESTION/
    STEP_DONE/ITERATION_CHECKPOINT/AWAITING_STEP_CONFIRM/STEER_CONSUMED/DONE/FAILED。

    CONTENT_DELTA 由 I4 引入,用于流式 LLM 响应 — 每个 token chunk 推一个
    CONTENT_DELTA 事件,前端 appendContent 累积实现逐字渲染。
    TOOL_CALL_DELTA 由工具参数流式化 (P2-O, 2026-12-15) 引入 — ACTING 之前
    实时下发 arguments 增量（index/id/name/arguments_delta），前端渲染草稿工具卡。
    REASONING 用于携带 LLM 思考/推理过程内容（reasoning_content）。
    PERMISSION_REQUEST 由 M1 工具安全加固引入 — 工具调用需要用户审批时
    携带 permission_request 字段,前端渲染审批对话框。
    ASK_USER_QUESTION 由 M2 part B 引入 — ask_user_question 工具向用户
    提问时携带 user_question 字段,前端渲染提问对话框。
    STEP_DONE 由 step-by-step ReAct 引入 — 每个 ReAct 迭代完成时触发,
    前端据此快照当前步骤为独立气泡。
    RETRY 由 LLM 重试可见性引入 — LLM 请求失败触发自动重试时推送,
    前端渲染"重试中"提示。
    HEARTBEAT 由重试退避心跳引入 (2026-10-26) — 退避等待期间每 5s 推送,
    只喂前端 watchdog 防止长退避期间误杀流,不渲染 UI。
    AWAITING_STEP_CONFIRM 由 Plan Mode 增强 (2026-10-28) 引入 — 破坏性步骤
    执行前暂停,等待用户 continue/skip/abort。
    REASONING_DELTA 由流式思考即时展示 (2026-11-02) 引入 — 适配器每吐一段
    reasoning_content 就即时下发,不再等流收尾汇总。
    STEER_CONSUMED 由插话暂存区 (2026-11-07) 引入 — run_loop 迭代边界消费
    待处理插话时下发,前端据此移除暂存 chip 并将消息落到聊天历史。
    """
    assert len(AgentState) == 18


def test_agent_state_enum_string_inheritance():
    """继承自 str,可与字符串直接比较(用于 HTTP 协议层)。"""
    assert AgentState.DONE == "done"
    assert AgentState.FAILED == "failed"
    assert AgentState.THINKING == "thinking"
    # str() 转换
    assert str(AgentState.DONE) == "AgentState.DONE"
    # 在集合中可用作字符串
    assert AgentState.DONE in {"done", "failed"}


@pytest.mark.parametrize(
    ("state", "raw"),
    [
        (AgentState.IDLE, "idle"),
        (AgentState.THINKING, "thinking"),
        (AgentState.REASONING, "reasoning"),
        (AgentState.ACTING, "acting"),
        (AgentState.OBSERVING, "observing"),
        (AgentState.CONTENT_DELTA, "content_delta"),
        (AgentState.DONE, "done"),
        (AgentState.FAILED, "failed"),
    ],
)
def test_agent_state_value_matches_string(state, raw):
    assert state.value == raw


def test_agent_state_iteration_order():
    """枚举迭代顺序稳定(避免序列化时顺序漂移)。"""
    expected = [
        "idle",
        "thinking",
        "reasoning",
        "reasoning_delta",  # 2026-11-02: 流式思考增量即时下发
        "acting",
        "observing",
        "content_delta",
        "tool_call_delta",  # 2026-12-15 P2-O: 工具参数流式增量
        "retry",  # 2026-10-13: LLM 重试可见性
        "heartbeat",  # 2026-10-26: 重试退避心跳(只喂 watchdog,不渲染 UI)
        "permission_request",  # M1 工具安全加固
        "ask_user_question",  # M2 part B: AskUserQuestion
        "step_done",  # step-by-step ReAct: 每步完成信号
        "iteration_checkpoint",  # 2026-10-31: 动态迭代预算检查点
        "awaiting_step_confirm",  # 2026-10-28 Plan Mode 增强：步骤级确认
        "steer_consumed",  # 2026-11-07: 插话暂存区消费回执
        "done",
        "failed",
    ]
    actual = [s.value for s in AgentState]
    assert actual == expected


# ---------------------- AgentEvent 序列化 ----------------------


def test_agent_event_to_dict_minimal():
    """AgentEvent 最小字段(state + iteration + step_index) 序列化。

    step_index 字段由 step-by-step ReAct 引入，默认值为 0 与单步行为兼容。
    """
    evt = AgentEvent(state=AgentState.THINKING, iteration=2)
    d = evt.to_dict()
    assert d == {"state": "thinking", "iteration": 2, "step_index": 0}


def test_agent_event_to_dict_with_error():
    """FAILED 事件应包含 error 字段。"""
    evt = AgentEvent(
        state=AgentState.FAILED,
        iteration=5,
        error="max_iterations_exceeded",
    )
    d = evt.to_dict()
    assert d["state"] == "failed"
    assert d["error"] == "max_iterations_exceeded"


def test_agent_event_to_dict_with_tool_call_and_result():
    """OBSERVING 事件同时包含 tool_call 和 tool_result。"""
    tc = ToolCallRequest(id="c1", name="list_dir", arguments={"x": 1})
    tr = ToolCallResult(tool_call_id="c1", content="1", is_error=False)
    evt = AgentEvent(
        state=AgentState.OBSERVING,
        iteration=0,
        tool_call=tc,
        tool_result=tr,
    )
    d = evt.to_dict()
    assert d["state"] == "observing"
    assert d["tool_call"]["function"]["name"] == "list_dir"
    assert d["tool_result"]["content"] == "1"
    assert d["tool_result"]["role"] == "tool"


def test_agent_event_omits_none_fields():
    """to_dict() 不会写出 None 字段(节省 NDJSON 流量)。"""
    evt = AgentEvent(state=AgentState.IDLE, iteration=0)
    d = evt.to_dict()
    assert "content" not in d
    assert "tool_call" not in d
    assert "tool_result" not in d
    assert "error" not in d


# ---------------------- ToolCallRequest/Result 边界 ----------------------


def test_tool_call_request_unicode_arguments_serialized():
    """中文/Unicode 参数应原样保留(确保中文工具参数不丢)。"""
    tc = ToolCallRequest(
        id="c_unicode",
        name="search",
        arguments={"query": "你好世界", "tag": "中文"},
    )
    d = tc.to_dict()
    args_str = d["function"]["arguments"]
    # ensure_ascii=False:Unicode 字符不被转义
    assert "你好世界" in args_str
    assert "中文" in args_str


def test_tool_call_result_serialization_minimal():
    """ToolCallResult 不必传 is_error,默认为 False。"""
    tr = ToolCallResult(tool_call_id="c1", content="ok")
    d = tr.to_dict()
    assert d == {"tool_call_id": "c1", "role": "tool", "content": "ok"}


def test_tool_call_result_error_case():
    """ToolCallResult 错误结果序列化时 is_error=True 不进入 dict(前端通过 content 判断)。"""
    tr = ToolCallResult(tool_call_id="c1", content="工具不存在", is_error=True)
    d = tr.to_dict()
    assert d["content"] == "工具不存在"
