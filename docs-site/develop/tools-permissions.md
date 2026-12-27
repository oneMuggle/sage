---
title: 工具与权限模型
description: 工具注册表、审批流、权限快照、审批租约与 allowed paths。
---

# 工具与权限模型

## 工具注册表

- 后端 `backend/tools/` 维护内置工具注册表（文件读写 / bash / 搜索 / Office / 浏览器 / 子代理等），
  按 tool bundle 装配
- 每类工具带风险分类；运行时门禁（PermissionEnforcer）据此决定：自动放行 / 需审批 / 拒绝
- 插件工具（`plugin__<plugin>__<capability>`）与 MCP 工具（`mcp__` 前缀）经同一门禁

## 审批流

- 命中"需审批"的操作弹审批框：**拒绝 / 允许一次 / 项目级允许**
- 结构化审批状态（待办清单、待确认步骤、提问）走统一的 Pending Interaction 注册表，
  带倒计时与 waitReason
- 审批等待有**租约**（ApprovalNotifyLease）：超时/中断优先处理，通知渠道不可用显式记录

## 子代理的权限快照

派发子代理时**钉死权限快照**：

- 继承父级时只收紧（取交集），父级广的 allow 不会下发给子代理
- `allowed_tools` 缺省 deny-by-default
- 审批租约随快照生效，保证子代理不能"顺手越权"

## 工作区与 allowed paths

- 工作区（项目）边界：**读取任意路径无需审批**；**工作区外写入**命中 `allowed_paths`
  自动放行，未命中弹审批（拒绝 / 允许 / 项目级允许）
- 新建项目可预填常用文档目录；`@`-mention 工作区外文件按白名单读取

## 可审计

- 操作/审批/门禁决策落审计日志（SQLite + 审计 jsonl）
- 工具展示信封与类型化错误契约：工具结果带 `display` / `error_info`，前端据此渲染徽章

延伸：技术专题
[§75 项目级文件访问控制](https://github.com/oneMuggle/sage/blob/main/docs/technical/75-allowed-paths.md) ·
[§225 权限快照与审批租约](https://github.com/oneMuggle/sage/blob/main/docs/technical/225-permission-snapshot-approval-lease.md) ·
[§239 工具卡折叠状态机](https://github.com/oneMuggle/sage/blob/main/docs/technical/239-tool-disclosure-state-machine.md)
