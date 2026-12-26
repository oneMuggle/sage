---
title: 远程网关
description: Telegram 远程对话与审批，内网 Web 访问。
---

# 远程网关

## Telegram 网关（默认关闭）

在 Telegram 上远程与家里的 Sage 对话：收发消息、远程审批危险操作、会话跨消息持续。
配合定时任务与唤醒调度，实现"随身 agent"。

### 启用

```bash
# 必需
set TELEGRAM_BOT_TOKEN=123456:ABC-DEF...        # BotFather 创建的 bot token
# 必需（安全白名单，逗号分隔；之外的 chat 一律拒答）
set TELEGRAM_ALLOWED_CHAT_IDS=123456789,987654321
# 可选
set SAGE_GW_HISTORY_TOKEN_BUDGET=4000           # 网关对话历史 token 预算（<=0 关闭）
```

配置后启动 Sage 后端，日志出现「Telegram 网关已启动」即生效。
状态查询：`GET /api/v1/gateway/telegram/status`。

### 常用命令

| 命令 | 说明 |
| --- | --- |
| `/pending` | 列出待审批请求 |
| `/approve <短id>` | 批准挂起的危险操作 |

> ⚠️ 白名单之外的 chat 一律拒答；请只用你自己的 bot token，approve 权限等于桌面端审批权。

## 内网 Web 访问

- 局域网内其他设备浏览器访问桌面端（网络模式门禁 + 取页下载回退）
- 相关：`SAGE_BACKEND_HOST` 可配置后端监听地址（服务器化部署）
- 自托管与网络模式说明见用户手册
  [网页访问与登录态](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/19-web-access.md) ·
  [自托管服务](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/60-selfhosted-services.md)

延伸：技术专题 [Telegram 消息网关](https://github.com/oneMuggle/sage/blob/main/docs/technical/32-telegram-gateway.md)
