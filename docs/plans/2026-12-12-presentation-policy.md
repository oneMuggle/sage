# 展示档位策略表四档化（P2-3）

> 2026-12-12 · 第三轮四维对标 P2 体验批（第 3 批）
> 对标：deepseek-harness `presentation-policy`（四档模式 → 能力策略表）。

## 背景与目标

sage 已有三档 `DisplayMode`（`result` / `trace` / `detail`）与
`DisplayContract` 策略表（思考面板/工具分组/卡片折叠），但：
1. 缺最详细的第四档（"完整明细"，不分组、全展开）；
2. P2-1/P2-2 新增的活动表面（实时面板活动列表、委派嵌套树）**不受
   档位策略驱动** —— 所有档位都一样展开/同一条数上限。

目标：把 `DisplayMode` 扩为四档（新增 `verbose`），把活动表面的展示
密度并入同一张 `DisplayContract` 策略表，前端统一按档位渲染：

| 档位 | 活动明细 | 活动上限 | 嵌套树默认展开 |
|---|---|---|---|
| result（仅结果） | 隐藏（只留最新一步） | 3 | 否 |
| trace（仅执行，默认） | 显示 | 6 | 否 |
| detail（详细思考） | 显示 | 10 | 否 |
| verbose（完整明细） | 显示 | 20 | 是 |

## 技术方案（纯前端）

- `features/chat/displayMode/types.ts`：`DisplayMode` 增 `verbose`；
  `DISPLAY_MODE_VALUES` 顺序 `['verbose','detail','trace','result']`
  （密度降序）；`isValidDisplayMode` 接受新值。既有三档与持久化
  偏好完全兼容（旧值原样有效，默认仍 `trace`）。
- `features/chat/displayMode/resolveDisplayMode.ts`：
  `DisplayContract` 增 `activityDetail: boolean`、`activityLimit: number`、
  `delegateTreeExpanded: boolean`；四个档位补全矩阵（verbose 不分组：
  `toolGroupThreshold = Number.MAX_SAFE_INTEGER`，全展开、树默认展开）。
- i18n（zh/en `chatDisplayMode`）：`chat.displayMode.verbose`、
  `settings.basic.chat_display_mode_verbose`。
- `DisplayModeSwitch` 与设置页 `BasicTab` 增第四档选项。
- 消费者接线（按会话档位，`useDisplayMode(sessionId, null)` +
  `getDisplayContract`）：
  - `SubagentLivePanel`：`activityDetail=false` 时不渲染活动列表（保留
    组头最新一步）；条数上限改用 `activityLimit`。
  - `DelegateSubagentTree`：树构建 `maxActivities = activityLimit`；
    初始折叠态 = `!delegateTreeExpanded`（verbose 默认展开）。
- 非目标：不改后端；不改思考面板/工具分组既有契约的语义（仅新增字段，
  旧消费者零影响）。

## 实施步骤

- [x] 步骤 1：types + resolveDisplayMode（四档矩阵与新字段）+ 单测
- [x] 步骤 2：i18n + DisplayModeSwitch + BasicTab 第四档
- [x] 步骤 3：SubagentLivePanel / DelegateSubagentTree 接线 + 测试
- [x] 步骤 4：tsc / eslint / prettier / 定向 vitest
- [x] 步骤 5：评审代理 + 修复（WARNING：1 HIGH + 4 MEDIUM + 5 LOW 全修）
- [ ] 步骤 6：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- 纯前端增量：新增档位与字段，旧持久化值与既有契约字段不变；
  `result` 档活动列表隐藏属有意收紧（"仅结果"语义）。
- `DisplayModeSwitch`/BasicTab 选项顺序变为密度降序；已有 e2e/单测
  若断言选项集合需同步。
- 依赖：P2-1 活动投影、P2-2 嵌套树、`useDisplayMode`（会话覆盖 >
  全局默认）。
- 评审补充：设置页 `parse` 改用 `isValidDisplayMode`（否则重载回填成
  trace）；settingsRegistry 枚举补 verbose；嵌套树同受 `activityDetail`
  约束（result 档隐藏活动明细）；verbose 档折叠态随档位变化同步；
  省略提示在 verbose 档对齐投影硬上限 20（该档不再可达，属有意取舍）。
