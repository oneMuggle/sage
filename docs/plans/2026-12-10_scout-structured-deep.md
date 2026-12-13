# P1-4 scout 结构化输出 + deep 泛化

> 日期：2026-12-10
> 分支：`feat/agent-orch-round3-p1-scout-structured`（worktree 同名）
> 来源：第三轮对标 P1（记忆 `sage-agent-orch-survey-round3-2026-12-08`）。参照 pi scout 固定结构输出（Files Retrieved+行号 / Key Code / Architecture / Start Here）与「lite 不足升级 deep」的调研链。

## 1. 背景

- lite scout（code/web 后端）输出自由文本，`scout_facts` 仅能按 bullet 拆成线性事实清单，丢失「相关文件/关键事实/架构/建议起点」的结构；
- deep 调研（`scout_deep`）被 `research_router` 限定为 academic 专用，complex 的 web 任务即使 lite 一无所获也不会升级深度调研。

## 2. 目标

- 三个 scout system prompt（默认 / code / web）统一要求固定四节结构：
  `## 相关文件`（路径:行号 — 说明）、`## 关键事实`（正文（来源：文件/URL））、`## 架构与结构`、`## 建议起点`；无内容的节可省略。
- `scout_facts` 新增结构化解析：识别小节 → `sections` 载荷（进 `plan_progress.detail` 与 `client_meta.scout_facts`）；`facts` 保持兼容（合并各节，相关文件行以路径为来源）。解析不出结构时回退既有 bullet 解析。
- 前端 FactReconBlock 优先按小节分组渲染；无 sections 时回退平铺事实。
- deep 泛化：`web` 后端 + `complexity=complex` + lite 无事实时，升级 `scout_deep`（复用 deep 管线；失败静默保持 lite 结果）。`code` 后端不升级（无代码图谱管线，避免误用 web deep）。
- 决策提取为纯函数 `should_escalate_to_deep(backend, complexity, facts)` 便于测试。

## 3. 实现

- `backend/orchestration/research_router.py`：prompt 增加结构模板；新增 `should_escalate_to_deep`。
- `backend/orchestration/scout_facts.py`：`parse_structured_scout(raw)`（小节识别、facts 合并、上限 12）；`to_detail` 附 `sections`；导出。
- `backend/orchestration/plan_preflight_academic.py`：抽取 `run_deep_scout(...) -> bool`（deep 尝试 + research_complete + result 回填）；`dispatch_academic_scout` 复用；新增 `dispatch_deep_upgrade`（仅 deep，无 lite 回退）。
- `backend/orchestration/plan_preflight.py`：code/web 分支 lite 后按 `should_escalate_to_deep` 调 `dispatch_deep_upgrade`；成功则覆盖 result。
- 前端：`ScoutFactsMeta.sections`；planProgress reducer 透传 sections；FactReconBlock 分组渲染（折叠头计数不变，事实正文仍不截断）。
- 测试：结构化解析（四节/缺节/无结构回退）；`should_escalate_to_deep` 矩阵；reducer sections 透传；FactReconBlock 分组渲染。

## 4. 步骤

- [x] prompts + 升级决策纯函数
- [x] scout_facts 结构化解析 + to_detail.sections
- [x] academic dispatch 抽取 + deep 升级接线
- [x] 前端类型/reducer/组件
- [x] 测试 + ruff/py38/tsc/prettier/架构棘轮
- [x] 代码评审（WARNING：1 HIGH + 3 MEDIUM 已修复 —— 分组计数/截断口径、未知 `#` 行不丢、标题规范化与同名合并、模板措辞）
- [ ] main PR + win7 同步

## 5. 风险

| 风险 | 应对 |
| --- | --- |
| LLM 不按结构输出 | 解析器同时兼容 bullet 回退，前端有 sections 才分组 |
| deep 升级增加耗时 | 仅在 complex+web+零事实时触发一次，沿用 120s 超时 |
| client_meta 体积 | 既有 32 KiB 上限；sections 复用同一 facts 文本，增量仅标题 |
| 双分支共用 | 无迁移、无 schema 变更 |
