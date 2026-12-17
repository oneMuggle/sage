# 审稿面板校准（gold set：FNR/FPR 决策误差画像）

## 背景与目标

对标评估（2026-12-14，`/home/fz/project/academic` ARS `academic-paper-reviewer`）
P1 第 4 项剩余部分：**reviewer calibration（gold set）**——「利用已有 benchmark 基础做
reviewer calibration」。

参考 ARS `references/calibration_mode_protocol.md` 与 `scripts/test_claim_audit_calibration.py`
（合成 gold set + 阈值 FNR<0.15 / FPR<0.10 + stub 裁判自测）：

- 输入用户裁决的 gold set（每例：稿件 + 期望决策 accept/minor/major/reject）；
- 对每例运行 Sage 既有审稿面板（4 角色互盲）+ 编辑综合，得到预测决策；
- 决策二值侧：可接受侧 = accept/minor，拒稿侧 = major/reject；
  - **FNR**（过严）= 可接受侧金标被判 major/reject；
  - **FPR**（过宽）= 拒稿侧金标被判 accept/minor；
  - **balanced accuracy** = (sensitivity + specificity) / 2；
  - **exact agreement** = 四标签完全一致数与比例；
  - **Minor/Major 边界 2×2**（两侧金标都出现时才可估计）。
- 验收阈值沿用 ARS：FNR < 0.15 且 FPR < 0.10；缺任一侧 → 指标不可计算（None）。
- **金标隔离**：gold 标签只在「面板决策冻结后」参与比较，不进入任何审稿/综合提示词。
- 单轮面板（不做重复集成 / 自助区间）；小样本结论不可外推（前端展示静态提示文案）。

## 涉及的文件与模块

后端
- 新增 `backend/peer_review/calibration.py`（纯函数：gold 归一化 / 决策方向 / 误差画像；
  `run_calibration` 逐例运行注入的 review_fn）。
- 修改 `backend/peer_review/router.py`：新增 `POST /api/v1/peer-review/calibrate`
  （DTO + 逐例 `run_panel` + `synthesize`；空/非法/超限 400；无 LLM 503）。
- 修改 `backend/research_pipeline/benchmark.py`：GATE_KINDS 追加第 10 类
  `reviewer_calibration`，`_eval_reviewer_calibration` 只调纯函数（合成 pairs），
  `_check_expected` 支持该类别；`benchmark_cases.json` 追加 4 例合成用例
  （完美一致 / 过严阈值未过 / 缺侧不可计算 / Minor-Major 边界计数）。
- 测试：新增 `backend/tests/unit/test_research_pipeline/test_reviewer_calibration.py`。

前端
- `src/shared/api/peerReviewApi.ts`：新增 `calibrate(cases, venue)` + 类型。
- `src/features/research-workspace/types.ts`：`ReviewCalibration*` 视图类型。
- `electron/commandRoutes/peer_review.ts`：新增 IPC `peer_review_calibrate`（manifest 537）。
- 新增 `src/features/research-workspace/standalone/ReviewCalibrationTool.tsx`；
  `StandaloneToolPage.tsx` 第 7 页签「审稿校准」（`?tool=review-calibration`）。
- 测试：`StandaloneToolPage.test.tsx` 新增用例（mock `peerReviewApi.calibrate`）。

文档
- `docs/technical/195-peer-review-blind-evidence.md` 新增一节；
- `docs/technical/199-research-benchmark.md` 更新门禁类别数（9 → 10 类）；
- `docs/technical/README.md` 对应行；`research-project` SKILL.md 能力/单环节清单。

## 技术方案

### 纯函数（`calibration.py`）
- 常量：`CALIBRATION_FNR_THRESHOLD = 0.15`、`CALIBRATION_FPR_THRESHOLD = 0.10`、
  `MAX_CASES = 20`、`MIN_CASES = 1`。
- `GoldCase{index, paper_title, paper_content, expected}`；
  `normalize_gold_cases(raw_cases)`（空 / 超 20 / 非法决策 / 空稿件 / 非对象 → ValueError）。
- `decision_direction(expected, predicted)` → `exact | lenient | harsh`
  （按 `DECISION_SEVERITY` 宽松/严格比较；predicted 更宽松 = lenient）。
- `compute_decision_error_profile(pairs)` → `DecisionErrorProfile`（frozen dataclass）：
  `n / exact_agreement / exact_agreement_rate / acceptable_gold_n / reject_gold_n /
  sensitivity / specificity / fnr / fpr / balanced_accuracy / minor_major_boundary /
  passed / missing_sides / thresholds`；比例统一 `round(..., 4)`；缺侧时相应指标与
  `passed` 为 None 并列出 `missing_sides`（`acceptable` / `reject`），边界计数无两侧时为 None。
- `async run_calibration(cases, review_fn)`：`review_fn(paper_title, paper_content)`
  **只收到稿件与标题（不接收 gold 标签）**，返回预测 `ReviewDecision`；逐例执行后
  再与 gold 比较；返回 `{"n", "cases": [{index, paper_title, expected, predicted,
  direction}], "metrics": {...}, "generated_at"}`。

### 路由
- `POST /api/v1/peer-review/calibrate`：
  body `{cases: [{paper_title?, paper_content, expected_decision}], venue?}`；
  先做 cases 语义校验（400：空 cases / 超过 20 例 / expected_decision 非法 / 稿件为空；
  结构缺失由 Pydantic 422），再取 LLM（不可用 503）；逐例
  `run_panel(paper_content, llm_call, venue=venue)` +
  `synthesize(project_id="calibration", paper_title, reports, llm_call, strict=True)`；
  严格失败语义：审稿人降级失败（`ReviewerReport.failed=True`）或综合 LLM 异常 / 缺可解析
  DECISION → 502（「审稿校准失败: {exc}」，不回退确定性推导）；其余意外异常 502。
- 响应：`{n, cases[], metrics{...}, venue, generated_at}`（结构同 `run_calibration`）。

### benchmark（第 10 类 `reviewer_calibration`）
- `_eval_reviewer_calibration(case)`：从 `case["pairs"]`（`[{expected, predicted}]`）
  构造 pairs → 调 `compute_decision_error_profile(...).to_dict()`，返回
  `{n, exact_agreement, fnr, fpr, balanced_accuracy, passed, missing_sides,
  minor_major_boundary}`；`_check_expected` 对该类按已知键逐一比对（未知期望键/空期望 → 失败）。
- `benchmark_cases.json` 追加 4 例（与既有用例风格一致：`kind` / `name` / `pairs` / `expected`）。

### 前端
- `ReviewCalibrationTool`：逐例添加表单（标题 / 期望决策 select / 稿件 textarea）→
  案例列表（可删除）→ 「运行校准」；展示汇总（exact、FNR/FPR 与阈值、balanced accuracy、
  达标状态 / 缺侧提示）、逐例表（gold / 预测 / 方向：一致 / 过宽 / 过严）、
  Minor/Major 边界表；附「单轮面板、小样本结论不可外推」提示。

## 实施步骤

- [x] 步骤 1：calibration.py 纯函数 + 单测
- [x] 步骤 2：router 端点 + 路由测试
- [x] 步骤 3：benchmark 第 10 类 + 4 例用例 + 测试
- [x] 步骤 4：前端 API / types / IPC / 工具页第 7 页签 + 前端测试 + manifest
- [x] 步骤 5：文档（§195 / §199 / README / SKILL.md）
- [ ] 步骤 6：代码审查修复、双分支 PR、CI、合并

## 验收

- 纯函数测试：决策方向、FNR/FPR/balanced accuracy、缺侧 None、Minor/Major 边界计数、
  阈值判定（FNR<0.15 且 FPR<0.10 严格小于）、gold 归一化错误、金标隔离（review_fn 只收到
  标题与稿件）。
- 路由测试：正常校准（多例决策映射）、400 校验、503 无 LLM、响应结构。
- benchmark：第 10 类 4 例全过，其余类别不回归；CLI 退出码 0。
- 前端：页签切换、添加/删除案例、运行校准并展示指标与逐例方向；IPC contract 测试通过。
- py38 兼容、ruff、typecheck、eslint、prettier、架构棘轮通过。
