# 侦察工具面补齐：子代理 grep/glob/symbol + 工作区边界 + 事实入账

> 2026-12-13 · 第五轮对标（round5）"预研侦察"性价比最高项的落地。

## 1. 背景

`build_readonly_tool_registry`（explore / plan 角色与 DB profile 子代理共用）此前只注册
`read_file / list_dir / web_search / web_fetch / http_download / memory_search / browser_*`。
但 code scout 的提示词要求"grep 定义"，而 `grep_search / glob_search / symbol_search`
在主 agent 已注册且均为 READ 级，子代理路径未下发 —— 侦察子代理看不到检索工具，只能
盲目读文件。

另一处断链：事实账本 `tool_fact_extractor` 对 grep/glob 只按"目录列表"形态解析
（要求 `{path, entries}`），而工具实际返回 `{matches, files, num_matches}` /
`{files, num_files}` —— 形状不匹配 → 不入账，即使下发工具也白跑。

## 2. 工具面（只读子代理）

`build_readonly_tool_registry` 增注册：

- `GrepSearchTool(policy, enforce_workspace=True)`
- `GlobSearchTool(policy, enforce_workspace=True)`
- `SymbolSearchTool(policy)`（无 `path` 参数，恒以 `policy.workspace_root` 为根）

`SUBAGENT_TOOL_WHITELIST` 契约同步列入三工具；模块 docstring 更新。子代理提示词本就
声明"只读文件/检索"，无需改动。

## 3. 工作区边界（安全前提）

`Glob/GrepSearchTool` 的显式 `path` 参数原只做存在性检查（`_resolve_search_root`），
子代理若直接下发即可用 `path=/` 逃逸工作区。两工具新增
`enforce_workspace: bool = False` 构造参数：

- 开启时在解析 root 后调用 `BaseTool._enforce_workspace(root)`（五层判定：
  workspace_root / 项目 allowed_paths / 文件引用 / 已审批作用域 / 其余拒绝），
  越界返回 `path_outside_workspace`；
- 默认关闭 —— 主 agent 行为逐字节不变（`tool_bundles` 注册路径不传该参数）。

注册时强制 `enforce_workspace=True`，并用越界/界内/默认关闭三组用例锁死。

## 4. 事实入账（tool_fact_extractor）

`extract_facts_from_tool` 新增三种实际返回形状：

| 工具 | 形状 | 入账 |
|---|---|---|
| `grep_search` | `{mode}="content", matches=["path:line:text"]` | 至多 3 条 `grep_match`（subject `path:Lline`，value 命中行文本；首段 `:<数字>:` 切分，Windows 盘符冒号不误伤） |
| `grep_search` | `{mode}="files", files=[...]}` | 1 条 `grep_files`（subject=root，value=`N 个文件: 前5`） |
| `glob_search` | `{pattern, root, files, num_files}` | 1 条 `glob_files`（subject=`glob:{pattern}`） |
| `symbol_search` | `{matches:[{name,kind,path,line}]}` | 至多 3 条 `symbol_definition`（subject `path:Lline`，value=`name (kind)`） |

单次工具调用事实条数上限 3（`_MAX_SEARCH_FACTS`），value 截断 500 字符；非 JSON /
形状不符 / 空结果一律返回空列表（fail-open，不猜、不落脏数据）。

## 5. 测试

- `test_search_tools`：grep/glob 越界拒绝、界内放行、默认关闭保持旧行为。
- `test_agent_tool_roles` / `test_agent_tool`：explore 只读注册表包含三工具
  （risk=READ），只读白名单精确集合契约更新。
- `test_tool_fact_extractor`：四种形状解析（含条数上限、Windows 盘符路径、files
  模式、畸形输入 fail-open）。
- 定向回归：search/fact/agent_tool/symbol/scout/profile 相关共 200+ 用例通过；
  ruff / py38 扫描 0 违规；架构棘轮按协议更新（`agent_tool.py` 945 行）。

## 6. 风险与后续

- **沙箱逃逸**是本批核心风险：grep/glob 若不经 `enforce_workspace` 下发等于给子代理
  整盘读权限；注册处硬编码 `True`，并由越界用例守护。
- 只读注册表 schema 增至 17 工具 / 约 4.5k tokens（仅子代理轮次生效）。
- 后续（round5 批次 B/C）：plan mode 复用 preflight、澄清决策账本、工具 I/O 流式化、
  子代理结算契约与全局容量治理。
