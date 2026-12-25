# Agent 会话能力优化·第二轮（续接摘要 / 已完成 todo / office_read 提示 / 子代理超时转后台）

> 日期：2026-12-25
> 分支：`feat/agent-session-followups`
> 状态：实施完成（待合并）
> 前置：`docs/plans/2026-12-25_agent-session-optimization.md`（M1–M5 已合并 main #4016 `4cefb3d5d`）

## 背景与目标

第一轮（M1–M5）落地后，方案文档仍列 5 项「后续项」。本期实施其中 4 项，工具面
裁剪/延迟加载单独推迟（理由见文末）：

| 项 | 目标 | 对标（`/home/fz/project/agent`） |
| --- | --- | --- |
| **M6** 会话续接摘要（resume digest）+ 中断感知 | 新回合自动注入「用户最近指令 / 上次运行是否中断（应用重启/失败原因/已执行步数）/ 最近修改的文件路径」，用户说「继续」或中断后模型可直接续接，不必反复重探索工作区 | 第一轮方案已列：hermes summary anchor index、openclaw summary checkpoint、pi `<modified-files>` |
| **M7** 已完成 todo 摘要注入 | `session_todos` 全部完成时，尾部注入已完成清单一行摘要（当前只注入 pending/in_progress，完成项完全不注入 →「继续」回合模型重造计划） | hermes `_fold_todo_snapshot` |
| **M8** `office_read` 错误可操作 | `document_not_found` 报错附带「先调用 office_list 获取 doc_id」提示（真实会话曾传 `doc_id: "none"` 猜 id） | hermes 结构化 tool_error 契约 |
| **M9** 子代理超时自动转后台 | `agent` 工具同步等待超时后**不再取消**，转入后台继续跑；完成后走既有「后台子代理完成」通知/交付账本通道。无活跃流等条件不满足时回退原「取消 + 失败」行为 | openclaw `sessions_yield` / hermes 后台子代理 |

## 涉及的文件与模块

| 层 | 文件 |
| --- | --- |
| 续接摘要（新） | `backend/chat/resume_digest.py`（替换状态捕获 + digest 组装） |
| 请求装配 | `backend/api/legacy_routes.py`（`update_run_status("running")` 前捕获中断态；尾部动态块注入 digest） |
| 上下文分账 | `backend/chat/context_sources.py`（`<resume-digest>` 计入其它动态块或单独分组） |
| todo 注入 | `backend/chat/todo_context.py`（`build_completed_block` + `build_todo_context` 合并输出） |
| office 工具 | `backend/tools/office_tool.py`（`OfficeReadTool` 错误文案） |
| 子代理超时 | `backend/tools/agent_background.py`（`adopt_timed_out_task`）、`backend/tools/agent_tool.py`（`asyncio.wait(timeout)` + 转后台 / 回退取消） |
| 单测 | 新 `backend/tests/unit/chat/test_resume_digest.py`；`test_todo_context.py`、`test_office_tool.py`、`test_agent_tool_async.py` 追加用例 |

## 技术方案

### M6 会话续接摘要 + 中断感知

**M6.1 中断态捕获**（`resume_digest.capture_run_state(session_id)`）

- 在 `legacy_routes` 调 `update_run_status(session_id, "running")`（会清空
  `last_error`）**之前**读取 `SessionRepository().get(session_id)`：
  `run_status == "failed"` 且有 `last_error` → 返回
  `{"last_error": ..., "run_status": "failed"}`；否则 None。fail-open。

**M6.2 digest 组装**（`resume_digest.build_resume_digest(...)`）

- 输入：`session_id`、`run_state`（M6.1）、可选注入 `messages`（测试）。
- 取最近 60 条消息（`MessageRepository().get_recent_messages`）：
  - 最后一条 **content 非空** 的 user 消息 → `用户最近指令`（截 80 字）；
  - 其后 assistant `tool_calls` 中 `write_file` / `edit_file` / `apply_patch`
    的 `path` / `file_path` → `最近修改的文件`（去重保序，最多 6 个，截断展示）；
  - 该 user 消息之后的 assistant 步数 → `已执行 N 步`（仅中断时展示）。
- **仅当存在强信号**（`run_state` 非空 或 有最近修改文件）才产出块；
  普通问答（无写文件、上轮正常完成）返回 None —— 不增加日常请求噪声。
- 渲染（总长 ≤ 800 字符）：

  ```
  <resume-digest>
  会话续接摘要（自动生成；用户说「继续」或中断后据此接着上次工作，无需重新探索）：
  - 用户最近指令：…
  - 上次运行：未正常收尾（原因：应用重启，运行中断），已执行 N 步
  - 最近修改的文件：/abs/a.md、/abs/b.py（可用 read_file 复核现状）
  </resume-digest>
  ```
- 开关 `SAGE_RESUME_DIGEST=0` 关闭；任何异常 → None（fail-open）。

**M6.3 注入**（`legacy_routes`）

- producer 开头（`update_run_status` 前）捕获 `_resume_run_state`；在 todo 上下文
  注入点附近追加 `build_resume_digest(data.session_id, _resume_run_state)` 到
  `dynamic_context_parts`。
- `context_sources.SOURCE_MARKERS` 增加 `<resume-digest>` 映射（不进入可追溯来源
  清单，归 other_dynamic 分账亦可）。

### M7 已完成 todo 摘要

- `todo_context.build_completed_block(todos)`：收集 `status == "completed"` 条目，
  取最近 `MAX_COMPLETED_ITEMS = 8` 条（每条截 60 字），渲染：

  ```
  <completed-todos>
  本会话已完成 N 项待办（按完成顺序，列最近 K 项）：A；B；C
  如用户说「继续」，从最后完成项之后接着做，并先复核已完成产出。
  </completed-todos>
  ```

  块总长 ≤ `MAX_BLOCK_CHARS`；无完成项 → None。
- `build_todo_context(session_id)` 改为 `[build_todo_block, build_completed_block]`
  非空块 `"\n".join`；`build_todo_block` / `build_todo_gate_reminder` 语义不变
  （既有「完成项不注入 current-todos / gate」测试保持绿）。

### M8 `office_read` 错误可操作

- `OfficeReadTool.execute`：`code == "document_not_found"` 时返回
  `"document_not_found: 未找到该 doc_id（或会话工作区绑定已失效）；请先调用 office_list 获取当前会话可用的 doc_id 后重试"`。
- 未知 doc_id 与 stale generation 仍是同一文案（既有「不可区分」安全语义保持）。

### M9 子代理超时自动转后台

**M9.1 `agent_tool.execute_async`**

- `asyncio.wait_for(coro, timeout)` 改为 `task = asyncio.ensure_future(coro)` +
  `asyncio.wait({task}, timeout=SUBAGENT_TIMEOUT_S)`：
  - `done` → `task.result()`（原路径，异常照旧落入 `except Exception`）；
  - 外层被取消（用户 Stop）→ `task.cancel()` 后重新抛出；
  - 超时 → 调 `agent_background.adopt_timed_out_task(...)`：
    - 成功转入后台：返回 `ToolResult(success=True, content={"status": "running",
      "adopted_from_timeout": True, "lane_id": ..., "partial": trace, "message": …})`
      —— lane/task 保持 RUNNING，不标失败；
    - 不可转入（无活跃流/无主 agent/后台配额满/闲时轮）→ `task.cancel()` 并
      抛 `asyncio.TimeoutError` 走原「取消 + lane FAILED」路径（测试/无流调用方
      行为不变）。
- 把 lane/task/emitter 的终态收尾抽成局部 `_finalize_run(answer, error)`，
  正常路径与后台回调共用。

**M9.2 `agent_background.adopt_timed_out_task`**

- 语义对齐 `start_background` 的前置检查：`is_off_peak_turn()` 拒绝、
  `resolve_main_agent(resolver, stream_id)`、`MAX_BACKGROUND_AGENTS_PER_STREAM`。
- 登记 `_BACKGROUND_TASKS[handle_id] = task` 与 `_BACKGROUND_COUNTS[stream_id] += 1`。
- `task.add_done_callback`：取 `(answer, error)`（CancelledError → cancelled 通道；
  其它异常 → error）→ `finalize(answer, error)` → 记账到 `agent_deliveries`
  （write-ahead，同 `_run_background`）→ `_notify_main_agent`
  「【后台子代理完成】任务：… 结果：…」/「【后台子代理失败】…」→ 回收句柄与计数。
- 不注册 JobRegistry（任务已在进行中，`register(starter=…)` 语义不匹配；句柄与
  交付账本仍可观测——记为已知差异）。

## 实施步骤

- [x] M6.1 `capture_run_state` + 单测
- [x] M6.2 `build_resume_digest` + 单测（信号门控 / 文件路径提取 / 长度上限 / env 关闭）
- [x] M6.3 legacy_routes 捕获与注入（`<resume-digest>` 与 `<current-todos>` 同归 other_dynamic，未改 `context_sources` 标记表）
- [x] M7 `build_completed_block` + `build_todo_context` 合并 + 单测
- [x] M8 office_read 错误文案 + 测试
- [x] M9.1/M9.2 超时转后台 + 单测（adopted / 回退取消 / 完成通知）
- [x] 回归：相关单测 144 + 集成 38 passed；ruff / import-linter / architecture-check / silent-exception 全通过

## 风险评估与依赖

- **M6 注入位置**：`update_run_status("running")` 会清 `last_error`，必须在其前
  捕获；捕获失败仅丢提示（fail-open）。
- **M9 语义变化**：有活跃流的真实聊天里超时不再立刻失败，而是返回
  `status=running` 的句柄并在完成后异步通知 —— 模型收到的是「已转后台」，
  需要其勿重复派发（消息文案已说明）。无流场景（单测/离线）保持旧行为。
- **M9 取消语义**：主流程 Stop 时对等待中的 `asyncio.wait` 做 `task.cancel()`
  传播；已转入后台的任务由既有 `_BACKGROUND_TASKS` 登记可被
  `reset_background_state` 统一取消。
- **M7** 既有测试 `build_todo_block([completed]) is None` 不变（完成摘要走独立块）。

## 不在本期（继续推迟）

- **工具面按会话裁剪 / 延迟加载**（33–38k tokens/请求的工具 schema）：涉及
  HarnessConfig 预设选择、prompt 前缀缓存稳定性与模型工具选择行为，改动面大，
  需单独评估与灰度；且 M4 的 spill 指针与 M2 的附件路径已先消化了「上下文
  丢失 → 重探索」中最贵的部分。
