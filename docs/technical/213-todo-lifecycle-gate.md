# Todo 生命周期与完成闸门：每轮未完成项注入 + 收尾提醒

> 2026-12-13 · 第五轮对标（round5）任务规划缺口 P0 项的落地。

## 1. 背景

会话内 `todo_write` 清单（`backend/tools/todo_state.py`，按 session 隔离并
write-through `session_todos` 表）此前对模型可见性有两个缺口：

1. **压缩后不可见**：压缩链路与请求装配零 todo 逻辑，LLM 压缩后模型只看到
   摘要，清单消失。
2. **收尾无闸门**：清单仍有 pending/in_progress 项时模型可直接收尾；既有
   `verification_nudge` 只覆盖"全部 completed 且无验证词"。

## 2. 每轮未完成项注入（`backend/chat/todo_context.py`）

请求装配时把清单的 **pending/in_progress** 项（完成项不注入）作为尾部 system
块追加进 `dynamic_context_parts`：

```
<current-todos>
本会话任务清单（todo_write）仍有 2 项未完成：
- [ ] 分析代码（进行中）
- [ ] 写测试
收尾前请完成上述项，或在回复中说明哪些项不再需要。
</current-todos>
```

- 尾部块每轮重建、不参与头部前缀缓存——**LLM 压缩后清单依然可见**（尾部
  在压缩摘要之后注入，无需改压缩链路）。
- 上限：20 条 / 1200 字符（超出以"另有 N 项未列出"概括）。
- 读 store 失败、无清单、全部完成 → 不注入（fail-open）。
- 开关 `SAGE_TODO_CONTEXT=0` 关闭。

## 3. 完成闸门（`SageAgent.run_loop` 一次性提醒）

「提醒而非硬阻断」（minimax task-completion-reminder / hermes turn_stop_gates 口径）：

- 仅当**本 run 调用过 `todo_write`**（`_tools_used_names` 含 `todo_write`）且清单
  仍有未完成项时，在模型给出最终答案（无 tool_calls）后注入一条 system 提醒
  （列出未完成项 + "若确已完成请说明处理方式，否则继续完成"），并 `continue`
  一轮让模型继续；
- **每 run 至多一次**（`_todo_gate_nudged`），下一次最终答案照常 DONE——不会
  死循环、不会硬阻断；
- 闸门读取异常、`SAGE_TODO_GATE=0` 或清单已无未完成项 → 直接放行。

## 4. 测试

- `test_todo_context`：过滤 completed、in_progress 标记、20 条/1200 字符上限、
  空清单、env 开关、store 异常 fail-open、闸门提醒 10 条上限。
- `test_agent_run_loop` 闸门四例：用过 todo_write + 有未完成项 → 3 次 LLM 调用
  （提醒后继续）；未用 todo_write → 1 次；全部 completed → 2 次；`SAGE_TODO_GATE=0`
  → 2 次（回退无闸门）。
- 定向回归：todo/run_loop/请求装配相关共 188+ 用例通过；ruff / py38 扫描 0 违规；
  架构棘轮按协议更新（legacy_routes 3640 / agent 4838 / run_loop 测试 1681）。

## 5. 风险与后续

- 闸门限定"本 run 用过 todo_write"，避免旧会话残留清单打扰纯问答回合；
  旧清单在下一次 todo_write 或自然结束前仍会以尾部块形式提醒模型。
- 闸门消耗一次迭代预算；提醒文本自带清单，最坏情况（极度受限的
  `max_iterations`）仍可接受。
- **后续（未做）**：长 run 陈旧节奏提醒（每 N 轮提醒更新清单）、压缩摘要
  内嵌清单快照（当前尾部注入已覆盖可见性）。
