# 规划验证语义与提醒（四维调研第三批）方案

> 日期：2026-12-06
> 分支：`feat/plan-verification-semantics`
> 基线：`origin/main`（含 #3561 工具卡展示批次）
> 来源：2026-12-06 四维增量调研「任务规划」缺口（查证后剔除已存在的 plan 模式只读门禁）

## 1. 背景与目标

现状核对（以代码为准）：

- ✅ **plan 模式工具隔离已存在**：`legacy_routes.py:887-895` 在 `plan_mode` 请求上注入
  `PermissionMode.READ_ONLY` enforcer（纵深防御 + 指令约束）——本批**不重做**；
- ❌ **验证三态语义反直觉**：`build_plan_verification`（`backend/orchestration/review.py`）
  现状映射为「fail 且有断言 → `PARTIAL`；无断言 → `FAIL`」。语义上：
  - "有证据但未过"就是 **FAIL**（只是失败原因有据可查），不是"部分通过"；
  - "reviewer 一条可解析断言都没产出"意味着**无法验证**（无法证伪也无法证实），
    才是真正的 `PARTIAL`（验证不完整）。
  该映射会让用户把「明确失败」误读为「部分成功」，与 claw-code 对
  `NotObservedInCheckedScope` / `UnknownNotChecked` 的二态区分背道而驰；
- ❌ **运行摘要只展示状态字**：`RunSummaryPanel` 的 `验证 PARTIAL/FAIL` 徽章
  没有说明原因（断言未过 vs 无法验证），evidence 只在 hover title 里；
- ❌ **TodoWrite 无验证提醒**：全部 todo 完成后若清单里没有任何"验证类"条目，
  模型可能不复验直接收尾（claw-code 的 `verification_nudge_needed` 缺失）。

目标：让「验证结论」可解释：状态语义正确、原因与证据可见、完成前有验证提醒。

## 2. 范围

| 里程碑 | 内容 | 主要文件 |
|---|---|---|
| M1 三态语义修正 | 映射改为 pass→PASS / fail+断言→FAIL / 无断言→PARTIAL；新增 `reason`（passed / assertions_failed / no_assertions） | `backend/orchestration/review.py`、`backend/tests/unit/test_review_module.py` |
| M2 摘要展示 | `PlanVerification` 增加可选 `reason`；运行摘要展开区展示「状态 + 原因 + evidence 列表」 | `src/shared/api/types/chatAndEventTypes.ts`、`src/widgets/chat/RunSummaryPanel.tsx`、`src/widgets/chat/__tests__/RunSummaryPanel.test.tsx` |
| M3 验证提醒 | todo_write 成功路径：≥3 项、全部 completed、无验证类关键词 → 结果携带 `verification_nudge`（模型可见） | `backend/tools/todo_tool.py`、`backend/tests/unit/test_todo_tool.py` |
| M4 验证 | 后端定向 / 前端定向 / tsc / eslint / prettier / ruff / py38 / 架构棘轮 | — |

**明确不做**：

- plan 模式工具隔离（已存在，仅回归确认）；
- 失败任务自动复审/运行期重侦察（依赖 conductor 重规划设计，另立项）；
- 可验证小步 `[DONE:n]` 协议（侵入 run_loop 协议，另立项）；
- 验证结果持久化结构/迁移（沿用 plan_json.verification）。

## 3. 技术方案

### M1 三态语义修正

`build_plan_verification` 新映射与 `reason`：

| reviewer verdict | 断言数 | status | reason |
|---|---|---|---|
| pass | 任意 | `PASS` | `passed` |
| fail | > 0 | `FAIL` | `assertions_failed` |
| fail / 缺省 | 0 | `PARTIAL` | `no_assertions` |

- `evidence`（前 3 条断言陈述）与 `at` 不变；`verdict` / `assertion_count` 保留；
- 兼容性：状态集合仍是 `PASS/PARTIAL/FAIL`，前端颜色映射无需改；
- 更新 `test_review_module.py` 两个用例的期望（fail+断言 → FAIL、
  无断言 → PARTIAL），并断言 `reason`。

### M2 运行摘要展示

- `PlanVerification` 类型（`chatAndEventTypes.ts:479`）增加 `reason?: string`；
- `RunSummaryPanel` 展开区新增「计划验证」段落（`data-testid="run-summary-verification-detail"`）：
  - 状态 + 原因文案：PASS→「全部断言通过」；FAIL→「{n} 条断言未通过」；
    PARTIAL→「未能验证（未产出可解析断言）」；
  - evidence 列表（逐条等宽展示，最多 3 条，已由后端截断）；
- 徽章 `验证 {status}` 保持（兼容既有测试），title 仍为 evidence join；
- 测试：PASS/FAIL/PARTIAL 的原因文案、evidence 渲染、无 verification 时不渲染段落。

### M3 TodoWrite 验证提醒

`todo_tool.execute` 成功路径追加：

- 常量：`VERIFICATION_NUDGE_MIN_ITEMS = 3`；
  `_VERIFICATION_HINT_RE = re.compile(r"验证|测试|复验|test|verif|check|lint|assert", re.I)`；
- 触发条件：`len(todos) >= 3` 且全部 `completed` 且**无**条目 content 命中提示词；
- 触发时 content 增加 `verification_nudge: "所有待办已完成，但清单中没有验证类条目；
  建议运行测试或复验后再收尾。"`（ToolResult content 会被序列化为模型可见 JSON，
  不改变前端 checklist 渲染）；
- 纯函数 `build_verification_nudge(todos) -> Optional[str]` 便于单测；
- 测试：≥3 全完成无验证项 → 触发；含「测试/验证」→ 不触发；<3 项 → 不触发；
  存在 in_progress → 不触发。

### 兼容与降级

- `reason` 为新增可选字段，旧前端/旧服务端互不影响；
- 状态枚举不变，历史 plan_json.verification 记录（无 reason）正常展示（原因行隐藏）；
- todo 工具 content 为附加键，前端与既有测试按 checklist/counts 读取，不受影响。

## 4. 实施步骤

- [x] M1 后端语义修正 + 测试
- [x] M2 前端类型/摘要展示 + 测试
- [x] M3 todo 验证提醒 + 测试
- [x] M4 本地验证（pytest / vitest / tsc / eslint / prettier / ruff / py38 / 架构棘轮）
- [ ] M5 提交 + PR + code review + CI 绿

**M4 验证记录**：后端 40 passed（review / todo / chat_dispatcher plan events）；
前端 `src/widgets/chat` 1114 passed（首轮 1 例偶发 flake，重跑全绿）；
`tsc --noEmit` 通过；ESLint 0 error；Prettier、ruff、py38 兼容 0 违规；
架构棘轮通过（chatAndEventTypes 1149→1151 基线同步）。

**code review 修复（WARNING → 已处理 1 HIGH / 3 MEDIUM / 3 LOW）**：
①FAIL 文案改用真实失败数 `failed_count`（仅计高置信 NEGATIVE_EVIDENCE），且 FAIL 时
evidence 优先展示失败断言（后端 `build_plan_verification` 计算）；
②旧记录（无 reason）按 `verdict + assertion_count` 重建新语义，徽章同步归一化
（旧 fail+断言 → FAIL；旧无断言 → PARTIAL）；
③todo 验证关键词改词边界 + 中文同义词（检查/校验/核对/审查/review），修复
latest/checkout 子串误命中；
④补齐旧记录兜底 / PASS 详情 / 关键词边界 / 纯函数畸形输入测试；
⑤验证文案助手抽到 `verificationNarrative.ts`（组件文件不再导出非组件）；
`chatAndEventTypes.ts` 基线随 `failed_count` 再同步至 1153。

## 5. 风险评估

| 风险 | 应对 |
|---|---|
| 状态映射变更影响既有消费方 | 状态集合不变，仅 fail 两分支互换；前端颜色映射无需改；测试同步 |
| 历史验证记录无 reason | 前端按 `verdict + assertion_count` 重建新语义（旧 fail+断言→FAIL、无断言→PARTIAL），状态徽章同步归一化 |
| todo 提醒导致噪声 | 阈值 ≥3 项且全完成且无验证词，三条件同时满足才触发 |
| 架构棘轮（review.py/RunSummaryPanel 增长） | 实测后按协议更新基线 |

## 6. 依赖

- 无数据库迁移、无新 IPC 通道；
- 无新增依赖。
