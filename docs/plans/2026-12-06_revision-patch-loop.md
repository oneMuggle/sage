# 科研流水线 P1-3：修订 patch 闭环（补丁提议 / 确定性应用 / diff 化 delta）

> 2026-12-06 · feat/revision-patch-loop
> 前序：P0-1（§190 状态机）、P0-2（§191 文献 API）、P0-3（§192 产物链）、P0-4（§193 分节写作）、P1-1（§194 诚信门禁）、P1-2（§195 审稿互盲/证据绑定）
> 审计结论：修订教练（REVISION 阶段）只有**对话**——`complete_round` 的 delta 摘要是 LLM
> 对聊天记录的复述，不反映稿件实际变化；`addressed_titles` 是用户手勾复选框，无任何核验；
> 整个修订过程**不产生可应用到稿件的文本补丁**，闭环断裂在"说"与"改"之间。

---

## 背景与目标

修订（REVISION）是 P0-1 三个强制 checkpoint 之一。当前 `backend/revision_coach`：

- 苏格拉底式对话（教练不给改写文本）——行为契约保留；
- `complete_round(addressed_titles)`：标题来自前端复选框；delta 摘要纯 LLM 生成；
- 会话不持有稿件，也不产出任何可应用改动 → 修订完成后稿件仍是旧稿。

本 PR 在**不破坏苏格拉底契约**（教练仍不替作者写）的前提下补齐闭环——**由作者提出补丁**：

- **T1 补丁模型**：`RevisionPatch{id, round_number, roadmap_item, old_text, new_text, rationale, created_at, applied_at}`；
  会话持有 `patches` 元组（frozen dataclass + replace）。
- **T2 提议补丁**：`propose_patch`——仅 ACTIVE 轮次可提议；old_text 非空、old≠new；
  `roadmap_item` 若提供必须在路线图中。
- **T3 确定性应用**：`apply_patch(session, patch_id, draft)`——在稿件中定位 old_text
  （先精确匹配，失败则空白容忍的 token 级正则）；**0 处 → 报错，>1 处 → 报错（要求更长片段）**；
  应用后返回新稿件并把 `applied_at` 写入补丁；重复应用报错。
- **T4 diff 化 delta**：`complete_round` 时若本轮有已应用补丁→**确定性** delta 摘要
  （按补丁逐条列出路线图项与改动计数），`addressed_titles` = 显式传入 ∪ 已应用补丁的 roadmap_item；
  无补丁时保留原 LLM 摘要行为（向后兼容）。
- **T5 REST**：`POST /api/v1/revision-coach/patches`（提议）、
  `POST /api/v1/revision-coach/patches/{patch_id}/apply`（{session_id, draft} → {session, draft}）；
  会话 DTO 增加 `patches`。
- **T6 前端**：RevisionStage 增加补丁表单（路线图项下拉 + 原文/新文 + 理由）、补丁列表
  （已应用/未应用徽标）、「应用」按钮把返回的新稿件写回 store.draft；路线图项状态由补丁推导
  （替代手勾复选框的可信度）；结束本轮显示确定性 delta。
- **T7 测试 + 文档 §197**。

### 非目标

- 教练自动生成补丁文本（违背苏格拉底契约）
- 多文件/多稿件版本的补丁合并（单一 draft 字符串）
- 重审（第二轮审稿）自动化

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/revision_coach/models.py` | `RevisionPatch` 模型；`RevisionSession.patches` |
| `backend/revision_coach/patches.py`（新） | `propose_patch` / `apply_patch` / 空白容忍定位 / 确定性 delta 构建 |
| `backend/revision_coach/coach.py` | `complete_round`：补丁存在时确定性 delta + addressed 推导 |
| `backend/revision_coach/router.py` | 2 个新端点 + PatchDTO + 响应结构 |
| `backend/tests/unit/test_research_pipeline/test_revision_patches.py`（新） | 提议/应用/歧义/delta 用例 |
| `src/shared/api/revisionCoachApi.ts` | proposePatch / applyPatch |
| `src/features/research-workspace/types.ts` | `RevisionPatchView`；`RevisionSession.patches` |
| `src/features/research-workspace/stages/RevisionStage.tsx` | 补丁表单/列表/应用/推导状态 |
| `src/features/research-workspace/__tests__/RevisionStage.test.tsx`（新） | 提议+应用更新草稿、delta 展示 |
| `docs/technical/197-revision-patch-loop.md` + README | 文档 §197 |

---

## 技术方案

### 1. 模型（`models.py`）

```python
@dataclass(frozen=True)
class RevisionPatch:
    id: str
    round_number: int
    roadmap_item: str = ""
    old_text: str = ""
    new_text: str = ""
    rationale: str = ""
    created_at: datetime = ...
    applied_at: Optional[datetime] = None

    @property
    def is_applied(self): return self.applied_at is not None
```

`RevisionSession` 增加 `patches: Tuple[RevisionPatch, ...] = ()`；`to_dict` 输出
（`applied: bool` 便捷字段）。`make_patch_id`（uuid hex）。

### 2. 补丁逻辑（`patches.py`）

```python
def propose_patch(session, old_text, new_text, roadmap_item="", rationale="") -> RevisionSession
    # ACTIVE + open_round；old_text 非空（strip 后）；old != new；
    # roadmap_item 若非空必须 ∈ session.roadmap

def apply_patch(session, patch_id, draft) -> Tuple[RevisionSession, str]
    # patch 存在且未应用；open_round 存在且 patch.round_number == current_round
    # span = _locate(draft, patch.old_text)
    #   精确 find；未命中 → re.escape 切词 + r"\s+" 连接的正则
    #   命中数 != 1 → CoachError("未找到…/出现 N 次，请提供更长的唯一片段")
    # new_draft = draft[:start] + patch.new_text + draft[end:]
    # patch 打上 applied_at；返回 (replace(session, patches=...), new_draft)

def deterministic_delta(round_patches) -> str
    # "第 N 轮应用 M 处修改：" + 逐条 "· {roadmap_item or '未关联项'}：{old[:24]} → {new[:24]}（+X/-Y 字符）"
```

- `_locate` 只返回**唯一**命中；避免误改多处。
- 空白容忍仅用于定位，替换用 `new_text` 原文。

### 3. `complete_round`（`coach.py`）

```python
round_patches = [p for p in session.patches if p.round_number == open_round.round_number]
applied = [p for p in round_patches if p.is_applied]
if applied:
    delta = deterministic_delta(round_patches)       # 确定性，不调 LLM
else:
    delta = await _ask(DELTA_PROMPT, ...) or DEFAULT_DELTA   # 兼容旧行为
titles = 去重有序(显式 titles ∪ [p.roadmap_item for p in applied if p.roadmap_item])
```

### 4. REST（`router.py`）

| 端点 | 说明 |
|---|---|
| `POST /patches` | {session_id, old_text, new_text, roadmap_item?, rationale?} → SessionDTO |
| `POST /patches/{patch_id}/apply` | {session_id, draft} → {session: SessionDTO, draft: str} |

- `PatchDTO`：id/round_number/roadmap_item/old_text/new_text/rationale/applied/created_at/applied_at。
- `CoachError` → 409（与既有端点一致）。

### 5. 前端（RevisionStage）

- store.draft 即为当前稿件；apply 成功后 `setDraft(resp.draft)`。
- 补丁表单：路线图下拉（from peerReviewReport.roadmap）+ old/new textarea + 理由；
  「提议」后出现在补丁列表（未应用徽标）。
- 补丁行：「应用」按钮（active 轮次），显示 old→new 摘要；已应用绿标。
- 「结束本轮」不再依赖手勾：路线图项状态 = 有已应用补丁 ✔ / 无；保留传入显式 titles 的能力
  但 UI 默认使用推导（前端展示推导结果）。
- 结束本轮后显示 round.delta_summary。

### 6. 测试

- `test_revision_patches.py`：
  - propose：OK / old 空 / old==new / 非 ACTIVE / 未知 roadmap_item；
  - apply：精确替换 / 空白容忍（多空格换行）/ 未找到 0 处 / 歧义 2 处 / 重复应用；
  - complete_round：有已应用补丁 → 确定性 delta + addressed 推导；无补丁 → LLM 路径兼容。
- router：提议/应用 200/409；SessionDTO.patches。
- 前端 `RevisionStage.test.tsx`：提议 + 应用更新草稿、未应用徽标、结束后 delta 展示。
- 回归：revision_coach 既有 24+ 用例、research_pipeline 全套、IPC contract。

### 7. 文档 §197

`docs/technical/197-revision-patch-loop.md`；README 增行，范围 15-196 → 15-197。

---

## 实施步骤

- [x] T1：models（RevisionPatch + session.patches）
- [x] T2：patches.py（propose/apply/定位/确定性 delta）+ 测试
- [x] T3：coach.complete_round diff 化 + 兼容测试
- [x] T4：router 2 端点 + DTO + 测试
- [x] T5：前端 api/types/RevisionStage + 测试
- [x] T6：全量验证（pytest/ruff/py38；vitest/tsc/eslint/prettier/arch）+ 文档 §197

---

## 风险

| 风险 | 应对 |
|---|---|
| old_text 在稿件中不唯一 → 误改 | 唯一命中才应用；歧义报错要求更长片段 |
| 空白/换行差异导致定位失败 | token 级 `\s+` 正则兜底 |
| 破坏苏格拉底契约 | 补丁由作者填写，教练 prompt 不变 |
| 旧 delta 测试依赖 LLM 摘要 | 仅在"无已应用补丁"时走旧路径，测试可继续覆盖 |
| 会话内存存储重启丢补丁 | 与现状一致（会话不落盘）；补丁结果已落到稿件 draft，损失可控 |
| win7 同步 | revision_coach 两端都有，直接 cherry-pick；文档编号到时顺延 |
