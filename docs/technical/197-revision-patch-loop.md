# 修订 patch 闭环：补丁提议 / 确定性应用 / diff 化 delta（P1-3）

> 2026-12-06 新增。修复修订教练（REVISION 阶段）的闭环断裂：
> ① 只有对话，改动不落到稿件；② `complete_round` 的 delta 摘要由 LLM 复述聊天、
> 不反映实际改动；③ `addressed_titles` 靠手勾复选框、无任何核验。
> 计划：`docs/plans/2026-12-06_revision-patch-loop.md`（已完成）。

## 一、补丁模型（`backend/revision_coach/models.py`）

- `RevisionPatch{id, round_number, roadmap_item, old_text, new_text, rationale,
  created_at, applied_at}`；会话持有 `patches` 元组。
- 补丁只由**作者**提出（苏格拉底契约：教练仍不代写）。
- `CoachError` 下沉至 models 层（coach / patches 共用，避免循环导入；
  `coach.CoachError` 保持可用）。

## 二、提议与应用（`backend/revision_coach/patches.py`）

- `propose_patch`：仅 ACTIVE 轮次；原文非空、原文≠新文；`roadmap_item` 必须在路线图中。
- `apply_patch(session, patch_id, draft)` → `(session, new_draft)`：
  - 定位 `old_text`：先精确匹配；未命中时**剥离空白**（任意位置空白差异均容忍）
    在压缩文本中定位并映射回原稿索引；
  - **唯一命中才应用**——0 处 / 多处均 409（宁可不改，不可误改）；
  - 已应用补丁拒绝重复应用；轮次结束后的补丁不可应用。
- `deterministic_delta`：由已应用补丁逐条生成
  「第 N 轮应用 M 处修改：· {路线图项}：「old」→「new」（字符数）」。
- `complete_round`：本轮存在已应用补丁 → delta 用确定性版本（不调 LLM），
  `addressed_titles` = 显式传入 ∪ 已应用补丁的路线图项；无补丁时保留原 LLM 摘要（兼容）。

## 三、REST（`/api/v1/revision-coach`）

| 端点 | 说明 |
|---|---|
| `POST /patches` | 提议补丁 → SessionDTO（含 patches） |
| `POST /patches/{patch_id}/apply` | {session_id, draft} → {session, draft}（新稿件） |

业务校验失败 → 409；会话 DTO 增加 `patches`（含 `applied` 便捷字段）。
2026-12-27 起会话 DTO 另含 `max_rounds`（= `MAX_REVISION_ROUNDS` 单一来源）：前端
`RevisionStage` 的轮次显示 /「开启第 N 轮」判定 / 达上限文案一律读它，不再硬编码「2 轮」。

## 四、前端（RevisionStage）

- 补丁表单：路线图项下拉 + 原文/新文 + 理由 →「提议补丁」；
- 补丁列表：未应用/已应用徽标、old→new 摘要、「应用」按钮——
  应用成功后把返回的新稿件写回 `store.draft`（后续阶段读到的是修订后稿件）；
- 路线图项状态由已应用补丁推导（替代手勾复选框）；结束本轮展示确定性 delta。

## 五、测试

- `test_revision_patches.py`（16 例）：提议校验 ×5、应用（精确/空白容忍/未找到/歧义/
  重复/未知补丁）×6、确定性 delta、complete_round 推导、REST 提议+应用+409。
- 前端 `RevisionStage.test.tsx`（3 例）：提议、应用写回 draft、delta 展示。
- 回归：revision_coach 既有 14 例、research_pipeline 全套、IPC contract（manifest 508）。

## 六、R&R 追溯矩阵（2026-12-16）

评估 P1-4：审稿改进路线图项 → 修订补丁 → 复验状态 的确定性追踪。

- `backend/revision_coach/rr_matrix.py`：`build_rr_matrix(session, draft="", findings=())`
  （纯函数，无 LLM）。行 = `session.roadmap` 项（按优先级），列：
  - `patches_total / patches_applied`、`rounds`（关联补丁与 `addressed_titles` 涉及的轮次）；
  - `status`：`applied`（存在已应用补丁）/ `patch_pending`（有补丁未应用）/
    `addressed`（无补丁但在轮次 `addressed_titles` 中）/ `open`（未处理）；
  - `verified`：`applied` 行里全部已应用补丁的 `new_text`（空白归一后）仍存在于当前稿件
    → `true`；被后续改动覆盖 → `false`；未提供 draft → `null`。删除型补丁（`new_text`
    为空）改为验证 `old_text` 已不在稿件中。
  - `summary`：`total / applied / patch_pending / addressed / open / verified /
    verification_failed`。
  - `findings_check`（传入 findings 时）：逐字证据原文复验——证据仍在稿件 → `still_present`；
    已不在 → `resolved`；空证据、`evidence_ok=False` 或未提供 draft → `unverifiable`。
- `POST /api/v1/revision-coach/{session_id}/rr-matrix` body `{draft, findings?}` → 矩阵 DTO；
  未知会话 404。IPC `revision_coach_rr_matrix`（manifest 527）。
- 前端 `components/RrMatrixPanel.tsx`（挂载在 `RevisionStage`）：汇总行 + 表格（# / 审稿改进项 /
  补丁 已应用/总数 / 轮次 / 状态 / 复验徽标）+ 审稿意见原文复验摘要 + 刷新按钮；
  随 `session.updated_at` 与 `draft`/`report` 变化自动刷新；findings 从
  `peerReviewReport.reviewer_reports[].findings` 展平提交。
- 测试：`test_rr_matrix.py`（纯函数 5 例 + 端点端到端 open→patch_pending→applied/verified +
  404）；`RevisionStage.test.tsx` +3（面板渲染/证据提交/失败恢复）。

## 七、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)
- [§195 模拟审稿并行互盲 + 证据绑定](./195-peer-review-blind-evidence.md)

## 八、对标优化 P0：修订防漂移（断言强度梯子 + token 守恒 + 处置账本）

> 2026-12-20（对标 ARS claim-strength ladder / token conservation / drift disposition，M1 批次）

- 新模块 `backend/revision_coach/drift.py`（纯函数，无 LLM）：
  - `detect_claim_strength_drift(old, new)`：句对齐（difflib）比较断言强度梯级
    （consistent-with/may-suggest < associated-with < predicts < contributes-to
    < affects/leads-to/causes < determines/demonstrates/proves，英文按词边界、中文按
    子串），双向检测 `strengthened / weakened / hedge_lost / hedge_added / caveat_removed`；
  - `check_token_conservation(old, new)`：数值 token（先剥离 `[cite:...]` 避免引用
    key 数字混入）与 `[cite:key]` 的多重集增删；
  - `assess_revision_drift(old, new, dispositions)`：`status ∈ clean|pending|disposed`；
    `restore` / 带非空理由的 `authorize_with_reason` 算已处置，`pause` 或缺理由留待处置；
    数字/引用 token 发生变化也令 `status` 非 clean（`token_pending=true`），需
    `kind="token_change"` 的处置确认；强度比较把「无显式强度短语（-1）」按中性基线 1
    处理（plain → proves 判 strengthened、proves → plain 判 weakened）；hedge 检测先
    剥离大写月份名（防 "May 2024" 误作情态词），中文「但/不过」带负向断言防「不但/不过滤」误报。
- `build_rr_matrix(..., previous_draft, drift_dispositions)` 增 `drift` 字段；
  `POST /revision-coach/{id}/rr-matrix` 请求/响应补字段；新增独立端点
  `POST /api/v1/revision-coach/drift-check`（IPC `revision_coach_drift_check`）。
- 前端：`RevisionStage` 开始会话时快照基线稿传 `RrMatrixPanel.previousDraft`；
  面板展示防漂移状态、逐条发现与 token 变化。
- 评测：benchmark 新类 `revision_drift`（5 例）。

## 九、修订轮次可配 + 早停/达上限裁决提示（2026-12-27）

- `RevisionSession.max_rounds`（默认 `MAX_REVISION_ROUNDS`，范围 1–5）进入 `to_dict`；
  `start_session(..., max_rounds=...)` 越界抛 CoachError；`complete_round` / `next_round` /
  `remaining_rounds` 改读 `session.max_rounds`；`StartCoachRequest.max_rounds`（可选 1–5，
  越界 422）；`RevisionSessionDTO.max_rounds` 用会话值。
- 前端：`revisionCoachApi.start(..., maxRounds?)`；`RevisionStage` 从
  `pipelineState.max_revision_rounds` 透传（流水线上限与会话上限同源）。
- `RrMatrixPanel` 提示：`round_completed` 且路线图项全部处理（total>0 且 open=0 且
  patch_pending=0）→「早停」提示可直接进入终检（无需开启下一轮）；`max_rounds_reached`
  且有未处理/待应用项 → 裁决警告（列出未关闭计数，确认后带警告进入终检）。

## 十、agentic 迭代上限 REST 透传（2026-12-27）

- 写作：`POST /api/v1/research-writing/sessions/{id}/sections/{sid}/generate` 增可选 body
  `{max_iterations?: 1–50}` → `agent_writer.write_section_with_tools(max_iterations_override=...)`
  （无 body 兼容旧调用；越界 422）。
- 审稿：`POST /api/v1/peer-review/run` 增 `max_iterations?: 1–50` → agentic 审稿
  `functools.partial(agent_reviewer.review_with_tools, ..., max_iterations_override=...)`
  （越界 422）。
