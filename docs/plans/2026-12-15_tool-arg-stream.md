# 工具参数流式化（streaming tool args，P2-O）

> 2026-12-15 · 分支 `feat/orchestration-p2o-tool-arg-stream` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）批次 B 的"调用展示"体验项（对标 OpenCode `Tool.input.delta` /
OpenClaw `input_delta` / deepseek-harness `tool-call-delta` / pi `updateArgs`）：

- 后端 `StreamToolCallAggregator` 已消费流里的 `delta.tool_calls` arguments 增量
  （`backend/core/legacy/llm_client.py`），但只在响应结束后由 `ACTING` 事件一次性
  出卡；长参数工具（write_file / office / 浏览器脚本）生成参数期间 UI 完全空白；
- 目标：参数边生成边出卡（草稿卡 + 参数逐字追加），`ACTING` 到达后无缝切换为
  正式工具卡。不改动工具执行与持久化契约（草稿永不落库）。

1. **LLM 流层**：`_chat_stream_events_raw` 新增事件 `("tool_call_delta", payload)`，
   `payload = {index, id, name, arguments_delta}`（`StreamToolCallAggregator.feed`
   返回每块增量）。
2. **Agent 层**：`AgentState.TOOL_CALL_DELTA = "tool_call_delta"` + `AgentEvent.tool_call_delta`
   字段（`to_dict` 透传）；`run_loop` 流式分支转 `AgentEvent`——`legacy_routes` 的
   `else` 分支自动转发，无需新增接线。
3. **前端**：`chatStreamStore` 新增草稿切片 `streamingToolDrafts` 与三个动作
   （`appendToolCallArgsDelta` / `consumeToolCallDraft` / `clearToolCallDrafts`）；
   `chatStreamRuntime` 消费 `tool_call_delta`，`acting` 到达时消费对应草稿；
   `useChat` 流式 overlay 把草稿转为 `ToolCall`（`streamingArgs` 标记）附加渲染；
   `GenericToolCard` 渲染原始参数流式预览；`step_done` / `finishStream` /
   `startStream` 清理草稿。
4. **安全/回放**：流式已下发 `tool_call_delta` 之后失败不得重放（`nothing_yielded`
   纳入工具增量，同 `content_delta` 语义）；`llm_record_replay` 支持录制/回放该事件。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/core/legacy/llm_client.py` | 新事件 `tool_call_delta`；`StreamToolCallAggregator.feed` 返回增量列表；`nothing_yielded` 计入工具增量 |
| `backend/core/legacy/agent_state.py` | `AgentState.TOOL_CALL_DELTA` + `AgentEvent.tool_call_delta`（`to_dict` 透传） |
| `backend/core/legacy/agent.py` | `run_loop` 流式分支转发 `tool_call_delta` → `AgentEvent` |
| `backend/core/legacy/llm_record_replay.py` | 录制/回放 `tool_call_delta` 行 |
| `src/shared/api/types/chatAndEventTypes.ts` | `AgentState` 增 `'tool_call_delta'`；`AgentEvent.tool_call_delta` 载荷类型 |
| `src/shared/api/llmStream.ts` | `AgentState` 联合同步 `'tool_call_delta'` |
| `src/shared/lib/store.ts` | `ToolCall.streamingArgs?: string`（草稿标记，临时字段） |
| `src/shared/lib/agentStateMapping.ts` | 两处 exhaustive switch 补 `tool_call_delta`（text=null；phase=Wrench/生成参数） |
| `src/features/send-message/chatStreamStore.ts` | `streamingToolDrafts` 切片 + 3 动作；`startStream` / `finalizeStep` / `clearSession` 重置 |
| `src/features/send-message/chatStreamRuntime.ts` | `tool_call_delta` → `appendToolCallArgsDelta`；`acting` → `consumeToolCallDraft`（按 id 优先、name 兜底） |
| `src/features/send-message/useChat.ts` | 流式 overlay 合并草稿（`draftsToToolCalls`）；`finishStream` 清草稿 |
| `src/widgets/chat/GenericToolCard.tsx` | `streamingArgs` 预览块（等宽、行数限高、只保留尾部） |
| `src/widgets/chat/Message.tsx` | 草稿跳过专用渲染器 → 走通用卡 |
| 测试 | 后端 `test_llm_stream_tool_calling.py` 扩展；前端新增 store/runtime 草稿用例 + 卡片渲染用例 + mapping 断言 |
| 文档 | `docs/technical/XXX-tool-arg-stream.md` + README 索引（编号按合并时最新） |

## 技术方案

### 后端

- `StreamToolCallAggregator.feed` 返回 `List[Dict[str, Any]]`（既有调用方忽略返回值，
  向后兼容）：每处理一条合法 delta（arguments 有增量 / 首次带 id 或 name）产出一条
  `{"index": int, "id": slot["id"] or "", "name": slot["name"] or "", "arguments_delta": piece}`；
  非法形状仍静默跳过。`build()` 不变。
- `_chat_stream_events_raw`：`tool_calls` 分支把 feed 返回值逐条 `yield ("tool_call_delta", d)`
  并更新 `first_token_at`；新增 `saw_tool_delta` 计入 `nothing_yielded`（增量后失败直接
  向上抛，不再重试/回退重放）；回退/重试重置段同步清零。
- `agent_state.AgentEvent.tool_call_delta: Optional[Dict[str, Any]]`，`__post_init__`
  非 dict 归一 None；`to_dict` 输出 `"tool_call_delta"`。
- `agent.run_loop` 流式分支：`elif evt_kind == "tool_call_delta": yield AgentEvent(
  state=AgentState.TOOL_CALL_DELTA, iteration=i, tool_call_delta=payload,
  agent_id=self.agent_id)`。
- `legacy_routes` 既有 `else: await queue.put(evt.to_dict())` 自动透传，无需改。
- `llm_record_replay`：录制 `{"kind":"tool_call_delta","delta":{...}}`；回放还原为
  `("tool_call_delta", dict)`。

### 前端

- 草稿模型（`chatStreamStore.ts`）：
  ```ts
  interface StreamingToolDraft {
    key: string;        // `${iteration}:${index}`
    iteration: number; index: number;
    id: string; name: string;
    argsTail: string;   // 仅保留尾部（≤2000 字符，供预览）
    argsLength: number; // 累计字符数（展示 "已生成 N 字符"）
    updatedAt: number;
  }
  ```
  `appendToolCallArgsDelta(sessionId, {iteration, index, id, name, arguments_delta})`：
  按 `key` upsert，id/name 只增补不覆盖；`argsTail` 追加后截尾。`consumeToolCallDraft
  (sessionId, {iteration, id, name})`：按 (iteration, id) 精确匹配优先，否则同 iteration
  内 name 匹配（空名草稿兜底），移除一条。`clearToolCallDrafts(sessionId)` 清空。
- `chatStreamRuntime.applyTransparencyAndToolEvents`：`tool_call_delta` 校验载荷形状
  （index 数字 / 字段类型）后调用 `appendToolCallArgsDelta`；`acting` 分支先
  `consumeToolCallDraft` 再走既有 `appendOrUpdateToolCall`。
- `useChat`：derivedMessages overlay 把 `streamingToolDrafts` 转
  `ToolCall { id: draft.id || \`draft:${key}\`, name: draft.name || '…', args: {},
  streamingArgs: 预览文本 }` 追加在 `streamingToolCalls` 之后；`finishStream` /
  `step_done`（`finalizeStep`）清草稿 —— 草稿永不进 `messages.tool_calls` 持久化。
- 展示：`Message.tsx` 对 `streamingArgs !== undefined` 的条目跳过专用渲染器；
  `GenericToolCard` 在 `streamingArgs` 非空且无 result 时渲染预览块（等宽、尾部
  240 字符、限高、`data-testid="tool-streaming-args"`）。`toolStatus.inferToolStatus`
  因 `result === undefined` 自然显示 running spinner。
- `agentStateMapping.ts` 两处 switch：text 返回 null（不覆盖占位/正文）；
  phase 返回 `{ iconName: 'Wrench', label: '生成参数' }`。
- 兼容：旧后端不发 `tool_call_delta` → 无草稿、行为与现状一致。

## 实施步骤

- [ ] 步骤 1：后端事件 + aggregator 增量 + `nothing_yielded` 防护 + record/replay + 后端单测
- [ ] 步骤 2：前端类型 / store 草稿切片与动作 / runtime 分发与 consume / useChat overlay 与清理
- [ ] 步骤 3：UI（GenericToolCard 预览、Message 草稿路由、agentStateMapping）+ 前端单测
- [ ] 步骤 4：定向回归 + ruff / py38 / tsc / 架构门禁 + 独立代码审查与修复
- [ ] 步骤 5：技术章节归档；PR（main）→ cherry-pick win7 → 双合并；删除本计划；记忆更新

## 风险与依赖

- **大参数内存/渲染**：草稿只留尾部文本 + 累计长度，预览限高；避免每个 delta 触发
  大字符串重渲染（store 仅 tail 更新）。
- **重试/回退**：已下发工具增量后流失败不再重放（与 `content_delta` 同一语义），
  否则草稿重复拼接。
- **不做的事**：子代理 transcript 流式化（`task.step.output_delta`）属 P0-2 另项；
  专用渲染器（write_file 等）流式态仍走通用草稿卡，acting 后恢复正常专用卡。
- **并行在途**：P2-N（澄清账本）由另一会话实施中；本项技术章节编号在合并时按
  实际最新可用编号调整（预计 main §216 / win7 §219）。
