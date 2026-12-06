# 科研流水线 P1-1：诚信门禁结构化（严格 JSON + 引用接地）

> 2026-12-05 · feat/integrity-grounding
> 前序：P0-1（§190 状态机）、P0-2（§191 文献 API）、P0-3（§192 产物链/护照）、P0-4（§193 分节写作，PR 在途）
> 审计结论：7 模式判定用子串匹配（输出里出现 "PASS" 即判 PASS）；
> 无确定性 grounding；LLM 不可用时全 SUSPECTED 且 UI 仍可推进。

---

## 背景与目标

诚信门禁（PRE/POST_INTEGRITY）是 P0-1 中唯一的强制 checkpoint，但判定不可靠：

- `parse_verdict` 对整段文本做子串匹配且先匹配 PASS → 模型输出里带 "pass" 字段名即误判；
- 引用幻觉（M2）完全依赖 LLM 阅读，不核对护照文献池——明明有 `papers.jsonl` 不用；
- LLM 不可用时全部 SUSPECTED，前端按 `passed=false` 仍可推进，无显式阻断语义。

本 PR：

- **T1**：严格 JSON 判定协议：prompt 要求 `{"verdict": "...", "reasoning": "..."}`；
  `parse_verdict` 改为 JSON 解析（容忍 ```json 围栏），**不再子串匹配**；解析失败 → SUSPECTED
  （reasoning 标记 parse_error）。
- **T2**：确定性引用接地：从草稿提取 `[cite:key]`，对照项目最新护照的 `papers.jsonl`；
  未知 key 列表进入报告 `grounding` 字段，并**直接判整体未通过**（不依赖 LLM）。
- **T3**：REST：integrity-check 请求新增 `ground_with_passport`（默认 true）；
  服务端从产物链解析最新 passport（P0-3 artifact 注册表）→ 读 papers.jsonl；
  响应新增 `grounding` DTO。
- **T4**：前端：IntegrityCheckPanel 展示「引用接地」行（对照 N 篇 / 未知引用列表 / 未找到护照跳过）。
- **T5**：测试 + 文档 §194。

### 非目标

- 逐 claim 语义 grounding（claims.jsonl 对照留给后续）
- 审稿互盲并行（P1-2）、修订 patch 闭环（P1-3）

---

## 技术方案

### 1. 严格 JSON 判定（`integrity_modes.py`）

- 7 个模式 prompt 末尾统一追加：`严格 JSON：{"verdict": "PASS|FAIL|SUSPECTED", "reasoning": "..."}，仅输出 JSON`。
- `parse_verdict(raw) -> ModeVerdict`：去 ```json 围栏 → `json.loads` → `verdict.upper()` ∈
  {PASS, FAIL, SUSPECTED}；否则 SUSPECTED。（旧子串匹配删除。）
- `check_single_mode`：reasoning = JSON 内 reasoning（解析失败保留原始文本，前缀 `parse_error: `）。

### 2. 引用接地

- `CITE_RE = r"\[cite:([A-Za-z0-9_-]+)\]"`；`extract_cite_keys(text)` 去重有序。
- `run_all_modes(..., paper_keys: Optional[Sequence[str]] = None)`：
  - `paper_keys is None` → `grounding = None`（未检查）；
  - 否则 `grounding = {"checked": True, "paper_count": len(paper_keys), "unknown_keys": [...]}`；
- `IntegrityModesReport.passed`：无 FAIL **且**（grounding 为空或 unknown 为空）。
- 响应 DTO 增加 `grounding`。

### 3. Router（`research_pipeline/router.py`）

- `_resolve_passport_paper_keys(artifact_store, project_id)`：
  列 artifacts（stage=literature, kind=passport，最新一条）→ path 去掉 `.zip` →
  读 `papers.jsonl`（`backend.literature.run_store.read_jsonl`）→ paper_key 列表；
  任何异常/无 artifact → None（日志 warning，grounding 跳过）。
- `IntegrityCheckRequest.ground_with_passport: bool = True`；响应 `grounding`。

### 4. 前端

- `types.ts`：`IntegrityCheckResult.grounding?: { checked: boolean; paper_count: number; unknown_keys: string[] } | null`。
- `IntegrityCheckPanel`：结果下方展示接地状态行。

### 5. 测试

- `test_integrity_modes.py` 更新：JSON 解析（PASS/FAIL/悬空文本→SUSPECTED/围栏/大小写）；
  grounding 未知 key → passed False；无 paper_keys → passed 不受影响。
- router 测试：artifacts 注册护照 → integrity-check 返回 grounding；
  未知引用 → passed False；无护照 → checked False。
- 前端：panel 接地行渲染。

---

## 实施步骤

- [x] Task 1：integrity_modes（JSON 解析 + grounding + passed 语义）。测试更新。
- [x] Task 2：router（ground_with_passport + artifact 护照解析 + grounding DTO）。路由测试。
- [x] Task 3：前端类型 + IntegrityCheckPanel 接地行。
- [x] Task 4：验证（pytest/ruff/py38；vitest/tsc/eslint/prettier/arch）+ 文档 §194。

---

## 风险

| 风险 | 应对 |
|---|---|
| 旧 LLM 输出非 JSON → 全部 SUSPECTED | 保守策略，reasoning 带 parse_error；提高 prompt 纪律 |
| 护照 artifact 路径为 zip | 统一去 `.zip` 后缀再读目录 |
| 接地失败（文件损坏） | 异常 → grounding 跳过（None），不阻塞检查主流程 |
| win7 同步 | research_pipeline 两端都有；前端面板两端都有，直接 cherry-pick |
