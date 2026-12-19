# 项目身份解耦 2A：会话显式归属项目

> 日期: 2026-12-19
> 分支: `feat/project-identity-decouple` / `feat/project-identity-decouple-win7`
> 前置: 项目首页对话优先（PR #3847 / #3848）

## 1. 背景

现阶段“会话是否属于某个项目”的唯一判据是：

```text
session_workspace_bindings.active.workspace_path == projects.path
```

这带来三个问题：

- 会话换一个工作目录就不再属于原项目；同一目录下无法拆成两个项目/课题。
- 项目页的会话数、最近会话、项目会话列表全部依赖 workspace 绑定，项目身份与工具权限耦合。
- 删除项目后会话归属丢失，且会话无法在不改工作区的情况下移入/移出项目。

本批先把“项目归属”显式化，不改变“项目仍有工作目录”的现状。

## 2. 本批范围

### 2.1 数据与迁移

- `sessions` 新增可空 `project_id`，外键 `REFERENCES projects(id) ON DELETE SET NULL`。
- 仅在列首次创建时做一次回填：活跃 `session_workspace_bindings.workspace_path`
  匹配 `projects.path` 的会话写入对应 `project_id`（生成 `idx_sessions_project`）。
- `Session` 数据模型 / `to_dict` / 前端 Session 类型暴露 `project_id`；fork 继承源会话的
  `project_id`。

### 2.2 后端读写口径

- 项目会话列表与统计改为按 `sessions.project_id` 查询：
  `sessions_for_project(project_id)`、`count_sessions_for_project(project_id)`、
  `session_stats()` 返回以 project_id 为 key 的结果。
- `open_project`、`create_project_session` 新建会话时写入 `project_id`；仍保留工作区绑定。
- `PATCH /sessions/{session_id}` 支持 `project_id`（传 null/空串 = 移出项目）。
- M3 项目上下文注入（元数据、阶段里程碑、约束、资料）改为按 `session.project_id`
  取项目，不再依赖 workspace 路径匹配。
- 项目硬删除沿用外键 `ON DELETE SET NULL` 清理会话归属；归档保留归属。

### 2.3 前端

- 项目对话页增加「移出项目」与「移入已有对话」入口；
  移入列表来自 `sessionApi.list()`，可把其他项目/无项目会话改归当前项目。
- 新 `sessionApi.setProject(sessionId, projectId | null)` 复用 session_update IPC，
  透传 `projectId`（null 显式清空）。

## 3. 非目标（后续 2B）

- `projects.path` 允许为空、虚拟项目、无目录项目的 UI 与路由降级。
- SAGE.md 文件级上下文仍按工作区发现（workspace 能力），不随项目归属变化。
- 工具工作区绑定与项目归属自动联动（成员关系与工作区是两条轴）。

## 4. 验收

1. 同一会话只按 `project_id` 出现在一个项目的会话列表；改绑工作区不改变项目归属。
2. 项目创建会话写入 `project_id`，旧数据迁移后归属与原绑定一致。
3. 会话可通过 PATCH 移入项目/移出项目；移出后项目列表不再出现。
4. 项目统计（session_count/last_session_id）按显式归属计算；空项目为 0。
5. 删除项目后会话仍在，`project_id` 清空。
6. main 与 win7 同实现；win7 通过 Python 3.8 测试与全量前端定向门禁。
