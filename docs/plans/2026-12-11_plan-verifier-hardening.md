# 计划级 verifier 强化（P1-6）

> 2026-12-11 · 第三轮四维对标 P1 最后一批
> 对标：minimax-code `thread-goal`（确定性 gate 先于 LLM judge、只读
> verifier 子代理、evidence 预算）+ ZCode `plan-file-continuity`
> （批准计划冻结 + 压缩重注入）。

## 背景与目标

现有计划级验证环（`review.run_review`）在所有计划任务派发完成后**无条件
调用 LLM reviewer**，即使结论可由任务终态确定性判定（存在失败/取消任务、
全部产出为空）——浪费 token 且结论不稳定。reviewer 子代理目前
`tools=[]`（无任何工具，也无法读文件核对）；验证记录 evidence 无长度
上限；批准后的计划没有冻结快照，conductor system prompt 的计划块在长
目标下会显著膨胀。

目标：

1. **确定性 gate 先于 LLM judge**：任务终态可决定性判负时直接产出 FAIL
   验证记录（reason=`tasks_failed` / `no_deliverables`），不再调用 LLM
   reviewer；仅"无法确定性判定"时回落 reviewer。**确定性 gate 永不自动
   PASS**（PASS/PARTIAL 仍由 reviewer 裁决）。
2. **只读验证子代理**：reviewer lane 结构性换装只读工具注册表
   （`build_readonly_tool_registry`，工作区根 = 编排 workspace），无法
   写文件/执行命令；仅能读文件/列目录/检索（网络按既有策略门禁）。
3. **evidence brief 硬上限**：reviewer 原始输出解析前截断
   （32k 字符）；验证记录 evidence ≤3 条、单条 ≤200 字符（与前端渲染
   口径一致）。
4. **批准计划冻结 + 压缩重注入**：首次派发时把已锁定的计划冻结进
   `plan_json["approved_plan"]`（canonical digest + frozen_at，
   512KiB 封顶，只写不覆写）；conductor 计划块超长时压缩注入（每个
   goal 截断 200 字符 + 任务 id/agent/依赖），并声明"已批准计划不可
   整体推翻重设计，局部调整用 re-plan 工具"。

非目标（有意不做）：sage 的计划块在 **system prompt**，迭代边界压缩
（microcompact/first_aid/final admission）从不删系统提示词，摘要压缩
（`compact_messages`）只替换消息历史——因此**不需要** ZCode 式"压缩后
把计划注入回消息历史"；本批的"重注入"落在每次流构建的计划块上（压缩
渲染），避免重复注入。

## 技术方案

### 后端

- 新模块 `backend/orchestration/plan_verify_gate.py`（纯函数）：
  - `cap_evidence(items, max_items=3, max_item_chars=200,
    max_total_chars=600)`：去空、逐条截断、总数封顶（review 与
    deterministic gate 共用）。
  - `deterministic_plan_verdict(states)`：输入 ChatTaskState-like 对象：
    - 存在 failed/cancelled 任务 → `status=FAIL,
      reason="tasks_failed"`，evidence 取前 3 条 `[tid] status: error[:160]`
      （skipped 不硬判负：用户单步跳过/级联 skip 交 reviewer）；
    - 否则全部 done 且所有产出为空白 → `status=FAIL,
      reason="no_deliverables"`；
    - 其余（可判定通过或无法判定）→ None（回落 LLM reviewer）。
  - `build_deterministic_block(verdict)`：reviewer 风格的聚合尾块
    （"## 复核结果（确定性门禁）"），含修复指引。
- `backend/orchestration/review.py`：
  - `MAX_REVIEW_OUTPUT_CHARS = 32_000`，`run_review` 解析前截断 raw；
  - `build_plan_verification` evidence 走 `cap_evidence`，并透传
    `gate`（deterministic 时前端可显示"确定性门禁"）；
  - `run_review(..., policy_root=None)`：reviewer 用
    `SubagentRunner(llm_config, readonly=True)`。
- `backend/orchestration/subagent_runner.py`：
  `SubagentRunner(readonly=False)`；构造 child 后按需换装
  `build_readonly_tool_registry(ToolPolicy(workspace_root=policy_root)
  或 None)` 并回传 `_owned_workspace_root`。
- `backend/orchestration/chat_dispatcher.py`：
  - 把验证段抽为 `_run_plan_verification(states, aggregated) -> str`：
    先跑确定性 gate；命中则 `_stamp_review_verdict(states, "fail", 0)` +
    `_emit_task_review(...)` + `_record_plan_verification(gate 记录)`；
    否则走既有 `_run_review`（`policy_root=self.workspace_root`）。
  - 首次派发 `_freeze_approved_plan()`：读 `plan_json`，无
    `approved_plan` 时冻结写回（不产生修订记录，元数据只写不覆写；
    fail-open）。
- 新模块 `backend/orchestration/plan_freeze.py`（纯函数）：
  - `canonical_plan_digest(tasks)`：sha256（sort_keys/紧凑分隔符），
    取前 16 hex；
  - `freeze_approved_plan(plan_json, frozen_at_ms)` → snapshot 或 None
    （空计划/畸形/超 512KiB fail-open）；
  - `build_compacted_plan_block(tasks, goal_max_chars=200)`：单行/任务，
    含 id/agent/截断 goal/依赖。
- `backend/api/orch_plan_block.py`：`build_orch_plan_block` 渲染时若完整
  块超 `COMPACT_PLAN_BLOCK_CHARS=4000`，改用压缩渲染（goal 截断 200）并
  附"计划较长已压缩；dispatch 时 goal 以计划项为准"；恒附"已批准计划
  不可整体重设计"约束行。

### 前端

- `src/widgets/chat/verificationNarrative.ts`：reason 联合补
  `tasks_failed` / `no_deliverables`（均映射 FAIL），文案
  「存在失败/取消的任务，计划未完成」「任务无有效产出」；
  `NormalizedVerification` 透传 `gate?`。

## 实施步骤

- [x] 步骤 1：`plan_verify_gate.py`（cap_evidence/deterministic verdict/block）+ 单测
- [x] 步骤 2：review.py（raw 截断/evidence 上限/gate 透传/readonly runner）
- [x] 步骤 3：subagent_runner readonly 换装 + 单测
- [x] 步骤 4：dispatcher `_run_plan_verification` + `_freeze_approved_plan` + 单测
- [x] 步骤 5：`plan_freeze.py` + `build_orch_plan_block` 压缩/冻结约束 + 单测
- [x] 步骤 6：前端 verificationNarrative + 测试
- [x] 步骤 7：定向测试 + ruff/tsc/prettier/py38/架构门禁
- [x] 步骤 8：评审代理 + 修复（WARNING：1 HIGH policy_root 死参数 + 3 MEDIUM + 精选 LOW 已修）
- [ ] 步骤 9：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- **确定性 FAIL 语义收窄**：仅"确定未交付"（failed/cancelled 任务、零产出）
  直接判负；`skipped` 不硬判负（用户单步跳过 / 级联 skip 交 reviewer，
  级联上游 failed 自身已触发 FAIL）；PASS/PARTIAL 永远经 reviewer。失败
  任务被 conductor 重派成功时，原 task_id 仍计入失败——与"计划全量交付"
  语义一致，evidence 明示来源。gate 的状态口径取 run 级终态（多批派发
  可见早批失败），reviewer 聚合文本口径不变。
- **只读 reviewer 能力变化**：reviewer 由零工具升级为只读工具（工作区根
  经 `Task.parameters.workspace_dir` 透传，指向编排 workspace；缺省时退化
  为临时 scratch 且用后清理）；bare 构造省全量注册成本。
- **冻结元数据**：只写 `plan_json.approved_plan`，不产生修订，不影响
  调度；计划修订快照剔除全量副本（只留 digest/frozen_at/revision）；
  超限/畸变 fail-open。
- 依赖：既有验证环（C5 三态）、plan_updated 事件、RunSummaryPanel。
