# 编排/子代理可靠性优化方案（会话 f62999e2 复盘）

> 复盘对象：会话 `f62999e2-f57d-4f49-8ff4-92d85397c935`（"Sage项目优化建议"，2026-12-26）
> 编排 run：`orch-d93f5fc5-47a5-4b6b-886c-b5e04fec0ba4`（8 个子任务：t1–t7 researcher + t8 writer）
> 参考实现：`/home/fz/project/agent/` 下 claw-code / opencode / openclaw / deepseek-harness / hermes-agent / ZCode / minimax-code / pi / hindsight / mem0

## 1. 背景与目标

该会话中用户请求"分析 /home/fz/project/sage，给出优化建议"，系统走出 澄清 → 侦察(scout) → 规划(8 任务) → 确认 → 派发 的完整编排链路，结果：

- **8 个子代理中 7 个（t1–t7，researcher）零有效产出**——只能调 `memory_search` 和 `report`，全部报告"未能核实/path_outside_workspace"；
- 仅 t8（writer）意外发现"相对路径可读仓库"，独自读了 16 份文件、产出 477 行报告（花费 1.92M tokens）；
- conductor 通过 `collect_subagents` 收取聚合结果**失败**（工具返回错误文案），最终自己用 ~50 次 bash 重做了全部分析，产生重复报告与 79MB 残留副本；
- 计划级验证器给出 **FAIL** 并指出了矛盾（"受阻结论不成立 / 子代理自相矛盾"），但系统仅将其作为附注文本，run 仍以 `completed` 收尾。

目标：修复编排链路中"子代理没有产出、产出不被消费、依赖不通、权限/工作区错位、验证无效"的系统性缺陷，并借鉴参考实现补齐编排鲁棒性。

## 2. 会话复盘（证据链）

| 阶段 | 事件 | 证据（DB 表） |
|---|---|---|
| 会话创建 | 会话工作区绑定为 `/home/fz/Sage`（上次会话的"百年孤独校对稿"工作区），**不是**用户点名的 `/home/fz/project/sage`；且 `projects` 表无 `/home/fz/Sage` 行 → `allowed_paths=[]` | `session_workspace_bindings`、`projects` |
| preflight | 澄清 3 问（3 个维度 / Markdown 交付 / 只读）→ 入 `orch_facts` | `orch_facts` (clarified ×3) |
| scout | 只读侦察子代理工作区为随机空目录 `/tmp/sage-subagent-u844yaf4`（`agent_tool._new_subagent_workspace`）；`list_dir/glob_search/read_file` 以**绝对路径**访问 `/home/fz/project/sage` → `path_outside_workspace`；`memory_search(scope=project)` 先报"记忆管理器未初始化"，后返回 `/home/fz/Sage`《百年孤独》校对稿记忆 | `orch_facts`（6 条 scout 事实，confidence=0.6，事后仍全部 active）、`orch_scout_cache` |
| 规划 | 8 任务 t1..t8：t1–t7 `researcher`、t8 `writer`；**全部基于 scout"目标仓库完全不可读"的错误前提**（plan reasoning 原文："核心约束是：目标仓库当前完全不可读…"）；`depends_on` 写成内部 `task-<uuid12>` id 而非 t1..tN | `orch_runs.plan_json`、`orch_plan_revisions` rev1 |
| 派发 | conductor 以 `dispatch_subagents(background=true)` 分两批（t1–t4、t5–t8）派发，goal 中写了修正（"用 bash …不要卡在权限报错"），但 **P2-7"计划权威"用计划里的 goal/agent 覆盖了调用参数**，conductor 的 goal 被静默丢弃；第一次调用因"JSON 过长被截断"重写 | `messages.tool_calls` |
| 执行 | t1–t7（researcher profile 工具= web_search/web_fetch/http_download/memory_search/browser_*）实际只有 `memory_search`+`report` 可调，全部报 failed/partial 并输出"未能核实"；t8（writer 有 read_file/write_file）先被 `write_file` 拒（写入锁 scratch），随后发现 `read_file` 相对路径按**后端进程 CWD=/home/fz/project/sage** 解析且无包含检查，遂读取全文 | `orch_task_messages`（t1–t7 仅 memory_search/report；t8 48×read_file） |
| 通信 | `report` 工具一次返回 `<coroutine object ReportTool.execute …>`（async 工具在同步分支未 await）；`collect_subagents` 返回"collect_subagents 仅支持异步调用（run_loop 内）"；task.reported 事件靠解析 arguments 才没丢 | `orch_task_messages` t8 seq56-58、`messages` e445b03e 结果 |
| 依赖/传递 | `depends_on` 引用的 `task-<hash>` 不在 `_states` → 依赖边全部失效（实际错峰来自 prompt-cache 闸门串行化）；`_upstream_results_block` 同样取不到上游产出，t7 自述"t4/t5/t6 原始问题条目未随事实账本传入，去重合并是在零输入下完成的" | `orch_events`、t7 report |
| 验证 | 每任务 reviewer 对 t1–t4 打出 `review_verdict=fail`（只写 lane metadata）；计划级 `verification.status=FAIL`（4 断言失败，含"t1 工具集不含 file 工具与侦察阶段调用过这些工具自相矛盾"），仅作附注文本；run 最终 `completed` | `orch_lanes.metadata`、`orch_events` seq265/574 |
| 收尾 | conductor 因 collect 失败转为自己 bash 全量分析，写 `/home/fz/Sage/sage-project-review.md`；t8 报告留在 `data/orch_scratch/<run>/t8/sage-analysis-report.md`（37KB）无人消费；`/home/fz/Sage/repo-copy`（79M）残留且删除被权限门拦截 | 文件系统、run.completed final_summary |

## 3. 问题清单与根因

### A. 任务编排

| # | 问题 | 根因（代码位置） |
|---|---|---|
| A1 | **计划 depends_on 全部断链**：任务 id 是 t1..t8，依赖写的是内部 `task-<uuid12>`；落库后还退化成字符串 `"['task-…']"`，调度器逐字符迭代后过滤为空 → 拓扑波次、级联失败、上游产出注入全部失效（实际执行顺序来自 `CacheGate` 的 wave-0 串行化） | `backend/api/legacy_routes.py:1260-1269`（`_index_by_task_id` 建了映射但 `depends_on` 用 `list(t.blocked_by)` 未映射）；全链路缺依赖完整性校验 |
| A2 | **conductor 的 goal 修正被静默丢弃**：派发参数与计划冲突时"计划权威"分支直接采用 plan 的 goal/agent，无提示 | `backend/orchestration/chat_dispatcher.py:1734-1739` |
| A3 | **畸形/缺失校验缺位**：计划落库没有"依赖必须指向本计划内的任务 id"与类型校验（参考：deepseek-harness `task-graph.ts assertTaskGraphCandidate` 三色 DFS、hermes `initial_task_state` 对 unknown parent 抛错、`link_tasks` 拒绝成环） | 同上 |
| A4 | **gate 任务失败不阻断下游**：t1 作为"证据闸门"失败后，t2–t8 仍执行并产出"未能核实"；无 replan，也不向用户请求最小权限变更 | `chat_dispatcher.dispatch` 级联只在任务 `status=failed` 时触发，而 `report(status=failed)` 不改变任务终态（见 C4） |
| A5 | **计划级验证 FAIL 只做附注**：reviewer 已指出矛盾，但"验证失败绝不阻塞聚合"仅是附加文本，不触发重试/重规划/暂停请用户确认 | `chat_dispatcher._run_plan_verification`、`_stamp_review_verdict` |

### B. 事实侦察

| # | 问题 | 根因 / 代码位置 |
|---|---|---|
| B1 | **侦察工作区是随机空 tmp 目录**：`build_readonly_tool_registry()` 未传 policy → `_new_subagent_workspace()` 建 `/tmp/sage-subagent-*` 且 `ReadFileTool(enforce_workspace=True)` → 读项目目录一律 `path_outside_workspace` | `backend/orchestration/plan_preflight.py:855`；`backend/tools/agent_tool.py:255,308` |
| B2 | **错误前提污染规划且事实不可作废**：scout 事实（confidence=0.6 的"不可读/工作区为空"）被 planner 当成硬前提写进 reasoning 与每个任务 goal；t8 用真实证据推翻后，6 条 scout 事实仍为 `active`（`orch_facts` 只有后写 supersede，没有"证据反驳→作废"） | `orch_facts`、`planner._build_decomposition_prompt` |
| B3 | **allowed_paths 静默为空**：会话绑定的 `/home/fz/Sage` 在 `projects` 表无行 → `get_session_allowed_paths` fail-closed 返回 `[]`，错误只说 "not in project allowed_paths"，不提示"该工作区未登记为项目" | `backend/office/allowed_paths.py:68-100` |
| B4 | **记忆跨项目串味**：项目记忆 `project_key` 随会话工作区绑定（`/home/fz/Sage`），用户问题指向 `/home/fz/project/sage` 时 `memory_search(scope=project)` 返回校对稿项目记忆；scout 首轮还返回"记忆管理器未初始化" | `orch_facts`、memory scope 实现 |
| B5 | 无确定性前置探测：本可用 1 次可读性检查判定"能否读目标路径"，却在 LLM 侦察里靠绝对路径碰壁并记成事实（对照 hermes `kanban_worker_preflight`、ZCode `world.run` 确定性检查） | —— |

### C. 多 agent 间通信

| # | 问题 | 根因 / 代码位置 |
|---|---|---|
| C1 | **`report` 工具 async 未被 await**：`ReportTool.execute` 是 `async def`，run_loop 异步特判名单只有 `agent / dispatch_subagents / run_workflow_script` 与 `is_blocking`，其余走同步 `tool.execute(**args)` → 返回 coroutine 字符串（t8 收到 `<coroutine object ReportTool.execute…>`；`read_spill_tool` 同类） | `backend/core/legacy/agent.py:2018-2028`；`backend/tools/report_tool.py:73` |
| C2 | **`collect_subagents` 必然失败**：`CollectSubagentsTool` 只有 `execute_async`，同步 `execute` 直接报错"仅支持异步调用（run_loop 内）"，而 run_loop 特判名单没有它 → conductor 永远收不到聚合结果 | `backend/tools/subagent_tool.py:113,160-162`；`agent.py:2018` |
| C3 | **上游产出不传下游**：`_upstream_results_block`（2026-12-05 C1）因 A1 的 id 错配恒为空；t7 明确报告"零输入去重合并" | `chat_dispatcher.py:2346-2378` |
| C4 | **子代理 report 状态不进入任务结算**：t1/t4/t5/t2 报 `failed`、t3/t6/t7 报 `partial`，但 `orch_tasks` 全部 `done`、`task.succeeded` 8/8；无"空产出/否证性产出"判定（对照 hermes `usable_summary`→failed、openclaw schema 校验失败 done→failed、claw-code `finished_pending_report`、opencode `NO_TEXT` 哨兵） | `chat_dispatcher` 任务终态判定；`subagent_settlement.py` 未接入任务状态 |
| C5 | 因 C4 不 failed，级联（`cascade.py`）与失败重规划提示（`_inject_replan_hint`）均未触发 | `chat_dispatcher.py` |

### D. 子 agent 权限 / 工作区

| # | 问题 | 根因 / 代码位置 |
|---|---|---|
| D1 | **能力路由错配**：planner prompt 示例与内置模板（`templates.py`"researcher 调研→researcher 分析→writer 报告"）把本地仓库分析派给只拥有网络/记忆工具的 `researcher`（`profiles.py:468-496`）；派发前无"任务所需工具 ⊆ 该角色有效工具"预检（对照 claw-code `allowed_tools_for_subagent` + 派发前拒绝、ZCode spawn 前 `ConfigurationError`、minimax `canDelegate`、hermes 子代理工具集取父集合交集、openclaw `delegatedToolPolicy` 只收紧不放宽） | `backend/agents/profiles.py:468-496`；`planner.py:684,700`；`templates.py:33-60`；`dispatchable_agent.py` 只校验"存在且启用" |
| D2 | **三套互不一致的沙箱**：① scout：空 tmp 目录 + **读也校验**；② 编排 lane：`ToolPolicy(workspace_root=scratch_dir)` 但 `ReadFileTool` 默认 `enforce_workspace=False` → **读不设界**，写入锁 scratch；③ 主控 bash：无路径围栏（cwd 碰巧是后端进程 cwd，可 `cd` 任意处）。相对路径解析基点是**后端进程 CWD** 而非声明的工区（t8 靠此意外读通仓库，`../` 穿越未拦） | `file_tool.py:260-310,385-420`；`subagent_runner.py:5-9`；`agent_tool.py:308-313` |
| D3 | **会话工区绑定脏数据**：`/home/fz/Sage` 绑定存在但 `projects` 无记录；用户消息明确提到另一绝对路径时无告警/重绑 | `session_workspace_bindings`、`projects` |
| D4 | 权限字段口径混乱：lane `permission_preset='implement'`，任务事件 `permission_mode='full_access'` + `permission_digest`，实际拦截来自 profile 工具白名单而非两者 | `orch_events task.queued`、`orch_lanes.metadata` |
| D5 | 副作用残留：`/home/fz/Sage/repo-copy`（79M）为绕过沙箱手动复制产生，删除被权限门拦住；两份报告（主控 1 份 + t8 1 份）无收敛 | 文件系统 |

## 4. 技术方案（按优先级）

### P0 — 先修"让链路工作"的接线 bug（小 diff、可独立验证）

1. **统一 async 工具执行（修 C1/C2）**
   - `agent.py::_await_tool_execution_inner` 改为能力探测：`callable(getattr(tool, "execute_async", None))` → await 之（保留 `agent` 的 `_tool_call_id` 注入与 dispatch 分支），同步 `execute` 只作兜底；再加 fail-loud 守卫：同步分支返回 coroutine → await 并 warning，绝不把 coroutine 字符串塞回模型。
   - `ReportTool`（`report_tool.py:73`）与 `read_spill_tool.py:60` 改同步 `execute` 或明确接入 `execute_async`；`CollectSubagentsTool`/`ObserveSubagentsTool` 纳入同一探测。
   - 测试：`collect_subagents` 在 conductor `run_loop` 内可收取聚合结果；`report` 返回正常信封（回归 t8 seq58 形状）。

2. **计划依赖图校验与修复（修 A1/A3）**
   - `legacy_routes.py:1269`：`"depends_on": [_index_by_task_id.get(d) for d in t.blocked_by if d in _index_by_task_id]`（与 `parent_task_id` 同映射），并断言无 dangling。
   - 新增 `validate_plan_graph(plan_items)`（类型必须 list[str]；引用必须存在且只引更早任务；三色 DFS 检环——对照 deepseek-harness `task-graph.ts`、hermes `kanban_db_graph._validate_children_graph`），在 `init_orch_run`、`update_plan`、`plan-items` 重写通道全部调用；非法直接 422，不再静默降级。
   - 统一"任务 id 解析"函数，dispatch 波次、`_upstream_results_block`、`annotate_write_overlaps`、cascade 共用，禁止逐字符迭代字符串。
   - 迁移：对既有 `plan_json` 中 `depends_on` 为字符串的 run 做一次性规范化（`ast.literal_eval` 容错解析后校验）。

3. **允许 conductor 覆盖/修订计划（修 A2）**
   - 派发参数与计划冲突时把 `goal`/`agent_id` 差异当作**计划修订**落库（`orc_plan_revisions` + `run.plan.updated`）并回执；或至少显式 warning `plan_goal_overridden`。禁止静默丢弃。
   - 参考 ZCode `AmendWorkflow`、deepseek-harness `task-board.edit/set_dependencies` 的 CAS 修订语义。

4. **能力预检 + 正确角色（修 D1）**
   - 角色配置增加能力声明（`can_read_files`/`has_bash`/`writes` 等），或派发时按 profile.tools ∩ permission snapshot 求有效工具集；planner 输出 `agent_hint` 后校验 `required_capabilities ⊆ effective_tools`（goal 出现"仓库/文件/读取/grep/bash"或 `writes` 非空 ⇒ 需要读/写能力）。不满足 → 自动改派或拒绝回传 planner 重规划。
   - 新增只读 `code-analyst` 角色（`read_file/list_dir/glob_search/grep_search/bash(readonly)`；执行侧按 claw-code 双重执行：schema 过滤 + 调用前拒绝），同步更新 `planner.py` prompt 示例与 `templates.py` 模板。

5. **子代理工区与路径校验统一（修 D2/B1）**
   - 唯一定义 `resolve_sidecar_workspace(session)`：编排 lane / scout / `agent` 工具的 `ToolPolicy.workspace_root` 一律取**会话工作区**（项目根），scratch 只作写入隔离（显式 `writable_roots=[scratch]`）；删除"随机空 tmp 目录"路径（或 scout 至少传 `_resolve_preflight_workspace(session_id)`）。
   - 文件工具用**单一 resolver**（对照 opencode `FileAccess.resolve` + openclaw `path-containment.ts`：resolve 最长存在前缀+符号链接后再 containment；相对路径相对声明的 workspace_root，**不用进程 CWD**）；读写统一走该 resolver（或 READ 非对称策略下 `enforce_workspace` 默认 True + 显式 `readOnlyRoots` 放行），修复"绝对路径拒/相对路径放行"不一致与 `../` 穿越。
   - `allowed_paths` 查找失败给可行动错误：`workspace_without_project_record(workspace_path)`（会话绑定时即校验 project 行存在）。

6. **会话工作区绑定校验（修 D3/B3/B4）**
   - 创建会话/首次 preflight 校验绑定工作区：① `projects` 有对应行；② 用户消息中显式绝对路径与绑定工作区不一致时，经 `ask_user_question` 一次性确认或自动重绑。
   - 项目记忆 `project_key` 与绑定工作区一致性同上；修正后 `memory_search(scope=project)` 不再串味（对照 hindsight 严格 `bank_id`+`*_strict` tag、mem0 强制身份键）。

### P1 — 编排鲁棒性（失败可见、可止损、可重规划）

7. **子任务结算状态机（修 C4/C5）**
   - 任务终态增加 `no_output` / `blocked`（与 `failed`/`cancelled` 并列）：`report.status` failed → 任务 failed；partial → `needs_review`；输出空串/`(empty)`/纯"未能核实"清单 → `no_output`（对照 hermes `usable_summary`、claw-code `finished_pending_report`、opencode `NO_TEXT`）；结构化输出 schema 校验不通过翻 `failed`（openclaw `swarm-collector`）。
   - 结算先落库再通知 conductor（opencode `subagent-report.ts` outbox、openclaw announce、deepseek-harness `notifySettlement`）。
   - 测试：t1 样式 `report(status=failed)` 必须使任务 `failed` 并触发级联。

8. **gate 失败语义 + 升级路径（修 A4/A5）**
   - 上游 failed/no_output → 下游默认不执行（cascade 已存在，靠 #7 接通），并向 conductor 注入"重规划 / 降级 / 请用户放权"提示；conductor 经 `ask_user_question` 请求最小权限变更（对照 hermes kanban typed block `dependency/needs_input/capability/transient` + `block_loop_detected`、失败熔断 `DEFAULT_FAILURE_LIMIT=2`；ZCode `escalate`）。
   - 计划级验证 FAIL 变 run 级状态，触发**有界**自动重试或暂停等用户确认（minimax goal verifier：PASS/FAIL/PARTIAL → met/not_met/inconclusive，相同缺口指纹累计 `notMetStreak` 达上限 `paused(no_progress)`；hermes review reopen）。

9. **事实账本可作废（修 B2）**
   - `orch_facts` 增 `verified/refuted` 状态与反驳通道：新事实与旧事实矛盾时自动标 `superseded/refuted` 并发 `facts.revised` 触发计划复核；scout 事实在 planner prompt 中标"未核实假设（confidence 0.6）——不得写成硬前提"。
   - 参考 hindsight：evidence 与 observation 分层、`invalidate_memory_units` 归档作废、`retract/retractions.py` 对"依据已删"的结论主动重刷、冲突按 `mentioned_at` 裁决并显式溯源；hermes `verification_evidence.py` 的 stale 判定。

10. **确定性前置探测（修 B5）**
    - 规划前用 1 步确定性探测（对用户消息提到的路径/会话工作区做 `os.access`/`list_dir`/`git rev-parse`）产出 `path_probe` 事实；失败才进"权限请求"分支（hermes kanban worker preflight、ZCode world.run）。

### P2 — 体验与清理

11. **上游产出注入增强（C3 修复后）**：改用 schema 校验过的结构化 `output`，按 `wrap_subagent_result` 标 untrusted，附产出时间与"可能过期需复核"提示（hermes `kanban_db_context.py`）。
12. **派发入参瘦身**：`dispatch_subagents` 可只传 `task_id` 引用计划（dispatcher 从 `plan_json` 读 goal），或拆批；入参大小告警，消除"JSON 过长被截断"。
13. **收尾清理与去重**：run 结束清理 `orch_scratch` 未声明交付物；清理失败给用户可点击动作而非被权限门拦住；conductor 在 collect 失败时先修正根因再重派，避免全量重做与双份报告。
14. **权限字段口径统一**：`permission_preset`/`permission_mode`/`permission_digest` 对齐；`review_verdict` 在任务卡可见。
15. **scout 记忆初始化一致性**：消除"记忆管理器未初始化"瞬时态（hindsight `initialize()` 生命周期 + 显式守卫；mem0 `get_memory_instance` 守卫）。

## 5. 涉及文件与模块

- `backend/core/legacy/agent.py`（async 工具执行，~2010-2030）
- `backend/tools/report_tool.py`、`read_spill_tool.py`、`subagent_tool.py`、`observe_tool.py`
- `backend/api/legacy_routes.py`（plan_items 构建 ~1244-1275，plan_json 落库 ~1480）
- `backend/orchestration/chat_dispatcher.py`（dispatch 计划权威 ~1734、`_upstream_results_block` ~2346、`_run_plan_verification`、`_stamp_review_verdict`、cascade）
- `backend/orchestration/planner.py`、`templates.py`、`plan_preflight.py`、`plan_freeze.py`、`plan_revisions.py`、`fact_ledger.py`、`fact_context.py`、`subagent_runner.py`、`subagent_settlement.py`、`review.py`、`task_review.py`、`cascade.py`
- `backend/agents/profiles.py`、`backend/orchestration/dispatchable_agent.py`
- `backend/tools/file_tool.py`、`backend/tools/agent_tool.py`、`backend/office/allowed_paths.py`、`backend/office/session_workspace.py`
- 前端：PlanCard（依赖/验证状态展示）、任务卡（review verdict 徽章）

## 6. 实施步骤（可独立验证的里程碑）

- [x] M0 复盘取证（本文件 §2/§3）
- [x] M1 async 工具执行统一 + `report`/`collect_subagents` 回归测试（#1）—— `tool_dispatch.py` 能力探测（execute_async / 协程 execute / awaitable），async 工具不进并行池；`test_async_tool_execution_wiring.py`
- [x] M2 计划依赖图映射修复 + `validate_plan_graph` 接入所有计划入口 + 历史数据迁移（#2）—— `plan_graph.py` + `plan_items.py`（blocked_by→tN 映射）、`update_plan` 422、dispatcher 读侧 coerce、`plan_freeze/plan_revisions/write_scope/orch_routes` 消费点归一；`test_plan_graph.py`
- [x] M3 conductor 覆盖计划走修订通道（#3）—— `dispatch_override.py`（冲突写回计划项 + run.plan.updated(action=override) + reason=dispatch_override + 聚合回执）；`_adjusted_plan_ids` 显式编辑保护；`test_dispatch_override.py`
- [x] M4 角色能力预检 + `code-analyst` 只读角色 + planner/template 修正（#4）—— `agents/code_analyst.py` + `capability_preflight.py`（planner 与 runner 双点改派）、prompt/模板改派；`test_capability_preflight.py`
- [x] M5 工区/路径 resolver 统一、scout 使用会话工区、allowed_paths 可行动报错（#5）—— `tools/path_resolver.py`、`ToolPolicy.writable_roots`、file/search 工具统一解析+校验、scout 绑会话工区、子代理「读工区/写 scratch」；`test_path_resolver_and_workspace_policy.py`
- [x] M6 会话工作区绑定校验 + 路径失配确认 + project 行校验（#6）—— `office/workspace_binding_guard.py`（消息点名声明的已存在目录失配 → 自动重绑 + project_registered 标记），multi 编排入口接入；`test_workspace_binding_guard.py`
- [x] M7 任务结算状态机（`no_output`/`failed`/`needs_review`）+ 级联接通 + 结构化输出校验（#7）—— `task_settlement.py`（report failed → failed；空产出 → `subagent_no_output`；schema 校验 → `subagent_output_schema_invalid`；partial 保持 done）；级联/重规划经既有 fail 路径收敛；`test_task_settlement.py`
- [x] M8 验证 FAIL → 有界重试/暂停 + gate 失败升级路径（#8）—— `review.apply_verification_streak` / `verification_escalation_note`（连续 FAIL 计数，达 2 次 → 停止重试并请用户确认指令块）；`test_verification_policy.py`
- [x] M9 事实账本 `verified/refuted` + 反驳触发计划复核 + scout 事实标注未核实（#9）—— `fact_validity.py`（成功工具事实入账即作废同 run/会话 scope 受阻类 active 事实）；planner scout 区块标注"未核实假设不得写成硬前提"；`test_fact_validity.py`
- [x] M10 确定性路径前置探测（#10）—— `path_probe.py`（无 LLM 探测消息路径+会话工区可读性）写入 `preflight_context.path_probe`；`test_path_probe.py`
- [~] M11 P2 项 —— 已做：上游产出注入增强（快照可过期提示 + `wrap_subagent_result` untrusted 包裹）；派发入参瘦身（`dispatch_subagents` required 收窄为 `task_id`，计划已有任务只传 task_id 复用计划 goal/agent，防长 goal 截断）；记忆初始化一致性（`memory_tool` 惰性回退全局 MemoryManager 单例，修 scout/agent 子代理"记忆管理器未初始化"）。留后续：run 收尾清理 orch_scratch、权限字段口径统一、任务卡 review_verdict 徽章（前端）。
- [x] 回归（核心场景已覆盖）：错误工区绑定（`test_workspace_binding_guard`）+ researcher 误派改派（`test_capability_preflight`）+ report failed → t1 failed → 下游级联未执行（`test_task_settlement` 集成用例）；conductor 经 `ask_user_question` 的端到端权限询问链路留作后续

## 7. 风险评估与依赖

- **风险**：`agent.py` async 特判改动影响所有工具调度（需覆盖并发池分支 `_run_one` 的同类同步调用）；文件工具沙箱统一可能破坏既有"READ 不做边界检查"行为与相关测试（同步更新测试与开关）；计划校验变严可能拒绝历史宽松计划（迁移脚本 + fail-open 警告回退）。
- **依赖**：M2 是 M7/M8 的前置（依赖图不修复则级联/上游注入仍死）；M5/M6 是 scout/编排共用同一工区的前提；参考实现只读调研，不引入外部依赖。
- **开放问题**：`code-analyst` 是扩 `researcher` 还是新建 profile（建议新建，避免破坏 researcher 的 web 定位）；`templates.py` 三阶段模板是否改为 `code-analyst → code-analyst → writer`。
