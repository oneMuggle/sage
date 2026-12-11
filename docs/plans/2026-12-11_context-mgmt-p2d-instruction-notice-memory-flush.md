# 上下文管理 P2-D：通用公告底座 + 项目指令冻结 / 压缩前记忆落盘

> 第三轮 8 项目对标（`/home/fz/project/agent`）P1 剩余项的第二批。前序批次：
> P0（缓存保真）、P1-A（摘要保真/鲁棒）、P1-B（溢出经济学）、P2-A（暖缓存）、
> P2-B（证据化缓存时钟/候选阶梯）、P2-C（surface 账本第一步）。

## 背景与目标

第三轮对标结论中尚有三项未落地：通用增量公告、压缩前 memory flush、工具目录
按需披露。本批实施前两项；第三项经调研后**本批不做**，理由见「范围决定」。

### 目标 1：通用公告底座 + 项目指令冻结窗口（对标 minimax/ZCode）

现状：项目指令文件（SAGE.md/CLAUDE.md/AGENTS.md + `~/.sage/SAGE.md`，经
`project_context_cascade` 渲染）位于**头部 system**，且**每轮重新渲染**。
用户在会话中编辑任一级指令文件 → 头部前缀逐字节变化 → Anthropic/OpenAI 系
prompt cache 整段失效（Anthropic 缓存顺序 tools → system → messages）。

P1-7 已为技能目录建立了「窗口内冻结 + 尾部偏差公告」模式
（`backend/chat/skill_catalog_window.py`）。本批将其泛化并应用到项目指令：

- **头部**：指令块在「会话首轮 → 下一次 LLM 压缩」窗口内逐字节冻结；
- **尾部**：窗口内文件实际变化以 `<project-instructions-update>` 公告陈述
  （含变化文件的新内容，截断到上限），并声明取代系统提示中的旧版本；
- **重冻**：LLM 压缩（`SUMMARY`/`PREPARED` COMMITTED）后窗口结束，下一轮
  重新冻结，新内容并入头部；`MECHANICAL` 不结束（与技能窗口一致）。
- 作用域键 = 归一化 workspace 路径：切换工作区视为新窗口（防止跨工作区
  沿用旧指令）。

注意与 minimax/ZCode 的形态差异：sage 的尾部 system 是**每轮临时装配、
不进历史**（`build_request_messages(trailing_system=...)`），因此纯 delta
公告不安全 —— 模型下一轮拿不到上一轮公告。正确形态是「头部冻结基线 +
尾部每轮重算完整偏差」，与 P1-7 技能窗口同构。

### 目标 2：压缩前记忆落盘（memory flush，对标 ZCode/minimax）

现状：LLM 历史压缩（`_persist_compaction`）只把摘要作为续接消息落库，
压缩后的摘要之外的信息（决策、路径、待办）只以摘要正文存在；一旦后续
再次压缩或话题切换，细节继续有损。记忆系统（episodic/semantic）是压缩
替换范围之外的持久层，每轮在压缩之后重新注入（legacy：压缩 →
`get_context_with_hits()` 注入尾部；hex：每轮 `retrieve()`）。

做法：压缩成功落盘后，把摘要的结构化小节（决策 / 涉及文件与代码 /
关键事实 / 待办事项）拆分为少量 episodic 记忆写入（`source=compaction_flush`
标记），fail-open、去重、受 autoMemory 开关与临时聊天（memory_mode=off）
门控、写入前凭证脱敏 + 记忆安全扫描。

## 范围决定（工具目录按需披露 → 本批不做）

调研（3 个并行只读代理 + 亲自核验）结论：

1. sage primary 工具声明约 **26.4k tokens**（80 个工具），恰在 minimax
   自动延迟阈值（27.5k）以下；仅 Office 上下文打开时到 35.2k。
2. 完整按需披露需要「窗口 + 目录 + tool_search + 权限同源过滤 + 缓存
   稳定性设计」，且 sage 工具声明变化本就破坏前缀缓存（P1-7 明确不冻结
   工具，工具可用性必须真实）。收益与风险不匹配本批。
3. `office_create`（~6.5k tokens）+ `office_update`（~1.6k tokens）两个
   超大 schema 是更集中的成本来源，但瘦身会牺牲工具的键位发现能力，
   属于工具设计工作流（后续单独评估），不在本批做。

本批完成后另立跟进项（未开始）：v8 投影消费 surface_op、工具声明成本
（瘦身/按需披露）、cache clock→warmer。

## 技术方案

### A. 通用公告底座

新增 `backend/chat/announcement_render.py`：从 `skill_catalog_window.py`
抽出可复用的纯函数（**行为不变**）：

- `strip_controls(text)` —— C0 + DEL 控制字符过滤；
- `first_line(text)` —— 首行提取；
- `escape_author_text(text)` —— 全角化 `<` `>` `&` 与反引号；
- `clip(text, max_chars)` —— 省略号截断；
- `neutralize_literals(text, literals)` —— 中性化会提前闭合/打开公告标签的
  字面量（全角化首字符），用于指令内容（指令是可信文本，不做全量转义）。

`skill_catalog_window.py` 改为从新模块导入并以模块级别名保留
`_strip_controls` / `_first_line` / `_escape_author_text` / `_clip`，
现有测试与调用零改动。

### B. 项目指令冻结窗口

新增 `backend/chat/instruction_window.py`（仿 `skill_catalog_window`）：

- `InstructionEntry(path, source, content, truncated)`；
- `instructions_from_cascade(cascade) -> List[InstructionEntry]`：级联路径取
  `global_entries + 各层 entries`；fallback（`ProjectContext`）取
  `fallback.entries`；
- `FrozenInstructions(entries, block)`；
- `compute_instruction_deviation(frozen, live) -> List[InstructionDeviation]`：
  按 path 对齐；`changed`（内容/source 变）、`added`、`removed`；
- `render_instruction_notice(deviation) -> str`：
  - 外层 `<project-instructions-update>` 包内层 `<system-reminder>`
    （与技能公告同嵌套顺序，兼容 `context_sources` 区间解析）；
  - 分节「已更新 / 新增 / 已移除」；更新/新增附新内容，单文件截断
    700 字符，总数上限 6 个文件；公告硬上限 2400 字符，超限先丢正文
    再退化为路径骨架；无偏差返回空串；
  - 声明「本公告取代此前所有指令更新公告；未提及的文件与系统提示一致」。
- `InstructionWindows`：线程安全、有界 LRU（512 会话、128 字符键上限，
  超长键不缓存），`freeze(session_id, entries, block, scope_key)` /
  `peek` / `end` / `clear`；语义仿技能窗口：
  - 无会话键 / 超长键 → 原样返回 live（不缓存）；
  - 已有窗口且作用域键一致 → 返回冻结快照（头部字节不变）；
  - 作用域键变化（切换工作区）→ 以 live 重冻；
  - 无窗口 → 建基线。
- 单例 `instruction_windows()` / `reset_instruction_windows()`。

接线 `backend/api/legacy_routes.py` M6 块（约 1538-1557）：

- `discover_project_context_cascade(path)` 后：
  - `live_entries = instructions_from_cascade(cascade)`；
  - `frozen = instruction_windows().freeze(session_id, live_entries,
    cascade.render(), scope_key=normcase(realpath(workspace_path)))`；
  - 头部追加 `frozen.block`；
  - `render_instruction_notice(compute_instruction_deviation(frozen.entries,
    live_entries))` → 暂存到 `m6_instruction_notice`，在
    `dynamic_context_parts` 建立后并入尾部（与 M3 尾部块同处）。
- 全部 fail-open：任何异常退回既有行为（直接渲染 live 块）。

窗口结束钩子 `backend/chat/compaction_events.py`：`_end_skill_freeze_window`
改为 `_end_freeze_windows`，同时结束技能窗口与指令窗口；条件不变
（COMMITTED + SUMMARY/PREPARED）。

来源登记 `backend/chat/context_sources.py`：
`("instructions_notice", "<project-instructions-update>",
"</project-instructions-update>")`，`SOURCE_ORDER` 紧随 `skill_notice`；
`context_budget.TRIM_ORDER` **不加入**（自带硬上限，避免截断破坏闭合标签）。
前端 `ContextMeter` 增加标签（`instructions_notice: '项目指令更新'`），
`usageApi.ts` 来源注释补充。

### C. 压缩前记忆落盘

新增 `backend/chat/compaction_memory_flush.py`（纯函数 + 薄写入层）：

- `FLUSH_SECTIONS = ("决策", "涉及文件与代码", "关键事实", "待办事项")`；
  跳过「上次摘要」「目标」「错误与修复」「当前状态与下一步」（前者防
  「摘要的摘要」递归，后三者会话局部或已由续接摘要承载）。
- `parse_summary_sections(text) -> Dict[str, str]`：按 `## <小节>` 切分。
- `build_flush_facts(summary) -> List[Tuple[str, str]]`：
  - 每节 `redact_secrets`（复用 P0 `credential_redaction`）→ 去首尾空白
    → 跳过空值与占位（`无` / `（无）` / `-` / `暂无`）；
  - 单条截断 600 字符，最多 4 条，跨节去重。
- `flush_compaction_summary(session_id, summary, *, memory_manager=None,
  agent_id=None, enabled=True) -> int`：
  - `enabled=False` 或 `app_settings.autoMemory=False` → 0；
  - 每条 `get_scanner().scan_write()` 严格扫描，blocked 即跳过；
  - `memorize_with_conflict_check(content=..., memory_type="episodic",
    importance=7, tags=["compaction_flush"],
    metadata={"source": "compaction_flush", "section": ..., "session_id": ...},
    session_id=session_id, agent_id=agent_id, title="压缩摘要 · <小节>")`；
    冲突消解天然去重（NOOP），避免多次压缩重复写入；
  - 任何异常只 warning，绝不外抛。

接线 `backend/api/chat_session_lifecycle.py`：

- `_persist_compaction(..., flush_memory: bool = True)`：`replace_prefix_
  with_continuation` 提交成功后（prepared 重置附近）调用
  `flush_compaction_summary(session_id, str(summary["content"]))`；
  注意用**未拼接 running_work_note 的原始摘要**。
- `_maybe_auto_compact_session(..., flush_memory: bool = True)` 透传到
  `_persist_compaction`。
- `backend/api/legacy_routes.py` 自动压缩调用处传
  `flush_memory=not memory_off`（临时聊天不写记忆）；
- 手动压缩 API（`legacy_session_routes.compact_session`）保持默认 True。

## 涉及文件

新增：

- `backend/chat/announcement_render.py`
- `backend/chat/instruction_window.py`
- `backend/chat/compaction_memory_flush.py`
- `backend/tests/unit/chat/test_instruction_window.py`
- `backend/tests/unit/chat/test_compaction_memory_flush.py`
- `backend/tests/integration/test_instruction_window_wiring.py`

修改：

- `backend/chat/skill_catalog_window.py`（抽函数，行为不变）
- `backend/chat/compaction_events.py`（结束指令窗口）
- `backend/api/legacy_routes.py`（M6 冻结 + 尾部公告 + flush 开关透传）
- `backend/api/chat_session_lifecycle.py`（`flush_memory` 参数 + 调用）
- `backend/chat/context_sources.py`（来源登记）
- `backend/tests/integration/test_chat_auto_compaction.py`（flush 断言）
- `src/widgets/chat/ContextMeter.tsx`、`src/shared/api/usageApi.ts`（来源标签）
- `architecture-baseline.json`（legacy_routes 行数棘轮）
- `docs/technical/185-context-management-optimization.md`（§8.14）

## 实施步骤

### 任务 1：公告渲染底座抽取（行为不变）

- [x] 新增 `announcement_render.py`（strip/first_line/escape/clip/neutralize）
- [x] `skill_catalog_window.py` 改导入 + 别名；跑原有
      `test_skill_catalog_window.py` 全绿（必须逐字节不变）
- [x] commit：`refactor(chat): 抽取公告渲染底座（announcement_render）`

### 任务 2：指令冻结窗口模块（TDD）

- [x] 先写 `test_instruction_window.py`（entries_from_cascade / 冻结稳定性 /
      作用域切换 / 无会话键 / LRU / 偏差计算 / 公告渲染上限与截断 / 空偏差）
- [x] 实现 `instruction_window.py`，单元测试全绿
- [x] commit：`feat(context): 项目指令冻结窗口 + 指令偏差公告渲染（P2-D）`

### 任务 3：接线 legacy /chat/stream（TDD）

- [x] 集成测试 `test_instruction_window_wiring.py`：两轮之间修改工作区
      SAGE.md → 头部逐字节冻结、尾部 `<project-instructions-update>` 含新
      内容、用户消息不改写；`safe_record_compaction_event(COMMITTED SUMMARY)`
      后重冻、公告消失；作用域切换（换 workspace_path）重冻
- [x] 接线 M6 块 + `dynamic_context_parts` 尾部 + `compaction_events`
      窗口结束 + `context_sources` 登记 + 前端标签
- [x] 集成测试全绿；相关既有集成测试（skill wiring / prefix stability）不红
- [x] commit：`feat(context): 指令冻结窗口接线 + 尾部增量公告（P2-D）`

### 任务 4：压缩前记忆落盘（TDD）

- [x] 先写 `test_compaction_memory_flush.py`（小节解析 / 占位跳过 / 脱敏 /
      截断 / 上限 / autoMemory 关 / 扫描 blocked / 冲突 NOOP / 异常吞掉）
- [x] 实现 `compaction_memory_flush.py`
- [x] `_persist_compaction` + `_maybe_auto_compact_session` 接线，透传
      `flush_memory`；legacy 自动压缩传 `not memory_off`
- [x] 扩展 `test_chat_auto_compaction.py`：压缩后 episodic 出现
      `source=compaction_flush` 行；`memory_mode=off` 时不写
- [x] 全部相关测试绿
- [x] commit：`feat(context): 压缩前记忆落盘——摘要结构化小节写 episodic（P2-D）`

### 任务 5：门禁 + 文档 + 收尾

- [x] ruff 全量；`check_py38_compat.py` 0 违规
- [x] 架构棘轮：`legacy_routes.py` 按实际行数更新 baseline
      （`chat_session_lifecycle` 经配套拆分回到 751 行，无需基线）
- [x] 定向 + 宽口径回归（`-k context|compact|instruction|skill` 2301 passed）
- [x] 技术文档 §185 增加 §8.14；计划勾选
- [ ] commit + push + PR（main）→ CI 绿 → 合并
- [ ] win7 cherry-pick + py38 环境回归 + PR → CI 绿 → 合并
- [ ] 归档计划删除（双分支 docs PR）+ worktree/分支清理 + 记忆更新

## 测试计划

- 单元：窗口冻结/作用域/LRU/偏差/公告渲染（含 2400 字符硬上限降级路径）；
  记忆落盘的解析、门控、扫描、去重、异常路径。
- 集成：真实 `/chat/stream` 驱动（仿 `test_skill_catalog_wiring.py`），
  patch `get_workspace_binding` + 临时目录真实 SAGE.md 文件；断言头部
  system 字节稳定、尾部分块结构、压缩事件后重冻。
- 回归：`test_skill_catalog_wiring.py`、`test_prefix_stability.py`、
  `test_chat_auto_compaction.py`、`test_session_compact_api.py`、
  `test_compaction_support_row_shape.py`、记忆相关既有测试。

## 风险评估与依赖

- **指令冻结的时效性**：窗口内编辑 SAGE.md 不进入头部，模型以尾部公告
  为准；下次 LLM 压缩后并入头部。这是 minimax/ZCode 同款取舍，用公告
  携带完整新内容（截断）弥补。开关兜底：所有异常退回不冻结。
- **缓存收益前提**：只冻结头部指令块；尾部分块（环境/日期/Git/约束/
  资料/公告）本就在缓存前缀之后，不受影响。
- **flush 幻觉/膨胀**：只取摘要结构化小节、单条 600 字符、每压缩 ≤4 条、
  冲突消解去重、严格扫描；临时聊天与 autoMemory=off 全部跳过。
- **依赖**：P1-7 窗口 LRU/公告模式、P0 凭证脱敏、P3 冲突消解、积分扫描器
  均已存在；无新依赖。
- **双分支**：新模块纯标准库 + 既有 typing 风格（py38 兼容）；`legacy_routes`
  基线按分支实际值更新；win7 文档编号在 cherry-pick 时按 win7 当前章节核对。
