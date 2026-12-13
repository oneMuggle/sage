# Todo 生命周期与完成闸门（每轮注入 + 收尾提醒）

> 2026-12-13 · 分支 `feat/orchestration-p2k-todo-lifecycle` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）任务规划缺口两项（P0）：

1. **压缩后无 todo/plan 重注入**：`compaction.py` 与请求装配路径零 todo 逻辑——会话内
   `todo_write` 清单（`backend/tools/todo_state.py`，按 session 隔离且 write-through
   `session_todos` 表）在 LLM 压缩后从模型视野消失，只会看到压缩摘要。
2. **完成声明闸门缺失**：模型在清单仍有 pending/in_progress 项时直接收尾无人提醒；
   现有 `verification_nudge` 只覆盖"全部 completed 且无验证词"。

目标（保守、非硬阻断，全部可开关回滚）：

- **每轮待办注入**：请求装配时把当前清单的 **pending/in_progress** 项（hermes
  `format_for_injection` 口径）作为尾部 system 块注入——尾部块每轮重新生成、
  不参与头部前缀缓存，天然覆盖"压缩后重注入"场景；无未完成项则不注入。
- **完成闸门（一次性提醒）**：`run_loop` 中若 **本 run 调用过 `todo_write`** 且清单
  仍有未完成项，模型给出最终答案（无 tool_calls）时注入一条 system 提醒并继续一轮；
  每 run 至多一次，绝不死循环、绝不硬阻断。
- 陈旧节奏提醒（deepseek 64 步 / minimax 15 轮）**本批不做**，列为后续（见 §风险）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/chat/todo_context.py`（新） | `build_todo_block(todos)`（过滤 completed、≤20 条、≤1200 字符、含收尾提示句）；`build_todo_context(session_id)`（读 `get_todo_store`，fail-open，`SAGE_TODO_CONTEXT` 默认开）；`build_todo_gate_reminder(session_id)`（≤10 条，`SAGE_TODO_GATE` 默认开） |
| `backend/api/legacy_routes.py` | `dynamic_context_parts` 尾部追加 `<current-todos>` 块（与 M3/M6/指令公告同渠道） |
| `backend/core/legacy/agent.py` | `run_loop` 跟踪本 run 是否用过 `todo_write`；最终答案分支一次性注入闸门提醒并 continue |
| `backend/tests/unit/chat/test_todo_context.py`（新） | 过滤/上限/空清单/开关/失败回退 |
| `backend/tests/unit/test_agent_run_loop.py` | 闸门：用过 todo_write + 有未完成项 → 请求第二次响应；无 todo_write / 全完成 / 第二次答案 → 不再提醒 |

## 技术方案

1. **注入块**：
   ```
   <current-todos>
   本会话任务清单（todo_write）仍有 N 项未完成：
   - [ ] 项目 A（进行中）
   - [ ] 项目 B
   收尾前请完成上述项，或在回复中说明哪些项不再需要。
   </current-todos>
   ```
   只列 open 项（in_progress 附"（进行中）"），完成项不注入；块随 trailing system
   每轮重建，压缩后仍然存在（无需改压缩链路）。
2. **闸门**：`agent.run_loop` 新增 `_todo_gate_nudged` / `_todo_write_used` 两个局部
   状态；工具执行处记录 `todo_write` 命中；最终答案分支在 append assistant 消息后，
   若条件满足且 `build_todo_gate_reminder` 返回非空 → append system 提醒、置位并
   `continue`（消耗一次迭代预算；下一次最终答案照常 DONE）。
3. **开关**：`SAGE_TODO_CONTEXT=0` 关闭注入，`SAGE_TODO_GATE=0` 关闭闸门；均 fail-open
   （读 store 异常 → 与无清单等价）。

## 实施步骤

- [x] 步骤 1：`todo_context` 模块 + 单测（过滤/上限/开关/fail-open）
- [x] 步骤 2：`legacy_routes` 尾部注入接线
- [x] 步骤 3：`run_loop` 闸门 + run_loop 单测（触发一次/只一次/不误触发）
- [x] 步骤 4：定向回归（todo/run_loop/请求装配相关 188+）+ ruff / py38 / 架构门禁
- [ ] 步骤 5：技术归档（§213）；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 6：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **误报**：用户旧会话残留清单可能引发一次收尾提醒；闸门限定"本 run 调用过
  `todo_write`"，避免对无计划会话打扰。
- **迭代预算**：闸门消耗一次迭代；在 `max_iterations` 极小时可能挤掉最后一次真实
  调用——提醒本身已包含清单，最坏情况可接受；且每 run 至多一次。
- **后续**：陈旧节奏提醒（长 run 每 N 轮提醒更新清单）、压缩时把清单快照写入摘要
  小节（当前尾部注入已覆盖可见性，摘要写入可另批评估）。
