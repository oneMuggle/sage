# 工具渲染器扩展面：动态注册 API + 内置渲染器扩展（P2-P）

> 2026-12-15 · 分支 `feat/frontend-p2p-tool-renderer-registry` · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标（round5）"调用展示"缺口之一：

- `src/widgets/chat/toolRenderers/registry.ts` 目前只有 **3 类**专用渲染器
  （bash / write_file+edit_file / web_search），而后端内置约百工具；
  `read_file`、`list_dir`、`grep_search`、`glob_search`、`symbol_search`、
  `web_fetch`、`http_download` 等高频工具全部落到通用卡（虽然通用卡已有
  证据预览，但缺少针对性的标题/摘要/路径交互）。
- 注册表是静态 `Readonly<Record>`，**没有运行时注册入口** —— 插件 / MCP 工具
  无法提供专用渲染器。

目标：

1. **动态注册 API**：`registerToolRenderer(names, renderer)` /
   `unregisterToolRenderer(names)` / `listRegisteredToolRenderers()`；注册表改
   可变 `Map`（内置映射不变）；未知名仍返回 null 由调用方降级通用卡。
2. **新增 3 个内置渲染器**（沿用 `ToolCallCard` 外壳与既有视觉风格）：
   - `FileReadToolRenderer`：`read_file` / `list_dir` —— 文件名点击在右侧面板
     预览（沿用 `FileWriteToolRenderer` 的 openFilePreview 交互），摘要显示
     行数 / 条目数；
   - `SearchToolRenderer`：`grep_search` / `glob_search` / `symbol_search` ——
     标题显示 pattern/query，摘要显示匹配数 / 文件数；
   - `FetchToolRenderer`：`web_fetch` / `http_download` —— 标题显示 verb + host，
     正文显示完整 URL，摘要显示结果字节/状态提示。
3. `Message.tsx` 已通过 `resolveToolRenderer(tc.name)` 分派 —— **无需改动**
   （新内置注册即自动生效）。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `src/widgets/chat/toolRenderers/registry.ts` | 静态表 → 可变 `Map`；新增 `registerToolRenderer` / `unregisterToolRenderer` / `listRegisteredToolRenderers`；内置注册表加入新工具 |
| `src/widgets/chat/toolRenderers/FileReadToolRenderer.tsx`（新） | read_file / list_dir 渲染器 |
| `src/widgets/chat/toolRenderers/SearchToolRenderer.tsx`（新） | grep_search / glob_search / symbol_search 渲染器 |
| `src/widgets/chat/toolRenderers/FetchToolRenderer.tsx`（新） | web_fetch / http_download 渲染器 |
| `src/widgets/chat/toolRenderers/index.ts` | barrel 导出新组件与注册 API |
| `src/widgets/chat/toolRenderers/__tests__/registry.dynamic.test.tsx`（新） | 动态注册/注销/覆盖/空白名忽略/内置映射含新工具 + 新渲染器渲染断言 |

## 实施步骤

- [x] 步骤 1：registry 动态注册 API + 内置扩展
- [x] 步骤 2：三个新渲染器组件 + barrel 导出
- [x] 步骤 3：vitest（10 文件 / 54 passed）+ tsc / lint / prettier
- [ ] 步骤 4：技术章节归档（§219）；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 5：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- 注册表为可变全局 `Map`：测试间需 `unregister` 清理自定义注册（测试用例内成对
  注销）；内置映射在模块初始化写入，不受运行时注册影响。
- 渲染器纯展示：不改变事件/状态语义；点击预览复用 `useRightPanelStore.openFilePreview`。
- 后续：插件/MCP 侧的渲染器注册入口（随插件系统）、工具参数/输出流式化（已在
  P2-O 由并行批次处理）。
