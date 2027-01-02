---
title: 自建服务与内网部署
description: 接入自部署的 MinerU 文档解析、DrawIO 图表服务；把 Sage 部署成内网 Web 服务（Web 模式 + 反向代理 + 备份）；以及文档站的内网托管方法。
---

# 自建服务与内网部署

## 可接入的自部署服务

Sage 支持把你**自己部署的服务**接进来使用，目前有两类：

| 服务 | 用途 | 在哪配置 |
|---|---|---|
| **MinerU** | 高保真文档解析：把 PDF / 图片等文档转成结构化文本、表格、公式 | 设置页「MinerU 文档解析」卡片 |
| **DrawIO** | 让 AI 画出可缩放、可下载的流程图 / 架构图 | 环境变量 |

不需要任何云端账号——只要你的服务在自己或内网环境可访问即可。

### 配置 MinerU

打开「**设置 → 外部服务 → MinerU 文档解析**」，填写卡片：

| 字段 | 怎么填 |
|---|---|
| **服务地址（Base URL）** | 你的 MinerU 服务地址，例如 `http://10.0.0.8:8000` |
| **API Key** | 服务若要求鉴权则填写；留空表示匿名访问 |
| **启用** | 勾选后才会在对话里真正调用 MinerU |
| **在聊天附件中使用** | 勾选后，直接拖进对话的文档会走 MinerU 解析 |

保存后卡片顶部会显示**服务状态**：「服务可达」（括号里是对方的鉴权模式）或「服务不可达」（括号里给出原因）。API Key 会**加密后**保存在本机，界面上不会明文回显。

### 用 AI 画图（DrawIO）

部署好 DrawIO 之后，在对话里描述你要的图即可，例如「画一个『用户下单 → 支付 → 发货』的三节点流程图」。AI 生成的图表直接显示在对话气泡里，是可交互的嵌入图：拖拽移动、Ctrl + 滚轮缩放、适应屏幕 / 实际大小、下载 PNG / SVG、全屏。刷新页面或切换会话后图表依然在（已存入本地媒体库）。

### 部署 DrawIO

DrawIO 通过环境变量接入，不需要在设置页填：

| 环境变量 | 说明 | 示例 |
|---|---|---|
| `DRAWIO_BASE_URL` | DrawIO 图编辑器的地址 | `http://localhost:8080` 或 `https://embed.diagrams.net` |
| `CHROME_PATH` | 用于渲染的系统 Chrome / Edge 路径 | `C:\Program Files\Google\Chrome\Application\chrome.exe` |

最简单的自部署办法：

```bash
docker run -d --name sage-drawio -p 8080:8080 jgraph/drawio
export DRAWIO_BASE_URL=http://localhost:8080
```

然后正常启动 Sage 桌面端即可。

## 内网服务器部署（Web 模式）

Sage 可以作为**内网 Web 服务**运行：后端以 headless 方式运行并托管前端，用户通过浏览器访问。

```
用户浏览器 ──HTTPS──▶ nginx / caddy（TLS 终止）
                          │ 同源反代
                          ▼
              Sage 后端（python -m backend.main）
              SAGE_WEB_MODE=1 托管 dist-web + /api/v1/*
```

- 后端默认仅监听 `127.0.0.1:8765`，由同机反代对外暴露；
- 前端为 `npm run build:web` 产物 `dist-web/`，由后端在 Web 模式下直接托管；
- 仓库自带部署模板：`scripts/deploy/`（`sage.env.example`、`sage-backend.service`、`nginx.conf.example`、`Caddyfile.example`、`backup.sh`）。

### 前置依赖

| 依赖 | 说明 |
|---|---|
| Python 3.10+ 环境 | 独立 venv / conda 环境，安装 `backend/requirements.txt` |
| Node.js（仅构建期） | 执行 `npm ci && npm run build:web`，产物 `dist-web/` 随代码部署 |
| 内网 LLM 端点 | OpenAI 兼容 `/chat/completions`（Sage 对话必需） |
| HTTPS 证书 | 内网 CA 签发，供反代使用 |
| 磁盘与用户 | 专用系统用户 `sage` 与数据目录 `/var/lib/sage` |

### 安装步骤

```bash
# 1) 系统用户与目录
sudo useradd --system --home /var/lib/sage --create-home sage
sudo mkdir -p /etc/sage /var/lib/sage/data /var/backups/sage
sudo chown -R sage:sage /var/lib/sage /var/backups/sage

# 2) 代码与依赖（示例部署到 /opt/sage）
cd /opt/sage && npm ci && npm run build:web
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt

# 3) 环境变量（含访问令牌，权限 0600）
sudo cp /opt/sage/scripts/deploy/sage.env.example /etc/sage/sage.env
sudo chmod 600 /etc/sage/sage.env
# 编辑 /etc/sage/sage.env：至少替换 SAGE_LOCAL_AUTH_TOKEN（生成方式见文件注释）

# 4) systemd
sudo cp /opt/sage/scripts/deploy/sage-backend.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now sage-backend

# 5) 反向代理（nginx / caddy 模板见 scripts/deploy/）
sudo cp /opt/sage/scripts/deploy/nginx.conf.example /etc/nginx/conf.d/sage.conf
sudo nginx -t && sudo systemctl reload nginx
```

### 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `SAGE_WEB_MODE` | 未设置 | `1` 启用 Web 模式（后端托管 dist-web） |
| `SAGE_LOCAL_AUTH_TOKEN` | 进程内随机 | 本地能力凭据；部署时必须显式设置强随机值 |
| `PYTHON_BACKEND_PORT` | `8765` | 后端端口（反代指向它） |
| `SAGE_BACKEND_HOST` | `127.0.0.1` | 后端监听地址；推荐保持回环由反代对外 |
| `SAGE_USER_DATA_DIR` | `backend/data` | 用户数据目录（调度任务、日志、技能等） |
| `SAGE_DB_PATH` | `<仓库>/data/sage.db` | SQLite 主库路径 |
| `SAGE_WEB_DIST_PATH` | `<仓库>/dist-web` | 前端产物目录覆盖 |
| `SAGE_LOG_LEVEL` | `info` | 日志级别 |

### 验证与排障

```bash
curl -s http://127.0.0.1:8765/health                     # 后端健康
curl -sI https://sage.internal/ | head -1                # Web 页面（经反代）
```

浏览器打开 `https://sage.internal/?token=<token>` 后应能看到对话界面并完成一轮对话，流式回答逐字出现。

| 症状 | 排查 |
|---|---|
| `/health` 不通 | `systemctl status sage-backend`、`journalctl -u sage-backend -n 200` |
| 页面 401「本地授权凭据无效或缺失」 | URL 的 `?token=` 与 `/etc/sage/sage.env` 的 `SAGE_LOCAL_AUTH_TOKEN` 是否一致 |
| 流式回答卡住到结束才显示 | 反代未关闭缓冲：nginx 需 `proxy_buffering off;`，caddy 需 `flush_interval -1` |
| 端口被占用 | `ss -ltnp` 查看 8765 占用；调整 `PYTHON_BACKEND_PORT` |
| 页面打不开但后端正常 | `dist-web/index.html` 是否存在（执行过 `npm run build:web`） |

### 安全注意

- `/etc/sage/sage.env` 含访问令牌，权限 `0600` 且属主 root；不进入版本库；
- 反代仅监听内网，不要将 8765 端口直接暴露在防火墙之外；
- 部署模板占位令牌（`change-me…`）会在启动时被拒绝，防止漏改直接上线；
- 反代应关闭或脱敏访问日志（避免 `?token=` 落盘）。

### 备份、恢复与升级

- 备份脚本：`scripts/deploy/backup.sh` —— 一致性备份 SQLite + 打包用户数据目录 + 按保留期清理（默认 14 天）。`BACKUP_ROOT`（默认 `/var/backups/sage`）、`SAGE_USER_DATA_DIR`、`SAGE_DB_PATH`、`RETENTION_DAYS`。
- 定时示例（`sudo crontab -u sage -e`）：

```text
30 2 * * * /opt/sage/scripts/deploy/backup.sh >> /var/lib/sage/backup.log 2>&1
```

- 恢复：停服务 → 清掉 `sage.db-wal` / `sage.db-shm` → 拷回主库并解开 `user-data.tar.gz` → `PRAGMA integrity_check` 校验 → 修 owner → 启动。
- 升级：先备份 → `git pull` → `pip install -r backend/requirements.txt` → `npm ci && npm run build:web` → `systemctl restart sage-backend` → 验证 `/health`。

## MCP 服务与内网云盘

MCP 服务器在 **设置 → MCP**（或 `POST /api/v1/mcp/servers`）添加，其 `env` / `headers` 中的敏感值会加密后落盘（SecretBox）。

`mcp__` 前缀工具按外部执行面门禁：`read_only` 模式拒绝，`workspace_write` 每次调用需审批（弹窗的 remember 选项不生效），`full_access` 放行。

仓库自带一个零依赖的 **WebDAV MCP 原型**（`scripts/webdav-mcp-server/server.py`），可把内网 WebDAV 云盘以只读方式暴露为 `webdav_list` / `webdav_stat` / `webdav_read` 三个工具。配置全走环境变量：`WEBDAV_BASE_URL`（必填）、`WEBDAV_USERNAME` / `WEBDAV_PASSWORD` 或 `WEBDAV_BEARER_TOKEN`、`WEBDAV_VERIFY_TLS`（内网自签设 0）、`WEBDAV_MAX_READ_BYTES`、`WEBDAV_ALLOWED_HOSTS`。用法见 `scripts/webdav-mcp-server/README.md`。

## 文档站内网部署

本文档站是一个合并的静态站点（首页 = 宣传页，文档在 `guide/` `develop/` `reference/`），可完全内网托管：

```bash
cd docs-site
npm install
npm run site:build:intranet   # SITE_BASE=/ 构建，产物在 docs-site/.vitepress/dist/
```

把 `dist/` 整个目录拷到内网静态服务器（nginx / IIS / 任意 HTTP 服务）即可。**不要**用 `file://` 直接打开 HTML。

```nginx
server {
    listen 80;
    server_name sage-docs.internal;
    root /srv/sage-site;        # 指向 dist 目录
    index index.html;

    location / {
        try_files $uri $uri/ $uri.html =404;
    }
}
```

本地快速验证：`cd docs-site && npm run site:preview`（VitePress 预览）或在 dist 上跑 `python -m http.server`。

**下载链接可改指向内网镜像**：站点根目录的 `site-config.json` 控制宣传页各下载按钮的最终地址，部署后直接编辑该文件即可生效，无需重新构建：

```json
{
  "downloads": {
    "windows": "http://mirror.internal/sage/Sage-Setup-latest.exe",
    "linuxAppImage": "http://mirror.internal/sage/Sage-latest.AppImage",
    "linuxDeb": "http://mirror.internal/sage/sage-latest_amd64.deb",
    "windows7": "http://mirror.internal/sage/Sage-Setup-win7.exe"
  }
}
```

- 键名与宣传页下载按钮一一对应（`data-download` 属性）；留空或不配置时回退到页面内嵌的 GitHub 直链。
- 站点内的外部 GitHub 链接（如 `reference/links.md` 中的仓库文档链接）在内网不可达，属已知限制。

---

**延伸**：[模型与端点](./models) · [技能与 MCP](./skills) · [终端模式（Console）](./console)
