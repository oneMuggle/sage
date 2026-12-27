---
title: 安装与平台
description: 平台矩阵、发布档位与从源码运行。
---

# 安装与平台

## 平台矩阵

Sage 维护两条独立的发布通道：

| 通道 | 分支 | 目标平台 | 产物 | 状态 |
| --- | --- | --- | --- | --- |
| main release | `main` | Win10+ / Linux / macOS | `Sage-Setup-<version>-win10.exe` / `sage_<version>_amd64.deb` / `Sage-<version>.AppImage` | 持续迭代 |
| LTS release | `release/win7` | **Windows 7 SP1 x64**（完全离线部署） | `Sage-Setup-<version>-win7.exe` | 维护至 2027-12-13 |

### Windows 7 LTS 注意

- 仅支持 **x64**，需预装 **KB3033929**（SHA-2 签名补丁）
- LTS 通道完全离线可用，带离线组件包（`.sagepkg`）与内网自检修入口
- main release 自 2026-06-23 起不再支持 Win7

## 发布档位

| 档位 | tag 格式 | 适合谁 | Release 标记 |
| --- | --- | --- | --- |
| alpha | `vX.Y.Z-alpha.N` | Sage 贡献者 | prerelease |
| beta | `vX.Y.Z-beta.N` | 公开测试者 | prerelease |
| rc / preview | `vX.Y.Z-rc.N` | 早期采用者 | prerelease |
| stable | `vX.Y.Z` | 全量用户 | latest |

Win7 LTS 派生 tag 追加 `-win7` / `-lts` 后缀。当前最新档位为 **Alpha**（`v0.4.9-alpha.*`）。

## 从源码运行

环境要求：Node.js ≥ 18、Python ≥ 3.11（主线）/ 3.8（win7 分支）。

```bash
git clone https://github.com/oneMuggle/sage.git
cd sage
npm install                                 # 前端 + Electron 依赖
cd backend && pip install -r requirements.txt && cd ..
cp .env.example .env                        # 按需填写模型端点 / API Key

# 终端 1：Python 后端（默认 :8765）
python -m backend.main
# 终端 2：Electron + Vite 开发模式
npm run electron:dev                        # 已含 --no-sandbox，自动构建并启动
```

常用脚本：`npm run typecheck` / `npm run lint` / `npm run test:run` / `bash scripts/pytest.sh`；
多分支并行开发用 `scripts/worktree.sh`（worktree 自动分配独立端口）。

## 安装后下一步

- [模型与端点](./models)
- [故障排查](./troubleshooting)
