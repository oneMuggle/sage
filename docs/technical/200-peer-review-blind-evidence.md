# 模拟审稿并行互盲 + 证据绑定（P1-2）

> 2026-12-06 新增。修复模拟审稿（REVIEW 阶段）两处可靠性缺口：
> ① 三个审稿 agent 串行执行（3× LLM 延迟）、互盲仅靠约定且无测试锁定；
> ② 意见无逐字证据，LLM 幻觉的 CRITICAL 可经确定性推导直接把决策拉到 REJECT。
> 计划：`docs/plans/2026-12-06_review-blind-evidence.md`（已完成）。

## 一、并行互盲（`backend/peer_review/reviewers.py`）

- `run_panel` 改 `asyncio.gather` **并发**执行，返回顺序与 `roles` 一致；
  可选 `per_reviewer_timeout`（`asyncio.wait_for`，超时降级为空报告）。
- 互盲由签名保证：`run_reviewer` 只接收稿件内容；测试断言三个 prompt
  均只含稿件、互不含其他审稿人输出，且并发峰值 = 3。
- 超时识别用 `isinstance(exc, asyncio.TimeoutError)`——py3.10 的 `wait_for`
  抛的是 `concurrent.futures.TimeoutError`（与内置 `TimeoutError` 在 3.11 才合并），
  直接 `except TimeoutError` 会漏接；ruff UP041 的自动改写在此场景不适用。

## 二、证据绑定（`reviewers.py` + `models.py`）

- 审稿输出协议扩展为 5 字段：
  `[SEVERITY] 标题 | 详情 | 修改建议 | 位置 | 证据`（证据 = 稿件逐字片段）。
- `Finding` 新增 `evidence` / `evidence_ok`；`ReviewerReport.bound_count / unbound_count`。
- `bind_findings(findings, paper_content, paper_keys=None)` 确定性校验：
  - 空白折叠归一后 `evidence` 必须存在于稿件（空证据 → 未绑定）；
  - 片段/详情/建议中的 `[cite:key]`（复用 P1-1 `extract_cite_keys`）在提供
    护照文献池时必须全部可解析。

## 三、决策防幻觉（`synthesizer.py`）

- `effective_severity`：未绑定证据的意见降一级（CRITICAL→MAJOR→MINOR→COMMENT）。
- `derive_decision` 按有效严重度推导：**无证据支撑的 CRITICAL 不再触发 REJECT**；
  LLM 编辑仍可给出更严格决策（`clamp_decision` 不变）。
- 综合 prompt 对未绑定意见追加「（未绑定证据）」标注。

## 四、REST（`/api/v1/peer-review/run`）

- 请求新增 `ground_with_passport`（默认 true）：服务端经
  `passport_paper_keys`（自 `research_pipeline/router.py` 迁至
  `research_pipeline/artifacts.py`，与 P1-1 共用）读取最新护照 `papers.jsonl`。
- 响应：Finding 带 `evidence/evidence_ok`；ReviewerReport 带 `bound_count/unbound_count`；
  报告带 `grounding: {checked, paper_count, unbound_count}`。
- `create_peer_review_router` 新增 `artifact_store(_factory)` 注入；`main.py`
  传入既有 `_pipeline_artifacts_store`。

## 五、前端（ReviewStage）

- 每条意见展示逐字证据（截断 120 字）；未绑定意见红字徽标「未绑定证据」；
  审稿人头部显示「证据 N/M」；决策区展示文献池接地统计（无护照时提示未参与校验）。

## 六、测试

- `test_peer_review.py`：并发峰值/互盲/超时降级/第 5 字段解析/`bind_findings`
  六种边界/有效严重度降级/绑定计数。
- `test_peer_review_grounding_router.py`：护照种子 → 已知 cite 绑定、未知 cite
  未绑定、`ground_with_passport=false` 跳过文献池（逐字证据仍校验）、无护照不阻塞。
- 回归：research_pipeline 全套 138 passed（含 IPC contract）；前端 workspace 套件。

## 七、Journal-Fit 角色与 venue 透传（2026-12-16）

评估 P1-4：审稿面板新增 Journal-Fit 角色，评估稿件与目标期刊/会议的契合度。

- `ReviewerRole.JOURNAL_FIT = "journal_fit_reviewer"`（models）；`REVIEWER_PROMPTS`
  新增 prompt：Associate Editor 视角审 scope 匹配 / 重要性与新颖性门槛 / 读者问题覆盖 /
  格式与声明要求（数据可用性、伦理、利益冲突、开源），并给出更匹配 venue 类型的建议。
- **默认面板 3 → 4 角色**：`DEFAULT_PANEL_ROLES`（methodology / domain / devils_advocate /
  journal_fit）为 `run_panel` 缺省值；编辑综合仍单独负责。
- `venue` 透传：`RunReviewRequest.venue: str = ""` → `run_panel(..., venue=)`
  → `run_reviewer(..., venue=)`，仅注入 Journal-Fit prompt（「目标期刊/会议：{venue}」；
  空值使用 `UNSPECIFIED_VENUE`「未指定（按通用高水平期刊标准评估）」）。
- 工具 action `peer_review` 新增可选 `venue` 参数；`run_reviewer` / `run_panel` 的
  `venue` 默认空串（向后兼容）。
- 前端：`ReviewStage` 与单环节 `ReviewTool` 新增「目标期刊/会议」可选输入，非空时作为
  第 5 参数传 `peerReviewApi.run(..., venue)`（空值保持原调用签名）；`ReviewReportView`
  新增标签「期刊契合度审稿人」。
- 测试：`test_peer_review.py` 默认面板 4 角色 + Journal-Fit prompt 含 venue/默认口径 +
  并发/互盲/超时 3→4；`test_peer_review_agentic.py` / `test_peer_review_grounding_router.py` /
  `test_research_pipeline_tool.py` / `agentic_eval.py` 同步 3→4；
  `ReviewStage.test.tsx` venue 透传 + 角色标签；`StandaloneToolPage.test.tsx` venue 透传。

## 八、审稿校准：gold set 决策误差画像（2026-12-17）

评估 P1-4 后半「reviewer calibration（gold set）」：对照用户裁决的 gold set 测量审稿面板的
决策误差（FNR/FPR），纯函数在 `backend/peer_review/calibration.py`（对标 ARS
`calibration_mode_protocol.md`）。

- **gold set 归一化** `normalize_gold_cases(raw)`：1–20 例，每例
  `{paper_title?, paper_content, expected_decision}`（`accept/minor/major/reject`）；
  空列表 / 超上限 / 非法决策 / 空稿件 → `ValueError`（路由 400）。
- **二值侧指标** `compute_decision_error_profile(pairs)`：可接受侧 = `accept|minor`，
  拒稿侧 = `major|reject`；FNR = 可接受侧金标被判拒稿侧（过严），FPR = 拒稿侧金标被判
  可接受侧（过宽）；sensitivity / specificity / balanced accuracy / exact agreement
  与比例（round 4 位）；阈值 **FNR < 0.15 且 FPR < 0.10**（严格小于，沿用 ARS）→
  `passed`；缺任一侧 → 对应指标与 `passed` 为 `None`，`missing_sides` 标注缺失侧
  （`acceptable` / `reject`）；Minor/Major 边界 2×2 计数（`minor_kept/minor_crossed/
  major_crossed/major_kept`）仅在 `minor` 与 `major` 金标都出现时给出。
- **金标隔离** `run_calibration(cases, review_fn)`：`review_fn(paper_title, paper_content)`
  只收到稿件与标题，不接收 gold 标签；标签在面板决策返回后的比较阶段才使用。
  逐例顺序执行；返回 `{n, cases[{index,paper_title,expected,predicted,direction}],
  metrics, generated_at}`；`direction` = `exact | lenient | harsh`（按
  `DECISION_SEVERITY` 比较）。
- **REST** `POST /api/v1/peer-review/calibrate`：body
  `{cases: [{paper_title?, paper_content, expected_decision}], venue?}`；先做 cases
  语义校验（400：空 / 超限 / 非法决策 / 空稿件；结构缺失由 Pydantic 422），再取 LLM
  （503）。逐例 `run_panel(paper_content, llm_call, venue=venue)` +
  `synthesize(project_id="calibration", ..., strict=True)` → 预测决策；**严格失败语义**：
  任一审稿人降级失败（`ReviewerReport.failed=True`）或综合 LLM 异常 / 缺可解析 DECISION
  一律 502（不回退确定性推导，避免 LLM 故障被静默记成 `accept` 的伪校准结果）；
  其余意外异常 502「审稿校准失败: {exc}」。单轮面板（不做重复集成 / 自助区间），
  小样本结论不可外推（前端静态提示）。
- **benchmark 第 10 类** `reviewer_calibration`（见 §203）：合成 `pairs` 直测
  纯函数（4 例：完美一致 / 过严未达阈值 / 缺侧不可计算 / Minor-Major 边界计数）。
- **前端**：`peerReviewApi.calibrate(cases, venue)`（IPC `peer_review_calibrate`，
  manifest 537）；单环节页第 7 页签「审稿校准」（`/research?tool=review-calibration`，
  `ReviewCalibrationTool`）：逐例添加/删除案例 → 运行 → 汇总指标与阈值判定 +
  逐例金标/预测/方向（一致 / 过宽 / 过严）+ Minor-Major 边界。
- **测试**：`test_reviewer_calibration.py` 16 例（画像指标、缺侧 None、阈值与
  balanced accuracy 基于原始比率（非舍入值）、方向、归一化错误、金标隔离、路由
  200/400/503/502（审稿失败与综合失败）、benchmark 第 10 类）；
  `StandaloneToolPage.test.tsx` 新增 1 例（共 167 passed）。

## 九、对标优化 P1：严重度 grounding + 校准 full 协议（2026-12-21）

> 对标 ARS severity grounding / calibration full protocol（M2 批次）

- **严重度 grounding**：`Finding` 增 `grounding`（"" 未声明 / `paper` 论文内证据 /
  `external` 外部规范并给出处 / `none` 无依据）；审稿输出格式扩可选第 6 栏「依据」
  （论文 | 外部规范:<出处> | 无，缺省兼容旧 4/5 栏格式）；`bind_findings` 为缺省项
  推导（evidence_ok→paper，否则 none）；`effective_severity` 对 `grounding=="none"`
  或未绑定证据统一降一级（单次降级，不叠加）——无依据的 CRITICAL/MAJOR 不再驱动
  最严决策。
- **校准 full 协议**：`run_calibration(..., replicates=1, bootstrap_samples=0,
  bootstrap_seed=7)`——每例重复审稿 N 次（1–5）多数投票（平票取更严）、记录逐例
  `replicates` 与 `replicate_agreement` / 总 `replicate_agreement_rate`；
  `bootstrap_decision_profile_intervals`（确定性 seed 百分位 CI，缺侧过半 → None）；
  `calibration_status` 状态纪律：`profile_measured`（n≥5 ∧ 双侧金标 ∧ replicates≥3）/
  `directional`（n≥3）/ `not_calibrated`。
- **路由**：`POST /peer-review/calibrate` 请求增 `replicates`（1–5，越界 400）、
  `bootstrap_samples`（0–2000）、`bootstrap_seed`；响应增 `intervals`
  （`CalibrationIntervalsDTO`）与 `replicates/calibration_status/replicate_agreement_rate`。

## 十、相关文档

- [§193 科研流水线状态机与 checkpoint 推进闭环](./193-research-pipeline-state-machine.md)
- [§196 科研流水线阶段产物链与护照贯穿](./196-research-pipeline-artifact-chain.md)
- [§198 诚信门禁结构化：严格 JSON 判定与引用接地](./198-integrity-grounding.md)
