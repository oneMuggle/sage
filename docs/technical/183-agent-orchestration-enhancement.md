# 183 · 智能体编排展示增强

> 2026-11-30 · PR #3400 · `0c4145fc9`

## 1. 背景

参考 deepseek-harness 项目，对 Sage 的智能体调用展示与编排协作能力做四项增强：工具调用变体样式、推理过程折叠展示、任务依赖图可视化、子智能体报告工具。

## 2. M1 · 工具变体系统

`src/widgets/chat/toolRenderers/variants.ts` 定义 8 种变体：

| 变体 | 工具示例 | 语义 |
|------|----------|------|
| search | `web_search`, `web_fetch` | 对外查询 |
| read | `read_file`, `list_dir` | 只读 |
| write | `write_file` | 写入新内容 |
| edit | `edit_file`, `apply_patch` | 修改已有内容 |
| code | `bash`, `execute_code`, `repl` | 代码执行 |
| network | `http_download`, `browser_navigate` | 网络操作 |
| memory | `memory_search`, `memory_save` | 记忆系统 |
| default | 其他 | 兜底样式 |

每种变体提供 `icon`（Lucide 图标）、`color`、`bgColor`、`summaryFn`。`ToolCallCard` 根据 `toolName` 查 `TOOL_VARIANT_MAP` 应用样式，无匹配时回退到 `default`。

接线：`registry.ts` / `index.ts` 暴露 `variantFor(toolName)`；各 Renderer（Bash / FileWrite / WebSearch）传入 `toolName` 以便查变体。

## 3. M2 · 推理过程展示

`ThinkingPanel`（`MessageMarkdownParts.tsx`）折叠预览策略：

- `isStreaming=true` → 取 reasoning 末行（流式期间展示最新内容）
- `isStreaming=false` → 取首行（完成后稳定摘要）
- 截断 60 字符

展开/折叠状态按 `mode`（detail/trace/result）隔离，使用 `thinkingExpansionKey` + `Map` 缓存；用户手动展开后，`prevModeRef` 守卫阻止 reset effect 把面板折回。

detail 模式 + 流式自动展开；trace/result 模式默认折叠。

## 4. M3 · 任务依赖图

`TaskDependencyGraph.tsx` 新增 SVG DAG 组件：

- 输入：`Task[]`（含 `blocked_by?: string[]`）
- 布局：Kahn 拓扑排序分层 → 按层级 x 坐标 + 同层内 y 均分
- 绘制：节点（taskId + 状态色）+ 有向边（箭头）
- 交互：点击节点跳转 `LaneDetailDrawer`

`TaskSummary` 模型新增可选字段 `blocked_by` / `label`。`LaneDetailDrawer` 新增 `peerTasks` 查找（从 `orchEvents` 同 `laneId` 任务集合）+ 依赖图区段。

## 5. M4 · 子智能体报告工具

`backend/tools/report_tool.py` 新增 `ReportTool`：

- schema：`name="report"`，参数 `summary`（str）/ `files_changed`（list[str]）/ `status`（success/partial/failure）/ `issues`（list[str]）
- 分类：`ToolCapability.READ`（无文件/配置/网络副作用，与 `structured_output` 同口径）
- 归入 `subagent` bundle（`tool_bundles.py`），仅子智能体可用
- `_INTENTIONALLY_UNPACKED`（`test_specialist_tool_packs_drift.py`）排除，不归入专家能力包

工具登记链：`tool_names.py` 新增 `REPORT_TOOLS = ("report",)` 并入 `ALL_BUILTIN_TOOL_NAMES`；`test_tool_bundles_parity.py` 黄金快照同步追加。

## 6. 验收

1. 工具调用卡片按工具名显示对应变体图标和颜色
2. 推理面板折叠预览在流式期间显示末行、完成后显示首行；按 mode 隔离展开状态
3. 任务依赖图正确渲染 DAG，支持节点点击跳转
4. 子智能体可调用 `report` 工具提交 summary/files_changed/status/issues

## 7. 后续演进（未在本 PR 范围）

- Phase 2：持续后台智能体支持
- Phase 3：工具呈现模式（native/code/both）
- Phase 4：智能体 Fork 播种机制
- Phase 5：插件式 UI Slot 系统
