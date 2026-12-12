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
