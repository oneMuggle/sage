# 跨轮工具轨迹回放（上下文丢失修复）

> 日期：2026-12-25
> 分支：`feat/context-tool-trace-replay`
> 状态：实施完成（待合并；合并后按规范删除本计划、内容已并入 185 §8.22）

## 背景与目标

### 背景

`/chat/stream` 每轮请求重建持久化历史（`backend/chat/history_context.py:78`
`db_rows_to_history` / `backend/chat/event_projection.py:144` `events_to_history`，
两者有 parity 契约）时：

- 只保留 user / assistant 的**纯文本**消息；
- 带 `tool_calls` 的 assistant 行（ReAct 工具步骤）整体跳过（注释口径：
  "裸 ReAct 中间态，重放进请求缺 tool 结果配对会被 API 拒绝"）。

一次 run 内的工具步骤（assistant.tool_calls + 结果）只存在于本轮内存循环里，
下一轮请求不可见。正常收尾时靠模型最终文本回复兜底；**中途失败**
（`tool_budget_exceeded` / 中断 / 取消）则完全失忆。

实证会话 `ba560f66`（2026-12-25 08:27）：`agent run_loop failed:
tool_budget_exceeded (limit=100)`，无最终文本 → 用户发「继续」→ 新轮
`history` 只有 911 tokens（此前历史纯文本回复），该 run 100 次 bash 调用的
执行痕迹全部不可见。

对标 `/home/fz/project/agent` 全部 8 个参考实现（deepseek-harness / opencode /
ZCode / hermes-agent / pi / minimax-code / claw-code / openclaw）：**工具轨迹
一律全量持久化并跨轮回放**，增长交给压缩/裁剪层治理。Sage 是唯一在轮边界
丢弃工具轨迹的实现。

### 关键勘察事实（简化实施）

工具结果**其实已经持久化**：producer 在 OBSERVING 事件把结果回填进
`accumulated_tool_calls`（`backend/api/legacy_routes.py:3026-3032`），STEP_DONE
时整行落盘为 assistant 消息的 `tool_calls` JSON（`[{id, name, args, result}]`），
`session_events.message.appended` 同 payload 双写。

→ **原方案 P0-1（持久化工具轨迹）取消**，不需要新增存储/新事件类型；
只差"投影回放"一步。

### 目标

1. 跨轮历史投影把带 `tool_calls` 的 assistant 步骤行展开为 OpenAI 兼容的
   `assistant(tool_calls)` + `role="tool"` 消息序列（与 run 内消息形态一致）。
2. 表投影与事件投影同步修改，输出逐条一致（parity 契约）。
3. 单个工具结果回放按字符上限截断（默认 2000，头 75% + 尾 25% + 截断标记）。
4. env 总开关：默认开启；`SAGE_REPLAY_TOOL_STEPS=0` 回滚旧行为（跳过）。
5. 未配对调用（无 result）丢弃；行内无任何配对调用时退化为纯文本（content
   非空）或跳过；非法 JSON / 异常形状一律不抛错。
6. 既有安全网保持有效：`truncate_history` 的 `find_balanced_cut` 配对平衡切点、
   `apply_turn_limit`、压缩阈值估算（`estimate_messages_tokens` 已计入
   tool_calls JSON）。

## 涉及的文件与模块

| 层 | 文件 |
| --- | --- |
| 新增 | `backend/chat/tool_trace_replay.py` |
| 投影 | `backend/chat/history_context.py`（`db_rows_to_history`） |
| 投影 | `backend/chat/event_projection.py`（`events_to_history`） |
| 测试（新增） | `backend/tests/unit/test_tool_trace_replay.py` |
| 测试（契约更新） | `backend/tests/unit/test_history_context.py`、`backend/tests/unit/test_event_projection.py` |
| 文档 | `docs/technical/185-context-management-optimization.md`（§8.22） |

## 技术方案

### 1. `backend/chat/tool_trace_replay.py`（新模块）

- `replay_tool_steps_enabled() -> bool`：`SAGE_REPLAY_TOOL_STEPS`，默认开；
  `0/false/off/no` 关闭。
- `resolve_replay_tool_result_chars() -> int`：`SAGE_REPLAY_TOOL_RESULT_CHARS`，
  默认 2000；非法回退默认；`<=0` = 不截断；正值下限 100。
- `replay_tool_step(content, raw_tool_calls, *, max_result_chars=None) -> List[dict]`：
  1. 解析 `tool_calls`（JSON 字符串 / list；兼容 Sage 现行
     `{id, name, args, result}` 与 OpenAI 风格 `{id, function:{name, arguments}}`）；
  2. 无 result 的调用丢弃（OpenAI 兼容端点要求每个 call 都有对应结果）；
  3. 无任何配对调用 → `content` 非空则退化为普通 assistant 文本，否则跳过；
  4. 有配对调用 → 输出
     `[{"role":"assistant","content":content,"tool_calls":[{id,type,function:{name,arguments}}]},
       {"role":"tool","tool_call_id":id,"content":截断(result)}, ...]`；
     `arguments` 序列化为 JSON 字符串（与 run 内 `LLMToolCall.arguments` 形态一致）。
- 截断：`len(result) > cap` 时保留头 75% + 尾 25% + 标记
  `…[工具结果已截断：原长 N 字符]…`。
- 失败语义：任何解析失败/异常形状返回空/退化，绝不抛错（历史注入 best-effort）。

### 2. `db_rows_to_history` 接入

`tool_calls` 非空的行：开关开 → `history.extend(replay_tool_step(content, tool_calls, ...))`；
开关关或展开为空 → 保持现状跳过。仍遵守 segment 切片 / `compacted_at` 跳过 /
user 连续去重（assistant 消息打断去重连续性）。

### 3. `events_to_history` 接入

对称：`payload.get("tool_calls")` 非空时同逻辑展开（payload 的 `tool_calls` 为
JSON 字符串）。parity 测试守门两边输出一致。

### 4. 安全网核对

- `truncate_history` → `find_balanced_cut`：回放消息的 `tool_calls[].id` 与
  `tool_call_id` 同源，id 精确配对可用；切点自动回退到配对平衡位置。
- `estimate_messages_tokens`：已计入 dict 消息 `tool_calls` 字段与 tool 行 content。
- `context_breakdown` / `token_meter`：已有 `history_tool` 分类与 tool 角色处理。
- `apply_turn_limit`：以 user 消息为界，工具轨迹随所属轮整体保留/丢弃。

### 5. 不在本批范围（后续）

- P1-2 按龄降级（旧轨迹逐轮压缩/清除，对齐 ZCode microcompact）：当前用
  统一字符上限近似，后续可按轮龄分级。
- P2 附件跨轮引用（turn-scoped 附件落盘 + 路径引用）。
- 失败轮确定性收尾摘要：回放上线后失败轮步骤已在库中、下轮自动回放，
  独立收尾摘要降级为可选项。

## 实施步骤

- [x] 步骤 1：新增 `tool_trace_replay.py`（解析/展开/截断/env）
- [x] 步骤 2：`db_rows_to_history` 接入回放
- [x] 步骤 3：`events_to_history` 接入回放（parity）
- [x] 步骤 4：单测 + parity 测试更新 + 相关回归（unit/chat、integration）
- [x] 步骤 5：文档更新（technical/185 §8.22）

## 风险评估与依赖

- **prompt 成本**：回放把上一 run 工具结果带入下一轮（会话实测 217 条结果
  总 25.3 万字符，中位 335，最大 1.3 万）；默认 2000 字上限截断后由
  `truncate_history` 预算兜底（1M 窗口 ≈ 983k / 128K 窗口 ≈ 112k tokens）。
- **回滚**：`SAGE_REPLAY_TOOL_STEPS=0` 逐字节恢复旧投影（单测锁定）。
- **旧数据兼容**：无 result 的老格式行（如裸 `[{"id":"t1"}]`）退化行为；
  存量会话无需迁移。
- **配对合法性**：回放侧丢弃未配对调用 + `find_balanced_cut` 双重保证；
  不会产出 API 400 的结构非法请求。
- **对拍/棘轮**：改动文件均未在 `architecture-baseline.json` 中；新模块远低于
  800 行上限。win7 后续 cherry-pick（py3.8 语法兼容，本批仅 main）。
