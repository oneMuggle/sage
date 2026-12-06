# 科研流水线 P1-2：模拟审稿并行互盲 + 证据绑定

> 2026-12-06 · feat/review-blind-evidence
> 前序：P0-1（§190 状态机）、P0-2（§191 文献 API）、P0-3（§192 产物链/护照）、P0-4（§193 分节写作）、P1-1（§194 诚信门禁结构化）
> 审计结论：`run_panel` 三个审稿 agent **串行**执行（3× LLM 延迟）；Finding 仅有自由文本
> `location`，无逐字证据，LLM 编造的"严重问题"可直接把决策拉到 REJECT，且无确定性校验。

---

## 背景与目标

模拟审稿（REVIEW 阶段）是 P0-1 三个强制 checkpoint 之一，但当前实现有两处可靠性缺口：

- **串行面板**：`run_panel` 逐个 `await`，总延迟 = 3 个审稿人延迟之和；互盲靠"只传 paper_content"
  的约定，无测试锁定（未来若有人把其他 reviewer 报告拼进 prompt 不会被发现）。
- **无证据绑定**：Finding 的 `location` 是自由文本，不校验其内容是否真实存在于稿件；
  文献引用（`[cite:key]`）也不对照护照文献池。幻觉的 CRITICAL 意见会通过
  `derive_decision` 直接产生 REJECT 下限，把可靠论文挡在修订循环里。

本 PR：

- **T1 并行互盲**：`run_panel` 改 `asyncio.gather` 并发执行（顺序保持）；可选
  `per_reviewer_timeout`；新增互盲测试（每个 reviewer 的 prompt 只含稿件，绝不含其他
  reviewer 的输出）。
- **T2 证据绑定**：Finding 增加 `evidence`（稿件逐字引用，≤200 字符）与 `evidence_ok`；
  确定性校验：去空白归一后 evidence 必须能在稿件中找到；finding 中出现的 `[cite:key]`
  在提供护照文献池时必须全部可解析。
- **T3 决策防幻觉**：`derive_decision` 按**有效严重度**推导——`evidence_ok=False` 的意见
  降一级（CRITICAL→MAJOR→MINOR→COMMENT）；未被证据支撑的 CRITICAL 不再触发 REJECT。
- **T4 REST**：`run` 请求新增 `ground_with_passport`（默认 true）；服务端复用 P0-3/P1-1
  的护照解析（从产物链最新 passport 读 `papers.jsonl`）；响应 Finding 带
  `evidence/evidence_ok`，报告带 `grounding {checked, paper_count, unbound_count}`。
- **T5 前端**：ReviewStage 展示每条意见的证据引用与「未绑定证据」徽标；
  报告头部展示绑定统计。
- **T6 测试 + 文档 §195**。

### 非目标

- 修订 patch 闭环（P1-3）
- 审稿人之间的"反驳轮"（rebuttal round）
- 人工审稿意见录入

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/peer_review/models.py` | Finding 增 `evidence/evidence_ok`；ReviewerReport 增 bound/unbound 计数 |
| `backend/peer_review/reviewers.py` | 并行 panel + 超时；输出协议 5 字段；`bind_findings` |
| `backend/peer_review/synthesizer.py` | 有效严重度降级；综合 prompt 标注未绑定 |
| `backend/peer_review/router.py` | `ground_with_passport` + 护照解析 + DTO 扩展 |
| `backend/research_pipeline/artifacts.py` | `passport_paper_keys(store, project_id)` 共享助手（从 router 迁出） |
| `backend/research_pipeline/router.py` | 改用共享助手（行为不变） |
| `backend/main.py` | peer_review 路由注入 artifact_store_factory |
| `backend/tests/unit/test_research_pipeline/test_peer_review.py` | 并行/互盲/证据绑定/降级/路由接地用例 |
| `src/features/research-workspace/types.ts` | Finding/Report 类型扩展 |
| `src/features/research-workspace/stages/ReviewStage.tsx` | 证据引用 + 未绑定徽标 + 统计 |
| `docs/technical/195-peer-review-blind-evidence.md` + README | 文档 §195 |

---

## 技术方案

### 1. 并行与互盲（`reviewers.py`）

```python
async def run_panel(paper_content, llm_call, roles=None, paper_keys=None,
                    per_reviewer_timeout=None):
    selected = roles or [METHODOLOGY, DOMAIN, DEVILS_ADVOCATE]
    coros = [
        run_reviewer(role, paper_content, llm_call,
                     paper_keys=paper_keys, timeout=per_reviewer_timeout)
        for role in selected
    ]
    return list(await asyncio.gather(*coros))   # 保序；run_reviewer 内部全捕获
```

- `run_reviewer` 增 `timeout`：`asyncio.wait_for(llm_call(prompt), timeout)`，超时 →
  "审稿 agent 超时" 空报告（与现有失败降级同路径）。
- **互盲**由签名保证（不传 reports），测试用记录式 fake `llm_call` 断言：
  - 3 个 prompt 互不包含对方 `SUMMARY:` 内容；
  - 并发性：fake 用 `asyncio.Event` 计数，断言三个调用同时进入（max_concurrent == 3）。

### 2. 证据绑定（`reviewers.py` + `models.py`）

- 输出协议扩展为 5 字段：
  `[SEVERITY] 标题 | 详情 | 修改建议 | 位置 | 证据`（证据 = 稿件中逐字片段，可为空）。
- `bind_findings(findings, paper_content, paper_keys=None) -> Tuple[Finding, ...]`：
  - `_norm(s)`：空白折叠（`" ".join(s.split())`）；
  - `evidence_ok = bool(evidence) and _norm(evidence) in _norm(paper_content)`；
  - 从 `detail + suggestion + evidence` 提取 `[cite:key]`（复用 P1-1 `extract_cite_keys`），
    当 `paper_keys is not None` 时要求全部可解析，否则 `evidence_ok=False`；
  - `dataclasses.replace` 生成带 `evidence_ok` 的新 Finding（frozen 不可变）。
- `ReviewerReport.bound_count / unbound_count`（property）；`to_dict` 输出。

### 3. 决策防幻觉（`synthesizer.py`）

```python
_DOWNGRADE = {CRITICAL: MAJOR, MAJOR: MINOR, MINOR: COMMENT, COMMENT: COMMENT}

def effective_severity(finding):
    return finding.severity if finding.evidence_ok else _DOWNGRADE[finding.severity]

def derive_decision(reports):
    ...  # 用 effective_severity 集合判断
```

- `format_reports_for_prompt`：未绑定意见追加 `（未绑定证据）` 标记；
- LLM 更严格仍可采纳（`clamp_decision` 不变），但**确定性下限**不再被幻觉抬高。

### 4. 路由与护照接地（`router.py`）

- `passport_paper_keys(store, project_id)` 从 `research_pipeline/router.py` 迁至
  `research_pipeline/artifacts.py`（`_passport_paper_keys` 原样迁移，公开命名），
  research_pipeline router 改 import；行为不变（现有测试守护）。
- `create_peer_review_router(llm_provider, artifact_store=None, artifact_store_factory=None)`；
  懒建 store（与 research_pipeline 路由同模式）。
- `RunReviewRequest.ground_with_passport: bool = True`；端点内
  `paper_keys = await passport_paper_keys(store, project_id)`（异常/无护照 → None，跳过文献池校验，
  但逐字证据校验始终执行）。
- DTO：`FindingDTO` 增 `evidence/evidence_ok`；`ReviewerReportDTO` 增 `bound_count/unbound_count`；
  `PeerReviewReportDTO` 增 `grounding: {checked, paper_count, unbound_count} | null`。
- `main.py`：`create_peer_review_router(llm_provider=_research_llm_call, artifact_store_factory=_pipeline_artifacts_store)`。

### 5. 前端

- `types.ts`：`ReviewFinding.evidence?/evidence_ok?`；`ReviewerReport.bound_count/unbound_count`；
  `PeerReviewReport.grounding?: {checked, paper_count, unbound_count} | null`。
- `ReviewStage`：
  - 每条 finding 下展示 `证据: 「…」`（截断 120 字符），`evidence_ok===false` 时红字徽标「未绑定证据」；
  - 报告头部统计 `证据绑定 N/M`；无护照时注明「文献池未参与校验」。

### 6. 测试

- 后端（`test_peer_review.py`）：
  - 并行：fake llm 用 Event 记录 max_concurrent，断言 == 3；顺序与 roles 一致；
  - 超时：fake 永不返回 + timeout=0.01 → 该 reviewer 降级报告，其余正常；
  - 互盲：3 个 prompt 均只含稿件、互不含对方 summary；
  - 证据解析第 5 字段；`bind_findings`（命中/空白差异/不存在/空证据/未知 cite key）；
  - `derive_decision` 降级：unbound CRITICAL → MAJOR（不再 REJECT）；
  - 路由：seed 护照（tmp_path/papers.jsonl + artifact 注册）→ `grounding.checked=True`；
    未知 cite key → finding `evidence_ok=False`；`ground_with_passport=false` → 跳过文献池。
- 前端：ReviewStage 渲染证据/徽标/统计（mock api）。
- 回归：peer_review 全套 + research_pipeline 全套 + IPC contract；前端 workspace 套件。

### 7. 文档 §195

`docs/technical/195-peer-review-blind-evidence.md`；README 增行，范围 15-194 → 15-195。

---

## 实施步骤

- [x] T1：models + reviewers（并行/超时/5 字段解析/证据绑定）+ 测试
- [x] T2：synthesizer 有效严重度 + 综合标注 + 测试
- [x] T3：artifacts 共享助手迁移 + peer_review router 接地 + 路由测试
- [x] T4：main.py 接线 + 前端类型/ReviewStage + 前端测试
- [x] T5：全量验证（pytest + ruff + py38 编译；vitest/tsc/eslint/prettier/arch）+ 文档 §195

---

## 风险

| 风险 | 应对 |
|---|---|
| 旧 LLM 输出无第 5 字段 | 证据为空 → `evidence_ok=False`（保守但仅影响决策下限，不阻断展示） |
| 超时/并发下错误丢失 | `run_reviewer` 内部捕获全部异常并降级，`gather` 不中断 |
| 共享助手迁移破坏 P1-1 | 原函数原样迁出 + research_pipeline 现有 grounding 路由测试守护 |
| 降级过激（真实 CRITICAL 无引用片段） | reviewer prompt 明确要求证据；未绑定意见仍完整展示、综合仍可给出更严决策（LLM 可收紧） |
| win7 同步 | peer_review/research_pipeline 两端都有；前端两端都有，直接 cherry-pick（py38 已验证模式） |
