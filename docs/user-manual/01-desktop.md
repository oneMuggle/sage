# 01. 桌面端安装与启动（Desktop Installation & Startup）

**最后更新**：2026-06-06
**适用版本**：Sage v0.1（桌面端）

## 1.1 系统要求

| 系统 | 最低 | 推荐 | 备注 | 下载来源 |
|------|------|------|------|---------|
| Windows 11 | ✅ | ✅ | Electron 内置 Chromium 106 | main release |
| Windows 10 | ✅ | ✅ | 1809+ (Electron 内置 Chromium) | main release |
| **Windows 7 SP1 x64** | ⚠️ LTS only | ⚠️ x64 only | main release 不再支持; KB3033929 必需 | **LTS release** (`v*-lts` tag) |
| macOS 12+ | ⏳ Phase 3 | ⏳ Phase 3 | 暂未发布 | — |
| Ubuntu 22.04+ | ✅ | ✅ | GTK + WebKitGTK 4.1 | main release |
| Linux 通用 (glibc 2.28+) | ✅ | ✅ | AppImage 通用 | main release |

## 1.2 安装 Windows

### 1.2.1 Windows 10 / 11 安装 (main release)

1. 从 main release 页面下载 `Sage-Setup-${version}-win10.exe`
2. 双击运行, 按向导安装 (默认 HKCU, 无需管理员权限)
3. 安装阶段静默装 VC++ 2015-2022 Redistributable (已装会跳过)
4. 桌面出现 Sage 快捷方式, 双击启动

**入口**: https://github.com/oneMuggle/sage/releases/latest

### 1.2.2 Windows 7 SP1 安装 (LTS release)

> ⚠️ **2026-06-23 起**: main release 不再支持 Win7。Win7 用户请下载 LTS release。

1. **前置**: 装 **KB3033929** (SHA-2 代码签名, 2016 年发布) — Win7 SP1 必装, 否则 Sage.exe 启动被拒
2. 从 LTS release 页面下载 `Sage-Setup-${version}-win7.exe`:
   https://github.com/oneMuggle/sage/releases?q=tag%3Av*-lts
3. 双击 `.exe` 运行安装 (NSIS, HKCU, 无需管理员)
4. 安装阶段静默装 VC++ 2015-2022 Redistributable
5. 桌面出现 Sage 快捷方式, 双击启动
6. **x64 only** — Electron 21 不支持 Win7 32-bit

**已知限制**（基于 EOL 技术栈 Electron 21.4.4 + Chromium 106）:

- 不保证 Win7 GPU 驱动兼容, 启动时已禁用硬件加速 (`--disable-gpu`)
- 7 个 Chromium 启动开关在 `electron/main.ts` 行内注释完整记录
- 详见 [`../technical/31-win7-lts.md` §6 风险声明](../technical/31-win7-lts.md)

### 1.2.3 验证安装

启动 Sage 后：
- 任务栏图标显示
- 主窗口打开
- 状态栏显示「就绪」

## 1.3 安装 macOS

1. 下载 `sage_0.1.0_x64.dmg`
2. 双击挂载
3. 拖动 Sage.app 到 Applications
4. 首次打开可能需「系统设置 → 隐私与安全 → 仍要打开」

## 1.4 选择合适的安装版本

> 自 v0.5.0 起，Sage 提供 4 个发布档位（alpha / beta / RC / stable），用户可根据风险偏好选择。普通用户请始终下载 **stable** 版本。

### 档位对比

| 档位 | 适合谁 | 风险 | 更新频率 | 安装包名示例 |
|------|--------|------|----------|--------------|
| **Stable** (推荐) | 所有用户 | 低 | main milestone 闭合时 | `Sage-Setup-0.5.0-win10.exe` |
| **RC / Preview** | 早期采用者 | 中 | RC 阶段 | `Sage-Setup-0.5.0-rc.exe` |
| **Beta** | 测试贡献者 | 中高 | beta 阶段 | `Sage-Setup-0.5.0-beta.exe` |
| **Alpha** | Sage 贡献者 | 高 | merge 后即发 | `Sage-Setup-0.5.0-alpha.exe` |

Win7 用户请从 LTS release 下载对应档位，artifact 同步带 `-lts` 后缀（如 `Sage-Setup-0.5.0-beta-lts.exe`）。

### 怎么装预发布版？

1. 访问 [Sage Releases](https://github.com/oneMuggle/sage/releases)
2. 点击 "Tags" 或筛选 "Pre-release"
3. 下载对应档位的 installer
4. ⚠️ 预发布版可能含已知 bug，重要数据请先备份

### 怎么回滚到 Stable？

下载最新 stable installer 覆盖安装即可。数据/配置保留在 `~/.config/sage/`。

## 1.5 安装 Linux

### Debian/Ubuntu
```bash
sudo dpkg -i sage_0.1.0_amd64.deb
sudo apt install -f  # 解决依赖
sage
```

### Fedora/RHEL
```bash
sudo dnf install sage-0.1.0.x86_64.rpm
sage
```

### AppImage（通用）
```bash
chmod +x sage_0.1.0_x86_64.AppImage
./sage_0.1.0_x86_64.AppImage
```

## 1.6 启动与配置

### 首次启动

1. 启动 Sage
2. 打开「设置」页面
3. 配置 LLM Provider：
   - **API Base URL**：`https://api.openai.com/v1`（或自部署端点）
   - **API Key**：填入你的 LLM Provider 密钥
   - **Model**：选择模型（如 `gpt-4o`、`claude-3.5-sonnet`）
4. 点击「测试连接」验证
5. 回到「聊天」页面开始对话

### 配置文件位置

| 平台 | 路径 |
|------|------|
| Windows | `%APPDATA%\Sage\settings.json` |
| macOS | `~/Library/Application Support/Sage/settings.json` |
| Linux | `~/.config/Sage/settings.json` |

> **自定义位置**：Windows 安装向导的「用户数据位置」页可以把全部用户数据
> （上表路径 + 下文的 `~/.sage` 内容）放到自选目录（例如 `D:\SageData`）。
> 选好后应用与命令行工具都会自动使用新位置；也可以用环境变量
> `SAGE_USER_DATA_DIR`（数据根）与 `SAGE_HOME`（`~/.sage` 等价目录）手动覆盖。
> 安装后也可在 **设置 → 基础 → 数据存储位置** 中更改位置：应用会把现有数据
> 复制到新的空目录并提示重启（重启后生效；原目录保留为备份，可手动删除），
> 也可以一键「恢复默认位置」。

## 1.7 常见问题

### Q: 启动报「端口被占用」

A: Sage 后端使用 8765 端口。如果被占用，关闭占用程序或修改 `backend/main.py` 的 `PYTHON_BACKEND_PORT`。

### Q: macOS 报「无法打开，因为来自身份不明的开发者」

A: 系统设置 → 隐私与安全 → 仍要打开。

### Q: Linux 启动黑屏

A: 检查 WebKitGTK：`sudo apt install libwebkit2gtk-4.1-0`。

### Q: 聊天发送没反应

A: 检查「设置」页面的 LLM Provider 配置 + API Key 是否正确。

### Q: 启动时页面空白 / 文档工作台红条「后端服务尚未就绪」

A: Sage 在冷启动期间会自动等待后端就绪并重试失败的拉取（侧边栏会话、聊天消息、文档工作台状态），通常 1–2 秒内自动恢复。若持续失败：
- 聊天/侧边栏/文档工作台：保持页面不动，等待后端就绪后会自动刷新。
- 项目总览页：顶部出现带「重试」按钮的提示条时，点击重试即可。
- 仍然异常：关闭 Sage 再打开；如仍不恢复，运行 `npm run doctor`（Win7 用 Sage 修复工具）体检。

## 1.8 卸载

### Windows
设置 → 应用 → Sage → 卸载

卸载过程中会询问「是否同时删除 Sage 用户数据？」：

- 默认按钮是「否」——保留聊天记录、设置、模型、日志，以及技能、人设、
  全局规则（`~/.sage` 或自定义数据目录下的 `.sage`）。日后重新安装 Sage
  可继续使用。
- 选择「是」将永久删除上述目录（安装时选择了自定义数据目录的，显示并删除
  的就是该目录）。清理结果写入 `%TEMP%\Sage-uninstall-report.txt`。
- 升级安装/应用内自动更新**不会**触发该询问，也不会触碰用户数据。
- 静默卸载（`Uninstall Sage.exe /S`）默认保留用户数据；加 `/CLEAN_DATA`
  参数可静默清理。

### macOS
拖动 Sage.app 到废纸篓

### Linux
```bash
sudo apt remove sage   # Debian
sudo dnf remove sage   # Fedora
```
卸载后用户数据默认保留；如需删除：`rm -rf ~/.config/Sage ~/.sage`（或你
设置的 `SAGE_USER_DATA_DIR` / `SAGE_HOME` 目录）。

## 1.9 数据与隐私

- **聊天历史** 存储在本地 SQLite：`%APPDATA%\Sage\sage.db`
- **API Key** 存储在本地 `settings.json`（明文，建议自行加密磁盘）
- **审计日志**：`%APPDATA%\Sage\audit\audit.jsonl`
- **技能 / 人设 / 全局规则 / 文献缓存**：`~/.sage`（安装时选择了自定义
  数据目录的，位于 `<自定义目录>\.sage`）
- **不上传任何数据到第三方**（除 LLM Provider API 调用）
