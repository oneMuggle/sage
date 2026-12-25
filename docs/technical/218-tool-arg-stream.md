# 工具参数流式化（tool_call_delta 草稿工具卡）

> 2026-12-15 · 第五轮对标（round5）批次 B 的"调用展示"项（P2-O）。

## 1. 背景

`StreamToolCallAggregator` 已消费流式响应里的 `delta.tool_calls` arguments
增量（`backend/core/legacy/llm_client.py`），但只在响应结束后由 `ACTING`
事件一次性出卡 —— 长参数工具（write_file / office / 浏览器脚本）生成参数
期间 UI 完全空白。对标 OpenCode `Tool.input.delta` / OpenClaw `input_delta` /
deepseek-harness `tool-call-delta`：参数边生成边出卡，`ACTING` 到达后无缝
切换为正式工具卡；工具执行与持久化契约不变（草稿永不落库）。

## 2. 实现

### 2.1 后端事件链

- **`StreamToolCallAggregator.feed`** 返回本次消费出的增量事件列表（向后
  兼容，旧调用方忽略返回值）：每项
  `{"index": int, "id": str, "name": str, "arguments_delta": str}`——id/name
  为槽位当前已知值（首块后补全），无任何增量的 chunk 不产事件；`build()`
  聚合逻辑不变。
- **`_chat_stream_events_raw`**：`tool_calls` 分支逐条 `yield ("tool_call_delta", d)`
  （不更新 `first_token_at` —— TTFT 只计文本/推理首 token）；新增
  `saw_tool_delta` 计入 `nothing_yielded`
  ——已下发工具增量后流失败直接终止（不重试/降级重放，否则草稿参数重复
  拼接）；重试/回退/端点切换重置段同步清零。
- **`AgentState.TOOL_CALL_DELTA = "tool_call_delta"`** + `AgentEvent.tool_call_delta`
  字段（非 dict 归一 None，`to_dict` 透传）；`run_loop` 流式分支转
  `AgentEvent` → `legacy_routes` 既有 `else` 分支自动 SSE 转发（无需改）。
- **`llm_record_replay`**：录制 `{"kind":"tool_call_delta","delta":{...}}`，
  回放还原为 `("tool_call_delta", dict)`。

### 2.2 前端草稿切片

- `src/features/send-message/toolCallDraft.ts`（新，纯逻辑）：`StreamingToolDraft`
  （`key = iteration:index`、id/name、`argsTail` 尾部 ≤2000 字符、`argsLength`
  累计字符数）、`applyToolCallArgsDelta`（按 key upsert，id/name 只增补不
  覆盖）、`consumeDraft`（同 iteration 内 id 精确 → 同名 → 空名兜底）、
  `draftsToToolCalls`（转 overlay 的 `ToolCall` 形状，`streamingArgs` /
  `streamingArgsLength` 标记草稿）。
- `chatStreamStore`：`SessionStreamSlots.streamingToolDrafts` 切片 +
  三个薄动作（`appendToolCallArgsDelta` / `consumeToolCallDraft` /
  `clearToolCallDrafts`）；`startStream` / `finalizeStep` 重置，`clearSession`
  删除整个槽位（`EMPTY_SLOTS` 兜底）。
- `chatStreamRuntime.applyTransparencyAndToolEvents`：`tool_call_delta`
  校验（index 须为有限数字）后写草稿（透传 `evt.agent_id` 供多智能体分组）
  + `setStreamingMeta(state=tool_call_delta)`；`acting` 分支先
  `consumeToolCallDraft` 再走既有 `appendOrUpdateToolCall`。
- `useChat`：derivedMessages overlay 把草稿追加在 `streamingToolCalls` 之后
  （`draftsToToolCalls`）；`finishStream` 清残留草稿；`retry`/`failover` 事件
  防御性清草稿 —— 草稿永不进 `messages.tool_calls`。
- **展示**：`Message.tsx` 对 `streamingArgs !== undefined` 的条目跳过专用
  渲染器（参数未解析完 args 为空）；`GenericToolCard` 对草稿条目（
  `streamingArgs` 非空；草稿必无 result）渲染预览块（等宽、尾部 240 字符、
  限高 `max-h-24`、`data-testid="tool-streaming-args"`）与「已生成 N 字符」
  （`tool-streaming-args-length`）；`toolStatus` 因 `result === undefined`
  天然显示 running spinner。
- `agentStateMapping`：两处 exhaustive switch 补 `tool_call_delta`
  （text=null 不覆盖气泡占位；phase=Wrench/生成参数）。
- 兼容：旧后端不发 `tool_call_delta` → 无草稿，行为与现状一致。

## 3. 测试

- 后端：`test_llm_stream_tool_calling` 新增 aggregator 增量返回、流事件
  产出、run_loop 转发、`AgentEvent.to_dict` 归一、run_loop 工具增量后失败
  不回退 5 例；`test_llm_client_fallback` 新增「已出工具增量后失败不重放」；
  `test_llm_record_replay` 新增 `tool_call_delta` 录制/回放往返；
  `test_agent_state_transitions` 枚举计数 17→18 + 迭代顺序补
  `tool_call_delta`；`test_console_events` 补 `KNOWN_STATES` 契约（自动覆盖）
  + verbose 静默用例。
- 前端：新增 `chatStreamStore.toolDraft.test.ts`（8 例）与
  `chatStreamRuntime.toolDraft.test.ts`（5 例），扩展 `GenericToolCard.test.tsx`
  草稿预览与 `agentStateMapping.test.ts` 映射；`send-message` +
  `widgets/chat` + mapping 定向回归 **259 文件 / 1516 例全绿**。
- 门禁：ruff / py38 兼容扫描 0 违规；`tsc --noEmit` 通过；架构棘轮按协议
  更新（agent.py 4854 / llm_client.py 1909 / chatStreamStore.ts 1088 /
  useChat.ts 1284 / chatAndEventTypes.ts 1235）。

## 4. 风险与后续

- **大参数内存/渲染**：草稿只留尾部 2000 字符 + 累计长度，预览限高
  240 字符；避免每个 delta 触发大字符串常驻。
- **重试/回退**：已下发工具增量后流失败不再重放（`llm_client` 层
  `saw_tool_delta` 计入 `nothing_yielded`；`run_loop` 层 `saw_tool_delta`
  阻止回退非流式重放，同 `content_delta` 语义）；前端 `retry`/`failover`
  到达时防御性清空草稿。
- **已知限制**：重连（renderer 重载 / 切回会话重放事件）路径不重建草稿
  （也不重建 `streamingToolCalls`，既有重连能力缺口）—— 参数生成中途重连
  只显示「生成参数」阶段文案，直到 `step_done`/`finishStream`。
- **不做的事**：子代理 transcript 流式化（`task.step.output_delta`）属
  P0-2 另项；专用渲染器（write_file 等）流式态走通用草稿卡，ACTING 后
  恢复正常专用卡。
