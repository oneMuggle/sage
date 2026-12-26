# 工具渲染器扩展面：动态注册 API + 内置渲染器扩展（P2-P）

> 2026-12-15 · 第五轮对标（round5）"调用展示"缺口之一。

## 1. 背景

- `src/widgets/chat/toolRenderers/registry.ts` 此前只有 3 类专用渲染器
  （bash / write_file+edit_file / web_search），高频工具 `read_file`、`list_dir`、
  `grep_search`、`glob_search`、`symbol_search`、`web_fetch`、`http_download`
  全部落到通用卡；
- 注册表为静态 `Readonly<Record>`，无运行时注册入口——插件 / MCP 工具无法提供
  专用渲染器。

## 2. 实现

### 2.1 动态注册 API（`registry.ts`）

- 注册表改为可变 `Map`（内置映射在模块初始化写入）；
- 新增导出：
  - `registerToolRenderer(names: string | string[], renderer)` —— 单名/多名、去空白、
    去重；同名后注册覆盖先前者（插件/扩展入口）；
  - `unregisterToolRenderer(names)` —— 未知名称静默忽略；
  - `listRegisteredToolRenderers()` —— 排序后的已注册工具名（审计/调试）。
- `resolveToolRenderer` / `resolveToolVariant` 签名与行为不变（未知名仍返回 null
  由调用方降级通用卡）。

### 2.2 新内置渲染器（沿用 `ToolCallCard` 外壳）

| 渲染器 | 工具 | 展示 |
|---|---|---|
| `FileReadToolRenderer` | `read_file` / `list_dir` | 文件名点击右侧面板预览（同 `FileWriteToolRenderer` 交互）；摘要 = 总行数（`total_lines`/content 行数）或目录条目数（`items`） |
| `SearchToolRenderer` | `grep_search` / `glob_search` / `symbol_search` | 标题 = Search + pattern/query；摘要 = 匹配数/文件数/总数（`num_matches`/`num_files`/`total`/数组长度）；正文 = Pattern + 搜索根路径 |
| `FetchToolRenderer` | `web_fetch` / `http_download` | 标题 = verb + host（URL 解析失败回退原文）；正文 = 完整 URL；附证据预览 |

`Message.tsx` 已通过 `resolveToolRenderer(tc.name)` 分派 —— 新内置注册即自动生效，
无接入改动；`index.ts` barrel 同步导出新组件与注册 API。

## 3. 测试

- 新增 `__tests__/registry.dynamic.test.tsx`（10 例）：内置扩展映射（7 个新工具）、
  运行时注册/注销、多名称与空白名清洗、后注册覆盖、注销后返回 null；三个新渲染器
  的行数/条目数/匹配数/host 渲染断言。
- 前端 `toolRenderers` 套件 **10 文件 / 54 passed**；`tsc --noEmit` 通过；
  prettier/eslint 通过；架构棘轮全绿。

## 4. 风险与后续

- 注册表为可变全局 `Map`：测试需在 `afterEach` 注销自定义注册；内置映射模块初始化
  写入，不受运行时注册影响。
- 渲染器纯展示，不改变事件/状态语义；预览复用 `useRightPanelStore.openFilePreview`。
- 后续：插件/MCP 侧渲染器注册入口随插件系统接入；更多办公类工具专用卡按需增补。
