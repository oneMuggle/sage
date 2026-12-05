# 智能体编排闭环（第二批 P1）方案

> 日期：2026-12-05
> 分支：`feat/agent-orch-p1-closure`
> 基线：`origin/main` @ `891238578`
> 来源：`/home/fz/project/agent` 8 项目四维调研的「第二批：闭环」建议

## 1. 背景与目标

第一批（PR #3508，双分支已合并）修复了正确性与接线。第二批补齐**执行闭环**：
子代理之间真正传递结果、运行期事实可被后续任务复用、失败与中断可恢复、复核结论
落回计划、scout 文本事实入账并分级、侦察缓存与工作区状态绑定。

## 2. 范围与文件

| 项目 | 文件 |
|---|---|
| C1 上游输出注入下游 | `backend/orchestration/chat_dispatcher.py`、`backend/orchestration/subagent_runner.py`、新增 `backend/tests/unit/test_upstream_results_injection.py` |
| C2 运行期事实回写 | `backend/orchestration/scout_fact_pipeline.py`、`backend/orchestration/fact_context.py`、`backend/orchestration/subagent_events.py`、`chat_dispatcher.py`、新增测试 |
| C3 中断运行续跑 | `backend/orchestration/lane_recovery.py`、`backend/data/orch_task_repo.py`、`backend/api/orch_routes.py`、`backend/tests/unit/test_lane_recovery.py`、`backend/tests/unit/test_orch_rerun_failed.py` |
| C4 失败回写计划 | `chat_dispatcher.py`（`_record_plan_failure`）、新增/扩展 plan events 测试 |
| C5 计划级验证记录 | `backend/orchestration/review.py`、`chat_dispatcher.py`、`src/features/send-message/chatStreamStore.ts`、`orchestrationEvents.ts`、`RunSummaryPanel.tsx`、测试 |
| C6 scout 文本事实 + 证据分级 | `scout_fact_pipeline.py`、`plan_preflight.py`、`build_fact`/`ingest_tool_facts`、测试 |
| C7 侦察缓存指纹 + 清理 | `backend/orchestration/scout_cache.py`、`plan_preflight.py`、测试 |

## 3. 技术方案

### C1 上游任务输出注入下游 prompt

- `ChatDispatcher._upstream_results_block(task_id) -> str`：取 `_plan_by_id[task_id].depends_on`，
  按依赖顺序收集 `_states[dep].output`（仅 `done`；`failed` 给出 `[失败] 原因` 摘要）；
  每条截断 `UPSTREAM_ITEM_MAX_CHARS=1200`，整体截断 `UPSTREAM_TOTAL_MAX_CHARS=4000`。
- `_run_subagent_impl` 写入 `parameters["upstream_results"]`（空则不加键，保持旧 prompt 逐字不变）。
- `SubagentRunner`：`parameters["upstream_results"]` 非空时在 user prompt 前置
  `【上游任务结果（可直接引用，无需重复执行）】` 区块（与 fact_context 区块并列，互不覆盖）。
- 测试：t1→t2 依赖，断言 t2 的参数含 t1 输出且不含无关任务；失败上游只带错误摘要；
  超长截断。

### C2 运行期事实回写（run scope）

- `scout_fact_pipeline.ingest_runtime_tool_facts(run_id, tool_name, content, settings_loader=None)`：
  复用 `extract_facts_from_tool`，`Fact(scope=run_id, confidence=0.8, source=tool_name)` 入账；
  受 `fact_ledger_enabled` 约束，fail-open。
- `SubagentEventSink._on_tool_result` 在事件投影后调用（惰性 import；绝不阻塞/抛错）。
- `fact_context.load_fact_context(session_id, run_id=None, limit=...)`：先读 run scope，再读
  session scope；按 `(subject, predicate)` 去重（run 优先）；合并后仍受 20 条/4000 字上限。
- `chat_dispatcher._run_subagent_impl` 调用时传 `run_id=self.run_id`。
- 测试：run 事实优先于 session、去重、run 隔离（另一个 run 的 scope 不串味）、
  sink 工具结果触发入账（mock repo）。

### C3 中断运行一键续跑

- `OrchTaskRepository.mark_failed(run_id, task_id, error)`：SQL 更新 `orch_tasks.status='failed'`
  + `error` + `finished_at`（毫秒）。
- `lane_recovery.reconcile_orphaned_lanes`：除 lane 置 failed 外，同步把对应 `orch_tasks`
  行置 failed（`orphaned_after_restart`），使 `rerun-failed` 可识别未完成任务。
- `rerun_failed`：可重跑集合从 `failed/cancelled/blocked` 扩展为
  `failed/cancelled/blocked/running/pending`（覆盖 interrupted run 的未完成任务）；
  done 任务仍以 `preset_output` 回放；子集模式的闭包排除同步扩展。
- 前端沿用既有 `run-summary-rerun` 按钮（失败任务存在时出现），后端修复后中断 run 可续跑。
- 测试：lane 对账同步 task 失败（含 run_id 与旧行回退）；interrupted run 的 running 任务
  可构建 plan_override；done 任务仍 preset。

### C4 失败回写计划

- `ChatDispatcher._record_plan_failure(state)`：`_plan_by_id[task_id]` 写入
  `execution_status="failed"` 与 `failure={"error", "at"}`（截断 500 字），随后
  `_persist_plan(f"llm_failure:{task_id}")` + `_publish_plan_updated({"action":"failure", ...})`；
  同错误重复触发时跳过（幂等）；fail-open。
- 在 `_run_one_inner` 的 finally（`state.status == "failed"` 分支）调用。
- 测试：失败后 plan_json 含 failure 且新增修订；成功任务不写；重复失败不重复写。

### C5 计划级验证记录（PASS / PARTIAL / FAIL + evidence）

- `review.run_review` 返回值新增 `"assertions": [a.to_dict(), ...]`（附加键，兼容既有消费）。
- `review.build_plan_verification(review)` →
  `{"status": "PASS"|"PARTIAL"|"FAIL", "verdict", "assertion_count", "evidence": [前 3 条 statement], "at"}`；
  映射：verdict=pass → PASS；verdict=fail 且 assertion_count>0 → PARTIAL；否则 FAIL。
- dispatcher 在 review 成功后：`self._plan_verification = verification` →
  `_persist_plan(f"verify:{status}")` → `_publish_plan_updated({"action":"verify","verification":...})`。
- `_persist_plan` 写入 `raw["verification"]`；`_publish_plan_updated` payload 附
  `verification`（供前端展示）。
- 前端：`TaskBoardState.verification` 字段；`orchestrationEvents.plan_updated` 合并该字段；
  `RunSummaryPanel` 增加验证徽章（`data-testid="run-summary-verification"`，PASS 绿 / PARTIAL 黄 / FAIL 红）。
- 测试：三态映射；plan_json 落 verification + 修订；前端 store 合并与徽章渲染。

### C6 scout 文本事实入账 + 证据分级

- `scout_fact_pipeline.ingest_scout_text_facts(session_id, text, ...)`：按行去 bullet，
  `fact_ledger.normalize_fact(line, source="scout")`；拆不出跳过；最多 10 条；
  `build_fact(..., confidence=0.6)` 入账；fail-open。
- `plan_preflight._scout._finalize` 成功产出文本后调用（缓存命中路径不重复入账）。
- 证据分级：工具结构化提取 0.8、scout 文本 0.6、REST 默认 1.0（现状）。
  `build_fact(scope, nf, confidence=...)` 增加参数；`ingest_tool_facts` 用 0.8。
- 测试：bullet/键值/主谓宾三种 scout 行入账；拆不出不入账；confidence 分级；
  最多 10 条。

### C7 侦察缓存工作区指纹 + 过期清理

- `scout_cache.workspace_fingerprint(workspace: Optional[Path]) -> str`：对
  `.git/HEAD` 内容 + `.git/index`/`package.json`/`backend/requirements.txt` 的
  `(size, mtime_ns)` 取 sha256 前 16 hex；不可用返回空串。
- `compute_cache_key(goal, fingerprint="")`；`ScoutCacheService.get/put` 增加 fingerprint；
  `plan_preflight._scout` 用 `_resolve_preflight_workspace(session_id)` 计算指纹。
- `ScoutCacheService.purge_expired()`；`build_scout_cache_service` 构造后调用一次（fail-open）。
- 测试：指纹随文件 mtime 变化；不同工作区不串缓存；purge 删除过期行。
- 说明：本轮不新增迁移（复用 `orch_scout_cache` 表）。

## 4. 实施步骤

- [x] **M1（C1）** 上游输出注入 + 测试。
- [x] **M2（C2）** 运行期事实回写 + fact_context run scope + 测试。
- [x] **M3（C3）** 中断续跑（任务行失败同步 + rerun 扩展）+ 测试。
- [x] **M4（C4）** 失败回写计划 + 测试。
- [x] **M5（C5）** 验证三态 + plan_json/plan_updated + 前端徽章 + 测试。
- [x] **M6（C6）** scout 文本事实 + 证据分级 + 测试。
- [x] **M7（C7）** 缓存指纹 + purge + 测试。
- [x] **M8 收口** 定向/全量测试、typecheck/lint/ruff/py38/架构棘轮、提交、推送、PR；合并后 win7 cherry-pick。

## 5. 风险与依赖

- 上游输出注入会增大子代理 prompt：用 1200/4000 字符双上限，空则不注入（旧行为逐字不变）。
- 运行期事实写入频率：仅白名单工具 + JSON 结果，失败全吞；事实按 `(scope,subject,predicate)` 幂等/取代。
- 中断续跑语义：done 任务仍回放 preset，不重复执行；running/pending 重建为新任务。
- 验证三态改变：`run_review` 只**附加** assertions 键，verdict 语义不变。
- 前端字段为可选，旧事件无 verification 时不渲染徽章。
- 迁移：本轮无新迁移；若并行 PR 新增，注意 v32 已被 #3508 占用。

## 6. 验收标准

1. 依赖任务能引用上游输出；无依赖时 prompt 与旧版逐字一致。
2. 同 run 后续任务能看到运行期工具事实；跨 run 不串。
3. interrupted run 可经 `rerun-failed` 生成续跑计划，done 任务不重复执行。
4. 失败任务在 plan_json/revisions 中留痕。
5. reviewer 结论写回 plan_json.verification（PASS/PARTIAL/FAIL + evidence），前端摘要可显示。
6. scout 文本事实入账且工具/文本/REST 置信度分级正确。
7. 侦察缓存命中随工作区状态变化，过期行有清理路径。
8. 全量测试与 CI 绿。
