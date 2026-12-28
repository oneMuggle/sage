# 会话 0129a189 P2 批次：延迟组 RPC 兜底 + 会话组持久化并发锁 + 子代理 bash 引导

> **For agentic workers:** 按任务顺序 TDD 实施（先写失败测试 → 最小实现 → 跑绿 → commit）。
> 步骤用 checkbox (`- [ ]`) 跟踪；每完成一项改为 `[x]`。

**Goal**：关闭 §256/§257 复盘遗留的三个小项——
（1）延迟组扩容后，`execute_code` RPC 白名单工具（`browser_navigate` 等）在组未加载时
报「工具不存在」——按需补装兜底；
（2）`record_session_groups` 读改写无锁，并发首轮激活可能互相覆盖丢组；
（3）general-purpose 子代理 `_build_full_registry` 的 bash 描述未追加
「别用 shell 读/搜/改」引导（主会话已有）。

**Architecture**：
- `backend/tools/tool_groups.py`：新增 `ensure_group_loaded_for_tool(registry, tool_name) -> bool`
  （按 `groups_for_tool_names` 反查 → `mgr.load` 补装，幂等 fail-open）+ 模块级
  `_SESSION_GROUPS_LOCK` 保护 `record_session_groups` 的读-改-写。
- `backend/tools/execute_code_tool.py::_serve_rpc`：`registry.get(name) is None` 时先
  `ensure_group_loaded_for_tool` 再查一次（仍 None 才报「工具不存在」）。
- `backend/tools/agent_tool.py::_build_full_registry`：尾部调用
  `_apply_structured_tool_bash_guidance(registry)`（agent_tool 棘轮 1141 → 需压缩同行数）。

**Tech Stack**：Python（py3.8 兼容 `typing` 命名类型）、pytest、ruff、架构棘轮脚本。

**Spec**：本文件（背景见 §256/§257 文档；P0 已合并 main `75c6ebafc`/win7 `d156809f5`；P1 已合并 main `76caea1ef`/win7 `777d66c84`/归档 `e7fbef931`）。

## Global Constraints

- 后端 Python：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- py3.8 兼容：`python scripts/check_py38_compat.py` 0 violations。
- 架构棘轮（`node scripts/architecture-check.mjs`）：`agent_tool.py` 1141 基线（wc 1140，slack 0）
  —— 加行必须等量压缩；`tool_groups.py` 473/800、`execute_code_tool.py` 436/800 有余量。
- Silent-exception 棘轮（宽泛 `except Exception` 需 `# noqa: BLE001 — 原因`，不得只 `pass`）。
- ruff 全绿；fail-open；conventional commits（每任务一 commit）。

---

## 背景（承接 backlog）

- §257 评审 H2/M3 遗留：`execute_code` RPC 白名单含 `browser_navigate`/`browser_cookies` 等
  （`execute_code_tool.py:71-82`），deferred 组未加载时 `registry.get(name)` 返回 None →
  RPC 失败；general-purpose 子代理（`agent_tool.py::_build_full_registry`）注册 BashTool 时
  绕过主会话的 bash 结构化工具引导。
- §257 评审 L1：`record_session_groups`（`tool_groups.py:342-369`）先 `repo.get` 再
  `repo.update` 无锁——同一会话并发请求首次激活不同组时可能互相覆盖（deferred 组从 2 →
  10 后触发面放大）。

---

## 任务与文件结构

| # | 文件 | 责任 |
|---|---|---|
| T1 | `backend/tools/tool_groups.py` (+tests) | `ensure_group_loaded_for_tool` + 并发锁 |
| T2 | `backend/tools/execute_code_tool.py` (+tests) | RPC 工具不存在时按需补装延迟组 |
| T3 | `backend/tools/agent_tool.py` (+tests) | general-purpose 子代理 bash 引导 |

---

### Task 1: `ensure_group_loaded_for_tool` + `record_session_groups` 并发锁

**Files:**
- Modify: `backend/tools/tool_groups.py`
- Test: `backend/tests/unit/test_tool_groups.py`

**Interfaces:**
```python
def ensure_group_loaded_for_tool(registry: Any, tool_name: str) -> bool
    # 目标工具属于默认延迟组（groups_for_tool_names 反查）且该组在 mgr.available_groups()
    # 中 → mgr.load(group)；有任一组新装成功返回 True（幂等/fail-open，无 mgr 或非组工具 False）。
```
- `record_session_groups`：模块级 `_SESSION_GROUPS_LOCK = threading.Lock()`，把
  `repo.get → _read_session_meta → merge → repo.update` 整段包进 `with _SESSION_GROUPS_LOCK:`
  （db IO 在锁内：首轮触发面小，正确性优先）。

**测试**：
- `test_ensure_group_loaded_for_tool_loads_browser`：默认注册表（deferred 生效）→
  `ensure_group_loaded_for_tool(reg, "browser_navigate") is True` 且 `browser_navigate` 出现在
  `list_names()`；再调一次 → False（already_loaded 不重复报 True）；`bash`（非组工具）→ False；
  `ENV_DEFERRED_TOOL_GROUPS=none` 注册表（无 mgr）→ False。
- `test_record_session_groups_concurrent_first_activation`：monkeypatch SessionRepository.get/update
  为「get 后 sleep 让出线程」的确定性交错替身；两线程分别
  `record_session_groups("s", ["office"])` 与 `["browser"]` 并发 → 最终 metadata 含两组
  （无锁实现会丢一组 → 该用例在实现前应失败）。

**验收**：`pytest backend/tests/unit/test_tool_groups.py -q` 全绿。

---

### Task 2: execute_code RPC 按需补装延迟组

**Files:**
- Modify: `backend/tools/execute_code_tool.py`（`_serve_rpc` 内 `tool is None` 分支）
- Test: `backend/tests/unit/test_tool_capabilities.py`（或同域新用例）

**改动**：`_serve_rpc` 中
```python
                    tool = registry.get(name)
                    if tool is None:
                        from backend.tools.tool_groups import ensure_group_loaded_for_tool

                        if ensure_group_loaded_for_tool(registry, name):
                            tool = registry.get(name)
                    if tool is None:
                        ok, value, error = False, None, f"工具不存在: {name}"
```
（`_rpc_denial_reason` 的静态拒绝在前——禁止工具不会因补装绕过门禁。）

**测试**：真实 `register_all_tools` 注册表（默认 deferred）→ `_call_rpc(tool, registry,
"browser_cookies")` 不再返回「工具不存在」（用 monkeypatch 把加载出的 browser_cookies.execute
换为成功替身更稳——断言 error 不含「工具不存在」且 `browser_cookies` 已进 `registry.list_names()`）。

**验收**：`pytest backend/tests/unit/test_tool_capabilities.py -q` 全绿。

---

### Task 3: general-purpose 子代理 bash 引导

**Files:**
- Modify: `backend/tools/agent_tool.py`（`_build_full_registry` 尾部）
- Test: `backend/tests/unit/test_tool_bundles_guidance.py`

**改动**：`_build_full_registry` 在注册 BashTool 等之后调用
`from .tool_bundles import _apply_structured_tool_bash_guidance` +
`_apply_structured_tool_bash_guidance(registry)`；为守 1141 行基线，压缩同文件等量行。

**测试**：`AgentTool(policy=ToolPolicy())._build_full_registry()` →
`registry.get("bash").schema.description` 含 `BASH_STRUCTURED_TOOL_GUIDANCE_MARKER` 且提到
read_file/grep_search。

**验收**：`pytest backend/tests/unit/test_tool_bundles_guidance.py backend/tests/unit/test_agent_tool*.py -q` 全绿。

---

## 实施步骤（跟踪）

- [x] T1 ensure_group_loaded_for_tool + 并发锁（`effc5a134`）
- [x] T2 execute_code RPC 按需补装（`5bf567828`）
- [x] T3 子代理 bash 引导（`695820646`）
- [x] 全量门禁：工具/子代理相关 369 passed；ruff / py38 / silent-exceptions / architecture-check（agent_tool 1140/1141 棘轮内）全绿
- [x] 代码评审（python-reviewer）→ 修复 `7ab174bde` → push + PR + CI → 合并 + win7 同步 + 归档 §258

### 代码评审修复（2026-12-28）

- **H1** `_serve_rpc` 补装后**无条件**重查 `registry.get(name)`（原 bool 门控在并发
  TOCTOU 下会把已装好的工具误报「工具不存在」）；`ensure_group_loaded_for_tool` 返回
  语义改为「调用结束时该工具是否可解析」。
- **H2** 非内置工具名（`browser_nonexistent` 等前缀伪名）直接 False、不触发整组加载
  （`ALL_BUILTIN_TOOL_NAMES` 预检）；返回以补装后实查为准。
- **M3** 按需补装成功 → `record_session_group` 记入当前会话元数据（同 `load_tool_group`）。
- **M4** bash 引导移到 `_build_role_registry` 的**最终** registry（general=full /
  profile=filtered），profile 过滤后不再宣传不存在的结构化工具；`tool_bundles` 增公开别名
  `apply_structured_tool_bash_guidance`（L10）。
- **M5** `record_session_groups` 锁内单次读取（`_parse_session_meta_row(row)`，去掉二次 SELECT）
  + 解析失败不回写（避免整列覆盖清空元数据）；锁注释注明单进程作用域。
- **M6/L7–L9** 补测试：无 mgr / 无 get / `mgr.load` 抛异常冷路径、`browser_nonexistent`
  不加载组、会话持久化、解析失败不回写、静态拒绝先于补装（`browser_login` 不触发加载）、
  并发测试 `is_alive` 断言；agent 引导测试改用 `ToolPolicy(workspace_root=tmp_path)` 不泄漏
  scratch（L8）；`ensure_group_loaded_for_tool` 入 `__all__`（L7）。
- 说明：方案正文中 `test_ensure_group_loaded_for_tool_loads_browser` 等名称/语义为初稿，
  以最终提交（`test_ensure_group_loaded_for_tool` / `test_ensure_group_cold_paths` /
  `test_record_session_groups_serialized`）为准；本文档归档时随 plans 删除。

## 风险评估

- T1 锁内做 DB IO：会话元数据读改写频率极低（仅首次激活组/显式 load），可接受。
- T2 RPC 补装只对 `groups_for_tool_names` 命中的延迟组生效，且 `_rpc_denial_reason` 静态拒绝
  在前——不扩大 RPC 权限面（browser_* 已在原白名单/拒绝表内，只是从「工具不存在」变为正常路径）。
- T3 仅加描述后缀（幂等），不改工具集合；行数必须压回 1141 基线内。
