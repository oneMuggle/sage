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

## 六、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)
- [§195 模拟审稿并行互盲 + 证据绑定](./195-peer-review-blind-evidence.md)
