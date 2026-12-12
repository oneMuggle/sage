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

## 七、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)
- [§194 诚信门禁结构化：严格 JSON 判定与引用接地](./194-integrity-grounding.md)
