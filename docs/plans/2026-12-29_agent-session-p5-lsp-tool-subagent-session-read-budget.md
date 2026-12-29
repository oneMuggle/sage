# 会话 0129a189 P5 批次：LSP 只读工具 + subagent session_read/session_search 权限预算细化

> **For agentic workers:** 按任务逐个 TDD（先写失败测试 → 最小实现 → 通过 → commit）。
> 每任务一个 commit，message 用 conventional commits。

**Goal:** 收官会话 0129a189 复盘的剩余两项 backlog：① **LSP 只读工具 `lsp`**（对标 deepseek-harness `tool-lsp` + `lsp-stdio`：四个语义查询 goToDefinition / findReferences / goToImplementation / hover，可配置 stdio 语言服务器）；② **subagent 里 session_search/session_read 的权限/预算细化**（进入只读子代理工具面，但带按次预算 / 条数上限 / 字符预算 / 禁止读当前父会话）。

**Architecture:**
- T1：新 `backend/tools/lsp_protocol.py`（Content-Length 帧编解码 + file URI 转换 + 1-based↔0-based 位置 + locations/hover 归一化 + 渲染，纯函数）+ 新 `backend/tools/lsp_tool.py`（`LspTool`：扩展名→语言服务器解析（内置默认 + `SAGE_LSP_SERVERS` env JSON 覆盖）、一次性 `_LspSession` 子进程 JSON-RPC（读线程+队列超时，跨平台不依赖 select）、四操作、结果帽与字节帽、错误信封）；注册到 `symbol_search` bundle（紧跟 SymbolSearchTool）与只读子代理注册表。
- T2：`session_read_tool.py` 加预算构造参数（`max_calls/max_limit/max_chars/forbid_current_session`）+ `build_subagent_session_read_tool(policy)` 工厂（SUBAGENT_SESSION_READ_MAX_CALLS=3 / MAX_LIMIT=30 / MAX_CHARS=16_000）；`SessionSearchTool` + 子代理版 SessionReadTool + LspTool 经新 `backend/tools/subagent_extras.py::register_subagent_read_extras(registry, policy)` 注册进 `build_readonly_tool_registry`。

**Tech Stack:** Python 3.8+（win7 LTS 兼容：`Dict`/`List`/`Optional` typing、`from __future__ import annotations`）、`subprocess` + `threading` + `queue`（stdlib，零新依赖）、pytest。

**Spec:** 本文件（沿用 [[sage-session-0129a189-analysis]] 复盘；对标 `/home/fz/project/agent/deepseek-harness` 的 `docs/subsystems/lsp.md`、`packages/lsp/tool-lsp/src/index.ts`、`packages/lsp/lsp-stdio/src/framing.ts`）。

## Global Constraints

- Python 3.8 兼容：`python scripts/check_py38_compat.py` 0 violations（无 `X | Y`、无 3.9+ 内建泛型注解之外的语法）。
- 宽泛 `except Exception` 必须有 `# noqa: BLE001 — 原因` 且不能只 pass/return（`python scripts/check_silent_exceptions.py` 39 上限）。
- 架构棘轮：`agent_tool.py` wc=1140（基线 1141=wc+1，0 余量）——新增注册行必须压缩等量注释；新文件 <800 行。
- 工具名一致性守卫：`domain/tool_names.py::ALL_BUILTIN_TOOL_NAMES` 必须含新工具名；`tools/permissions.py::TOOL_CAPABILITIES` 每个内置工具必须显式登记（test_tool_capabilities 守卫）；`tests/unit/test_tool_bundles_parity.py` 黄金快照 `_EXPECTED_ONLINE` / `_EXPECTED_SCHEMA_NAMES` 按注册顺序插入 `"lsp"`。
- 测试用 `/home/fz/anaconda3/envs/sage-backend/bin/python`；`cd backend && python -m ruff check .` 全绿。
- 测试不得依赖真实语言服务器（用假 LSP server 脚本 + `SAGE_LSP_SERVERS` env 注入）；脚本 ASCII-only、py3.8 语法。

---

### Task 1: LSP 只读工具 `lsp`

**Files:**
- Create: `backend/tools/lsp_protocol.py`
- Create: `backend/tools/lsp_tool.py`
- Modify: `backend/tools/tool_bundles.py`（`_install_symbol_search` 在 SymbolSearchTool 之后注册 LspTool + import）
- Modify: `backend/domain/tool_names.py`（`LSP_TOOLS = ("lsp",)` + `ALL_BUILTIN_TOOL_NAMES` 并集 + `__all__`）
- Modify: `backend/tools/permissions.py`（`"lsp": ToolCapability.READ`）
- Modify: `backend/tools/agent_tool.py`（whitelist 加 `"lsp"`；只读注册表注册 LspTool——经 T2 的 `subagent_extras`）
- Test: `backend/tests/unit/test_lsp_protocol.py`（新）
- Test: `backend/tests/unit/test_lsp_tool.py`（新，假 LSP server 子进程）
- Modify: `backend/tests/unit/test_tool_bundles_parity.py`（`_EXPECTED_ONLINE` / `_EXPECTED_SCHEMA_NAMES`：`"symbol_search", "lsp"` 相邻）
- Modify: `backend/tests/unit/test_tool_registration_gating.py`（只读注册表含 `lsp`）

**Interfaces:**
- `lsp_protocol.py`（纯函数，`__all__` 导出）：
  - `LSP_OPERATIONS = ("goToDefinition", "findReferences", "goToImplementation", "hover")`
  - `encode_message(message: Dict[str, Any]) -> bytes`：`Content-Length: N\r\n\r\n` + UTF-8 JSON。
  - `read_message(stream) -> Optional[Dict[str, Any]]`：读响应头（上限 `MAX_HEADER_BYTES = 65536`）/正文（上限 `MAX_MESSAGE_BYTES = 8 * 1024 * 1024`）；EOF → None；畸形 → `LspProtocolError`。
  - `path_to_uri(path: str) -> str` / `uri_to_path(uri: str) -> str`：`file://` + `urllib.parse.quote(safe="/:")`；Windows 盘符 `file:///C:/...`；非 file URI 原样返回。
  - `to_lsp_position(line: int, character: int) -> Dict[str, int]`（1-based → `{line: line-1, character: character-1}`）；`from_lsp_position(pos) -> Dict[str, int]`（0-based → 1-based）。
  - `normalize_locations(result: Any) -> List[Dict[str, Any]]`：兼容 `Location | Location[] | LocationLink[] | None`；返回 `[{"uri", "line", "character", "end_line", "end_character"}]`（1-based，`LocationLink` 用 `targetUri`/`targetSelectionRange`）。
  - `normalize_hover(result: Any) -> Optional[Dict[str, Any]]`：`{"contents": str, "line"?, "character"?, "end_line"?, "end_character"?}`；`MarkupContent {kind, value}` / `MarkedString str | {language, value}` / 数组 join 换行；null → None。
  - `format_locations(locations, workspace_root) -> str`：每行 `rel_path:line:character`（工作区外保留绝对路径）。
  - 异常：`LspProtocolError`（`lsp_protocol` 内定义）。
- `lsp_tool.py`：
  - `DEFAULT_LSP_SERVERS: Dict[str, Dict[str, Any]]`（`.py/.pyi` → `["pyright-langserver", "--stdio"]`/python；`.ts/.tsx` → `["typescript-language-server", "--stdio"]`/typescript|typescriptreact；`.js/.jsx`；`.go` → `["gopls"]`；`.rs` → `["rust-analyzer"]`）。
  - `resolve_lsp_server(suffix: str) -> Optional[Tuple[List[str], str]]`：env `SAGE_LSP_SERVERS`（JSON `{".ext": {"command": [...], "language_id": "..."}}`）逐扩展覆盖内置；`none`/空 → 禁用全部。
  - `resolve_lsp_timeout() -> float`：env `SAGE_LSP_TIMEOUT`（秒，默认 `DEFAULT_LSP_TIMEOUT_S = 20.0`）。
  - `server_command_available(command: Sequence[str]) -> bool`：`shutil.which(command[0])`（绝对路径命令直接 `os.path.isfile`）。
  - `_LspSession(command, cwd, timeout)`：`Popen(stdin/stdout/stderr=PIPE)`；stdout 读线程→`queue.Queue`（EOF 放 None 哨兵）；stderr 读线程收集尾部 ≤2KB；`notify(method, params)` / `request(method, params)`（id 自增；跳过 notification；服务端发来的 request 回 `result: null`；超时 → `LspTimeout`；进程退出 → `LspServerExited(stderr_tail)`；JSON-RPC error → `LspServerError(code, message)`）；`close()`：`shutdown`+`exit` 短超时后 `kill()`。
  - `class LspTool(BaseTool)`：name `lsp`；schema 参数 `operation`（enum 四值）、`file_path`、`line`、`character`（1-based，文档注明）；description 注明「需要本机安装语言服务器（python: pyright-langserver；ts: typescript-language-server；go: gopls；rust: rust-analyzer；可用 SAGE_LSP_SERVERS 覆盖）；不可用或文字检索足够时应改用 symbol_search / grep_search」。
  - `execute(...)` 流程：参数校验（`lsp_invalid_args`）→ 需要 `policy.workspace_root`（否则 error「lsp 需要绑定工作区（workspace）」）→ 相对路径拼 workspace 根 + `_enforce_workspace`（`path_outside_workspace` 原样返回）→ 文件存在/文本/大小 ≤2MB（`lsp_file_error`）→ `resolve_lsp_server`（未知扩展 → `lsp_unavailable`）→ 命令可用性（缺失 → `lsp_unavailable` + 安装提示）→ 会话 `initialize` → `initialized` → `textDocument/didOpen` → 查询 → `didClose` 在 close 内 → 归一化 + `DEFAULT_MAX_LOCATIONS=100` 截断（`omitted` 计数）→ 返回 `ToolResult(success=True, content={"operation", "file", "line", "character", "locations"|"hover", "rendered", "omitted"?})`；`hover` null → `note`「该位置没有 hover 信息」。
  - 错误信封：`ToolResult(success=False, error=..., error_info={"code": ..., "message": ...})`；codes：`lsp_invalid_args` / `lsp_unavailable` / `lsp_file_error` / `lsp_timeout` / `lsp_server_error`。
  - 超时/服务器错误文案带 `hint`（改用 symbol_search/grep_search）。
- `tool_bundles.py::_install_symbol_search`：`ctx.registry.register(SymbolSearchTool(policy=ctx.policy))` 之后 `ctx.registry.register(LspTool(policy=ctx.policy))`（+ import）。
- `domain/tool_names.py`：新 `LSP_TOOLS = ("lsp",)`（放 SYMBOL_TOOLS 附近）+ `ALL_BUILTIN_TOOL_NAMES` 并集 `set(LSP_TOOLS)` + `__all__` 加 `"LSP_TOOLS"`。
- `permissions.py`：在 `session_read` 附近注释 `# 代码导航（READ）` 下加 `"lsp": ToolCapability.READ`。

**Steps:**

- [x] Step 1：写失败测试 `test_lsp_protocol.py`：
  - `test_encode_message_framing`：`encode_message({"jsonrpc": "2.0", "id": 1})` 以 `b"Content-Length: N\r\n\r\n"` 开头，正文可 `json.loads`，N == 正文 UTF-8 字节数（含中文）。
  - `test_read_message_roundtrip`：`io.BytesIO(encode_message(msg))` → 读回 msg；两个连续帧顺序读回；EOF 后返回 None。
  - `test_read_message_rejects_oversize_body` / `test_read_message_rejects_bad_header`：`LspProtocolError`。
  - `test_path_uri_roundtrip`：tmp 路径（含空格/中文）`uri_to_path(path_to_uri(p)) == os.path.abspath(p)`（normcase 比较）；`path_to_uri` 以 `file://` 开头；非 file URI 的 `uri_to_path` 原样返回。
  - `test_position_conversions`：`to_lsp_position(2, 3) == {"line": 1, "character": 2}`；`from_lsp_position` 反向。
  - `test_normalize_locations_single_array_link_null`：单 Location / 数组 / `LocationLink`（targetUri+targetSelectionRange）/ None → 归一化 1-based 列表。
  - `test_normalize_hover_variants`：MarkupContent / 字符串 / MarkedString 列表 / None。
  - `test_format_locations_relativizes_workspace`：workspace 内 `rel:line:character`，外留绝对。
- [x] Step 2：`pytest tests/unit/test_lsp_protocol.py -q`（RED：模块不存在）。
- [x] Step 3：实现 `lsp_protocol.py` 至 GREEN。
- [x] Step 4：写失败测试 `test_lsp_tool.py`（假 server 脚本写入 `tmp_path`，`monkeypatch.setenv("SAGE_LSP_SERVERS", json.dumps({".py": {"command": [sys.executable, "-u", str(script)], "language_id": "python"}}))`）：
  - `test_definition_returns_normalized_locations`：fake server 对 `textDocument/definition` 回 `[{"uri": <file uri>, "range": {"start": {"line": 1, "character": 2}, "end": {"line": 1, "character": 5}}}]` → `content["locations"][0]` 的 `line==2, character==3`（1-based）、`path` 相对；`rendered` 含 `demo.py:2:3`。
  - `test_hover_markdown_contents` / `test_hover_null_gives_note`。
  - `test_find_references_includes_declaration_flag`：fake server 收到 `includeDeclaration=False` 则回 error，否则正常回 locations（断言 params context.includeDeclaration）。
  - `test_unavailable_when_command_missing`：`SAGE_LSP_SERVERS={".py": {"command": ["definitely-not-existent-lsp-xyz"], ...}}` → `success False`、`error_info["code"] == "lsp_unavailable"`、error 文案含 `symbol_search`。
  - `test_unknown_extension_unavailable`：`.txt` 文件 → `lsp_unavailable`。
  - `test_path_outside_workspace_rejected`：`file_path="../outside.py"` → `success False`、error 含 `path_outside_workspace`。
  - `test_missing_file_error`：不存在的文件 → `lsp_file_error`。
  - `test_invalid_operation_rejected`：`operation="bogus"` → `lsp_invalid_args`。
  - `test_timeout_returns_lsp_timeout`：fake server 对查询 sleep；`SAGE_LSP_TIMEOUT=0.4` → `lsp_timeout`，且总耗时 < 3s。
  - `test_requires_workspace_root`：`ToolPolicy()`（无 workspace_root）→ error。
  - `test_workspace_file_without_server_registry_unavailable`：env `SAGE_LSP_SERVERS=none` → `lsp_unavailable`。
- [x] Step 5：`pytest tests/unit/test_lsp_tool.py -q`（RED）。实现 `lsp_tool.py` 至 GREEN。
- [x] Step 6：注册与守卫：`tool_bundles.py`（import + register）；`tool_names.py`（LSP_TOOLS + ALL_BUILTIN + `__all__`）；`permissions.py`（READ）；`test_tool_bundles_parity.py` 两处黄金列表 `"symbol_search",` 后插 `"lsp",`；`agent_tool.py` whitelist + 只读注册表（配合 T2 的 `subagent_extras`，或本任务先直接注册再在 T2 挪入 helper——以 helper 一次落地为准，见 T2）；`test_tool_registration_gating.py` 只在 readonly 测试里断言 `"lsp" in names`（ONLINE）。
- [x] Step 7：跑 `pytest tests/unit/test_lsp_protocol.py tests/unit/test_lsp_tool.py tests/unit/test_tool_bundles_parity.py tests/unit/test_tool_names.py tests/unit/test_tool_capabilities.py tests/unit/test_tool_registration_gating.py -q` + `node scripts/architecture-check.mjs`（GREEN）。
- [x] Step 8：Commit：`feat(tools): 新增 lsp 只读工具（语言服务器语义导航：定义/引用/实现/hover）`

---

### Task 2: subagent session_read / session_search 权限/预算细化

**Files:**
- Modify: `backend/tools/session_read_tool.py`
- Create: `backend/tools/subagent_extras.py`（`register_subagent_read_extras(registry, policy)`：LspTool + SessionSearchTool + 子代理版 SessionReadTool）
- Modify: `backend/tools/agent_tool.py`（`SUBAGENT_TOOL_WHITELIST` 加 `lsp/session_search/session_read`；`build_readonly_tool_registry` 调 `register_subagent_read_extras`；压缩 whitelist 注释抵消行数守 1141 棘轮）
- Test: `backend/tests/unit/test_session_read_tool.py`（新）
- Test: `backend/tests/unit/test_tool_registration_gating.py`（只读注册表含 session_search/session_read/lsp）

**Interfaces:**
- `session_read_tool.py`：
  - 常量：`DEFAULT_SESSION_READ_LIMIT = 20`、`MAX_SESSION_READ_LIMIT = 100`、`SUBAGENT_SESSION_READ_MAX_CALLS = 3`、`SUBAGENT_SESSION_READ_MAX_LIMIT = 30`、`SUBAGENT_SESSION_READ_MAX_CHARS = 16_000`。
  - `SessionReadTool.__init__(self, policy=None, *, max_calls=None, max_limit=MAX_SESSION_READ_LIMIT, max_chars=None, forbid_current_session=False)`；实例态 `self._calls_used = 0`（每个子代理注册表实例 = 一次子代理 run 的预算）。
  - `build_subagent_session_read_tool(policy=None) -> SessionReadTool`：`SessionReadTool(policy=policy, max_calls=3, max_limit=30, max_chars=16_000, forbid_current_session=True)`。
  - `execute` 语义：
    - 参数校验（`session_id` 空 → 原错误）；
    - `forbid_current_session=True` 且目标 == `current_tool_context().session_id` → `ToolResult(success=False, error="session_read 在子代理中不得读取当前会话原文（内容已在上下文中）…", error_info={"code": "session_read_current_session_forbidden"})`；
    - `max_calls is not None and self._calls_used >= max_calls` → `error_info={"code": "session_read_budget_exhausted"}`，文案含上限次数；成功进入 repo 读取后 `self._calls_used += 1`；
    - `_clamp_limit` 上限改 `self._max_limit`（主 agent 默认 100 不变；子代理 30）；
    - `max_chars is not None`：按消息顺序累计正文字符，超出预算 → 该条截断（`content[:room] + "…[已截断]"`、条目 `"truncated": True`），其后消息省略（`omitted` 计数）；结果 dict 加 `"truncated": True` / `"omitted": N` / `"hint"`「已按子代理预算截断（单次最多 N 字符）；可用更小 limit 或 offset 分页读取剩余」。未超预算时不加任何新键（主 agent 输出逐字节不变）。
- `subagent_extras.py`：`register_subagent_read_extras(registry, policy) -> None`——注册 `LspTool(policy=policy)`、`SessionSearchTool(policy=policy)`、`build_subagent_session_read_tool(policy)`（函数内惰性 import 工具模块，防循环）。
- `agent_tool.py`：
  - `SUBAGENT_TOOL_WHITELIST` 增加 `"lsp", "session_search", "session_read"`；
  - `build_readonly_tool_registry` 末尾（MemorySearchTool 后）`from .subagent_extras import register_subagent_read_extras` + `register_subagent_read_extras(registry, policy)`；
  - 压缩 whitelist 上方 8 行注释为 ≤4 行（守 1141 棘轮）。

**Steps:**

- [x] Step 1：写失败测试 `test_session_read_tool.py`（monkeypatch `backend.data.session_repo.MessageRepository.get_by_session` 返回假消息对象列表 `SimpleNamespace(id=..., session_id=..., role=..., content=..., created_at=...)`）：
  - `test_default_tool_behavior_unchanged`：`SessionReadTool()` 上限 100、content 键集合与旧版一致（无 truncated 键）。
  - `test_subagent_variant_clamps_limit_to_30`：`build_subagent_session_read_tool()` 传 `limit=100` → content `limit == 30`；传 `limit=5` → 5。
  - `test_subagent_budget_exhausted_after_three_calls`：成功 3 次后第 4 次 → `success False`、`error_info["code"] == "session_read_budget_exhausted"`、文案含 `3`。
  - `test_subagent_char_budget_truncates_and_omits`：3 条 8000 字符消息、`max_chars=16_000` → `truncated True`、`omitted == 1`、`hint` 非空、截断条目 `truncated True`。
  - `test_subagent_forbids_current_session`：`monkeypatch` `backend.tools.session_read_tool.current_tool_context` 返回 `SimpleNamespace(session_id="s-parent")`；目标 `s-parent` → `session_read_current_session_forbidden`；目标 `s-old` → 正常读取。
  - `test_main_tool_allows_current_session`：默认工具（forbid=False）读当前会话不受限。
  - `test_budget_counts_only_executed_calls`：参数校验失败（空 session_id / 禁止当前会话）不消耗预算。
- [x] Step 2：`pytest tests/unit/test_session_read_tool.py -q`（RED）。
- [x] Step 3：实现 `session_read_tool.py` 改造 + `subagent_extras.py` + `agent_tool.py` 接线；`test_tool_registration_gating.py` 加只读注册表断言（`session_search/session_read/lsp in names`、`session_read` 为子代理预算版：实例属性 `_max_calls == 3` 或行为断言）；`test_tool_registration_gating` 里既有断言不回归。
- [x] Step 4：`pytest tests/unit/test_session_read_tool.py tests/unit/test_tool_groups.py tests/unit/test_tool_registration_gating.py tests/unit/test_profiles_default_tools.py tests/unit/test_profiles_bash_migration.py tests/unit/test_tool_bundles_parity.py tests/unit/test_tool_names.py tests/unit/test_tool_capabilities.py -q`（GREEN）+ `node scripts/architecture-check.mjs`（agent_tool ≤ 基线）。
- [x] Step 5：Commit：`feat(tools): 子代理接入 session_search/session_read（预算与权限细化）`

---

## 门禁（全部任务后）

- [x] `cd backend && /home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/unit/test_lsp_protocol.py tests/unit/test_lsp_tool.py tests/unit/test_session_read_tool.py tests/unit/test_tool_bundles_parity.py tests/unit/test_tool_names.py tests/unit/test_tool_capabilities.py tests/unit/test_tool_registration_gating.py tests/unit/test_tool_groups.py -q`
- [x] `node scripts/architecture-check.mjs`（agent_tool ≤ 基线；新文件 <800）
- [x] `/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_py38_compat.py`（0 violations）
- [x] `/home/fz/anaconda3/envs/sage-backend/bin/python scripts/check_silent_exceptions.py`（39/39）
- [x] `cd backend && /home/fz/anaconda3/envs/sage-backend/bin/python -m ruff check .`
- [ ] python-reviewer 评审 → 修复 → push + PR → CI 绿 → squash merge main → win7 cherry-pick 同步 → 文档归档 §261（`docs/technical/261-agent-session-p5-lsp-tool-subagent-session-read.md` + README 目录 + 删除本计划）→ 清理分支/worktree → 更新记忆。

## 会话 0129a189 复盘 backlog（本批完成后清零）

- ~~上下文看板 / 缓存 miss 归因~~（P4）
- ~~LSP 只读工具~~（本批 T1）
- ~~多进程会话组 SQL 原子 merge~~（P4）
- ~~subagent 里 session_read 的权限/预算细化~~（本批 T2）
