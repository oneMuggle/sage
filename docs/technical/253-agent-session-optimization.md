# Agent 会话能力优化（M1–M10：确认流 / 附件可寻址 / 子代理超时 / 续接摘要 / 延迟工具组）

> 2026-12-25 新增。源于真实会话 `ba560f66-2408-4e97-addb-32797e2f2d5d`
> （「百年孤独正版获取」，216 次 LLM 调用 / 21.7M prompt tokens / 139 工具
> 35.6k schema tokens）的复盘；对标 `/home/fz/project/agent` 的
> hermes-agent / openclaw / claw-code / opencode / pi 参考实现。
> 三轮交付：#4016（M1–M5 `4cefb3d5d`）、#4019（M6–M9 `564b1272d`）、
> #4026（M10 `3ed2bd66e`）。

## 一、复盘发现的缺口

| 现象（会话实证） | 根因 |
| --- | --- |
| `web_fetch` 返回 `needs_confirmation` 后回合只能结束等用户点右栏确认，两张确认单整晚无人裁决 | HTTP 站点闸门只把「需确认」渲染为工具错误：无等待、无超时、无恢复；`resolve` 只 grant + set_state，不重放挂起的调用 |
| 「本次会话允许」实际是进程级全局放行，和 browser 通道授权对不上 | `web_tool.py` / `download_tool.py` 调 `gate_http_url(url, session_id="")` 硬编码空串，会话键为 `""` |
| `researcher` 子代理 300s 超时零结果（本机历史已复发）；`orch_plan_tasks` 留 `created` 孤儿行（全库 199 条） | 超时取消即丢全部进展；`task_registry.mark_running` 从未调用 → `mark_failed/completed` 静默失败；子代理白名单含需人工确认的出网工具但无人可确认 |
| 粘贴 59,928 字文本后模型用 **91 次 `cat >> … <<EOF`** 把全文重吐出来写盘 | `<attached_document>` 无可读路径；附件正文只作当轮 dynamic_context 注入，下一轮（「继续」）即消失 |
| microcompact 清空旧工具结果后，4 个「继续」回合反复重发现工作区（`cat build_docx.py` 3 次、`find /home/fz` 7 次） | `[旧工具结果已清除]` 哨兵无 spill 指针；跨回合无续接摘要（已完成 todo 也不注入） |
| 207/215 次工具调用是 bash，`write_file/edit_file/apply_patch` 0 次 | 工具描述无「文件编辑优先专用工具」引导 |
| 每请求 ~35.6k tokens 工具 schema（约 prompt 的 1/3），其中 `office_*` 15.2k + `design_*` 1.1k 占 46% | 重型工具组对普通会话无差别注入 |

## 二、M1–M5（#4016）：确认流 / 附件 / 子代理 / spill / 工具描述

### M1 HTTP 出网确认流（`backend/tools/http_site_gate.py` + `backend/services/browser_safety.py`）

- **会话归属**：`gate_http_url` 的 `session_id` 缺省回落
  `current_tool_context().session_id`（`web_tool` / `download_tool` 不再传空串）——
  修「会话级授权 = 进程级全局放行」。
- **等待原语**：`ConfirmationRegistry` 新增 `wait_for_decision(id, timeout)` /
  `find_pending(kind, domain, conversation_id, session_id)`；`create` 登记
  Event，`resolve` 记录裁决（留存 `DECISION_RETENTION_SECONDS=60s`）并锁外置位；
  `_purge` / `reset_session` / `clear` 唤醒并清理等待方。
- **等待窗口**：待确认后最多等 `SAGE_HTTP_GATE_WAIT_SECONDS`（默认 45s；0 关闭；
  仅在有对话上下文时生效）——窗口内裁决 `session/always` → 当次调用直接继续，
  `deny` → `site_denied`，超时保持原 `needs_confirmation: <id>`（pending 保留，
  稍后裁决仍生效）。同对话同域的并行调用 coalesce 复用同一张确认单。
- **子代理无人值守**：`current_subagent_depth() > 0` 时不建挂起确认单，直接返回
  `subagent_confirm_required`（指引回主对话发起），不再拖到 300s 超时。
- 单测：`test_http_site_gate.py`（+13）、`test_browser_safety.py`（+5）。

### M2 附件可寻址（`backend/chat/attachment_manifest.py` + `legacy_routes` + `media_store`）

- `<attached_document>` 增 `path=`（media store 原始文件绝对路径）。
- 新模块 `attachment_manifest.build_session_attachment_block`：每轮注入跨轮常驻
  `<session_attachments>` 清单（最近 10 条、≤1200 字符；条目 =
  `- 文件名 id=… chars=… path=…`），模型可 `read_file(path, offset, limit)`
  分页回读原文，不必重抄。开关 `SAGE_SESSION_ATTACHMENTS=0`；fail-open。
- `MediaStore.resolve_path(media_id)`（不读内容的轻量路径解析）；
  `context_sources.SOURCE_MARKERS` 把 `<session_attachments>` 归入 attachments 组。
- 单测：`test_attachment_manifest.py`（8 例）。

### M3 子代理超时部分进展 / 状态修复 / 深度置位（`backend/tools/agent_tool.py`）

- **孤儿行修复**：`execute` / `execute_async` 建 task 后补
  `task_registry.mark_running` —— 此前 `mark_failed/mark_completed` 因状态仍
  CREATED 抛 ValueError 被吞，`orch_plan_tasks` 留 199 条 `created` 孤儿。
- **超时部分进展**：`trace = {iterations, tools, last_error}` 随事件循环记录
  （`_record_subagent_trace`）；超时错误文案与 `content.partial` 带「已执行 N 步；
  最近工具：…；最后错误：…。可缩小任务重试，或用 background=true 改为后台执行」。
- **`_run_subagent_async` 置位 `enter_subagent_depth`**（此前恒 0，嵌套派生守卫
  与 M1 的无人值守判定都失效）。

### M4 microcompact 清空前 spill（`backend/core/legacy/context_microcompact.py` + `context_pipeline`）

- `micro_compact(..., session_id=…)`：清空白名单旧结果前先落 `SpillStore`，哨兵
  改为 `[旧工具结果已清除，完整内容见 spill://…（可用 read_spill 分页读回）]`；
  保存失败回退裸 `CLEARED_SENTINEL`（不传 session_id 时输出逐字节不变）。
- 新增前缀常量 `CLEARED_SENTINEL_PREFIX`，`_clearable_indexes` / `_clear_plan` /
  去重判定改 `startswith`。`context_pipeline._layer_microcompact` 传 `session_id`。

### M5 工具描述引导（`file_tool.py` / `edit_tool.py`）

- `write_file`：「写入整文件或大段文本时优先使用本工具（append=true 追加），不要
  用 bash 的 cat > file <<EOF 重定向」；`edit_file`：「小范围精确修改优先用本
  工具，不要写临时 python 脚本做替换」。

## 三、M6–M9（#4019）：续接摘要 / 已完成 todo / office 提示 / 超时转后台

### M6 会话续接摘要（新 `backend/chat/resume_digest.py`）

- `capture_run_state(session_id)` 必须在 `legacy_routes` 调
  `update_run_status("running")`（会清 `last_error`）**之前**调用：上一轮
  `failed` 且有 `last_error`（含「应用重启，运行中断」）→ 返回终态，否 None。
- `build_resume_digest(session_id, run_state)`：从最近 60 条消息提取用户最近
  指令（截 80 字）、最近修改文件（write_file/edit_file/apply_patch 的
  `path`/`file_path`，去重取最近 6 个）、已执行步数（仅中断时）；**强信号门控**
  （仅中断/失败 或 最近写过文件才产出，普通问答零噪声）；总长 ≤ 800 字符。
- 渲染 `<resume-digest>` 尾部块（归 other_dynamic 分账）。开关
  `SAGE_RESUME_DIGEST=0`；fail-open。单测 `test_resume_digest.py`（9 例）。

### M7 已完成 todo 摘要（`backend/chat/todo_context.py`）

- `build_completed_block(todos)` → `<completed-todos>`：已完成 N 项（按完成顺序，
  最近 8 项、每条截 60 字）+「如用户说「继续」，从最后完成项之后接着做，并先复核
  已完成产出」；`build_todo_context` 改为合并 `<current-todos>`（pending/
  in_progress，原语义不变）与 `<completed-todos>` 两块。单测 +5。

### M8 `office_read` 错误可操作（`backend/tools/office_tool.py`）

- `document_not_found` 文案附「请先调用 office_list 获取当前会话可用的 doc_id
  后重试，不要传猜测的占位值」；未知 doc 与 stale 绑定共用同一文案（既有
  「不可区分」安全语义保持）。

### M9 子代理超时自动转后台（`agent_tool.py` + `agent_background.py`）

- `execute_async` 由 `asyncio.wait_for` 改为 `ensure_future + asyncio.wait(timeout)`：
  - `done` → 原路径；外层被取消（Stop）→ `task.cancel()` 后重抛；
  - 超时 → `agent_background.adopt_timed_out_task(...)`：
    - 可转入（非闲时轮、有活跃流且可解析主 agent、每 stream 配额未满）→
      **不取消**，登记 `_BACKGROUND_TASKS` + 计数，返回
      `ToolResult(success, content={status: "running", adopted_from_timeout: true,
      handle_id, lane_id, partial, message})`；任务完成后经 done-callback：
      `finalize(answer, error)`（lane/task 终态 + 合成事件）→ write-ahead 交付
      账本 → 「【后台子代理完成/失败/已取消】」通知注入主 agent 下一迭代边界；
    - 不可转入 → `task.cancel()` + `await sub_task`（等取消收口）后抛
      `TimeoutError` 走原「取消 + lane FAILED」路径（无流测试/离线行为不变）。
- lane/task/emitter 终态收尾抽为局部 `_finalize_run` 正常/后台共用。不注册
  JobRegistry（任务已在进行中）——已知差异。单测 +2。

## 四、M10（#4026）：重型工具组延迟加载

**实测**：默认注册表 139 工具 / 35,643 tokens，其中 `office_*`（44 个，15,223）
与 `design_*`（6 个，1,132）占 46%。默认延迟这两组后 eager 面 = **89 工具 /
19,288 tokens（−16,355 ≈ −46%/请求）**。

### 4.1 组定义与管理（新 `backend/tools/tool_groups.py`）

- `TOOL_GROUPS`：`office`（office_core/pdf/template/analysis/journal/quality 6 个
  bundle）、`design`（design bundle）、`browser`（browser bundle，**默认 eager**，
  可经 env 启用延迟）；每组带描述、`tool_prefixes`（工具名反查）与保守
  `keyword_pattern`（office：`.docx/.xlsx/.pptx/.pdf`、`\bword\b/\bexcel\b/
  \bpowerpoint\b`、幻灯片、演示文稿、office_* 等；design：`design_*`、网页版
  幻灯片、landing page、原型设计；browser：浏览器、browser_）。
- `resolve_deferred_groups()`：`SAGE_DEFERRED_TOOL_GROUPS` 覆盖 > 默认
  `("office","design")`；`none`/空 = 关闭延迟（回全量 eager，一键回滚）；未知
  组名 warning 忽略。
- `DeferredToolGroupManager` 挂 `registry.deferred_tool_groups`：`load(group)`
  幂等补装（`install_bundles(ctx, bundles, strict=False)` 进同一注册表，
  status ∈ loaded/already_loaded/failed/unknown）；`available_groups` /
  `loaded_groups`。
- 会话级持久化：`sessions.metadata.tool_groups`（JSON 列表；`record_session_group(s)`
  去重合并；`get_session_groups` 过滤非法值）——新回合重放，工具面跨轮稳定
  （prompt 前缀缓存不抖动），后端重启不丢。
- `activate_chat_deferred_groups(registry, session_id, *, text, tool_names,
  office_scope)`：chat 装配层统一入口，候选顺序 = 会话持久化组 → `tool_names`
  反查 → `office_scope` → 用户消息关键词；只持久化本轮真正新激活的组；fail-open。

### 4.2 安装期拆分（`tool_bundles.install_default_bundles`）

`select_bundle_objects(harness)` 后按 `resolve_deferred_groups()` 把延迟组
bundle 从 eager 列表剔除；「组 → bundle 对象」映射挂 manager；无延迟组（env
关闭 / harness 已排除全部）→ `deferred_tool_groups=None`，行为逐字节同历史。

### 4.3 元工具 `load_tool_group`（新 `backend/tools/tool_group_tool.py`）

- schema：`group`（enum=可用延迟组），description 列各组一句话说明并指引
  「用户任务需要时先调用本工具加载，成功后的工具从下一步起可用」；
  `risk = RiskClass.READ`（被加载的写工具各自照常过逐工具门禁）。
- execute：`manager.load(group)` → 持久化 → 返回
  `{group, status, loaded: [...], count, message}`。
- 注册：`register_all_tools` 存在延迟组时追加注册（排末尾）；
  `domain/tool_names.py` 新增 `TOOL_GROUP_TOOLS = ("load_tool_group",)` 并入
  `ALL_BUILTIN_TOOL_NAMES`；`tools/permissions.py` `TOOL_CAPABILITIES` 登记 READ；
  `profiles._PRIMARY_SEED_TOOLS` 末尾补 `"load_tool_group"`（存量 DB 经差集兜底
  自动补齐）。

### 4.4 自动激活信号（避免模型「看不到工具」）

| 信号 | 位置 |
| --- | --- |
| 会话持久化组重放 | `activate_chat_deferred_groups`（全入口共用） |
| `@office` 文档授权（`office_doc_scope` 非空 → office） | `legacy_routes` agent 构造后 |
| 用户消息关键词 | 同上 + `run_loop` 入口兜底（直接 `run_loop` 的调用方/测试） |
| R38 技能自动激活的 `allowed-tools` 反查 | `legacy_routes` R38 块 / `chat_service` 2.6 后（`InprocSkillAdapter.allowed_tools_for`） |
| 非主助手专家 profile 白名单反查 | `SageAgent.__init__`（**`agent_id == "primary"` 跳过**——primary 白名单是全量厨房清单，不代表本轮需要；primary 走信号 + 显式加载） |
| 模型显式 `load_tool_group` | 元工具（加载即持久化） |

hex 路径：`InprocToolAdapter.activate_deferred_groups` + `ChatService._run_turn_inner`
在 `_build_llm_tools` 快照前调用（会话持久化组 + 技能 allowed-tools + 文本）。

## 五、开关与回滚

| 开关 | 默认 | 作用 |
| --- | --- | --- |
| `SAGE_HTTP_GATE_WAIT_SECONDS` | 45 | HTTP 出网确认等待窗口秒数；0 关闭（同步返回 needs_confirmation） |
| `SAGE_SESSION_ATTACHMENTS` | 1 | `0` 关闭 `<session_attachments>` 清单注入 |
| `SAGE_RESUME_DIGEST` | 1 | `0` 关闭 `<resume-digest>` 注入 |
| `SAGE_DEFERRED_TOOL_GROUPS` | `office,design` | 延迟组列表；`none` 一键回全量 eager |

## 六、已知差异与后续

- **hex `ChatService._build_llm_tools` 是循环外一次性快照**：hex 路径下
  `load_tool_group` 的加载在下一轮才反映到工具面；legacy `/chat/stream`（桌面
  生产路径）run_loop 每迭代重拉 schema，同轮生效。后续如需 hex 同轮生效，需把
  `_build_llm_tools` 挪进循环或加注册表版本号缓存失效。
- `adopt_timed_out_task` 不注册 JobRegistry（任务已在进行中，
  `register(starter=…)` 语义不匹配）；句柄（`_BACKGROUND_TASKS`）与交付账本
  仍可观测。
- `browser` 组可按同一机制延迟（`SAGE_DEFERRED_TOOL_GROUPS=office,design,browser`），
  默认保持 eager（右栏浏览器面板与 literature-research 等技能直接引用 browser_*）。
- 测试与守卫：新增 `test_tool_groups.py`（11 例）/ `test_resume_digest.py`（9）/
  `test_attachment_manifest.py`（8）等；`test_tool_bundles_parity.py` 的 autouse
  fixture 固定 `SAGE_DEFERRED_TOOL_GROUPS=none` 保持全量黄金快照，并新增 M10
  三例（默认延迟快照 / install report / env 关闭还原）；`test_tool_names.py` /
  `test_risk.py` / 运营 office 集成测试在 `register_all_tools` 后补装延迟组再断言。
