# 文献流水线内核（Literature Pipeline Kernel）设计

> **Date**: 2026-11-28
> **Status**: 设计中（五节设计与四项关键决策均已确认，待实施）
> **Author**: Claude + User
> **参考**: microsoft/ResearchStudio（IdeaSpark 的 `next` 导航器 / 质量契约 / 恢复语义）

## 背景

Sage 的文献调研能力已经在 `backend/literature/` 落地：19 个模块、约 3160 行，
覆盖运行目录（`run_store`）、文献记录模型（`models` / `pipeline_models`）、
确定性门禁（`gates`）、元数据核验（`verify`）、四维 rubric（`rubric`）、
证据账本（`ledger`）、导出（`export`）以及 CLI（`cli`，19 个子命令）。

但这些能力**没有程序化入口**。实测结论：

| 入口 | 实测结果 |
|---|---|
| `execute_code` | `subprocess.Popen([sys.executable, "-I", script])`。`-I` 同时移除脚本目录与 cwd 的 `sys.path`，且仓库无 `setup.py` / `pyproject.toml`、`backend` 未安装 → `ModuleNotFoundError: No module named 'backend'` |
| `bash` | 默认 cwd = `policy.workspace_root`（`~/Sage/`），不是仓库；工作区守卫拒绝越界 |
| `script_runner` | stdlib 快照沙箱，导入不到 `backend.*` |
| 工具面 | `tool_bundles.py` 现有 34 个 bundle，**无文献工具**；`grep -rn literature backend/tools/` 零命中 |

后果：`literature-research` 技能（`backend/skills/skill_md/shipped/literature-research/SKILL.md`）
里所有 `from backend.literature.run_store import ...` 代码片段**在应用内无法执行**；
`gates` / `verify` / `rubric` / `export` 从未被真正调用过，技能实际退化成
"浏览器抓取 + 手写 markdown"。流程也不可恢复：多步骤流转全靠对话记忆，
应用重启后无处续跑。

ResearchStudio 的 IdeaSpark 用 **`run.py next --dir $RUN_DIR`** 解决了同一个问题：
导航器只读、幂等，每次输出恰好一步；模型产物只能写进 `result.json`，
由 `quality_record` 做契约校验后发布并留 receipt；失败有界恢复，
失败超过重试预算降级交付而不是假装成功。本设计把这一内核移植进 Sage，
并以**现有 `literature-research` 流水线作为第一个真实消费者**。

## 目标

1. **桥接**：把 `backend/literature/` 暴露为一等工具 `literature_pipeline`，
   会话内可直接调用（in-process，与 `office_*` 同模式）。
2. **导航**：`next` 只读、幂等，每次恰好回答"下一步做什么"，
   运行状态全部落盘，应用重启可续跑。
3. **可追溯**：每个模型产物都对应一个 prepare 时的输入指纹；
   record 拒绝过期输入、错 request_id、越界路径与并发覆盖。
4. **诚实降级**：质量校验失败有界重试，超预算降级交付并显式标注，
   `completed_degraded` 在任何出口都不得渲染为成功。
5. **薄技能**：`literature-research` SKILL.md 退化为"问 next → 照做 → 再问 next"，
   不再携带无法执行的 Python 片段。

## 非目标

- 不放宽 `execute_code` 的 `-I` 隔离语义，不把 `backend` 装进 site-packages。
- 不改既有 run-dir 契约文件（只新增 `provenance/`、`run.lock`、`meta.contract_version`）。
- 不改 `gates.py` / `rubric.py` 的判定逻辑，只做包装与编排。
- 不接管无契约目录（无 `contract_version` 或元数据不可读的目录 → `TERMINAL(legacy_unsupported)`）。
- 不做 UI、不做多源检索增强、不做选题生成、不做衍生物料（分属 P1–P3）。

## 增强路线与推荐

| 路线 | 内容 | 依赖 | 建议 |
|---|---|---|---|
| **P0 流水线工程化底座**（本 spec） | 导航器 + 质量契约 + 失败恢复 + 桥接工具 | 无 | **先做**：它是另外三条路线的执行载体 |
| P1 多源检索增强 | 跨进程限速（`fcntl.flock`）、多查询轮转合并、双通道碰撞检索、站点知识 | P0 的 `search` 阶段 | 第二 |
| P2 选题与新颖性（Idea 侧） | 三轴 rubric（问题定位 / 方法质量 / 问题契合）、引用证据打分、双轨绝对+成对评审 | P0 的阶段图机制 | 第三 |
| P3 衍生物料工厂（Reel 侧） | 排版填充预算带、磁盘熔断、海报/视频产物 | P0 的 receipt 机制 | 最后 |

推荐顺序的理由：P1/P2/P3 都需要"产物落盘 + 契约校验 + 可恢复"的同一套地基，
先做 P0 可以避免三套互不兼容的临时编排；P0 自身的验收标准（真机完整跑一次调研）
又能立刻暴露检索与写作环节的真实缺口，为 P1/P2 提供优先级依据。

## 已确认决策

| 决策点 | 选择 |
|---|---|
| 增强方向 | 四条全做，按 P0→P3 顺序 |
| 实现形态 | 后端能力优先：确定性模块放 `backend/literature/`，SKILL.md 只做薄封装 |
| 首条落地路径 | 迁移先行 —— 现有 `literature-research` 流水线作为第一个消费者 |
| 桥接层形态 | 一等工具：`ToolBundle("literature")` → `literature_pipeline`（in-process，非 RPC 嵌套） |
| 用户确认步骤 | 纳入导航器（`USER_STEP`），重启后仍可恢复 |
| 旧 run | 不接管；`next` 遇无 `contract_version` 或元数据不可读的目录返回 `TERMINAL(legacy_unsupported)` |
| LLM 步骤执行 | 子 agent：主 agent 只传文件路径，子 agent 读写磁盘并回 ≤250 字 |

---

## 一、架构与边界

```
┌─ 技能层（薄）──────────────────────────────────────────────┐
│ literature-research SKILL.md：「问 next → 照做 → 再问 next」  │
└───────────────────────────┬───────────────────────────────┘
┌─ 桥接层 ──────────────────▼───────────────────────────────┐
│ ToolBundle("literature") → literature_pipeline 工具         │
│   action = create | next | prepare | record | run |          │
│            validate | status | list                          │
│   capability = WRITE；由 agent 直接调用，不嵌套 RPC           │
└───────────────────────────┬───────────────────────────────┘
┌─ 领域层 ──────────────────▼───────────────────────────────┐
│ backend/literature/pipeline/                                │
│   step_models.py  phases.py  navigator.py                    │
│   transactions.py validators.py recovery.py                  │
│   ── 复用 run_store / gates / verify / rubric / ledger / export │
└───────────────────────────┬───────────────────────────────┘
┌─ 状态层 ──────────────────▼───────────────────────────────┐
│ <workspace>/.sage/literature_runs/<run_id>/                  │
│   既有契约文件保持不变 ＋ provenance/<stage>/ ＋ run.lock     │
└─────────────────────────────────────────────────────────────┘
```

依赖方向单向向下：技能层只认识工具名；工具层只调 `pipeline` 包的公开函数；
`pipeline` 复用现有模块，不反向依赖工具层或技能层。

**路径约束**：运行根目录固定为 `<workspace_root>/.sage/literature_runs/`，
由 `ToolPolicy.workspace_root` 解析；工具对 `run_id` 与所有产物路径做
归一化与越界检查（`backend/tools/base.py::_is_safe_path` 同款），
任何逃逸出 run-dir 的路径一律拒绝。

**能力分级**：整个 `literature_pipeline` 归 `ToolCapability.WRITE`。
理由：`create` 会建目录，`record` / `run` 会写出产物；`next` / `status` / `list` / `validate`
只读（`validate` 只重跑校验器、不写 `verification.json`），但能力仍按整面写面登记，
拆成两个工具得不偿失。

## 二、组件与职责

六个模块，每个 200–400 行，单一职责：

| 模块 | 职责 | 明确不做 |
|---|---|---|
| `step_models.py` | `Step` / `StepKind` / `ProvenanceRequest` / `RecordOutcome` 纯 dataclass 契约 | 不含业务逻辑，不读盘 |
| `phases.py` | 阶段图声明：`PhaseSpec(stage_id, is_satisfied(run), kind, inputs, outputs, validators)` | 不判断"现在该干嘛" |
| `navigator.py` | `next(run_dir) -> Step`：返回第一个未满足阶段对应的**恰好一步**；只读、幂等 | 不写任何文件 |
| `transactions.py` | 三元组 `prepare` / `record` / receipt | 不判质量（校验委托给 `validators`） |
| `validators.py` | 校验器注册表 `(name, severity, check_fn)`；产出 `fail[]` / `warn[]` | 不修改产物（"gate reports, author writes"） |
| `recovery.py` | 有界恢复状态机（磁盘计数） | 不猜该改什么，只决定"再试 / 降级 / 终止" |

> 命名说明：不叫 `ledger.py`，因为 `backend/literature/ledger.py` 已存在（`EvidenceLedger`，
> 文献证据账本），同名会造成"两个 ledger"的长期混淆。

### Step 契约

```python
Step(
    step_id="draft_section_3",
    kind=StepKind.LLM_STEP,            # COMMAND | LLM_STEP | USER_STEP | TERMINAL
    stage="draft_section_3",
    title="撰写第 3 节",
    # COMMAND:   command={"action": "run", "payload": {"stage": "gates"}}
    # LLM_STEP:  prompt_path, input_paths[], output_path, routing_signal
    # USER_STEP: question_spec, answer_path
    # TERMINAL:  terminal_state   # DONE | do_not_generate | failed | completed_degraded
    needs_work=[],                     # record 被拒 / 校验失败时回填的 Finding 列表
)
```

**只支持 py38 语法**（`release/win7` 为 Python 3.8）：全部用 `dataclass`，
不用 pydantic（顺带绕开 v1/v2 `Config` 共存问题），不用 `match`，
运行期联合类型一律 `from __future__ import annotations` + `Optional[...]`。

### 阶段图

| stage | 类型 | 满足条件 | 产物 |
|---|---|---|---|
| `scope_confirm` | USER_STEP | `scope.json` 存在且含非空 `answer` | `scope.json`（用户原话逐字保存） |
| `search` | LLM_STEP | `query_log.jsonl` ≥1 条且 `papers.jsonl` 非空 | `query_log.jsonl`、`papers.jsonl` |
| `evidence` | LLM_STEP | `evidence.jsonl` ≥3 条且覆盖 ≥2 篇文献 | `evidence.jsonl` |
| `outline` | LLM_STEP | `outline.json` 可被 `outline_from_dict` 解析 | `outline.json` |
| `draft_section_<id>` | LLM_STEP（每节一步） | `draft_sections/<id>.md` 存在 | 分节草稿 |
| `assemble` | COMMAND | `draft.md` 存在且按 outline 顺序拼装 | `draft.md` |
| `gates` | COMMAND | `verification.json`、`claims.jsonl`、`metadata_verification.json`、`ledger.json`、`export/rubric_review.json` 均存在 | 五份校验产物 |
| `export` | COMMAND | `export/final.md`、`export/references.json`、`export/papers.bib` 均存在 | 导出三件套 |

`draft_section_<id>` 由 `outline.json` 动态展开，节数不写死；
`section.id` 必须匹配 `^[A-Za-z0-9_-]+$`（防止路径注入）。

## 三、数据流与状态

### Run 目录新增物

```
run_dir/
  meta.json                     # 新增 contract_version: 1
  scope.json                    # 新增：用户确认原话
  provenance/
    <stage>/
      request.json              # prepare 时算定，之后不可变
      result.json               # 模型只能写这个
      result.parts/NN.json      # 大产物分片（按文件名序合并）
      receipt.json              # 提交标记，最后写
    _recovery.json              # 失败计数（磁盘持久化，跨重启）
  run.lock                      # 咨询锁（pid + 心跳）
```

确定性阶段（`assemble` / `gates` / `export`）没有模型参与，
只写 `provenance/<stage>/receipt.json`（含输入与输出 sha256），
不造 request/result 三元组。

```jsonc
// request.json
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "stage": "draft_section_3",
  "prepared_at": "2026-11-28T12:00:00Z",
  "prompt": {"path": "prompts/section.md", "sha256": "..."},
  "inputs": [{"path": "outline.json", "sha256": "..."},
             {"path": "evidence.jsonl", "sha256": "..."}],
  "expected_outputs": ["draft_sections/section_3.md"] }

// result.json —— 模型唯一可写的文件
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "artifacts": {"draft_sections/section_3.md": "# 第 3 节…"} }

// receipt.json
{ "request_id": "lit-20261128T120000Z-3f9a2c",
  "recorded_at": "2026-11-28T12:05:00Z",
  "published": [{"path": "draft_sections/section_3.md", "sha256": "..."}],
  "validators": {"passed": ["citation_keys_resolve"],
                  "warned": ["reference_style"], "failed": []} }
```

`request_id` 由 `run_id + stage + 时间戳 + 随机后缀` 组成，全局唯一；
`sha256` 用规范化写法（UTF-8、`\n` 行尾、JSON 键排序），
保证跨平台可比（对齐 ResearchStudio `quality_contract.digest()` 的语义：
**哈希只建立来源，不证明科学正确**）。

### record 的五条发布前契约（任一失败 → 拒绝、不落盘、`next` 原样重发同一步）

1. `request.json` 存在，且 `request_id` 与 result 中**完全一致**。
2. `stage` 与 `next` 刚发出的步骤一致（防止"用旧步骤的授权写新阶段"）。
3. `inputs[]` 的 sha256 全部仍等于 prepare 时的值（上游未变）。
4. artifact 的键 ⊆ `expected_outputs`，且路径归一化后仍在 run-dir 内；产物内容结构合法（`outline.json` 必须可被 `outline_from_dict` 解析、`section.id` 仅含 `[A-Za-z0-9_-]`；`artifacts` 与 `result.parts` 合并后不得为空 → `empty_artifacts` / `invalid_outline`）。
5. 目标文件若已存在，其 sha256 必须等于本次要发布的内容之一——不等即视为**并发覆盖**，拒绝；
   相等即幂等重放，直接返回成功（不重写文件、不重复记 receipt）。

拒绝时把 findings 写回步骤，**不消耗重试预算**（这是契约错误，不是质量问题）。

### 发布后质量校验

`validators.py` 注册表，severity ∈ {fail, warn}：

| 校验器 | 严重度 | 检查 |
|---|---|---|
| `citation_keys_resolve` | fail | 草稿中每个 `[cite:KEY]` 都在 `papers.jsonl` |
| `claims_verdicts_clean` | fail | `claims.jsonl` 无 `unsupported` / `unresolved` |
| `evidence_keys_resolve` | fail | `evidence.jsonl` 的 `paper_key` 都在文献池 |
| `metadata_not_tampered` | fail | `papers.jsonl` 未经 prepare 就变更过（比对 receipt 哈希） |
| `outline_covers_draft` | fail | outline 每节都有分节稿，且分节稿都有对应节 |
| `evidence_coverage` | warn | 引用文献中带证据的比例低于阈值 |
| `reference_style` | warn | `build_references` 有缺失 key 或为空 |
| `claim_flagged` | warn | 存在 `flagged` 结论的 claim（列出 id） |

**故意"先发布后评判"**：fail 时产物留在磁盘上，作者原地修补后 `validate` 重跑。
若先丢弃再重写，会引入新的不一致（ResearchStudio 的实测结论）。

### 状态机

```
active → completed_degraded | failed | abandoned
```

正常走完全部阶段时 status 保持 active，由 next「全部阶段满足」判定 done。

降级要求（全部成立才算合规降级）：

- `meta.json.status = "completed_degraded"`
- `verification.json.ok = false`
- `failed_validators` 非空
- `export/verification_report.md` 顶部有醒目横幅
- 交接给 paper-writing 的数据里 `degraded: true`

`completed_degraded` 在任何渲染出口都不得显示为"成功"。

### 并发

`run.lock` 存 `{pid, hostname, heartbeat_at}`，咨询锁：
同一 run-dir 第二个会话拿到显式错误而非损坏目录；
心跳超过 5 分钟视为陈旧，允许接管。

## 四、执行隔离与错误恢复

### LLM 步骤通过子 agent 执行

主 agent 收到 `LLM_STEP` 后，spawn 一个子 agent，只传：

- `prompt_path`（提示词文件）
- `input_paths[]`（输入文件，不内联内容）
- `output_path`（= `provenance/<stage>/result.json`）

子 agent 读盘、写盘，回 ≤250 字（输出路径 + `routing_signal`）。
主对话上下文不承载任何阶段产物（ResearchStudio 实测：完整 run 累积
180–250k tokens，主上下文必须 ≤ ~30k）。

实现复用 `backend/orchestration/subagent_runner.py` 与 `subagent_events.py`，
不新造执行器。

### 恢复动作

| 失败位置 | 动作 | 语义 |
|---|---|---|
| `record` 契约校验拒绝 | `REGENERATE` | 旧 result 作废，重新 prepare（上限 2 次，不消耗质量预算） |
| 质量校验 `fail` | `REVALIDATE` | 产物不动，修补后重跑校验（对应 ResearchStudio `REAUDIT`） |
| 上游产物被推翻 | `RESTAGE` | 回退上游阶段；**sage 独有：必须用户确认** |

- 同一阶段的 `fail` → 修订 → 再 `fail`，最多两轮。**第二轮 `fail` 之后不再发
  `needs_work`**，直接走降级出口（对齐 `host-runbook.md:134`：
  "a flagged-imperfect card beats a watchdog-killed run with zero output"），
  并必须满足上面的降级五项标注。即：质量预算 = 2 次修订机会，第 3 次结果直接降级。
- 计数落在 `provenance/_recovery.json`，**磁盘持久化**，重启不清零。

### 用户原话保真

`scope_confirm` 阶段把用户回答**逐字**写入 `scope.json`；
后续阶段（`outline`、`draft_*`）必须在 receipt 里声明
"遵守/偏离"了哪些范围约束，而不许改写用户原意
（对应 ResearchStudio 的 `user_query.txt` + `user_direction` 校验器）。

## 五、工具契约与登记点

```python
literature_pipeline(
    action: str,               # create | next | prepare | record | run | validate | status | list
    run_id: Optional[str] = None,
    payload: Optional[dict] = None,
) -> ToolResult
```

- 工具**永不调用 LLM**；`next` 返回的 `LLM_STEP` 由主 agent 自行 spawn 子 agent。
- 只读四件套：`next` / `status` / `list` / `validate` **零副作用**（不建目录、不落盘）；
  其余四个 action（`create` / `prepare` / `record` / `run`）预期写盘。
- `status` 复用 `run_store.run_status()`，附加各阶段状态与恢复预算。
- `list` 列出工作区下全部 run（`run_id` / `topic` / `status` / `updated_at`）。

### 六处登记点（漏一处 CI 红灯）

| # | 文件 | 改动 |
|---|---|---|
| 1 | `backend/domain/tool_names.py` | 新增 `LITERATURE_TOOLS = ("literature_pipeline",)`，并入 `ALL_BUILTIN_TOOL_NAMES` 的集合并 |
| 2 | `backend/tools/permissions.py` | `TOOL_CAPABILITIES["literature_pipeline"] = ToolCapability.WRITE`（该表与 `ALL_BUILTIN_TOOL_NAMES` 精确相等） |
| 3 | `backend/tools/__init__.py` | 懒加载映射 `"LiteraturePipelineTool": ".literature_pipeline_tool"` |
| 4 | `backend/tools/tool_bundles.py` | `ToolBundle("literature", _install_literature)` + `BUNDLES` 末尾追加 |
| 5 | `backend/application/kernel/harness_config.py` | 不进 `focus` 的 `excluded_bundles`：工具本身廉价，focus 已排除 `browser`，再排它只会让 focus 模式无法跑文献 |
| 6 | `backend/tests/unit/test_tool_bundles_parity.py` | 四份清单追加 `literature_pipeline` |

### Agent 画像

- 只加进 **primary** 的 `_PRIMARY_SEED_TOOLS`；同时更新
  `_PRIMARY_CURRENT_DEFAULT_TOOLS` 迁移路径（存量 DB 差集兜底）。
- **不加**进 `researcher`：`USER_STEP` 需要可交互 agent，researcher 是
  一次性 web 检索子代理，拿不到用户回答。子 agent 只需文件路径，不需要工具。

## 六、兼容性与约束

| 约束 | 处理 |
|---|---|
| **Python 3.8**（`release/win7`） | 纯 dataclass；无 `match`；运行期联合类型用 `Optional`/`from __future__ import annotations` |
| **架构棘轮** | 新文件进入 `architecture-baseline.json`；数字**按分支实测**，不得跨分支复制 |
| **无契约目录** | `meta.json` 无 `contract_version` 或不可读 → `TERMINAL(legacy_unsupported)`；旧 run 仍可用现有 CLI / 导出读取 |
| **`gates.py` 有副作用** | `run_gates()` 会写 `verification.json` —— 因此 `validate` 必须传播为 WRITE 能力，且 `next` 绝不调用它 |
| **Windows 路径** | 产物路径统一 `PurePosixPath` 归一化后比对，落盘再转原生路径 |
| **大产物** | 单文件超过 256 KB 时建议 `result.parts/NN.json`；`record` 按文件名序合并 |
| **PR #3351（站点知识）** | 独立工作树中的检索层设计；P0 的 `search` 阶段只消费其将来暴露的站点接口，不阻塞 |

## 七、测试策略

| 层 | 内容 | 门槛 |
|---|---|---|
| 单元 | `navigator`（半成品 run-dir 逐阶段推进、幂等、只读）、`phases`、`recovery`（预算边界）、`validators`（每个校验器正反例） | `navigator` / `transactions` 接近全覆盖 |
| 契约 | 五条拒绝路径逐一构造（错 request_id / 阶段不符 / 输入被改 / 越界路径 / 并发覆盖） | 五条全绿 |
| 端到端 | fixture run-dir → `next` → 桩模型写 result → `record` → 断言状态与 receipt；人为 fail 走到 `completed_degraded` | 无跳过 |
| 工具级 | action 分发；`next` 两次调用输出完全一致且文件 mtime 不变 | 断言 mtime |
| 回归 | `test_tool_bundles_parity` / `test_tool_capabilities` / `test_tool_names` | 精确相等 |

总体覆盖率 ≥ 80%（项目规则要求）。

## 八、实施里程碑

| M | 交付 | 验收 |
|---|---|---|
| M1 | `step_models` + `phases` + `navigator` | fixture 驱动的半成品 run-dir 能正确答出下一步；两次 `next` 完全一致 |
| M2 | `transactions` 三元组 + 五条契约拒绝 | 拒绝路径全绿，且拒绝时不落盘 |
| M3 | `validators` + `recovery` + 降级路径 | 人为制造 fail 能走到 `completed_degraded`，且导出带横幅 |
| M4 | `literature_pipeline` 工具 + 六处登记 | 会话内工具真实可见可调 |
| M5 | `literature-research` SKILL.md 与 `references/pipeline.md` 改写为薄封装 | **真机完整跑一次调研，全程只用工具 + 子 agent，不手打 CLI**；receipt 齐全，产出 `export/final.md`，`verification_report.md` 无 fail |
| M6 | 技术文档 + 用户手册章节，删除计划文件 | `docs/technical/README.md` 与 `docs/user-manual/README.md` 目录合规 |

M5 是硬验收：任何"用 bash 跑 `python -m backend.literature.cli` 补一步"都算未通过。

## 九、风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 子 agent 写错路径或漏写 `request_id` | record 被拒，流程卡住 | 契约检查给出精确 finding；`next` 原样重发并附 findings |
| `workspace_root` 未配置或只读 | `create` 失败 | 返回明确错误码（`workspace_unavailable`），技能提示用户先绑定工作区 |
| `run_gates` 的写副作用 | 误把 `next` 做成写操作 | 架构上禁止 `navigator` 导入 `gates`；测试断言 mtime |
| 大产物撑爆工具返回 | 上下文膨胀 | result 写盘不回传；工具只回路径与摘要 |
| 棘轮数字按主分支写死 | win7 分支 CI 红 | 合并后在 win7 分支本地实测再改基线 |
| 真机检索失败（登录墙 / 反爬） | M5 跑不通 | 已有 xueshu789 经验沉淀在 `references/pipeline.md`，保留为背景契约文档 |

## 十、开放问题（实施中决定，不阻塞）

1. `export/rubric_review` 的四维评分是否纳入 fail 级校验 —— 本期只做 warn。
2. `scope_confirm` 的问题模板是否按站点差异化 —— 先用统一模板。
3. 是否暴露 `list` 到前端 —— 本期仅工具面。

---

## 附录：与 ResearchStudio 的对应关系

| ResearchStudio | Sage（本设计） |
|---|---|
| `run.py next --dir` | `literature_pipeline(action="next")` |
| `run_contract.json` 拒绝无契约目录 | `meta.contract_version` 缺失或不可读 → `legacy_unsupported` |
| `.quality/<stage>/request.json` | `provenance/<stage>/request.json` |
| `result.json` 信封（request_id + artifacts） | 同形 |
| `quality_record` 发布 + receipt | `transactions.record` |
| `REGENERATE` / `REAUDIT` / `REREVISE` / `REDERIVE` | `REGENERATE` / `REVALIDATE`（`REREVISE` 并入同阶段修补；`REDERIVE` 暂不需要） |
| 重试预算 2 后降级交付 | 同 |
| `result.parts/NN.json` 分片 | 同 |
| 隔离子 agent、产物只落盘、阶段间压缩 | 同 |
| 用户查询逐字保存 + `user_direction` 校验 | `scope.json` + receipt 声明遵守/偏离 |
| Sage 独有 | `RESTAGE` 回退上游必须用户确认；`gates` / `rubric` / `export` 复用既有实现 |
