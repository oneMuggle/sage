# 后端 chat 流 NDJSON 合批：24ms 窗口 / 4KB 上限 / barrier

> 2026-12-25 新增（§246 后续路线第 4 项「后端/relay 层合批」）。main / win7
> 对应 PR 同内容。

## 一、问题与目标

§246 P0 在渲染层做了 50ms 增量合批（`streamDeltaCoalescer`），但**后端 → 中继
→ 渲染层**链路仍是每 token chunk 一条事件：`agent.run_loop` 每个
`content_delta` / `reasoning_delta` / `tool_call_delta` 入队一次，
`GET /api/v1/chat/stream/{id}` 的 `event_generator` 每条 `yield _ndjson(event)`
→ HTTP chunk 一行 NDJSON → Electron relay（`electron/relay.ts`
`relayChatStream`）逐行 `webContents.send` 一次 IPC。长回答数千 chunk = 数千
NDJSON 行 + IPC 消息（Win7 软件合成下主进程/渲染进程 IPC 成本被放大）。

目标：在后端 attach 生成器出口把连续 delta 合并成更少事件（24ms 窗口 /
4KB 上限 / barrier），**事件形状不变**（仅 content/reasoning 等字段拼接），
渲染层零改动；与逐条投递语义等价。

## 二、模块与接口（`backend/api/chat_stream_batching.py`，新建）

- 常量：`CHAT_STREAM_BATCH_WINDOW_MS = 24`（16–30ms 区间中值；ZCode 16ms /
  openclaw 30ms）、`CHAT_STREAM_BATCH_MAX_CHARS = 4096`、
  `CHAT_STREAM_ATTACH_IDLE_TIMEOUT_S = 1.0`。
- `delta_payload_chars(event)`：单事件增量载荷字符数（content / reasoning /
  tool_call_delta.arguments_delta）。
- `merge_delta_event(prev, nxt)` → 合并后事件（**不修改输入**）或 `None`：
  - 仅 `content_delta` / `reasoning_delta` / `reasoning` / `tool_call_delta`；
  - 先校验结构键完全一致（去掉增量载荷字段后键集合与值逐项相等——不同
    iteration / step_index / agent_id / 额外键 → `None` barrier）；
  - content_delta 拼 `content`；reasoning_delta / reasoning 拼 `reasoning`
    （后端 `REASONING` 状态只在无流式增量的兜底路径整段发一次，每轮至多
    一条，拼接语义与渲染端 append 一致）；
  - `tool_call_delta`：同 `index` 合并，`arguments_delta` 拼接，`id` / `name`
    只在缺失侧增补（对齐渲染端 `applyToolCallArgsDelta` 的 `existing.id || id`
    语义）；其它嵌套键（如 `agentId`）不一致 → `None`。
- `iter_batched_events(queue, is_producer_done, *, window_ms, max_chars,
idle_timeout_s, sentinel)` 异步生成器：
  - 窗口从首条 delta 起算（`deadline = loop.time() + window_ms/1000`）；窗口内
    可合并 delta 累积；累积载荷 ≥ `max_chars` 立即 flush；
  - 不可合并 / 非 delta 事件：先 flush 待发缓冲（**barrier**）再处理当前事件；
    **当前事件若是合法增量则作为下一批首条**（避免它后面的同形增量被屏障
    挡在批次外逐条发出）；
  - `sentinel`（`is` 比较）：flush 待发增量后结束迭代（不 yield）；
  - 无待发增量且 queue 空闲 `idle_timeout_s`：`is_producer_done()` 为真则
    结束（等价原 attach 的 1s 空闲轮询）。
- `backend/api/legacy_chat_routes.py`：`chat_stream_attach` 的 `event_generator`
  改为 `async for event in iter_batched_events(subscriber_queue, lambda:
entry.status in ("done", "failed"), sentinel=SENTINEL): yield _ndjson(event)`。

## 三、语义等价

- **事件顺序**：非增量事件相对顺序与载荷逐项不变；任何非增量 / 不可合并事件
  之前，先前收到的增量必然已经 flush（barrier）—— 渲染端看到的
  content/reasoning 前缀与逐条投递一致。
- **累计值**：同一 (state, iteration, step_index, agent_id) 的连续增量拼接后
  文本等于逐条投递累计；`tool_call_delta` 按渲染端草稿语义（`iteration:index`
  upsert、id/name 只增补、arguments 拼接）折叠结果等价。
- **事件形状**：仍是 `AgentEvent.to_dict()`（`state/iteration/step_index/
content/...`）—— Electron relay、`useChat.onEvent`、重连（reattach）路径
  零改动。
- **收尾**：`done` / `failed` / `suspended` 等非增量事件到达即 barrier flush；
  SENTINEL 前残留增量先 flush；producer 结束且空闲 1s 兜底收敛（同原逻辑）。
- **多 subscriber**：每个 attach 基于各自 subscriber queue 独立合批（
  BroadcastQueue 广播语义不变）；producer / 落库 / 会话持久化路径不改。
- **首字延迟**：首个 delta 最多等待 24ms 窗口（≤ 2 帧）；短回答由
  SENTINEL/barrier 立即 flush，不等窗口。

## 四、测试

- 新增 `backend/tests/unit/test_chat_stream_batching.py`（22）：
  - 纯函数：content / reasoning_delta / reasoning 合并与不可变；结构差异
    barrier（iteration / step_index / agent_id / 额外键 / 跨 state）；非 dict
    与畸形载荷拒绝（含 tool_call_delta 非 str 的 id/name/arguments_delta）；
    tool_call_delta 同 index 合并 + id/name 增补 + 冲突 barrier；
    `delta_payload_chars`；
  - 生成器（预装队列 + 大窗口由 SENTINEL/barrier 确定性触发）：窗口内合并；
    barrier 顺序；iteration 切换 barrier；barrier 后 delta 作为下一批首条；
    `max_chars` 即时 flush（含 tool args 计数）；SENTINEL 立即收尾（不等待
    窗口）；窗口超时在无 SENTINEL 时 flush（`__anext__` + `wait_for` 门控，
    无墙钟阈值）；空串 content_delta 并入后续文本；pending 存在 + producer
    done 无 SENTINEL 时 flush 后收敛；空队列 + producer done 结束；
    tool_call_delta 与 content 交错合并；
  - **语义等价**：固定交错 delta + 非 delta 序列，合批后按渲染端语义折叠
    （累计正文/推理、草稿工具参数、非 delta 事件序列、barrier 时正文与推理
    前缀长度）与原序列逐项一致；相邻批事件不可再合并（最大合批）；事件可
    JSON 序列化。
- 回归：chat stream 相关集成（`test_chat_stream*.py` 等）+ stream 单测共
  106 例全绿（sage-backend py3.10）；新单测在 `sage-backend-py38`（win7
  兼容）全绿；ruff 0 告警；architecture-check 通过。

## 五、范围与边界

- 仅 chat attach NDJSON 流（`/api/v1/chat/stream/{id}`）；orch run events /
  shell stream / wiki 等其它 NDJSON 流事件频率低、语义不同，未纳入。
- Electron relay 未改动（事件仍按行转发；行数已因后端合批减少）。
- 渲染层 §246 P0 的 50ms 合批保留（两回合批互补：后端减事件数，前端减渲染数）。

## 六、评审（code-reviewer）

0 CRITICAL / 0 HIGH / 1 MEDIUM / 3 LOW（APPROVE），全部处理：

- MEDIUM：部分确定性单测用真实时钟窗口（60ms 预装队列 / 250ms sleep 墙钟
  断言）有 CI flake 风险 → 预装队列测试改用 5s 大窗口（由 SENTINEL/barrier
  确定性触发 flush）；窗口超时测试改 `__anext__` + `wait_for` 门控（队列空且
  无 SENTINEL，唯一返回途径即窗口超时）。
- LOW：`tool_call_delta` 畸形载荷类型校验偏松 → 非 str 的 id / name /
  arguments_delta 返回 None（barrier）+ 单测。
- LOW：生成器级 tool_call_delta / max_chars(tool args) / pending+done 无
  SENTINEL / 空串 delta 覆盖缺口 → 各补用例；语义等价模型增推理前缀断言。
- LOW：计划文档步骤回填 / 「随机交错」措辞 → 已修正。
