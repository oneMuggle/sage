---
title: 插件开发
description: 30 分钟跑通第一个 Python tool 插件。
---

# 插件开发

从零生成一个 Python tool 插件：静态校验 → 独立子进程调用 → 登记静态索引。
完成标准是这条链全部退出 0：

```text
init -> validate -> dev(invoke) -> index build -> index validate/search
```

## 三个状态

Sage 刻意把"登记""启用"和"运行"拆开：

| 动作 | 实际发生什么 | 会不会执行插件代码 |
| --- | --- | --- |
| 安装插件记录 | 保存 manifest、版本和本地安装路径 | 否 |
| 启用插件记录 | 把生命周期状态改成 enabled | 否 |
| 启动运行 | 为 enabled 记录拉起独立 Python worker，加载 tool 入口 | **是** |

进程外 worker 提供崩溃隔离、超时和资源边界，但它仍以当前 OS 用户运行，**不是安全沙箱**。
只运行你审阅过的代码。manifest 权限声明用于安装确认与审计，不等于操作系统级强制隔离。

## 前置条件

- 已克隆仓库并按 [贡献指南](./contributing) 准备好后端 Python 环境
- 插件代码兼容 Python 3.8；脚手架只依赖标准库、不 import `backend.*`（独立可测）

```bash
python -m backend.cli.plugin templates     # 看模板
```

## 快速路径

```bash
python -m backend.cli.plugin init <name>        # 生成插件骨架
python -m backend.cli.plugin validate <dir>     # 静态校验 manifest 与入口
python -m backend.cli.plugin dev <dir>          # 进程外调用一次
python -m backend.cli.plugin index build        # 登记静态索引
python -m backend.cli.plugin index validate --search <query>
```

（打包环境的 `sage plugin ...` 是 `python -m backend.cli.plugin` 的等价 wrapper。）

## 插件工具如何进入对话

声明了参数 `input_schema` 的 tool，在 runtime 显式启动后，会以
`plugin__<plugin>__<capability>` 的名字发布给聊天 Agent 的 `ToolRegistry`；
runtime 停止或失败时同步消失。安装/启用记录本身不会暴露工具。

`skill`、`hook`、`mcp_server`、`command` 可以写进 manifest（schema 1.0），
当前宿主只执行 Python `tool` capability。

延伸：用户手册
[插件开发：30 分钟跑通第一个插件](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/21-plugin-development.md)
