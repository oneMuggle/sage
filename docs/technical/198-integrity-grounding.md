# 诚信门禁结构化：严格 JSON 判定与引用接地（P1-1）

> 2026-12-05 新增。修复 7 模式诚信门禁的两处可靠性问题：
> ① `parse_verdict` 子串匹配（输出里任意 "PASS" 即判通过）；
> ② 引用幻觉（M2）完全依赖 LLM、不核对护照文献池。
> 计划：`docs/plans/2026-12-05_integrity-grounding.md`（已完成）。

## 一、严格 JSON 判定（`backend/research_pipeline/integrity_modes.py`）

- 7 个模式 prompt 统一追加判定协议：
  `{"verdict": "PASS|FAIL|SUSPECTED", "reasoning": "<引用草稿证据>"}`，仅输出 JSON。
- `parse_verdict` 改为严格 JSON 解析（`parse_verdict_detail`）：
  - 容忍 ```json 围栏；`verdict` 大小写不敏感；
  - 非 JSON / 未知 verdict → **SUSPECTED**，reasoning 以 `parse_error:` 前缀标记；
  - **删除子串匹配**——散文里的 "PASS" 不再被误判为通过。
- `check_single_mode` 的 reasoning 取 JSON 内 reasoning（解析失败保留原文前缀）。

## 二、确定性引用接地

- `extract_cite_keys`：按序去重提取 `[cite:key]`。
- `check_citation_grounding(text, paper_keys)`：
  `{"checked": true, "paper_count": N, "unknown_keys": [...]}`。
- `run_all_modes(..., paper_keys=None)`：提供 paper_keys 时接地；
  `IntegrityModesReport.passed` = 无 FAIL **且** 接地无未知引用（不依赖 LLM）。
- 报告 `to_dict` / REST 响应新增 `grounding` 字段。

## 三、REST（`/api/v1/research-pipeline/{id}/integrity-check`）

- 请求新增 `ground_with_passport`（默认 true）。
- 服务端 `_passport_paper_keys`：从产物链（P0-3 artifact 注册表）取最新
  `literature/passport` 记录 → 路径去 `.zip` → 读 `papers.jsonl` → paper_key 列表；
  无 artifact / 文件损坏 → 接地跳过（`grounding: null`），不阻塞检查。
- 响应新增 `grounding: {checked, paper_count, unknown_keys}`。
- **LLM 前置条件**：7 模式判定需要已配置的 LLM。生产路径 `main.py` 注入
  `_research_llm_call`，无可用模型时端点返回 503（「未配置可用的 LLM 模型」），
  fail-fast 防止无 judge 时 7 模式全为 SUSPECTED 却被当成「通过」。
  引用接地本身是确定性逻辑、不依赖 LLM，但随模式报告一并返回。

## 四、前端（IntegrityCheckPanel）

- `IntegrityCheckResult.grounding` 类型；结果区展示「引用接地」行：
  对照 N 篇 / 未知引用列表（红字）/ 未执行。未知引用会令整体 `passed=false`，
  与后端一致性由响应传递。

## 五、测试

- `test_integrity_modes.py`：JSON 判定（通过/失败/围栏/散文→SUSPECTED/未知值）、
  引用提取、接地未知 key 阻塞整体通过、无 paper_keys 跳过接地。
- `test_integrity_grounding_router.py`：无护照跳过、已知引用通过、
  未知引用 passed=false、`ground_with_passport=false` 关闭接地。
- 回归：research_pipeline 全套 118 passed + IPC contract；前端 workspace 套件 57 passed。

## 六、相关文档

- [§193 科研流水线状态机与 checkpoint 推进闭环](./193-research-pipeline-state-machine.md)
- [§196 科研流水线阶段产物链与护照贯穿](./196-research-pipeline-artifact-chain.md)（artifact 注册表）
- [§190 科研流水线证据闭环](./190-research-pipeline-evidence-loop.md)（claims/passport v2）

## 七、对标优化 P0：7 模式判定升级（4 值 + override 裁定 + 终检零容忍）

> 2026-12-20（对标 academic-research-skills 7-mode 协议，M1 批次）

- **verdict 扩四值**：`PASS / FAIL / SUSPECTED / INSUFFICIENT_EVIDENCE`
  （后者=草稿缺少运行日志/代码等可核查材料，LLM 无法判断）。
- **阻塞规则**（`is_blocking`，pre 阶段）：FAIL 永远阻塞且不可 override 清除（可用
  `fix` 记录回炉决定）；SUSPECTED 阻塞（M4 例外：仅 flag）；INSUFFICIENT_EVIDENCE
  对 M1/M3/M5/M6 阻塞（需用户补日志/证据），对 M2/M4/M7 仅提示。
  `stage == "post_integrity"` 自动 `strict=True` 零容忍：SUSPECTED /
  INSUFFICIENT_EVIDENCE 全部阻塞（M4 也阻塞）。
- **`passed` 收紧**：无 FAIL ∧ 引用接地无未知 key ∧ 无待裁定阻塞项。SUSPECTED 不再
  静默带过：需逐条 `override_with_reason`（理由非空，留档）、`accept_insufficient`
  （仅 INSUFFICIENT 项）清除，或修复后重跑得到 PASS；`fix` 只是处置记录不清除。
- **override 端点**：`POST /api/v1/research-pipeline/{project_id}/integrity-check/override`
  `{report_id, mode, action, reason}`（子路由 `integrity_router.py`，避开 800 行棘轮；
  内存 `IntegrityReportStore` 按 `report_id` 暂存报告并校验归属 project_id，锁内原子
  read-modify-write；理由上限 2000 字）；检查响应新增
  `report_id/strict/pending_count/insufficient_count/overrides`，verdict 统一大写
  （修复前端标签大小写失配）。
- **审计留档**：检查自动登记 `integrity_report` 产物（metadata = `audit_summary()`，
  不含全文）；override 追加更新留档；过程记录新增「六、失败模式审计日志
  （Failure Mode Audit Log）」小节（按阶段取最新一份，含 verdicts/overrides/待裁定）。
- **前端**：`IntegrityReport` 增「材料不足」标签/待裁定计数/逐项理由输入与
  「记录裁定」「接受材料不足」按钮；`IntegrityCheckPanel` 经 `overrideIntegrityCheck`
  （IPC `research_pipeline_integrity_override`）刷新结果。
- **评测**：benchmark 新类 `integrity_gate`（6 例：全过 / 存疑阻塞（M4 例外）/
  override 清除 / post 零容忍 / 材料不足分流 / FAIL 不可 override）。
