# Agent 会话能力优化（确认流 / 附件可寻址 / 子代理超时 / 上下文恢复）

> 日期：2026-12-25
> 分支：`feat/agent-session-optimization`
> 状态：实施中

## 背景与目标

对真实会话 `ba560f66-2408-4e97-addb-32797e2f2d5d`（「百年孤独正版获取」，
2026-12-24 ~ 12-25，216 次 LLM 调用 / 21.7M prompt tokens）做复盘后，确认
以下可复现的能力缺口（对标 `/home/fz/project/agent` 下的参考实现）：

| # | 现象（会话实证） | 根因 |
| --- | --- | --- |
| 1 | `web_fetch` 返回 `needs_confirmation` 后回合只能结束等用户点右栏确认；两张确认单（bing/duckduckgo）整晚无人裁决 | `http_site_gate` 只把「需确认」渲染为工具错误：无等待、无超时、无自动恢复；`resolve` 只 grant + set_state，不重放挂起的调用 |
| 2 | 点「本次会话允许」实际是进程级全局放行，且与 browser 通道授权对不上 | `web_tool.py:713` / `download_tool.py:462` 调 `gate_http_url(url, session_id="")` 硬编码空串，`check_site/grant_site` 的会话键是 `""` |
| 3 | `researcher` 子代理 300s 超时、零结果、零步级遥测；`orch_plan_tasks` 留 `created` 孤儿行（全库 199 条） | 子代理白名单含需人工确认的出网工具但无人可确认；超时取消即丢全部进展；`task_registry.mark_running` 从未调用 → `mark_failed/mark_completed` 静默失败 |
| 4 | 粘贴 59,928 字文本后模型用 **91 次 `cat >> … <<'RAWEOF'`** 把全文重新吐出来写盘 | `<attached_document>` 块只有 id/name/type，**没有可读路径**；正文只作当轮 dynamic_context 注入，下一轮（「继续」）即消失 |
| 5 | 140k 上下文触发 microcompact / first-aid 清空旧工具结果后（`[旧工具结果已清除]`），4 个「继续」回合反复重发现工作区（`cat build_docx.py` 3 次、`find /home/fz` 7 次） | 清空哨兵不带 spill 指针，被清内容不可恢复（`SpillStore`/`read_spill` 已存在但 microcompact 未接） |
| 6 | 207/215 次工具调用是 bash，`write_file/edit_file/apply_patch` 0 次 | 工具描述无「文件编辑优先专用工具」引导；模型（deepseek-flash）偏好 heredoc |

**目标**（本期实施 M1–M5，M6 列为后续）：

1. 出网确认流可用：会话归属正确、同域确认单合并、等待窗口内用户放行则当次调用直接继续；子代理无人值守时不再产生无人能确认的挂起确认单。
2. 附件可寻址：当轮 `<attached_document>` 带 `path=`；新增常驻 `<session_attachments>` 清单，跨轮可用 `read_file` 分页回读，无需重抄。
3. 子代理超时可诊断：超时返回部分进展（已执行步数 / 最近工具 / 最后错误）与可操作提示；修 `orch_plan_tasks` 孤儿行。
4. microcompact 清空旧工具结果前先落 SpillStore，哨兵带 `spill://` 指针。
5. 文件工具描述补「大文本/整文件写入优先 write_file，避免 bash heredoc」引导。

参考实现锚点（`/home/fz/project/agent`）：

- `hermes-agent/approval/gateway_wait.py`（`_await_gateway_decision`：阻塞等待 + Event 轮询 + coalesce + 超时 fail-closed）
- `hermes-agent/agent/subagents/spawn.py`（无人值守子代理 deny-by-default 审批回调）
- `openclaw/src/agents/bash-tools.exec-approval-request.ts`（approval-pending 携带 approvalId/expiresAtMs）
- `claw-code/rust/crates/tools/src/lib.rs`（`resolve_attachment` 返回 canonical 绝对路径交给模型）
- `opencode/packages/core/src/tool-output.ts`（截断时全量落盘并回传路径）

## 涉及的文件与模块

| 层 | 文件 |
| --- | --- |
| 确认登记表 | `backend/services/browser_safety.py`（`ConfirmationRegistry`：wait 原语 / coalesce / 决策留存） |
| HTTP 出网闸门 | `backend/tools/http_site_gate.py`（会话归属、等待窗口、子代理无人值守分支、coalesce） |
| 出网工具调用点 | `backend/tools/web_tool.py`、`backend/tools/download_tool.py`（去掉 `session_id=""`） |
| 子代理工具 | `backend/tools/agent_tool.py`（`mark_running`、depth 置位、超时部分进展） |
| 媒体存储 | `backend/services/multimodal/media_store.py`（`resolve_path` 轻量路径解析） |
| 附件上下文 | `backend/api/legacy_routes.py`（`<attached_document path=…>` + 注入 `<session_attachments>` 块） |
| 附件清单（新） | `backend/chat/attachment_manifest.py` |
| 上下文分账 | `backend/chat/context_sources.py`（`<session_attachments>` 计入 attachments 组） |
| 微压缩 | `backend/core/legacy/context_microcompact.py`（清空前 spill + 哨兵前缀判定）、`backend/chat/context_pipeline.py`（传 `session_id`） |
| 工具描述 | `backend/tools/file_tool.py`、`backend/tools/edit_tool.py`（使用引导） |
| 单测 | `backend/tests/unit/test_http_site_gate.py`、`test_browser_safety.py`、`test_agent_tool.py`、`test_context_microcompact.py`、新 `test_attachment_manifest.py` 等 |

## 技术方案

### M1 出网确认流修复

**M1.1 `ConfirmationRegistry` 等待原语**（`browser_safety.py`）

- 新增字段：`_waiters: Dict[str, threading.Event]`、`_decisions: Dict[str, Tuple[str, float]]`（decision, expiry）。
- `create()` 同时登记 `Event`；`resolve()` 在弹出 pending 后记录 decision 并 `Event.set()`
  （事件在锁外置位，避免等待方抢锁死锁）。
- 新增 `wait_for_decision(confirmation_id, timeout) -> Optional[str]`：已裁决立即返回；
  否则 `Event.wait(timeout)`；超时返回 None（pending 保留，可晚些时候裁决）。
- 新增 `find_pending(kind=, domain=, conversation_id=, session_id=)`：查已有待确认项用于合并。
- `_purge` / `reset_session` / `clear` 同步清理 `_waiters` / `_decisions`（清理前先
  `Event.set()` 唤醒等待方，等待方读不到 decision 按超时处理）。

**M1.2 `gate_http_url` 会话归属 + 等待窗口 + coalesce**（`http_site_gate.py`）

- `effective_session = session_id or _current_conversation()`：`check_site` 与
  `registry.create` 都使用它 —— 修掉「会话级授权键为空串 → 进程级全局放行」。
- 子代理无人值守：`current_subagent_depth() > 0` 时**不建 pending**，直接返回
  `SiteGateVerdict(allowed=False, reason="subagent_confirm_required", domain=…)`，
  文案指引主代理回主对话发起（避免 300s 空转）。
- coalesce：`find_pending(kind="site_access", domain=…, conversation_id=…, session_id=…)`
  命中则复用该确认单（并行抓同域只弹一张）。
- 等待窗口：`SAGE_HTTP_GATE_WAIT_SECONDS`（默认 45，0 关闭；仅在有对话上下文
  `_current_conversation()` 时生效——单测/无上下文路径保持同步返回）。
  等待结果：`session`/`always` → `allowed=True`（resolve 路由已 grant_site）；
  `deny` → `reason="denied"`（`gate_error_message` 渲染 `site_denied: …`）；
  超时 → 维持原 `reason="confirm"`。
- `gate_error_message` 新增 `denied` / `subagent_confirm_required` 分支。

**M1.3 调用点去硬编码**（`web_tool.py` / `download_tool.py`）

- `gate_http_url(url, session_id="")` → `gate_http_url(url)`（空串由闸门内部回落上下文）。

### M2 附件可寻址

**M2.1 `MediaStore.resolve_path(media_id) -> Optional[Path]`**

- 不读内容，只按 `<id>.*`（跳 `.meta.json`）rglob 命中第一个文件返回绝对路径。

**M2.2 当轮 `<attached_document>` 加 `path=`**

- `legacy_routes.py` 附件循环：`r37_doc_attrs` 追加 ` path={repr(abs_path)}`（解析失败省略）。

**M2.3 常驻 `<session_attachments>` 清单**（新模块 `backend/chat/attachment_manifest.py`）

- `build_session_attachment_block(session_id, exclude_ids=(), max_items=10, max_chars=1200)`：
  从 `MessageRepository().get_recent_messages(session_id, 200)` 扫 `role=user` 的
  `client_meta.attachments_status`（`status == "ok"`），按时间倒序去重（media_id），
  经 `MediaStore().resolve_path` 附上路径，渲染：

  ```
  <session_attachments>
  本会话历史附件（原始文件可直接读取，无需重抄内容；用 read_file(path, offset, limit) 分页读取）：
  - 粘贴文本.txt id=f8652daa2a60 chars=59928 path=/abs/…
  </session_attachments>
  ```

- 非法/无附件/查询失败 → None（fail-open）。
- `legacy_routes.py` 在附件循环之后 append（`exclude_ids = 本轮已内联注入的 media_id 集合`）。
- `context_sources.py` 的 `SOURCE_MARKERS` 增加 `("attachments", "<session_attachments>", "</session_attachments>")`。

### M3 子代理超时与遥测

**M3.1 修 `orch_plan_tasks` 孤儿行**（`agent_tool.py`）

- `execute`（同步）与 `execute_async` 在建 task 后补 `task_registry.mark_running(task.task_id)`
  （此前从未调用 → `mark_failed/mark_completed` 因状态仍为 CREATED 抛 ValueError 被吞）。

**M3.2 超时部分进展**

- `execute_async` 建 `trace = {"iterations": 0, "tools": [], "last_error": None}`，
  经受探测的 kwarg 透传给 `_run_subagent_async`（兼容窄签名测试桩）。
- 事件循环内：`state == acting` 且 `event.tool_call` → 记 `tool_call.name`（尾 10 条）；
  `observing` 且 `tool_result.is_error` → 记截断 200 字错误；`iteration` 取 max+1。
- 超时分支：error 文案附「已执行 N 步；最近工具：a、b；最后错误：…。可缩小任务重试，
  或用 background=true 改为后台执行」；`ToolResult.content` 增 `"partial": trace`；
  lane FAILED metadata 同步带 partial。

**M3.3 子代理 depth 置位**

- `_run_subagent_async` 进入 `enter_subagent_depth(current + 1)` / finally 退出 ——
  同时修复嵌套派生守卫盲区，并让 M1.2 的「子代理无人值守」可判定。

### M4 microcompact 清空前 spill

- `micro_compact(..., session_id: Optional[str] = None)`：给定时，在把通用白名单条目
  换成 `CLEARED_SENTINEL` 前先 `SpillStore().save(session_id, content, suggested_name=tool)`
  得 locator，哨兵改为 `[旧工具结果已清除，完整内容见 spill://…（可用 read_spill 分页读回）]`；
  保存失败回退裸哨兵（不阻断）。
- 新增前缀常量 `CLEARED_SENTINEL_PREFIX = "[旧工具结果已清除"`，
  `_clearable_indexes` / `_clear_plan` / 去重判定改 `startswith(前缀)`，
  `CLEARED_SENTINEL` 原值保留（无 spill 路径下行为与输出逐字节不变）。
- `context_pipeline._layer_microcompact` 传 `session_id=self.session_id`。

### M5 文件工具使用引导

- `WriteFileTool` 描述补充：「写入整文件或大段文本时优先使用本工具（`append=true` 追加），
  不要用 bash 的 `cat > file <<EOF` heredoc 重定向；大文本分多次 append 写入。」
- `EditTool` 描述补充：「小范围精确修改优先用本工具，不要写临时 python 脚本做替换。」

## 实施步骤

- [x] M1.1 `ConfirmationRegistry`：wait 原语 + coalesce + 清理（含单测）
- [x] M1.2 `http_site_gate`：会话归属 / 等待窗口 / 子代理分支 / coalesce（含单测）
- [x] M1.3 `web_tool` / `download_tool` 调用点去硬编码（含单测）
- [x] M2.1 `MediaStore.resolve_path`
- [x] M2.2 `<attached_document path=…>`
- [x] M2.3 `attachment_manifest` + legacy_routes 注入 + context_sources 映射（含单测）
- [x] M3.1 `task_registry.mark_running` 修复
- [x] M3.2 超时部分进展 + 可操作错误
- [x] M3.3 `_run_subagent_async` depth 置位
- [x] M4 microcompact spill 指针（含单测）
- [x] M5 工具描述引导
- [x] 回归：相关单测打包跑通（463 passed；import-linter kept；architecture-check 通过）

## 风险评估与依赖

- **默认行为变化**：`gate_http_url` 在有对话上下文的真实会话中会最多等待 45s
  （`SAGE_HTTP_GATE_WAIT_SECONDS=0` 可关闭）。等待发生在 `is_blocking=True` 的
  web_fetch 线程池执行路径，不阻塞事件循环；`http_download` 需确认
  `is_blocking` 语义一致。
- **会话级授权语义**：确认单 `session_id` 从 `""` 变为真实会话 id，历史上以 `""`
  键放行的 session grant 不再命中（进程重启后内存态本就清空，无迁移问题）。
- **microcompact 哨兵**：改为前缀判定后，需确认无其它模块以 `== CLEARED_SENTINEL`
  判断（已检索：仅本模块内部）。
- **子代理 depth**：`agent` 工具派生的子代理 depth 从 0 → 1，会使其内再派生被
  `is_nesting_allowed()` 拒绝（预期行为，与 O5 设计一致）。

## 后续项（不在本期）

- 子代理超时自动转后台续跑（openclaw `sessions_yield` 式）与 continue 工具。
- 新回合 resume digest（已完成/下一步/关键文件）常驻注入；todo 注入含 completed 摘要。
- 后端重启后中断会话的「上次中断」提示与恢复。
- 工具面按会话裁剪 / 延迟加载（33–38k tokens/请求）。
- `office_read` `document_not_found` 错误文案补「先 office_list 取 doc_id」。
