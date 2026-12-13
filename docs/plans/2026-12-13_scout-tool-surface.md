# 侦察工具面补齐（子代理 grep/glob/symbol + 工作区边界 + 事实入账）

> 2026-12-13 · 分支 `feat/orchestration-p2j-scout-tool-surface` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（[[sage-agent-orch-survey-round5-2026-12-13]]）"预研侦察"维度性价比最高的一项：

- `build_readonly_tool_registry`（explore/plan 角色与 DB profile 子代理共用）只注册
  `read_file/list_dir/web/browser/memory_search`，但 code scout 的提示词要求"grep 定义"，
  `grep_search`/`glob_search`/`symbol_search` 在主 agent 已注册且均为 READ 级，子代理路径
  未下发——侦察子代理看不到这三个工具，只能盲目读文件。
- 事实账本 `tool_fact_extractor` 对 grep/glob 只按"目录列表"形态解析（要求 `{path, entries}`），
  而实际返回是 `{matches, files, num_matches}`/`{files, num_files}`——形状不匹配 → 不入账，
  即使下发工具也白跑。

**安全前提**：`Glob/GrepSearchTool` 的显式 `path` 参数当前只做存在性检查（
`_resolve_search_root`），子代理若直接下发即可用 `path=/` 逃逸工作区，必须同步加
`enforce_workspace` 守卫（与 `ReadFileTool(enforce_workspace=True)` 同口径）。

目标：让只读侦察子代理具备 grep/glob/symbol 工具面、守住工作区边界、并把结果结构化
入账（供 FactRecon/事实注入使用）。主 agent 行为不变（新开关默认关闭）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/tools/search_tools.py` | `Glob/GrepSearchTool` 增加 `enforce_workspace: bool = False`；解析 root 后经 `_enforce_workspace` 校验（默认关闭 → 主 agent 行为不变） |
| `backend/tools/agent_tool.py` | `build_readonly_tool_registry` 注册 `GrepSearchTool`/`GlobSearchTool`（`enforce_workspace=True`）与 `SymbolSearchTool` |
| `backend/orchestration/tool_fact_extractor.py` | 新增 `grep_search`/`glob_search`/`symbol_search` 形状解析（`{matches,files,num_matches}` / `{files,num_files}` / `{matches:[{name,kind,path,line}]}`），带上限与 fail-open |
| `backend/tests/unit/test_search_tools.py` | enforce_workspace：工作区外显式 path 拒绝、工作区内放行、默认不生效 |
| `backend/tests/unit/test_agent_tool_roles.py` | 只读注册表包含三工具且 risk=READ |
| `backend/tests/unit/test_tool_fact_extractor.py` | 三种形状入账、上限、畸形输入 fail-open |

## 技术方案

1. **工作区守卫**：`Glob/GrepSearchTool.__init__(policy, *, enforce_workspace=False)`；
   `execute` 内 `_resolve_search_root` 之后，若 `enforce_workspace` 则调用
   `self._enforce_workspace(root)`（`BaseTool` 已有五层判定：workspace /
   allowed_paths / 文件引用 / 已审批作用域）。默认 False → 主 agent 与现有测试不变。
2. **注册**：`build_readonly_tool_registry` 增三行注册。`SymbolSearchTool` 只接受
   `query`（无 path），天然以 `policy.workspace_root` 为根（子代理策略恒有 root：
   绑定工作区或私有 scratch 目录）。
3. **事实入账**（`extract_facts_from_tool`）：
   - `grep_search` content 模式：`matches: ["path:line:text"]` → 至多 3 条
     `predicate="grep_match"`（subject=`path:line`，value=text，截断 500 字符）；
     files 模式：`files` → 1 条 `predicate="grep_files"`（subject=root，value=前 5 个路径）。
   - `glob_search`：`pattern/root/files` → 1 条 `predicate="glob_files"`
     （subject=`glob:{pattern}`，value=`N files: 前5`）。
   - `symbol_search`：`matches:[{name,kind,path,line}]` → 至多 3 条
     `predicate="symbol_definition"`（subject=`path:line`，value=`name (kind)`）。
   - `_KNOWN_TOOL_PREFIXES` 补 `glob`/`symbol`；未知形状/非 JSON 仍返回空（fail-open）。
4. 不新增 env 开关：三工具均为只读且主 agent 早已暴露；子代理提示词已声明只读工具面。

## 实施步骤

- [x] 步骤 1：Search 工具 `enforce_workspace` + 单测（越界/界内/默认关闭）
- [x] 步骤 2：只读注册表注册三工具 + 角色/白名单测试
- [x] 步骤 3：事实提取器三种形状 + 测试（含上限/畸形 fail-open）
- [x] 步骤 4：定向回归（search/fact/agent_tool/symbol/scout/profile）+ ruff / py38 / 架构门禁
- [ ] 步骤 5：技术归档（§215）；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 6：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **沙箱逃逸**（本批核心风险）：不开启 `enforce_workspace` 就直接下发等于给子代理整盘读
  权限；注册时强制 `enforce_workspace=True`，并用越界用例锁死。
- **子代理 schema 体积**：三工具 schema 合计约 1.2k tokens（仅子代理轮次生效，可接受）。
- 后续（P1，另批）：plan mode 复用 preflight、澄清决策账本、Impact Brief。
