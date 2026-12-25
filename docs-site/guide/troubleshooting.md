---
title: 故障排查
description: sage doctor、终端模式、日志与诊断包、常见问题。
---

# 故障排查

## sage doctor（一键环境体检）

`sage doctor` 运行 13 项安装/环境级检查，报告 CRITICAL / WARN / INFO 三级结果，覆盖率
最常见的"装好起不来"场景（conda 环境错配、8765 端口被占、数据目录不可写、配置损坏、
Python 版本不符、磁盘空间不足等）。

```bash
# 在 sage-backend 环境中
python -m backend.cli.doctor           # 体检
python -m backend.cli.doctor --json    # 机器可读（接监控）
python -m backend.cli.doctor --fix     # 可执行修复（部分项）
```

退出码：`0` 全过 / `1` 有 WARN / `2` 有 CRITICAL。细节见
[用户手册 §11](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/11-sage-doctor.md)。

## 终端模式（Sage Console）

桌面端打不开、浏览器也受限时，在终端里继续使用 Sage（聊天、恢复会话、审批、技能、任务、支持包）：

- Windows 安装版：开始菜单「Sage 终端模式」或 `SageCLI.cmd`
- 源码环境：`scripts/sage-cli.sh`（Linux/macOS）/ `scripts\sage-cli.bat`（Windows）

见 [用户手册 §66](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/66-sage-console.md)。

## 日志与诊断包

- 日志位置与查看方式：[用户手册 §06](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/06-diagnostics.md)
- **诊断包导出**：最近 50 次 LLM 调用（脱敏）打包 zip，发给支持人员
  （托盘菜单 / 设置页入口），见
  [用户手册 §15](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/15-diagnostic-export.md)

## 常见问题

**记忆系统不工作？** 检查 `EMBEDDING_MODEL` 配置与 `sqlite-vec` 是否就绪（`pip show sqlite-vec`）；
设置 → 诊断里跑 Sage Doctor。

**Win7 下无法运行 / 哪里下载？** 从 [LTS release](https://github.com/oneMuggle/sage/releases?q=tag%3Av*-lts)
下载 win7 安装包；需 KB3033929，仅 x64。

**端口被占用？** 后端默认 `8765`、Vite 默认 `1420`，用 `PYTHON_BACKEND_PORT` / `VITE_DEV_PORT` 修改。

**安装包为什么 100MB+？** Electron 自带 Chromium 与打包的 Python 运行时（Win7 LTS 与完全离线的代价）。

**记忆占用空间？** 设置 → 记忆策略调整保留期或手动修剪；进化系统会定期摘要归档。
