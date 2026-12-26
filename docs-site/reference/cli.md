---
title: CLI 参考
description: sage doctor 与 Sage Console 终端模式命令速查。
---

# CLI 参考

## sage doctor — 环境体检

运行 13 项安装/环境级检查，输出 CRITICAL / WARN / INFO。

```bash
# 必须在 sage-backend 环境中运行（否则 conda_env 检查立刻 CRITICAL）
python -m backend.cli.doctor              # 体检
python -m backend.cli.doctor --json       # 机器可读（接监控 / CI）
python -m backend.cli.doctor --fix        # 可执行修复（部分项）
```

| 退出码 | 含义 |
| --- | --- |
| `0` | 全部通过 |
| `1` | 存在 WARN |
| `2` | 存在 CRITICAL |

- `SAGE_DOCTOR_ON_START=false` 可跳过 Electron 启动时的自动 doctor
- 覆盖场景：conda 环境错配、8765 端口被占（孤儿进程）、`~/.sage` 不可写、配置损坏、
  Python 版本不匹配、磁盘空间不足等

细节见 [用户手册 §11 sage doctor](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/11-sage-doctor.md)。

## Sage Console — 终端模式 REPL

桌面端打不开、浏览器也被限制（SSH / 无图形界面）时在终端继续使用 Sage：

| 场景 | 入口 |
| --- | --- |
| Windows 安装版 | 开始菜单「Sage 终端模式」或 `SageCLI.cmd` |
| Linux / macOS 源码 | `scripts/sage-cli.sh` |
| Windows 源码 | `scripts\sage-cli.bat` |

能力：聊天（流式）、恢复历史会话、切换模型、响应工具审批与提问、查看/执行技能、
查看/取消后台任务、生成支持包。headless 后端 + 瘦客户端（attach / spawn / 失联自动降级 rescue）。

细节见 [用户手册 §66 终端模式](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/66-sage-console.md) ·
技术专题 [§214 Sage Console](https://github.com/oneMuggle/sage/blob/main/docs/technical/214-sage-console.md)。

## 其他常用命令

```bash
python -m backend.cli.plugin templates    # 插件 CLI（见 develop/plugin）
python -m backend.cli.skills lint <dir>   # SKILL.md 静态校验
python -m backend.cli.harness check       # harness 预设检查
```
