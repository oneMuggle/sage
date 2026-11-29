# 并行多账号实例池（P2-3）实施计划

> 前置：P0（#3319）、P1（#3327）、P2-1（#3358）、P2-2（#3366/#3368）已双分支合并。
> 本计划对应 P1 计划「非目标（P2）」中的最后一项：**并行多账号实例池
> （多账号 spec 的未来演进）**。

## 背景与目标

多账号（Cookie State Swap，#3156/#3165）目前是「单实例热切换」语义，P2 系列
补上了实例归属与按对话分区，但「并行多账号」仍不可行，串行点如下：

- 账号绑定粒度是**整个浏览器实例**：`browser_account_service._active:
  browser_id → account_id`（进程内字典），`BrowserSession` 没有账号字段；
  `switch_account` 清空**浏览器级** cookie 后注入目标账号。
- 登录浏览器**全局唯一**：`_LOGIN_PROFILE_NAME = "login-default"` 固定
  browser_id/profile（`backend/tools/browser_tool.py:3361,3683-3701`），第二个
  对话发起登录直接 `login_busy`。
- 登录任务表**单 worker + 全局单 active**（`backend/services/site_login_jobs.py:
  70,95-105`）：不同 URL 的第二登录直接 `login_in_progress`，同 URL 不同账号
  也只能排队。
- 前端账号切换**不指定实例**（`BrowserAccountsSection.tsx:73` 只传 account.id），
  `startAccountLogin`（带 account 的登录任务）已实现但无 UI 调用；实例面板 /
  `/browser/status` 无账号字段，用户看不到「哪个实例是哪个账号」。
- 设置页发起的登录任务线程没有工具上下文，owner 为空 → 内嵌浏览器落回旧共享
  分区，两个账号的登录窗口会互相串 cookie。

目标（复用现有 `BrowserSessionManager` 作为实例池，不新增独立池层）：

1. **实例级账号归属一等公民**：`BrowserSession.account_id` 为单一事实源，
   `/browser/status` 暴露 `account_id` / `account_label`，实例面板可见。
2. **不同账号并行登录**：登录浏览器按账号派生 `login-<slug>`；登录任务多
   worker 且按账号键并发；设置页发起的登录任务结束后自动关闭窗口、释放实例名额。
3. **同账号严格互斥**：同一账号同一时刻唯一登录窗口（跨对话全局）；同一对话
   同一时刻仅一个登录窗口（内嵌模式下同对话共用一个分区，避免串 cookie）。
4. **实例可指定/切换账号**：`browser_launch` 新增 `account_id` 启动即注入；
   实例面板显示账号徽章并支持按实例切换账号；设置页账号行支持「登录该账号」。

## 非目标

- external 共享标签页的并行（全局单锁 + 单共享标签保持不变，用户日常浏览器
  只有一个页面）。
- Firefox 多实例（调试端口固定 9229，保持单实例约束）。
- 凭据库按 key 分锁（`preferences` 整表读-改-写，保留全局 RLock；单次写入为
  毫秒级，不构成并行登录瓶颈）。
- 跨会话借用实例（`owner` 隔离保持）。
- 会话级默认账号自动绑定（不做 conversation→account 持久绑定；绑定发生在
  实例上，入口为 `browser_launch(account_id)` / `browser_switch_account` /
  实例面板切换）。
- 登录浏览器存活期的分区磁盘清理（沿用 P2-2 已知限制）。

## 技术方案

### 1. 会话账号归属（后端权威状态）

- `BrowserSession` 新增 `account_id: str = ""`（空 = 未绑定 / 匿名实例）。
  注释写明：账号归属以实例为单位，切换 = 清空该实例 cookie 后注入目标账号。
- `browser_account_service` 删除 `_active` 字典，改为以
  `BrowserSession.account_id` 为单一事实源：
  - `get_active_account(browser_id)`：经 `get_browser_manager().get(browser_id)`
    读取 `account_id` 再查账号表；
  - `delete_account`：扫描 `manager.all_sessions()` 找 `account_id == id` 的
    实例，清空其 cookie 并置空字段（原 `_active` 清理逻辑迁移）；
  - `switch_account`：快照判断与切换成功后写入均改读/写
    `session.account_id`；
  - `snapshot_account_state` 不变（按 account_id 存 vault）。
- `manager.get_status()` 的 `sessions[]` 新增 `"account_id": s.account_id`。
- REST `/browser/status`（`backend/api/browser_use_routes.py`）在返回前用一次
  `browser_account_service.list_accounts()` 建立 `id → label/color` 映射，
  给每个 session 补 `account_label` / `account_color`（api→services 允许；不在
  tools 层跨层 import）。账号已删除时 label 为空，不报错。
- REST `POST /browser-accounts/switch` 的 body 增加可选 `conversation_id`，
  路由以 `owner=body.conversation_id` 传给服务 → `manager.require(browser_id,
  owner)` 做服务端归属校验（面板传当前对话；设置页不传，保持旧语义）。

### 2. 登录浏览器按账号派生（不同账号并行窗口）

- `backend/tools/browser_tool.py` 新增纯函数（可单测）：

  ```python
  _LOGIN_PROFILE_NAME = "login-default"      # 无账号 / 默认账号（保持兼容）
  _LOGIN_BROWSER_PREFIX = "login-"

  def _login_browser_id(account_id: Optional[str]) -> str:
      raw = (account_id or "").strip()
      if not raw:
          return _LOGIN_PROFILE_NAME
      safe = "".join(ch for ch in raw if ch.isalnum() or ch in "-_")[:40]
      if safe != raw or not safe:
          safe = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
      return f"{_LOGIN_BROWSER_PREFIX}{safe}"
  ```

- `BrowserLoginTool.execute` 新增参数 `owner: str = ""`（空则回退
  `_current_owner()`）与 `close_on_finish: bool = False`；未知参数错误信息同步。
- 登录浏览器 id/profile 改为 `_login_browser_id(account_id)`（显式 profile 名，
  `allow_suffix=False` 保持同名互斥）；复用判定沿 `manager.get(login_id)`：
  存活且 owner 不同 → `login_busy`（同账号跨对话互斥）。
- **同对话并发守卫**：模块级 `_login_owner_locks: Dict[str, threading.Lock]`
  （dict 由 `_login_owner_locks_guard` 保护），工具入口非阻塞 acquire 当前
  owner 的锁，拿不到 → `login_busy: 当前对话已有登录窗口在等待操作`；整个登录
  执行期持有，`finally` 释放。owner 为空时键为 `"__anonymous__"`。
- 登录成功后写 `session.account_id = account.id`（有账号时），使登录窗口的
  账号归属与后续导出/面板一致。
- `finally` 中若 `close_on_finish=True`：`manager.remove(browser_id)` +
  `_terminate_session(session)`（与 `browser_close` 同口径），释放实例名额与
  持久 profile 占用；否则维持现状（关闭目标标签、浏览器保留）。
- 内嵌模式下同一对话不同账号串行 → 同对话共用一个 Electron 分区，天然不串
  cookie；不同对话/设置任务各有独立分区（P2-2 `agentPartitionFor`），可并行。

### 3. 登录任务并行（site_login_jobs）

- `SiteLoginJobs(max_workers=3)`（新增常量 `DEFAULT_LOGIN_WORKERS = 3`）。
- 每次 `start` 计算登录键：

  | 输入 | key |
  |---|---|
  | `account_id` 非空 | `acct:<account_id>` |
  | 否则 `account_label` 非空 | `label:<account_label>` |
  | 都没有 | `default` |

  并发规则（取代旧的「全局单 active」）：
  - **同 key + 同 URL** → 返回正在运行的 job_id（幂等复用，旧行为）；
  - **同 key + 不同 URL** → `ValueError("login_in_progress")`（该账号已有
    登录窗口在等待操作）；
  - **不同 key** → 允许并发提交，多 worker 并行执行（新能力）。
- 任务记录增加 `login_key`；runner 调用改为
  `self._runner(url, account_id, account_label, owner)`，其中
  `owner = f"login-job:{key}"`（伪归属：使设置页登录也拥有独立
  owner → 独立持久分区 + profile 占用互斥；不会被任何真实对话认领）。
- `_run_browser_login` 签名扩展为
  `(url, account_id=None, account_label=None, owner="")`，调用
  `BrowserLoginTool().execute(..., owner=owner, close_on_finish=True)`：
  任务结束（成功/失败/超时）自动关闭登录浏览器，释放实例池名额，避免并行
  登录把池占满、也避免设置登录窗口阻塞后续同账号的对话内登录。

### 4. browser_launch 启动即绑定账号

- `BrowserLaunchTool` schema 增加可选 `account_id`（描述：启动后把该账号的
  已保存登录态注入新实例；从 `browser_list_accounts` 获取）。
- 执行顺序：`launch_browser(...)` → 下载目录/事件跟踪不变 → 若 `account_id`
  非空，调用
  `browser_account_service.switch_account(account_id, browser_id=session.browser_id, owner=_current_owner())`；
  失败则 `manager.remove` + `_terminate_session` 关闭新实例并返回
  `account_apply_failed: <message>`（避免半绑定实例）。成功时返回内容增加
  `account_id` / `account_label`。
- 显式 `browser_switch_account`（已有 browser_id 参数）无需改动逻辑，仅随
  方案 1 改为写 `session.account_id`。

### 5. 前端

- `src/shared/api/browserSettingsClient.ts`：`BrowserSessionInfo` 增加
  `account_id?: string; account_label?: string; account_color?: string | null;`。
- `src/features/browser/BrowserSessionStatus.tsx`（实例面板）：
  - 打开面板时 `fetchBrowserAccounts()`（失败静默，不阻塞实例列表）；
  - 每个实例行渲染账号徽章（label + color，未绑定不显示）；
  - 提供「切换账号」下拉（按 domain 分组显示 `label（domain）`）；选择后
    `switchBrowserAccount(accountId, session.id, currentSessionId)`，
    成功 toast + 立即刷新 status；`ownedByOther` 的实例禁用（与绑定按钮同
    判定）。
- `src/shared/api/webAccessClient.ts`：`switchBrowserAccount` 增加可选
  `conversationId`，body 传 `conversation_id`。
- `src/pages/settings/BrowserAccountsSection.tsx`：账号行增加「登录」按钮 →
  `startAccountLogin({ url: `https://${account.domain}`, accountId: account.id })`
  → `waitForSiteLogin(jobId)` 等待结果；按账号维护 busy 态；409 /
  `login_in_progress` 复用现有文案键；成功 toast 并刷新账号列表。
- i18n：`chatAndSider.ts`（zh/en）新增实例面板账号徽章/切换与账号登录按钮
  文案（约 6 个键），替换/更新「登录窗口串行」相关描述。

### 6. 文档

- 技术文档（main §159 / win7 §162）新增「P2-3 并行多账号实例池」小节：
  实例级账号归属、`login-<slug>` 登录窗口、登录任务并发规则、伪归属
  `login-job:<key>`、`browser_launch(account_id)`；更新「已知限制」——移除
  并行多账号项，保留分区磁盘 TTL 清理；顺带修正既有 `PATCH /browser/config`
  笔误（实现为 `PUT`）。
- 用户手册（main §54 / win7 §55）：更新「同时登录两个账号时登录窗口串行」
  段落为——不同账号可并行登录与操作、同一账号仍串行、同一对话同一时刻仅一个
  登录窗口；补充实例面板账号徽章与切换、账号区「登录」按钮、并行登录受
  `browser.maxSessions` 实例上限约束。

## 涉及文件

| 文件 | 改动 |
|---|---|
| `backend/tools/browser_cdp.py` | `BrowserSession.account_id`；`get_status` 输出 |
| `backend/services/browser_account_service.py` | `_active` → 会话字段迁移；switch/delete/snapshot 读写 |
| `backend/tools/browser_tool.py` | `_login_browser_id`、owner 守卫锁、`close_on_finish`、`browser_launch(account_id)` |
| `backend/services/site_login_jobs.py` | 多 worker、登录键并发规则、伪 owner |
| `backend/api/browser_use_routes.py` | `/browser/status` 补 account_label/color |
| `backend/api/browser_account_routes.py` | switch body `conversation_id` |
| `backend/tests/unit/test_site_login_jobs.py` | 并行/复用/互斥用例 |
| `backend/tests/unit/test_browser_login_parallel.py` | 新增：登录 id 派生、同账号互斥、不同账号并行、close_on_finish |
| `backend/tests/unit/test_browser_account_service.py` | 会话字段迁移后的 switch/get_active/delete |
| `backend/tests/unit/test_browser_session_ownership.py` | status 含 account_id |
| `backend/tests/unit/test_browser_tool.py` | browser_launch 注入账号成功/失败清理 |
| `src/shared/api/browserSettingsClient.ts` | 类型字段 |
| `src/shared/api/webAccessClient.ts` | switch 传 conversation_id |
| `src/features/browser/BrowserSessionStatus.tsx` | 账号徽章 + 按实例切换 |
| `src/pages/settings/BrowserAccountsSection.tsx` | 「登录该账号」按钮 |
| `src/features/browser/__tests__/BrowserSessionStatus.test.tsx` | 徽章/切换断言 |
| `src/pages/settings/__tests__/BrowserAccountsSection.test.tsx` | 新增：登录按钮/失败提示 |
| `src/shared/lib/i18n/locales/{zh,en}/chatAndSider.ts` | 新文案键 |
| `docs/technical/159-controlled-browser-use.md` | P2-3 小节 + 已知限制更新 |
| `docs/user-manual/54-browser-use.md` | 并行登录/账号徽章说明 |
| `architecture-baseline.json` | 按实测更新（两分支独立实值） |

## 实施步骤

- [ ] 步骤 1：`BrowserSession.account_id` + `browser_account_service` 迁移
      （get_active/switch/delete/snapshot）+ `get_status` 输出，单测
- [ ] 步骤 2：`/browser/status` 账号标签补全 + switch `conversation_id` 归属校验，API 单测
- [ ] 步骤 3：`_login_browser_id` 纯函数 + 同对话并发守卫锁 + `close_on_finish`，
      登录工具单测（同账号互斥 / 不同账号并行 / 关闭释放）
- [ ] 步骤 4：`SiteLoginJobs` 多 worker + 登录键并发规则 + 伪 owner，单测
      （同键复用 / 同键异 URL 409 / 异键并行）
- [ ] 步骤 5：`browser_launch(account_id)` 注入 + 失败清理，单测
- [ ] 步骤 6：前端 status 类型 + 实例面板账号徽章/切换，组件测试
- [ ] 步骤 7：设置页账号「登录」按钮 + i18n（zh/en），组件测试
- [ ] 步骤 8：文档 §159 + 用户手册 §54 + 已知限制更新
- [ ] 步骤 9：本地验证：相关 pytest（sage-backend 环境）、vitest、ruff、
      `node scripts/architecture-check.mjs`（按实测更新基线）、tsc/build
- [ ] 步骤 10：推分支 → PR（main）→ CI 绿灯 → squash 合并
- [ ] 步骤 11：cherry-pick 到 release/win7（py38 验证 + 文档 §162/§55 + 棘轮按
      win7 实值），PR → CI 绿灯 → 合并
- [ ] 步骤 12：双分支删除计划文档（PR）、清理分支、更新记忆

## 风险评估

- **并行的登录窗口数量**：受 `browser.maxSessions`（2–8）实例上限约束；设置页
  任务结束自动关闭登录浏览器释放名额；对话内登录窗口保留（现状），实例满时报
  可读「浏览器实例数已达上限」。文档明示并行登录会占用实例名额。
- **内嵌模式分区**：设置页登录任务使用伪 owner（`login-job:<key>`）→ 每个
  账号独立持久分区，不同账号并行不串 cookie；同一对话内不同账号串行，避免
  同分区串态。分区磁盘累积沿用 P2-2 已知限制。
- **行为变化**：旧「同 URL 不同账号排队、不同 URL 直接 409」变为「按账号键
  判定」；同一账号跨对话仍互斥。文档与会话任务文案同步更新。
- **`_active` 迁移兼容面**：`get_active_account` 保持公开签名；`delete_account`
  清理改为扫描 manager 会话，需覆盖「实例已死 / 账号已删 / 会话无账号」用例。
- **伪 owner 进入 manager**：owner 仅用于归属/分区/profile 互斥，不参与审计
  展示；登录浏览器以 `login-` 前缀识别，`/browser/status` 正常展示（含账号
  徽章）。
- **win7（py38）**：无新语法；`hashlib`/`ThreadPoolExecutor` 均为标准库；
  ruff + `scripts/check_py38_compat.py` 验证。文档编号 win7 为 §162/§55，
  棘轮基线按 win7 实值更新。
- **真机验收**：两个对话各开实例分别绑定账号 A/B，并行登录同一站点，确认
  cookie 不互串；设置页并行登录 A/B 两个账号，窗口独立且结束后自动关闭；
  实例面板账号徽章与切换生效。
