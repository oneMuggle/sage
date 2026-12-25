---
title: 快速开始
description: 安装 Sage，配置模型端点，完成第一个任务。
---

# 快速开始

本页用 5 分钟带你从零开始：安装 → 配置模型 → 运行第一个任务。

## 1. 安装

从 [GitHub Releases](https://github.com/oneMuggle/sage/releases) 下载对应平台的安装包：

| 平台 | 产物 |
| --- | --- |
| Windows 10+ | `Sage-Setup-<version>-win10.exe` |
| Linux | `sage_<version>_amd64.deb` / `Sage-<version>.AppImage` |
| macOS | Releases 中的对应资产 |
| Windows 7 SP1 x64 | `Sage-Setup-<version>-win7.exe`（[LTS 通道](https://github.com/oneMuggle/sage/releases?q=tag%3Av*-lts)，完全离线） |

各平台细节见 [安装与平台](./installation)。

## 2. 配置模型

首次启动会进入引导页。填入一个 **OpenAI 兼容端点**（或本地模型地址）即可开始：

- 端点 URL（如 `https://api.openai.com/v1`）与 API Key
- 模型名

之后可以在 **设置 → 模型与服务** 里增删端点、调整优先级与故障转移，详见 [模型与端点](./models)。

## 3. 运行第一个任务

在会话输入框里直接说要做什么，例如：

> 帮我写一份项目周报，引用格式用 GB/T 7714，目录自动生成

Sage 会调用 Office 工具链生成 `.docx` 并回读校验格式，产物落盘在你的工作区里，可随时预览、回滚。

## 4. 界面导览

- **会话**：与 Sage 对话；左侧是会话列表，右侧可展开产物面板（Artifacts）
- **项目**：在侧边栏登记本地目录为项目，绑定工作区后可读写文件、运行工具；项目说明/指令/资料会被带入对话
- **设置**：端点、模型、编排、权限与工具、MCP、插件与技能、记忆、更新源等（`Ctrl+K` / `Cmd+K` 可搜索设置项）
- **工具审批**：涉及写入、删除、命令执行等高风险操作时，会弹出审批框；可单次批准或按项目放行

## 下一步

- [模型与端点](./models) — 多端点、故障转移、本地模型
- [Office 全链路](./office) — 让 Sage 直接交稿
- [科研流水线](./research) — 从选题到定稿的论文工作台
- [故障排查](./troubleshooting) — 起不来、白屏、端口冲突怎么办
