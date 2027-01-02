# 257 — 会话 0129a189 P1 批次：工具选择引导 + 工具面瘦身（延迟组扩容）+ 会话账目接线

> 来源：会话 `0129a189` 复盘 P1 建议（对标 `/home/fz/project/agent`：hermes `tools/schemas.py::_rewrite_terminal` / `tools/deferral.py`、opencode `read.ts`、pi `tools/grep.ts`）。前置 P0 批次见 [§256](./256-agent-session-p0-downgrade-grounding.md)。
> 交付：PR #4071（squash `76caea1ef`）；win7 同步 #4075（cherry-pick `7daf6c196`，零冲突）；评审修复 `fcdf51c94` 随 squash 进入。

## 1. 背景

- 模型 39/41 次 bash、read_file/grep_search/glob_search 全可用却 0 次使用——工具描述/系统提示无「优先专用工具」引导，截断结果无「下一步怎么读」提示。
- 90 个 eager 工具 schema ≈15.7k tokens（首步 prompt 73%）；office/design 已延迟但 browser 已定义未启用，multimodal/schedule/sage_config 等 7 组未利用。
- `sessions.total_tokens / total_cost` 恒 0（usage_events 逐条落库但会话行不累加）。

## 2. 改动

### 2.1 工具选择引导 + 续读/截断提示（`backend/tools/result_hints.py` 新）
- `read_page_hints(shown_start, shown_end, total_lines, truncated, max_bytes)`：还有剩余行 → `next_offset` + `[已显示第 a-b 行（共 N 行）；用 offset=X 继续读取。]`；字节截断（`truncated=True`，只加载前 N 行前缀）→ 明确「offset/limit 无法越过截断边界——请用 grep_search 定位目标行」；`file_tool.py` 结果新增 `next_offset` 与可选 `hint`（尾随换行幻影行剔除，`next_offset` 不指向空行）。
- `grep_truncated_hint()` / `glob_truncated_hint()`：`search_tools.py` 截断时 payload 加 `hint`（上限数字 + 收窄建议 + `output_mode=files`）。
- `tool_bundles.py::_apply_structured_tool_bash_guidance(registry)`：`install_default_bundles` eager 安装后调用——当 `read_file`+`grep_search` 在注册表时，把「不要用本工具读/搜/改文本文件（cat/head/tail/sed -n/grep/find/heredoc/sed -i）——优先用 …」追加到 bash 描述**末尾**（仅当对应工具真实存在；文案按实际可用工具动态生成；幂等、fail-open）。

### 2.2 默认延迟工具组扩容（`backend/tools/tool_groups.py`）
- `DEFAULT_DEFERRED_GROUPS`：`(office, design)` → 10 组（+ `browser`、`multimodal`、`schedule`、`sage_config`、`literature_research`、`document_parse`、`self_status`、`worklog`）；`SAGE_DEFERRED_TOOL_GROUPS=none` 一键回全量。
- `ToolGroup` 新增 `tool_names`（前缀不可表达工具的精确名反查，`groups_for_tool_names` 同时匹配前缀与精确名）。
- 关键词正则保守匹配并带词边界（标识符类 `(?<![A-Za-z0-9_])…(?![A-Za-z0-9_])`、OCR 中文相邻可触发、`每天[^。\n]{0,8}(?:提醒|定时)` 等防误触）；browser 覆盖 `浏览器|截图|网页|网站|打开.{0,6}链接|访问.{0,6}(页面|站点)`。
- **实测：eager 工具面 139 个 30.0k → 58 个 8,848 tokens**（schema 字节 104,987 → 30,968，-70%）。
- 既有激活信号不变：会话持久化 `sessions.metadata.tool_groups` / 技能白名单 / profile 工具名反查 / 用户消息关键词 / `load_tool_group` 元工具（描述枚举可用组）。

### 2.3 会话账目接线（`backend/services/session_usage_accounting.py` 新）
- `accumulate_session_usage(session_id, total_tokens, cost_usd)`：`UPDATE sessions SET total_tokens = COALESCE(total_tokens,0)+?, total_cost = COALESCE(total_cost,0)+COALESCE(?,0) WHERE id=?`（`_SQLITE_LOCK` 内；fail-open）。
- `UsageTracker._persist` 在 usage_events INSERT+commit 之后单行调用（守 `usage_tracker.py` 1249 行棘轮）。
- `total_cost` 口径：按已知成本累加（`None` 记 0；不回填历史；跨事务容忍窗口，fail-open）。

## 3. 测试与门禁

- 新增 `test_result_hints.py`、`test_tool_bundles_guidance.py`（含真实 `register_all_tools`/`get_schemas_for_llm` 链路）、`test_session_usage_accounting.py`；扩展 `test_file_tool.py`（next_offset/幻影行/字节截断 hint）、`test_search_tools.py`（truncated hint）、`test_tool_groups.py`（新组/关键词正反例/10 组延迟断言）、`test_tool_bundles_parity.py`（`_DEFERRED_NAMES`）。
- 3 个既有测试（schedule getter / inproc adapter / literature_pipeline）在断言前显式 `mgr.load(...)`。
- 回归：工具/用量相关 508 passed；`backend/tests/tools` 11 + 编排集成 18 passed；win7 侧 smoke 27 passed。
- 门禁：architecture-check（usage_tracker 1249/1249、file_tool 876/877）、check_py38_compat 0 violations、silent-exception 39/39、ruff 全绿。

## 4. 未做（backlog）

`record_session_groups` 读改写并发窗口（M10 既有，L1）；general-purpose 子代理 bash 的引导追加（agent_tool 棘轮 0 slack）；工具结果 50KB+落盘游标 + 冷缓存 prune、session_search 复用、上下文看板/缓存 miss 归因、skills 名录预算、lsp 工具、readFileState 守卫。
