# 内嵌浏览器按对话分区（P2-2）实施计划

> 前置：P0（#3319）、P1（#3327）、P2-1（#3358）已双分支合并。本计划对应 P1 计划
> 「非目标（P2）」中的「内嵌浏览器 per-conversation Electron 分区
> （`persist:sage-agent-<conversation>`）与手动面板按会话分区」。

## 背景与目标

当前内嵌浏览器的三条创建路径（Agent 隐藏/可见窗口、CDP 桥、右栏手动面板）全部
共用同一个持久分区 `persist:sage-agent-browser`：cookie / localStorage / IndexedDB
跨对话共享。多对话并行时，A 对话的登录态、表单草稿、站点偏好会串到 B 对话，
构成数据隔离缺口。

目标：按对话（conversation_id，即后端 `BrowserSession.owner`）派生 Electron 分区
`persist:sage-agent-<conversation>`：

- Agent 窗口按发起该浏览器会话的对话落分区；
- 右栏手动面板按当前对话落同一分区 —— 同对话内「面板登录 → agent 复用」语义保留；
- 无归属（`owner` 为空：渲染池、旧调用方、新建对话尚未落 id）回退到旧共享分区
  `persist:sage-agent-browser`，保持向后兼容。

## 非目标

- 并行多账号实例池（另一项 P2，另行计划）。
- 分区磁盘数据的 TTL / 删除清理（当前无会话删除到 Electron 的回传通道；
  记录为已知限制，后续单独治理）。
- 登录态跨对话复用（本次**有意**改变的产品行为：每对话独立登录）。

## 技术方案

### 分区解析（纯函数，可单测）

新建 `electron/sessionPartition.ts`：

```ts
export const LEGACY_AGENT_PARTITION = 'persist:sage-agent-browser';
const PARTITION_PREFIX = 'persist:sage-agent-';
const SAFE_RE = /^[A-Za-z0-9_-]{8,48}$/;

export function agentPartitionFor(conversation?: string | null): string {
  const raw = (conversation ?? '').trim();
  if (!raw) return LEGACY_AGENT_PARTITION;
  if (SAFE_RE.test(raw)) return PARTITION_PREFIX + raw;
  const digest = createHash('sha1').update(raw).digest('hex').slice(0, 16);
  return PARTITION_PREFIX + digest;
}
```

规则：空 → 旧共享分区；常规 id 原样拼接；异常字符/超长/过短 → sha1 摘要
（防路径穿越与分区名冲突）。

### 后端：owner 贯通到 Electron

`backend/tools/browser_cdp.py::_embedded_command` 的 payload 增加
`"conversation": getattr(session, "owner", "") or ""`。`owner` 是 P0 引入的
`ToolExecutionContext.session_id`（聊天对话 id）；渲染池会话 owner 为空，
自然落回旧分区。

### Electron 桥（agentBrowserBridge.ts）

- `BridgeRequest` 增加 `conversation?: string`。
- `BridgeDeps.createWindow(visible, session?, conversation?)`。
- `BridgeDeps.getSession(conversation?)`：`Storage.getCookies` / `Network.setCookie`
  走对应分区的 Electron session（当前固定返回共享分区）。

### Electron 宿主（agentBrowserHost.ts）

- 分区 session 缓存 `Map<partition, Electron.Session>`；首次创建分区时注册
  权限拒绝处理器与 `will-download` 转发（下载目录逻辑不变）。
- 导出 `createAgentWindow(partition, visible, sessionId?, sessionsByWebContents?)`
  （从现有 `createWindow` 抽出并参数化分区），窗口 `webPreferences.partition`
  与 `setWindowOpenHandler` 子窗口的 partition 均使用该值；UA 归一化改走
  `win.webContents.session`。
- `bridgeSession` 的 cookies 按 `agentPartitionFor(conversation)` 取分区 session。
- `AGENT_BROWSER_PARTITION` 保留为 `LEGACY_AGENT_PARTITION` 的再导出，兼容既有
  import（如有）。

### 手动面板（browserPanel.ts）

- `show` 参数新增 `conversationId`；`ensurePanel(win, partition)`：分区变化时
  销毁旧 BrowserView 并按新分区重建（同一 BrowserWindow 只挂一个 view）。
- 面板与 agent 使用同一 `agentPartitionFor` 结果 → 同对话共享登录。

### 渲染层

- `electron/preload.ts`：`browserPanel.show(conversationId?)` →
  `args: { action: 'show', conversationId }`。
- `src/shared/types/electron-api.d.ts`：`show(conversationId?: string)`。
- `src/features/browser/BrowserPanel.tsx`：显示效应
  `apiRef.show(conversationId ?? undefined)`，effect 依赖补 `conversationId`
  （切换对话时重建面板分区）。

## 涉及文件

| 文件 | 改动 |
|---|---|
| `electron/sessionPartition.ts` | 新增：分区解析 |
| `electron/agentBrowserBridge.ts` | conversation 透传、按分区取 cookies |
| `electron/agentBrowserHost.ts` | 分区缓存、`createAgentWindow`、按分区下载/权限 |
| `electron/browserPanel.ts` | 面板按对话分区 |
| `electron/preload.ts` | `show(conversationId?)` |
| `src/shared/types/electron-api.d.ts` | API 类型 |
| `src/features/browser/BrowserPanel.tsx` | 传 conversationId |
| `backend/tools/browser_cdp.py` | embedded payload 增 `conversation` |
| `electron/__tests__/sessionPartition.test.ts` | 新增单测 |
| `electron/__tests__/agentBrowserBridge.test.ts` | conversation 透传/分区 cookies |
| `electron/__tests__/agentBrowserHost.test.ts` | 新增（mock electron）：窗口分区 |
| `electron/__tests__/browserPanel.test.ts` | 新增（mock electron）：面板分区切换 |
| `src/features/browser/__tests__/BrowserPanel.test.tsx` | show 参数断言 |
| `backend/tests/unit/test_browser_cdp_embedded.py` | payload 断言 |
| `docs/technical/159-controlled-browser-use.md` | 分区语义、已知限制 |
| `docs/user-manual/54-browser-use.md` | 每对话独立登录说明 |

## 实施步骤

- [ ] 步骤 1：`sessionPartition.ts` + 单测（legacy 回退 / 稳定 / 隔离 / 异常 id 摘要）
- [ ] 步骤 2：后端 `_embedded_command` 增 `conversation`，单测断言 payload
- [ ] 步骤 3：桥 conversation 透传 + 按分区取 cookies，扩展桥单测
- [ ] 步骤 4：宿主分区缓存 + 导出 `createAgentWindow`，新增宿主单测（mock electron）
- [ ] 步骤 5：面板按对话分区（分区变化重建），新增面板单测（mock electron）
- [ ] 步骤 6：preload / d.ts / BrowserPanel 传 conversationId，前端测试断言
- [ ] 步骤 7：文档 §159 + 用户手册 §54
- [ ] 步骤 8：本地验证：vitest（electron + browser）、pytest embedded、ruff、
      `node scripts/architecture-check.mjs`、`npm run build`/tsc
- [ ] 步骤 9：推分支 → PR（main）→ CI 绿灯 → squash 合并
- [ ] 步骤 10：cherry-pick 到 release/win7（py38 验证 + 文档 §162 + 棘轮按 win7 实值），
      PR → CI 绿灯 → 合并
- [ ] 步骤 11：双分支删除计划文档（PR）、清理分支/worktree、更新记忆

## 风险评估

- **登录态不再跨对话复用**：产品决策已在 P1 计划中登记（"需产品决策与真机验收"）；
  用户需在每个对话内单独登录目标站点。文档明示。
- **web_fetch 渲染池**：owner 为空 → 继续使用旧共享分区，凭据注入/回写路径不变。
- **子窗口（window.open）**：强制继承当前对话分区，站点弹窗登录链路不串对话。
- **分区数据累积**：每对话一份持久分区目录，暂无清理；文档记为已知限制。
- **win7**：Electron 21.4.4 与 main 同版本，`session.fromPartition` / BrowserView
  行为一致，无额外适配；后端改动为 dict 字段级，py38 兼容。
- **真机验收**：两个对话分别登录同一站点，确认 cookie 不互串；同对话内面板登录
  后 agent 复用；切换对话时面板不串态。
