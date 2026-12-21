# 文献调研流水线内核（Literature Pipeline Kernel）

> 2026-11-28 新增。把 `backend/literature/` 已有的运行目录、确定性门禁、元数据核验、四维 rubric、证据账本与导出能力，暴露为一等工具 `literature_pipeline`，并以「问 next → 照做 → 再问 next」的导航器驱动整条调研流水线。核心目标：程序化入口 + 可恢复 + 可追溯 + 诚实降级。

## 背景与定位

`backend/literature/` 早已落地完整的文献调研领域能力，但此前**没有程序化入口**：`execute_code` 的 `-I` 隔离让 `backend.*` 不可导入，`bash` 默认工作区不是仓库，`script_runner` 是 stdlib 沙箱，工具面也没有文献工具。于是 `literature-research` 技能里的 Python 片段在应用内无法执行，`gates` / `verify` / `rubric` / `export` 从未被真正调用，流程也无法跨重启恢复。

本内核把这一层补齐：把 `backend/literature/` 包装为一等工具，用只读导航器回答「下一步做什么」，把每个模型产物纳入带输入指纹的事务发布，失败有界恢复并诚实降级，旧运行目录不接管。技能层退化为薄封装（纯调用工具）。

设计规格见 `docs/superpowers/specs/2026-11-28-literature-pipeline-kernel-design.md`。

## 一、架构与边界

```
技能层（薄）      literature-research SKILL.md：「问 next → 照做 → 再问 next」
      │
桥接层            ToolBundle("literature") → literature_pipeline 工具
      │           action = create | next | prepare | record | run | validate | status | list
      │           能力 = WRITE_LOCAL；由主 agent 直接调用，不嵌套 RPC
      │
领域层            backend/literature/pipeline/
      │           step_models / phases / navigator / transactions /
      │           validators / recovery / commands / prompts
      │           复用 run_store / gates / verify / rubric / ledger / export / report
      │
状态层            <workspace>/.sage/literature_runs/<run_id>/
                  既有契约文件 ＋ provenance/<stage>/
```

依赖方向单向向下：

- 技能层只认识工具名；
- 工具层（`backend/tools/literature_pipeline_tool.py`）只做参数校验与领域错误到 `ToolResult` 的映射，调用 `backend.literature.pipeline` 的公开函数；
- `pipeline` 复用既有文献模块，**不得**反向依赖 `backend.tools`。

工具层与 `pipeline` 包均以 `from __future__ import annotations` 书写，导入方向由 `backend/literature/pipeline/__init__.py` 的 `__all__`（`next_step` / `prepare` / `record` / `run_stage` / `run_validators`）界定公开面。

### 模块职责

| 模块 | 行数量级 | 职责 | 明确不做 |
| --- | --- | --- | --- |
| `step_models.py` | ~217 | `Step` / `StepKind` / `TerminalState` / `ProvenanceRequest` / `RecordOutcome` / `Finding` 纯 dataclass，加哈希与安全读工具 | 不含业务规则，不写盘 |
| `phases.py` | ~314 | 阶段图声明 `PhaseSpec` + `stage_satisfied` / `phases_for` 满足判定 | 不判断「现在该干嘛」，不写盘 |
| `navigator.py` | ~207 | `next_step(run_dir) -> Step`：返回第一个未满足阶段的**恰好一步** | 只读、幂等、不写任何文件 |
| `transactions.py` | ~488 | 三元组 `prepare` / `record` / receipt；五条发布契约；发布后跑校验 | 不判质量（委托 `validators`） |
| `validators.py` | ~467 | 校验器注册表 `(name, severity, check_fn)`，产出 `passed/warned/failed/findings` | 不修改产物（「gate reports, author writes」） |
| `recovery.py` | ~191 | 有界恢复（磁盘计数）+ 降级标记 + 降级五项自检 | 不猜该改什么，只决定「再试 / 降级 / 终止」 |
| `commands.py` | ~275 | 确定性阶段 `assemble` / `gates` / `export` 的执行与统一摘要 | 不回传产物正文 |
| `prompts.py` | ~52 | LLM 步骤提示词模板（写入 `provenance/<stage>/prompt.md`） | 不含逻辑 |

所有模块均在 800 行架构红线内（最大的 `transactions.py` 约 488 行）。

### 路径约束与能力分级

- 运行根目录固定为 `<workspace_root>/.sage/literature_runs/`，由 `ToolPolicy.workspace_root` 解析。未绑定工作区 → `workspace_unavailable`。
- 工具对 `run_id` 与所有产物路径做归一化与越界检查，任何逃逸出 run-dir 的路径一律拒绝（`path_escape`）。
- 整面 `literature_pipeline` 归 `ToolCapability.WRITE`（风险等级 `RiskClass.WRITE_LOCAL`）：`create` 建目录、`prepare` / `record` / `run` 落盘；`validate` 只重跑校验器不落盘；**四个只读 action（`next` / `status` / `list` / `validate`）** 零副作用，但能力仍整体按写面登记。

### 登记点

新工具需要**五处登记 + 两处守卫**：`backend/domain/tool_names.py`（`LITERATURE_TOOLS` 并入全集）、`backend/tools/permissions.py`（`TOOL_CAPABILITIES`，与全部内置工具名精确相等）、`backend/tools/__init__.py`（懒加载映射）、`backend/tools/tool_bundles.py`（`ToolBundle("literature")`）、`backend/tests/unit/test_tool_bundles_parity.py`（四份清单）；两处守卫（无需改动）：`backend/application/kernel/harness_config.py`（`focus` 预设的 `excluded_bundles` 默认不含 `literature`）、primary 画像种子 `profiles.py`（工具只加入 primary；`researcher` 是一次性检索子代理，刻意不加）。

## 二、阶段图与满足判定

### 阶段顺序

```
scope_confirm ─→ search ─→ evidence ─→ outline ─→ draft_section_<sid>… ─→ assemble ─→ gates ─→ export
   (USER)        (LLM)      (LLM)       (LLM)        (LLM，每节一步，动态)      (COMMAND)   (COMMAND) (COMMAND)
```

`draft_section_<sid>` 由 `outline.json` 的 `sections[].id` 动态展开，节数不写死；`section.id` 必须匹配 `^[A-Za-z0-9_-]+$`（防止路径注入），否则该阶段永不满足。`phases_for(run_dir)` 在运行时按当前 `outline.json` 生成完整阶段列表。

### 满足判定（`phases.stage_satisfied`）

| stage | 类型 | 满足条件 | 产物 |
| --- | --- | --- | --- |
| `scope_confirm` | USER_STEP | `scope.json` 为对象且 `answer` 去空白后非空 | `scope.json`（用户原话逐字保存） |
| `search` | LLM_STEP | `query_log.jsonl` ≥1 条且 `papers.jsonl` 非空 | `query_log.jsonl`、`papers.jsonl` |
| `evidence` | LLM_STEP | `evidence.jsonl` ≥3 条且覆盖 ≥2 篇文献（`MIN_EVIDENCE_COUNT=3` / `MIN_EVIDENCE_PAPERS=2`） | `evidence.jsonl` |
| `outline` | LLM_STEP | `outline.json` 可被 `outline_from_dict` 解析且 ≥1 节 | `outline.json` |
| `draft_section_<sid>` | LLM_STEP | `draft_sections/<sid>.md` 存在且去空白后非空（UTF-8） | 分节草稿 |
| `assemble` | COMMAND | `draft.md` 存在且非空（`read_draft` 可读） | `draft.md` |
| `gates` | COMMAND | 五份门禁产物齐备；正常 run 还要求 `verification.json.ok` 不为 `false`；**降级 run 只要五份产物齐备即视为收尾** | 五份校验产物 |
| `export` | COMMAND | `export/final.md`、`export/references.json`、`export/papers.bib` 均存在 | 导出三件套 |

门禁阶段产物（`GATE_ARTIFACTS`）：`verification.json`、`claims.jsonl`、`metadata_verification.json`、`ledger.json`、`export/rubric_review.json`。导出三件套（`EXPORT_ARTIFACTS`）：`export/final.md`、`export/references.json`、`export/papers.bib`（外加 `export/verification_report.{md,json}`、`export/rubric_review.{md,json}`）。

**降级收尾放宽**：`_gates_ok` 仅在 `meta.status == "completed_degraded"` 时把「五份齐备」当作满足，从而让降级 run 能继续走到 `export` 写出降级横幅与 `references.json.degraded`；正常 run 不会放宽，`verification.json.ok=false` 会让 `next` 重发 gates 命令步，而不是产出无降级标注的成品。

### 导航器语义（只读、幂等）

`next_step` 的处理顺序：

1. `meta.json` 无 `contract_version`（或元数据不可读）→ `TERMINAL(legacy_unsupported)`，本内核不接管旧 run。
2. 内核 run 但元数据损坏 → `TERMINAL(failed)`。
3. `status ∈ {completed, failed, abandoned}` → 直接 `TERMINAL`（`abandoned` 映射到 `do_not_generate`）。
4. 否则逐阶段找第一个未满足者，按 kind 构造 `LLM_STEP` / `USER_STEP` / `COMMAND` 步骤，回填该阶段的 `findings` 与恢复计数。
5. 全部满足 → 降级 run 返回 `TERMINAL(completed_degraded)`，正常 run 返回 `TERMINAL(done)`。

**降级 run 不提前终止**：导航器读取 `provenance/degraded.json.stage`，**跳过**被标记降级的那个阶段（其产物已发布但校验失败，不再要求修订），下游从已落盘产物继续，其余阶段（含 `export`）照常推进，直到全部满足才返回 `TERMINAL(completed_degraded)`。计划原文的「降级立即终止」已废弃。

**正常完成的 `meta.status` 保持 `active`**：正常路由走完所有阶段时，没有任何代码把 `meta.status` 写成 `"completed"`；`next` 依据「全部阶段满足」返回 `TERMINAL(done)`，而不是依据 status。因此 `status` 字段对已完成 run 仍是 `active`，这是预期行为。

## 三、数据流：三元组 prepare / record / receipt

运行目录新增物：

```
run_dir/
  meta.json                     # 新增 contract_version: 1
  scope.json                    # 用户确认原话
  provenance/
    <stage>/
      prompt.md                 # prepare 渲染的提示词
      request.json              # prepare 时算定，之后不可变
      result.json               # 模型唯一可写的文件
      result.parts/NN.json      # 大产物分片（按文件名序合并，最多 64 片）
      receipt.json              # 提交标记，最后写
      findings.json             # record 拒绝/校验失败时回填给 next
    _recovery.json              # 质量失败计数（磁盘持久化，跨重启）
    degraded.json               # 降级记录 {stage, marked_at, findings}
```

确定性阶段（`assemble` / `gates` / `export`）没有模型参与，不造 request/result 三元组，只写 `provenance/<stage>/receipt.json`（含输入与输出的 sha256）。

### prepare

`prepare(run_dir, stage)` 为阶段写 `prompt.md`（若该阶段有模板）与 `request.json`。`request_id` 形如 `lit-<YYYYMMDDTHHMMSSZ>-<hex6>`，全局唯一。`inputs[]` 记录每个输入路径的 sha256（缺失即 `missing_input` 报错）。**幂等**：已存在 request 且输入 sha256 集合与 `expected_outputs` 都匹配时直接返回旧 request；输入变了则签发新 `request_id`。

`prepare` / `record` 只接受 LLM 阶段（含动态 `draft_section_<sid>`）；`scope_confirm` 由用户答复直接写 `scope.json`，确定性阶段走 `run`；其它阶段调用报 `not_llm_stage`，`section.id` 非法报 `invalid_section_id`。

```jsonc
// request.json
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "stage": "draft_section_intro",
  "prepared_at": "2026-11-28T12:00:00+00:00",
  "inputs": [{"path": "outline.json", "sha256": "..."},
             {"path": "evidence.jsonl", "sha256": "..."}],
  "expected_outputs": ["draft_sections/intro.md"],
  "prompt_path": "provenance/draft_section_intro/prompt.md",
  "prompt_sha256": "..." }

// result.json —— 模型唯一可写的文件
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "artifacts": {"draft_sections/intro.md": "## 引言\n\n正文…\n\n[cite:KEY1, KEY2]"} }

// receipt.json —— 先写 published[]，跑完校验器再补 validators
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "recorded_at": "2026-11-28T12:05:00+00:00",
  "published": [{"path": "draft_sections/intro.md", "sha256": "..."}],
  "validators": {"passed": [...], "warned": [...], "failed": [...],
                  "findings": [...]} }
```

哈希用规范化写法（UTF-8、键排序、紧凑分隔），保证跨平台可比：**哈希只建立来源，不证明科学正确**。

`.jsonl` 产物在 `record` 时逐行落盘（键排序的 canonical JSON），字符串原样写入，其余 `canonical_json`。单文件超过 256 KB 时建议拆成 `result.parts/NN.json`（每片须带相同 `request_id` 且 `artifacts` 为 dict），`record` 按文件名序合并，损坏分片记 `part_unreadable` 但跳过，不击穿发布。

## 四、五条发布前契约（`record`）

任一失败 → **拒绝、不落盘、不消耗质量预算**，findings 写回 `provenance/<stage>/findings.json`，`next` 原样重发同一步（附带 `needs_work`）。

1. `request.json` 存在，且 result 的 `request_id` 与 request **完全一致**（`request_id_mismatch`）。
2. request 的 `stage` 与 `record` 的 `stage` 一致（防止用旧步骤的授权写新阶段，`stage_mismatch`）。
3. `inputs[]` 的 sha256 全部仍等于 prepare 时的值（上游未变，`stale_inputs` / `missing_input`）。
4. artifact 的键 ⊆ `expected_outputs`（`unexpected_artifact`），且路径归一化后仍在 run-dir 内（`path_escape`）；产物内容结构合法（`outline.json` 必须可被 `outline_from_dict` 解析、`section.id` 仅含 `[A-Za-z0-9_-]`），且 `artifacts` 与 `result.parts` 合并后不得为空（`empty_artifacts` / `invalid_outline`）。
5. 目标文件若已存在且内容不同 → 视为**并发覆盖**，整批拒绝（`concurrent_overwrite`）；内容相同 → **幂等重放**，直接返回 `idempotent`，不重写文件、不重复记 receipt。

契约 5 分两段实现：先全量冲突检查（纯读，不落盘），全部无冲突后才真正写。同阶段自我修订时，只要上次 receipt 的 `published[]` 记录了该路径的现有哈希就放行，从而允许「原地修补后重新发布」。

分片（`result.parts`）同样校验：任一分片 `request_id` 不一致或 `artifacts` 非 dict → 整批 `contract_rejected`。

**record 的返回码（`RecordCode`）**：`ok`（发布成功）/ `idempotent`（幂等重放）/ `published_failed_validation`（已落盘但质量校验失败，预算内）/ `degraded`（质量预算耗尽，已标记降级）/ `contract_rejected`（契约拒绝，未落盘）。

## 五、八个校验器（`validators.py`）

发布后「先发布、后评判」：fail 时产物留在磁盘上，作者原地修补后重跑；若先丢弃再重写会引入新的不一致。

| 校验器 | 严重度 | 检查 |
| --- | --- | --- |
| `citation_keys_resolve` | fail | 草稿中每个 `[cite:KEY]` 都在 `papers.jsonl` |
| `claims_verdicts_clean` | fail | `claims.jsonl` 无 `unsupported` / `unresolved` |
| `evidence_keys_resolve` | fail | `evidence.jsonl` 的 `paper_key` 都在文献池 |
| `metadata_not_tampered` | fail | `papers.jsonl` sha256 等于最近一次发布它的 receipt 记录的 sha256（找不到发布记录 = 无法证明未篡改 → fail） |
| `outline_covers_draft` | fail | outline 每节都有分节稿，且分节稿都有对应节 |
| `evidence_coverage` | warn | 引用文献中带证据的比例低于阈值（`MIN_EVIDENCE_COVERAGE=0.5`） |
| `reference_style` | warn | 草稿里每个引用都能解析为参考文献条目 |
| `claim_flagged` | warn | 存在 `flagged` 结论的 claim（列出 id） |

**异常语义**：每个 checker 整个函数体都包在 try 中；读取/解析失败落成一条「无法判定」finding（不静默通过），finding 的 `code` 必须等于校验器自身名字（下游据此反推 `failed_validators`）。单个校验器崩溃不中止整轮校验。`meta.json` 不存在 = run 尚未初始化 → pass；存在但损坏 → 走「无法判定」分支。

**发布与写 receipt 顺序是契约**：`record` 先写 receipt 的 `published[]`，再跑校验器，最后补写含 `validators` 的完整 receipt。该校验器依赖 receipt 已记录 papers 的 sha 来判定篡改，故顺序不可调换。若 receipt 的 `validators` 为 `null`（写完 published 后崩溃），视为「写了一半」，下次 record 会重跑校验器并补全。

## 六、有界恢复与降级

- 质量预算 `QUALITY_BUDGET = 2`（`recovery.py`），计数落在 `provenance/_recovery.json`，**磁盘持久化，重启不清零**。
- 每次质量失败调用 `note_quality_failure`：计数 +1；当累计达到 `QUALITY_BUDGET`（2）时返回 exhausted。**第 1 次失败** → `published_failed_validation`，`next` 重发同一步并附 findings；**第 2 次仍失败** → 触发降级。
- **契约拒绝不计入质量预算**（那是契约错误不是质量问题）；它只写 findings 并让 `next` 原样重发。
- **门禁失败也算质量失败**：`gates` 命令在 `report.ok=false` 时同样调用 `note_quality_failure`；预算内不写 receipt、`next` 重发 gates；耗尽则 `mark_degraded` 并改写 `verification.json` 为降级版。
- `mark_degraded` 先写 `provenance/degraded.json` 再写 `meta.json`（顺序保证「status 已降级 ⇒ degraded.json 可读」；反向会永久卡住）。若 `meta.json` 缺失/损坏无法标注，降级会归入契约拒绝分支并附 `degrade_marking_failed` finding，绝不伪造或覆盖 meta。

## 七、工具 action 表（`literature_pipeline`）

签名：`literature_pipeline(action, run_id=None, payload=None)`。工具**永不调用 LLM**；`next` 返回的 `llm_step` 由主 agent 自行 spawn 子 agent 执行（子 agent 只拿文件路径，产物写盘，回 ≤250 字）。

| action | 只读? | 关键 payload | 行为 |
| --- | --- | --- | --- |
| `create` | 写 | `topic`、`site_id`（默认 `xueshu789`） | 建 run 目录并写 `meta.json`（含 `contract_version:1`）；同秒撞目录自动 `-2`/`-3` 重试。返回 `run_id` / `run_dir` |
| `next` | 只读 | — | 返回恰好一步 `Step` |
| `prepare` | 写 | `stage` | 写 `prompt.md` + `request.json`，返回 `request_id` |
| `record` | 写 | `stage`、`result={request_id, artifacts}` | 五条契约校验 → 发布 → 跑校验器 → 写 receipt，返回 `ok/code/findings/published` |
| `run` | 写 | `stage ∈ {assemble, gates, export}` | 执行确定性阶段，返回 `{stage, ok, artifacts, errors, warnings, degraded}` |
| `validate` | 只读 | `stage` | 重跑该阶段校验器（纯读，不写 verification.json），返回 passed/warned/failed/findings |
| `status` | 只读 | — | 返回 `run_id` / `topic` / `status` / `created_at` / `run_status` / `recovery` 预算状态 |
| `list` | 只读 | — | 列出工作区全部 run（`run_id` / `topic` / `status` / `created_at` / `updated_at`），按最近活动排序 |
| `prisma` | 写（旁路） | `criteria`、`overrides?` | PRISMA 系统综述筛选：读 run 文献池做确定性去重/纳入/排除，落盘 `prisma_screening.json`，返回 `{flow, items, ...}`；空池 `invalid_state` |

只读四件套 `next` / `status` / `list` / `validate` **零副作用**（不建目录、不落盘），单测断言 `next` 两次调用输出完全一致且文件 mtime 不变。工具领域结果在 `content["ok"]` / `content["code"]`；领域错误以 `ToolResult.error` 前缀 `pipeline_error:<code>:` 返回。

## 八、降级交付的五项标记

一个合规降级 run 必须同时满足（`recovery.assert_degraded_complete` 的对外验收口径）：

1. `meta.json.status = "completed_degraded"`；
2. `verification.json.ok = false`；
3. `verification.json.failed_validators` 非空列表；
4. `export/verification_report.md` 首行是统一的降级警示横幅（以警示符号开头、含「降级交付」字样，由 `recovery.degraded_banner_line()` **单一来源**生成，写出侧与判定侧共用，杜绝文本漂移）；
5. `export/references.json.degraded = true`。

背后还有一份运维记录 `provenance/degraded.json`（`{stage, marked_at, findings}`）：导航器据此得知该跳过哪个已降级阶段，`assert_degraded_complete` 也检查它存在。`export` 阶段允许降级（`export_run(allow_failed_gates=True)`），并负责把横幅前置到报告、把 `references.json.degraded` 置真。

`completed_degraded` 在任何渲染出口都**不得**显示为「成功」。

## 九、兼容性（Python 3.8 / `release/win7`）

- 纯 `dataclass`，不用 pydantic（顺带绕开 v1/v2 `Config` 共存问题），不用 `match`；
- 运行期联合类型用 `from __future__ import annotations` + `Optional[...]`；
- 时区用 `datetime.timezone.utc` 并在 `strftime`/`fromtimestamp` 处标注 `# noqa: UP017`；
- 文件顶部统一 `# ruff: noqa: UP006, UP007, UP035, UP045` 以放行旧式 typing 写法；
- 路径统一按 `PurePosixPath` 语义归一化后比对，落盘再转原生路径（Windows 兼容）；
- 并发：same-run 咨询锁 `run.lock` 已实现（`backend/literature/run_lock.py`，见 §十一）——
  pid + 心跳 + 5 分钟过期接管（env `SAGE_LITERATURE_LOCK_STALE_SECONDS` 可调），
  `prepare`/`record`/`run_stage` 全程持锁；锁被占 → `PipelineError("run_locked")`（HTTP 409）。

## 十、测试策略

| 文件 | 覆盖 |
| --- | --- |
| `test_literature_pipeline_kernel.py` | `step_models` / `phases` / `navigator`：半成品 run-dir 逐阶段推进、幂等、只读、终态映射 |
| `test_literature_pipeline_transactions.py` | 五条契约拒绝路径（错 request_id / 阶段不符 / 输入被改 / 越界路径 / 并发覆盖）+ 幂等重放 + 两段式 receipt |
| `test_literature_pipeline_commands.py` | `assemble` / `gates` / `export` 确定性阶段、降级改写、统一摘要 |
| `test_literature_pipeline_validators.py` | 八个校验器正反例 + 「无法判定」异常分支 |
| `test_literature_pipeline_recovery.py` | 质量预算边界、降级标记、五项降级自检 |
| `test_literature_pipeline_resilience.py` | 损坏产物 / 坏 JSON / 非 UTF-8 不击穿流水线 |
| `test_literature_pipeline_kernel_tool.py` | action 分发、只读零副作用、路径越界、`list` 排序 |

另由 `test_tool_bundles_parity` / `test_tool_capabilities` / `test_tool_names` 保证五处登记与全部内置工具名精确相等。架构棘轮将本内核各实现文件纳入基线（按分支实测）。

**M5 真机验收**（真正端到端）要求：全程只用 `literature_pipeline` 工具 + 子 agent（不手打 CLI），receipt 齐全，产出 `export/final.md`，`verification_report.md` 无 fail。上述单测/契约测试**不构成** M5 的替代。

## 十一、M3 补强：并发锁 / 失效传播 / LLM 步自动执行（2026-12-21）

- **run.lock**（`backend/literature/run_lock.py`）：`acquire_run_lock(run_dir)` 上下文管理器——
  `os.open(O_CREAT|O_EXCL)` 原子建 `<run_dir>/run.lock`（JSON：`{pid, owner, token,
  acquired_at, heartbeat_at, heartbeat_epoch}`）；锁存在且心跳未过期 → `RunLockBusy`；
  心跳超过 `stale_after`（默认 300s）→ 经 `run.lock.takeover` 守卫串行化接管
  （O_EXCL 守卫 + 二次确认仍过期，`lock.takeovers=1`）；空文件写入窗口按真实 mtime
  判忙（不立即接管）；持锁期间后台心跳线程按 `stale_after/3`（≤60s）自动刷新；
  释放要求 token 与文件 inode 都仍属自己（`replace` 换 inode → 绝不删别人的锁）。
  `lock_status(run_dir)` 只读查询。
  `transactions.prepare` / `transactions.record` / `commands.run_stage` 全程持锁。
- **失效传播**（`backend/literature/pipeline/invalidation.py`）：`detect_stale_stages(run_dir)`
  比对已记录 receipt 的输入/输出 sha 与当前文件（`stale_inputs` / `modified_output` /
  `missing_file`）；LLM 阶段另核对 `receipt.request_id == request.request_id`——
  输入变更后仅 prepare（未 record）判 `request_superseded`（单次失败的 prepare 不能
  洗白 stale）。命令阶段 receipt 记录真实输入（assemble 含 `draft_sections/*.md`、
  gates 含 papers/evidence、export 含 papers），分节重写后 assemble/gates/export
  自动回退。`navigator.next_step` 对 stale 阶段不再跳过（返回该阶段步骤并附同码
  finding）；`GET /{run_id}` 增 `lock` + `stale_stages` 两个只读字段。
- **LLM 步自动执行**（`backend/literature/pipeline/auto_runner.py`）：`run_auto(run_dir,
  llm_call, max_steps)` 以 `next_step` 驱动——LLM 步走 prepare → `build_stage_messages`
  （protocol system + prompt.md + 截断输入文件）→ `llm_call` → `parse_stage_result`
  → `record`（五契约照常生效，不绕过内核）；COMMAND 步走 `run_stage`；USER_STEP /
  TERMINAL / 任何失败显式停止（`stopped_reason`：parse_error / request_id_mismatch /
  record_rejected / command_failed / run_locked / llm_error / error）；降级
  （`RecordCode.DEGRADED` / 命令 `degraded=True`）不中止，与导航器「降级后继续走到
  export」一致。同步内核调用走线程池（`/auto` 为 async 端点，避免阻塞事件循环）。
  HTTP：`POST /{run_id}/auto`（`max_steps` 1–8，无 LLM 503）。
