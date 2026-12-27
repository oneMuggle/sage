# 231 · 内网服务器部署与运维（Web 模式 + 反向代理 + 备份）

> 2026-12-17 · 内网服务器化平台计划 M0（`docs/plans/2026-12-14_sage-intranet-platform.md`）
> 适用分支：main。P0 试点口径：单机 headless 后端 + Web 模式 + 同机反向代理；
> 用户认证 / 多租户在 M2 引入（见计划 §5.2），本阶段的共享令牌仅限可信小范围试点。

## 1. 部署形态

```
用户浏览器 ──HTTPS──▶ nginx / caddy（TLS 终止）
                          │ 同源反代
                          ▼
              Sage 后端（python -m backend.main）
              SAGE_WEB_MODE=1 托管 dist-web + /api/v1/*
```

- 后端默认仅监听 `127.0.0.1:8765`（`SAGE_BACKEND_HOST` 缺省），由同机反代对外暴露；
- 前端为 `npm run build:web` 产物 `dist-web/`，由后端在 Web 模式下直接托管，前后端同源，无 CORS 问题；
- 相关既有能力：`docs/technical/152-web-fallback-mode.md`（Web 模式）、`docs/technical/211-sage-console.md`（CLI 瘦客户端，可 `--attach-url` 连远程）。

## 2. 前置依赖

| 依赖 | 说明 |
|---|---|
| Python 3.10+ 环境 | 独立 venv / conda 环境，安装 `backend/requirements.txt` |
| Node.js（仅构建期） | 在构建机（或本机）执行 `npm ci && npm run build:web`，产物 `dist-web/` 随代码部署 |
| 内网 LLM 端点 | OpenAI 兼容 `/chat/completions`（Sage 对话必需） |
| 内网 Embedding 端点（可选） | 语义检索用；未配置时关键词通道与本地 ONNX 向量可用 |
| HTTPS 证书 | 内网 CA 签发，供反代使用 |
| 磁盘与用户 | 专用系统用户 `sage` 与数据目录 `/var/lib/sage` |

## 3. 安装步骤

```bash
# 1) 系统用户与目录
sudo useradd --system --home /var/lib/sage --create-home sage
sudo mkdir -p /etc/sage /var/lib/sage/data /var/backups/sage
sudo chown -R sage:sage /var/lib/sage /var/backups/sage

# 2) 代码与依赖（示例部署到 /opt/sage）
sudo mkdir -p /opt/sage && sudo chown sage:sage /opt/sage
# 将仓库检出/复制到 /opt/sage，然后：
cd /opt/sage && npm ci && npm run build:web
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt

# 3) 环境变量（含访问令牌，权限 0600）
sudo cp /opt/sage/scripts/deploy/sage.env.example /etc/sage/sage.env
sudo chmod 600 /etc/sage/sage.env
sudo chown root:root /etc/sage/sage.env
# 编辑 /etc/sage/sage.env：至少替换 SAGE_LOCAL_AUTH_TOKEN（生成方式见文件注释）

# 4) systemd
sudo cp /opt/sage/scripts/deploy/sage-backend.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now sage-backend
sudo systemctl status sage-backend
journalctl -u sage-backend -f

# 5) 反向代理（二选一，模板见 scripts/deploy/）
#    nginx：
sudo cp /opt/sage/scripts/deploy/nginx.conf.example /etc/nginx/conf.d/sage.conf
sudo nginx -t && sudo systemctl reload nginx
#    caddy：将 Caddyfile.example 合并进 /etc/caddy/Caddyfile 后
sudo systemctl reload caddy
```

## 4. 环境变量参考

| 变量 | 默认 | 说明 |
|---|---|---|
| `SAGE_WEB_MODE` | 未设置 | `1` 启用 Web 模式（后端托管 dist-web） |
| `SAGE_LOCAL_AUTH_TOKEN` | 进程内随机 | 本地能力凭据；部署时必须显式设置强随机值（P0 共享令牌） |
| `PYTHON_BACKEND_PORT` | `8765` | 后端端口（反代指向它） |
| `SAGE_BACKEND_HOST` | `127.0.0.1` | 后端监听地址（`backend/config/__init__.py:backend_host`）；推荐保持回环由反代对外。设为具体 IP 时 `BACKEND_URL`/探活 URL 自动换算为该地址，通配（`0.0.0.0`/`::`）回落 `127.0.0.1`，IPv6 自动加方括号 |
| `SAGE_USER_DATA_DIR` | `backend/data`（缺省） | 用户数据目录（调度任务、日志、技能等） |
| `SAGE_DB_PATH` | `<仓库>/data/sage.db` | SQLite 主库路径 |
| `SAGE_WEB_DIST_PATH` | `<仓库>/dist-web` | 前端产物目录覆盖 |
| `SAGE_LOG_LEVEL` | `info` | 日志级别 |

## 5. 验证清单

```bash
# 1) 后端健康（本机回环）
curl -s http://127.0.0.1:8765/health

# 2) Web 页面（经反代；首跳凭据在 URL，随后写入 localStorage 并从地址栏移除）
curl -sI https://sage.internal/ | head -1

# 3) CLI 远程挂接（终端客户端）
SAGE_LOCAL_AUTH_TOKEN=<token> python -m backend.cli.console --attach-url https://sage.internal
```

- 浏览器打开 `https://sage.internal/?token=<token>` 后能看到对话界面并完成一轮对话；
- 流式回答逐字出现（若整段卡住到结束才显示 → 检查反代是否关闭了缓冲，见 §8）。

## 6. 备份与恢复

- 脚本：`scripts/deploy/backup.sh`。一致性备份 SQLite（sqlite3 backup API，可安全处理 WAL 在途写入）+ 打包用户数据目录（排除主库及其 WAL/SHM）+ 按保留期清理（默认 14 天）。产物权限 700/600（`umask 077`），先写临时目录、成功后原子切换，失败自动清理半成品。
- 环境变量：`BACKUP_ROOT`（默认 `/var/backups/sage`）、`SAGE_USER_DATA_DIR`、`SAGE_DB_PATH`、`SAGE_PYTHON`、`RETENTION_DAYS`。

定时示例（cron，每日 02:30；建议装到 `sage` 用户 crontab：`sudo crontab -u sage -e`）：

```cron
30 2 * * * /opt/sage/scripts/deploy/backup.sh >> /var/lib/sage/backup.log 2>&1
```

恢复步骤：

```bash
sudo systemctl stop sage-backend
# 清掉残留 WAL/SHM，避免旧日志重放到恢复后的主库
sudo rm -f /var/lib/sage/data/sage.db-wal /var/lib/sage/data/sage.db-shm
sudo cp /var/backups/sage/<stamp>/sage.db /var/lib/sage/data/sage.db
sudo tar -C /var/lib/sage -xzf /var/backups/sage/<stamp>/user-data.tar.gz
# 可选但推荐：完整性校验通过后再启动
sudo -u sage python3 -c "import sqlite3; print(sqlite3.connect('/var/lib/sage/data/sage.db').execute('PRAGMA integrity_check').fetchone()[0])"
sudo chown -R sage:sage /var/lib/sage
sudo systemctl start sage-backend
```

## 7. 升级

```bash
# 1) 先备份（见 §6）
/opt/sage/scripts/deploy/backup.sh

# 2) 更新代码并重建依赖 / 前端产物（在 /opt/sage 下）
git fetch origin main && git checkout main && git pull --ff-only
.venv/bin/pip install -r backend/requirements.txt
npm ci && npm run build:web

# 3) 重启并验证
sudo systemctl restart sage-backend
curl -s http://127.0.0.1:8765/health
journalctl -u sage-backend -n 100 --no-pager
```

回滚：`git checkout <上一个可用 tag/commit>` → 重建依赖与 `dist-web` → `systemctl restart`；若新版执行了数据库迁移，先按 §6 用升级前备份恢复主库再回滚代码。

## 8. 排障

| 症状 | 排查 |
|---|---|
| `/health` 不通 | `systemctl status sage-backend`、`journalctl -u sage-backend -n 200` |
| 页面 401「本地授权凭据无效或缺失」 | 浏览器 URL 的 `?token=` 与 `/etc/sage/sage.env` 的 `SAGE_LOCAL_AUTH_TOKEN` 是否一致；`curl http://127.0.0.1:8765/health` 是否 200 |
| 流式回答卡住到结束才显示 | 反代未关闭缓冲：nginx 需 `proxy_buffering off;`，caddy 需 `flush_interval -1` |
| 端口被占用 | 用 `ss -ltnp` 查看 8765 占用；调整 `PYTHON_BACKEND_PORT` |
| 页面打不开但后端 `:8765` 正常 | `dist-web/index.html` 是否存在（`npm run build:web`）；`SAGE_WEB_DIST_PATH` 指向 |
| `SAGE_BACKEND_HOST` 设为内网 IP 后本机探活失败 | 健康检查与浏览器 URL 需用该 IP；Web 模式启动器已按配置 host 探活与拼 URL |
| 服务启动即退出 | `EnvironmentFile` 权限 / 变量格式；`/var/lib/sage` 归属 `sage` 用户且可写 |

## 9. 安全注意

- `/etc/sage/sage.env` 含访问令牌，权限 `0600` 且属主 root；不进入版本库（本模板只含占位符）。
- P0 共享令牌会出现在首跳 URL 的 `?token=`；反代应关闭或脱敏访问日志（nginx 模板已 `access_log off`）。
- 反代仅监听内网；不要将 8765 端口直接暴露在防火墙之外。
- 默认 `SAGE_BACKEND_HOST=127.0.0.1`；确需直绑内网地址时由防火墙限制来源。
- 部署模板占位令牌（`change-me…`）会在启动时被拒绝（`initialize_local_auth_token` 抛错），防止漏改直接上线。
- 同机反代下 `/api/v1/web/*` 仅限本机端点通过 `X-Forwarded-For` / `X-Real-IP` 判定拒绝远程访问（nginx/caddy 模板均会写入这些头）。
- 服务器无桌面 keyring 时 SecretBox 会诚实降级并在 doctor 告警（见 `docs/technical/174-selfhosted-service-framework.md` 既有语义）。

## 10. 相关文件

| 文件 | 说明 |
|---|---|
| `scripts/deploy/sage.env.example` | 环境变量模板（含占位令牌） |
| `scripts/deploy/sage-backend.service` | systemd 单元模板 |
| `scripts/deploy/nginx.conf.example` | nginx 反代示例（HTTPS + 流式不缓冲） |
| `scripts/deploy/Caddyfile.example` | Caddy 2 反代示例 |
| `scripts/deploy/backup.sh` | 备份脚本 |
| `backend/config/__init__.py` | `backend_host()` / `backend_connect_host()`：监听地址与可连接地址换算（缺省 `127.0.0.1`） |
| `backend/api/local_auth.py` | 占位令牌拒绝（`change-me…` 启动即报错） |
| `backend/api/web_compat_routes.py` | `_is_loopback` 反代头守卫（`X-Forwarded-For` / `X-Real-IP`） |
| `backend/cli/console_server.py` / `backend/cli/checks/backend_health.py` | CLI 拉起与 doctor 健康检查的 host 透传 |
| `backend/main.py` / `backend/cli/web.py` | uvicorn 监听地址与 Web 启动器 host 透传 |

## 11. 测试

- `backend/tests/test_web_config.py`：`backend_host()` 默认 / 空白回退 / 环境变量 / 显式映射；`backend_connect_host()` 通配回落 / IPv6 方括号；
- `backend/tests/test_cli_web.py`：`build_web_url` 配置 host、通配与 IPv6 映射，`prepare_runtime_env` 按 host 探端口与 `BACKEND_URL`，`wait_for_health` 按 host 探测；
- `backend/tests/unit/test_local_auth.py`：占位令牌拒绝；
- `backend/tests/test_web_compat_routes.py`：`_is_loopback` 反代头守卫；
- `backend/tests/unit/cli/test_console_server.py`：配置 host 下 CLI 拉起地址。
