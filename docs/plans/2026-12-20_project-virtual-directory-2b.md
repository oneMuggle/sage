# 项目身份解耦 2B：可选工作目录与虚拟项目

> 日期: 2026-12-20
> 分支: `feat/project-virtual-directory` / `feat/project-virtual-directory-win7`
> 前置: 2A 会话显式归属（PR #3926 / #3927）

## 1. 目标

把 `projects.path` 从“项目身份”降级为可选能力：

- 虚拟项目：有名称、类型、规则、资料、里程碑、规程与会话，但没有目录。
- 目录项目：行为与现有版本保持一致。
- 无目录项目仍可打开、创建/复用会话、注入项目元数据与资料；所有依赖文件系统的功能返回明确的
  `409 project_path_unset`，而不是 500 或 410。

## 2. 数据与 API

- `projects.path` 改为可空且保留唯一性；SQLite 重建表迁移（保留全部现有列与项目 id，
  关闭/恢复外键检查，重建索引）。
- `Project.path: Optional[str]`；`ProjectRegisterRequest` 新增 `name` 与可空 `path`：
  - `path` 存在：沿用目录登记/幂等语义，可用 `name` 覆盖显示名。
  - `path` 缺失：必须有非空 `name`，`project_type` 默认 `personal`，创建新虚拟项目。
- `POST /projects/{id}/open` 与 `POST /projects/{id}/sessions`：无路径项目跳过
  `validate_workspace` 与工作区绑定，仍创建带 `project_id` 的会话。
- 所有文件系统路由（tree/location/bootstrap/scaffold/git/checkpoints/charter/
  from-file/context-budget/workspace-overview/git-status/diagnose/project wiki）在进入
  文件操作前统一返回 `409 project_path_unset`。
- 规则/规程的数据库能力继续可用；ProjectDocAdapter、规则导出/导入的文档层和
  上下文级联对空路径跳过文件层；wiki 队列跳过无路径项目。

## 3. 前端

- `ProjectSummary.path` 改为 `string | null`，所有展示使用“未绑定工作目录”，
  文件操作入口在空路径时隐藏/禁用。
- 项目创建向导增加「创建虚拟项目」入口：输入项目名、选择类型，跳过目录选择与 AI 扫描；
  虚拟项目不触发脚手架/检查点。
- 项目首页继续可对话、里程碑、规程、健康检查；项目结构里的目录/Git 区块在空路径时隐藏。
- 知识页：资料文本与约束继续可用，文件入库/工作区发现隐藏；设置页的目录初始化、
  外部路径、Wiki 生成、检查点、目录诊断等在空路径时隐藏或给出说明。

## 4. 验收

1. 现有目录项目数据无损迁移，仍可幂等登记与正常打开。
2. 创建虚拟项目后：列表可见、可打开、可新建对话、会话归属正确、M3 上下文注入不崩溃。
3. 虚拟项目访问目录能力返回 `409 project_path_unset`；数据库类功能正常。
4. `rules`、`playbook`、`constraints`、`materials`、`milestones` 对虚拟项目可用。
5. 删除虚拟项目与会话归属清理沿用 2A 行为。
6. main 与 win7 同实现并通过定向测试、typecheck、架构基线与 lint。
