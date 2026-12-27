# 256 — 会话 0129a189 P0 批次：编排降级不静默 + 侦察路由 + 事实接地 + bash 超时契约

> 来源：会话 `0129a189-6665-48f0-bfdb-39c2db51ffdc`（"分析这个项目 /home/fz/project/sage，给出优化建议"）实测复盘的四维对标（参考 `/home/fz/project/agent`：hermes `kanban_decompose.py`、ZCode `workflow-failure-recovery.md`、opencode `system-prompt/meta.txt` / `shell.ts`、pi `tools/bash.ts`）。
> 交付：PR #4061（squash `75c6ebafc`，2026-12-27）；win7 同步 #4064（cherry-pick `5fcd669c9`，零冲突）。

## 1. 背景（实测链条）

该会话 mode 判 multi → 预检 84s（澄清 3 题已答 + scout 12 facts + 21 条入 `orch_facts`）→ `Planner.decompose_request` 只拆出 ≤1 任务 → `legacy_routes` 静默降级 single，预检产出全部丢弃（scout facts 只写 `messages.client_meta` 回显，`load_fact_context` 仅 plan_mode / dispatcher 调用），主 agent 23 步串行 bash 从零重挖；`research_router` 把纯路径请求（无代码关键词+标识符）误判 → web 后端跑了网络检索；最终报告凭记忆写出未核实事实（Chromium 98 / Electron「2022-04」）；step10 命令内 `timeout 180` > 外层默认 120 被硬杀，零部分输出、无操作提示、120s 白等。

## 2. 改动（4 个 P0）

### 2.1 侦察路由（`backend/orchestration/research_router.py`）
- 新增 `_LOCAL_PATH_RE`：消息含本地路径（POSIX `/…`、`~/…`、Windows `C:\…`）即判 `code` 后端（academic 仍优先；URL `://` 不命中；冒号分隔符要求前一位非字母数字 → `file:/tmp`、`s3:/bucket` 等 URI scheme 不误判）。

### 2.2 降级上下文（新 `backend/orchestration/downgrade_context.py`）
- `build_decompose_retry_context`：预检 context 拷贝 + `decompose_feedback`（「2–{MAX_PLAN_TASKS} 个可独立子任务」粒度约束；经 planner 的「其他上下文」JSON 渲染，不新增 planner 代码行——800 行棘轮 0 slack）。
- `build_downgrade_fact_block`：预检产出 → 尾部注入块（≤6000 字截断）。小节：用户澄清结论（可信）/ 侦察事实（取 `scout_facts` 原文 > `sections` 渲染，包 `<subagent_result trust="untrusted_data">` 围栏 + 关闭标签转义）/ 事实账本 `fact_context`（与侦察正文行级去重后并留）/ 未检查范围（与原文行级去重）。
- `retry_single_task_decomposition`：带反馈重试一次拆解（run_planning_stage 事件照常）；异常/空 plan 返回 `None`（fail-open，不覆盖原 plan_tasks）。
- `apply_downgrade_facts`：构建块 + `logger.info` + `emit_plan_progress(stage=decompose, status=skipped, kind=skip_reason, text="拆解仅 N 个任务，编排降级为单智能体执行（已注入/未注入）")`；构建异常仍推进度事件（不静默）。

### 2.3 legacy_routes 接线（`backend/api/legacy_routes.py`）
- multi 分支入口捕获 `preflight_has_output = bool(preflight_context)`（预检 None→`{}` 后 `path_probe`/`session_references` 恒写入，不能用 dict 真值判断）。
- 拆解 ≤1 任务且 `mode == "multi"` 且 `preflight_has_output` → 带反馈重试一次；仍 ≤1 → 降级 single 时把事实块并入 `_plan_fact_tail`（→ `dynamic_context_parts` → trailing_system 进主 agent 上下文，不破前缀缓存）并推降级进度事件。

### 2.4 事实接地（`backend/chat/specialist_prompt_composer.py`）
- `_GROUNDING_PROMPT`（`## 证据与事实接地`，安全规则之后、专家身份之前）：版本号/日期/数量/配置默认值断言必须来自本轮工具输出或注入的侦察事实/事实账本，否则标注「未核实」；引用代码位置用 `path:line`；侦察事实与实测冲突以实测为准。

### 2.5 bash 超时契约（`backend/tools/bash_tool.py` + `backend/core/legacy/tool_error_envelope.py` + `agent.py`）
- `extend_timeout_for_inner_timeout(command, timeout, max_timeout)`：命令内 `timeout [OPTIONS] N CMD` 的 N（N+5s 宽限）超过外层超时 → 外层抬到 `min(N+5, timeout_max)`（只抬不降）；仅 `timeout=None`（默认）路径调用，显式参数不被覆盖。解析：先剔除引号段（`grep "timeout 900"` 不误抬）；仅命令位（行首/换行/; & | ( 之后）；支持 s/m/h/d 单位与 `-s/-k` 选项参数。
- `_run_foreground` 超时分支：kill 后读已捕获部分输出（`read_capped_output`）→ `content`（`timed_out/exit_code/stdout/stderr/duration_seconds/truncated`）+ 可操作 hint（`timeout` 参数上限 / `run_in_background=true` / 内层 timeout 放宽规则）+ `display`（summary=`timeout after Ns`）+ `error_info` 保持 `{"code":"timeout","retryable":True}`；schema description 同步说明自动放宽语义。
- `core/legacy/tool_error_envelope.py::build_typed_error_envelope`（从 `agent.run_loop` 抽出守 5331 行棘轮）：`error_info.code == "timeout"` 且 `content.timed_out` 时，失败信封顶层提升 `stdout/stderr/exit_code/truncated`（对齐前端 `buildShellEvidence`）+ 完整 `content` + `display`；其余失败/成功路径形状不变。

## 3. 测试与门禁

- 新增：`test_downgrade_context.py`、`test_specialist_prompt_grounding.py`、`test_chat_orchestration_downgrade.py`（重试成功 / 降级注入+事件 / 预检无产出不重试不注入 / 拆解异常不重试 / helper 锚点）；扩展 `test_research_router.py`、`test_bash_tool.py`、`test_tool_display_envelope.py`。
- 回归：目标 13 套 139 passed；`test_agent_*.py` 全量 500 passed。
- 门禁：architecture-check（legacy_routes 3906/3908、agent.py 5318/5331）、check_py38_compat 0 violations、silent-exception 39/39、ruff 全绿。

## 4. 未做（P1/P2 backlog）

工具面瘦身（hermes deferral / ZCode tool-search）、工具结果 50KB+落盘游标 + 冷缓存 prune、`session_search` 复用历史结论、上下文看板 / 缓存 miss 归因、skills 名录预算、lsp 工具、readFileState 守卫、`sessions.total_tokens` 账目接线、"同请求→编排生效" E2E 回归。
