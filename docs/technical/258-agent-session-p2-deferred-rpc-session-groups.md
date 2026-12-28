# 258 — 会话 0129a189 P2 批次：延迟组 RPC 按需补装 + 会话组持久化并发锁 + 子代理 bash 引导

> 来源：§256/§257 复盘遗留 backlog 三项（承接 [§256](./256-agent-session-p0-downgrade-grounding.md) / [§257](./257-agent-session-p1-tools-accounting.md)）。
> 交付：PR #4078（squash `a6eb9fb35`）；win7 同步 #4079（cherry-pick `4e66d0086`，零冲突）；评审修复 `7ab174bde` 随 squash 进入。

## 1. 背景

- §257 延迟组扩容（2→10 组）后，`execute_code` RPC 白名单工具（`browser_navigate`/`browser_cookies` 等）在组未加载时 `registry.get(name)` 为 None → RPC 报「工具不存在」。
- `record_session_groups` 读改写无锁——同一会话并发请求首次激活不同组时可能互相覆盖丢组（§257 review L1）。
- general-purpose 子代理 `_build_full_registry` 注册 BashTool 时未追加主会话的「别用 shell 读/搜/改」引导（§257 review M3 遗留）。

## 2. 改动

### 2.1 延迟组按需补装（`backend/tools/tool_groups.py::ensure_group_loaded_for_tool`）
- 语义：**返回调用结束时目标工具是否可解析**（已在表内 → True；非内置工具名 → False 且不触发整组加载；属默认延迟组 → `mgr.load` 补装，补装成功 `record_session_group` 记入当前会话元数据（同 `load_tool_group`，跨轮重放），返回以补装后实查为准）；fail-open。
- `record_session_groups`：模块级 `_SESSION_GROUPS_LOCK` 包住读-改-写（单进程作用域）；锁内单次读取（`_parse_session_meta_row(row)` 直接从已取 row 解析，去掉二次 SELECT）；**解析失败不回写**（避免整列覆盖清空既有元数据）。

### 2.2 execute_code RPC 接线（`backend/tools/execute_code_tool.py::_serve_rpc`）
- `registry.get(name) is None` 时 `ensure_group_loaded_for_tool(registry, name)` 并**无条件重查** `registry.get(name)`（review H1：bool 门控在并发 TOCTOU 下会误报「工具不存在」）；仍 None 才报「工具不存在」。`_rpc_denial_reason` 静态拒绝在补装之前——禁止工具不因补装绕过门禁、也不触发组加载。

### 2.3 子代理 bash 引导（`backend/tools/agent_tool.py` + `tool_bundles.py` 公开别名）
- `tool_bundles.apply_structured_tool_bash_guidance`（`_apply_structured_tool_bash_guidance` 公开别名）。
- `_build_role_registry` 在**最终** registry 上追加引导：general = `full`；DB profile = `filtered`（review M4：profile 过滤后不宣传不在注册表内的结构化工具）；explore/plan 只读无 bash 不受影响。

## 3. 测试与门禁

- 新增/更新：`test_tool_groups`（ensure 语义/幂等/伪名不加载/冷路径无 mgr·无 get·load 抛异常/会话持久化/并发序列化+`is_alive`/解析失败不回写）、`test_tool_capabilities`（真实注册表 RPC 按需补装；静态拒绝不触发加载）、`test_tool_bundles_guidance`（general role 引导；filtered profile 引导只含实际可用工具；`workspace_root=tmp_path` 不泄漏 scratch）。
- 回归：相关套件 131 passed；win7 侧 smoke 75 passed。
- 门禁：architecture-check（agent_tool 1140/1141 棘轮内）、check_py38_compat 0 violations、silent-exception 39/39、ruff 全绿。

## 4. 未做（backlog）

`record_session_groups` 锁为单进程（后端单 worker）；多进程/多 worker 写者需改 SQL 原子 merge。其余见 §257 §4 与 §256 §4。
