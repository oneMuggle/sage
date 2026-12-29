# 262 — 会话 0129a189 P5 批次：LSP 只读工具 + 子代理 session_search/session_read 权限预算细化

> 来源：§260 长尾 backlog 最后两项（承接 [§256](./256-agent-session-p0-downgrade-grounding.md) / [§257](./257-agent-session-p1-tools-accounting.md) / [§258](./258-agent-session-p2-deferred-rpc-session-groups.md) / [§259](./259-agent-session-p3-session-refs-read-stale-result-cap.md) / [§260](./260-agent-session-p4-context-items-cache-waste.md)），会话 0129a189 复盘 backlog 至此清零。
> 交付：PR #4093（squash `7396a7c76`；CI 修复 `d25f84228` 随 squash 进入）；win7 同步 #4095（cherry-pick，零冲突）。

## 1. 背景

- 会话 0129a189 复盘指出：代码语义导航只有文本/符号检索，缺语言服务器（LSP）只读查询能力（对标 deepseek-harness `tool-lsp` + `lsp-stdio`）。
- `session_search` / `session_read` 只对主 agent 开放；子代理需要跨会话历史上下文，但直接暴露会有「读当前父会话原文重复占用上下文」「无上限翻页/大字符结果灌爆上下文」的风险，需要按次预算 + 条数上限 + 字符帽 + 禁止当前会话 + 上下文缺失 fail-closed。

## 2. 改动

### 2.1 LSP 只读工具 `lsp`（`backend/tools/lsp_protocol.py` + `lsp_tool.py`）
- 协议层纯函数（`lsp_protocol.py`）：`LSP_OPERATIONS = ("goToDefinition", "findReferences", "goToImplementation", "hover")`；`encode_message` / `read_message`（`Content-Length` 帧，头 ≤64KiB、正文 ≤8MiB，畸形头/超限/JSON 根非对象 → `LspProtocolError`，EOF → None）；`path_to_uri` / `uri_to_path`（`quote(safe="/:")`，Windows 盘符，非 file URI 原样返回）；`to_lsp_position` / `from_lsp_position`（工具 1-based ↔ LSP 0-based）；`normalize_locations`（兼容 `Location | Location[] | LocationLink[] | None`，`LocationLink` 用 `targetUri`/`targetSelectionRange`）；`normalize_hover`（`MarkupContent` / `MarkedString` 字符串或数组 / null）；`format_locations`（工作区内相对路径 `rel:line:char`，区外保留绝对路径）。
- `LspTool`（`risk=READ`、`is_blocking=True`）：schema 参数 `operation`（enum）/`file_path`/`line`/`character`（1-based）；`execute` 校验参数 → 需要 `workspace_root` → `_enforce_workspace` → 文件存在/文本/大小帽（`MAX_DOCUMENT_CHARS = 2_000_000`）→ `resolve_lsp_server` → `server_command_available` → 一次性 `_LspSession`（`initialize`/`initialized`/`didOpen` → 查询 → `close()`）；`findReferences` 固定 `context={"includeDeclaration": True}`；location 结果按 `DEFAULT_MAX_LOCATIONS = 100` 截断（`omitted` 计数）且渲染文本 ≤`MAX_RESULT_CHARS = 16_000`；hover 文本超帽截断并写回 `hover["contents"]`，null 给 `note`。
- 服务器解析：`DEFAULT_LSP_SERVERS`（`.py/.pyi` → `pyright-langserver --stdio`；`.ts/.tsx` → `typescript-language-server --stdio`；`.js/.jsx`；`.go` → `gopls`；`.rs` → `rust-analyzer`）；`SAGE_LSP_SERVERS` env JSON 覆盖（`none`/`off`/`0`/`false`/`{}` 禁用全部，空串/无有效条目回退默认表）；`SAGE_LSP_TIMEOUT`（秒，默认 20.0）。
- 进程管理：`Popen` + `start_new_session=True`（Windows `CREATE_NEW_PROCESS_GROUP`）；stdout/stderr 读线程 + 写队列，`request()` 带 deadline；进程退出透传 stderr 尾部，`close()` 先 `shutdown`/`exit` 短等待再 `_kill_process_tree` + wait。
- 错误信封 codes：`lsp_invalid_args` / `lsp_unavailable` / `lsp_file_error` / `lsp_timeout` / `lsp_server_error`（文案含改用 `symbol_search`/`grep_search` 的 hint）。
- 注册：`tool_bundles._install_symbol_search` 在 `SymbolSearchTool` 后注册；`domain/tool_names.py` 新增 `LSP_TOOLS` 并入 `ALL_BUILTIN_TOOL_NAMES`；`permissions.py` 登记 `"lsp": ToolCapability.READ`；`src/entities/specialist/toolCapabilities.ts` 的 `file-read` 能力包归类 `lsp`（CI 修复补齐）。

### 2.2 子代理 session_search / session_read 权限预算细化（`session_read_tool.py` + `session_search_tool.py` + `subagent_extras.py`）
- `SessionReadTool` 新增构造参数 `max_calls=None, max_limit=MAX_SESSION_READ_LIMIT, max_chars=None, forbid_current_session=False`；`_calls_used` 实例态（每个子代理注册表 = 一次 run 预算）+ `threading.Lock`；`_clamp_limit` 改 `@staticmethod (limit, max_limit)`；主 agent 默认行为与输出键逐字节不变。
- `build_subagent_session_read_tool(policy=None)`：`max_calls=3`（`SUBAGENT_SESSION_READ_MAX_CALLS`）、`max_limit=30`、`max_chars=16_000`、`forbid_current_session=True`。
- 预算语义：先做参数校验与禁止当前会话校验（失败不消耗预算）→ 预算锁内占位，repo 异常回滚计数；`session_read_budget_exhausted` 文案含上限次数。
- 禁止当前会话 / fail-closed：`forbid_current_session` 时从 `current_tool_context()` 取当前会话 id；上下文缺失 → `session_read_context_missing`（不假设不是父会话），目标 == 当前 → `session_read_current_session_forbidden`。
- 字符预算：按消息顺序累计正文，超出 → 当前条截断（`content[:room] + "…[已截断]"`、条目 `truncated: True`），其后省略（`omitted` 计数），结果附 `truncated` / `omitted` / `hint`；未超预算不加任何新键。
- `SessionSearchTool` 新增 `max_calls=None, forbid_current_session=False` + `build_subagent_session_search_tool(policy=None)`（`SUBAGENT_SESSION_SEARCH_MAX_CALLS = 3`）：fail-closed `session_search_context_missing`、参数 `session_id == current` → `session_search_current_session_forbidden`、预算耗尽 `session_search_budget_exhausted`；结果中消息命中与摘要命中的当前会话条目剔除并计 `filtered_current_session`。
- 只读子代理注册：新 `backend/tools/subagent_extras.py::register_subagent_read_extras(registry, policy)` 注册 `LspTool` + 子代理版 `SessionSearchTool` / `SessionReadTool`；`agent_tool.py` 的 `SUBAGENT_TOOL_WHITELIST` 加 `lsp` / `session_search` / `session_read`（压缩注释守 1141 行棘轮）；`subagent_roles.EXPLORE_SYSTEM_PROMPT` 补充新工具说明与「不能读取当前父会话」。

## 3. 测试与门禁

- 新增/更新：`test_lsp_protocol.py`（12：帧编解码/畸形头/超帽/非对象根/URI 往返/位置转换/locations 变体/hover 变体/相对路径渲染）；`test_lsp_tool.py`（19：假 LSP server 子进程，definition/hover/null note/references includeDeclaration/命令缺失/未知扩展/越工作区/缺文件/非法操作/超时/无 workspace/none 禁用/默认表/超时解析/JSON-RPC 错误含消息/退出带 stderr 尾/大 hover 截断/env 无效回退）；`test_session_read_tool.py`（17：默认不变/limit 30/3 次预算/字符预算截断省略/禁读当前会话/上下文缺失 fail-closed/主工具允许当前/预算只计已执行/session_search 禁参/过滤当前命中/预算/缺上下文/只读注册表行为断言）；`test_tool_bundles_parity.py`（黄金列表 `symbol_search` 后插 `lsp` ×2）；`test_tool_registration_gating.py`（只读注册表暴露 lsp 与 session 历史工具）；`test_agent_tool.py`（白名单期望集合补 3 工具，CI 修复）；`test_specialist_tool_packs_drift.py` 对应 `toolCapabilities.ts` `file-read` 加 `lsp`。
- 回归：backend 95 passed（上述 + test_tool_names / test_tool_capabilities / test_tool_groups 等）；前端 `toolCapabilities.test.ts` 18 passed、SpecialistWizard/SpecialistDetail 11 passed。
- 门禁：architecture-check（agent_tool 1138/1141、permissions 963/964）、check_py38_compat 0 violations、silent-exception 39/39、ruff 全绿；PR #4093 CI 14 pass / 2 skip，win7 同步 PR #4095。
- 评审（python-reviewer）修复：H1 `is_blocking=True`；H2 上下文缺失 fail-closed；M3 session_search 预算与过滤；M4 hover 截断写回；M5 stat 先行；M6 进程树 kill+wait；M7 写线程 + deadline 前置；M8 JSON 根 dict 校验；M9 stderr `read1` + join；L 系列清理。

## 4. 未做（backlog）

会话 0129a189 复盘 backlog 清零。后续可选：LSP 会话复用 / 增量同步文档、更多语言服务器默认表。
