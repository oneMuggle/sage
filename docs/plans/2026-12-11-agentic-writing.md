# 工具循环写作（agentic section writer，首个切片）

> 「科研流水线与智能体能力整合」最后里程碑的首刀：把分节写作从**单发补全**
> 升级为**可选的多轮工具循环**——复用子代理基础设施（`SageAgent(bare=True)` +
> 只读工具注册表），受限迭代/超时/工具预算，失败自动回退现有单发 writer。

## 背景与事实（调研结论）

- `backend/tools/agent_tool.py:_run_subagent_async` 已是成熟范式：
  `SageAgent(bare=True)` + `build_readonly_tool_registry(policy)` +
  `async for event in agent.run_loop(messages, max_iterations=...)`
  收「done/failed」事件拿最终答案；`asyncio.wait_for` 可真正取消循环。
- 只读注册表内容：`read_file` / `list_dir` / `web_search` / `web_fetch` /
  `http_download`（网络模式门禁）/ 浏览器只读组 / `memory_search`；
  `ToolPolicy.workspace_root` 是文件工具边界，`max_tool_calls_per_run` 是工具预算。
- `WritingSession.workspace_path` 已持久化（写作会话创建时必填），可直接作
  工具循环的工作区边界。
- 基线：批次 3 + 全文通道后，单发 writer 已有 claims/全文/摘要三级接地与
  确定性引用核验；工具循环只替换「生成」环节，**核验/门禁不变**。

## 涉及的文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/research_writing/agent_writer.py` | 新增 | 开关/预算环境变量、只读注册表构造、`write_section_with_tools()`（事件收口 + 超时 + 回退语义） |
| `backend/tests/research_writing/test_agent_writer.py` | 新增 | 事件收口/failed/无 done/超时/注册表内容/提示词注入 |
| `backend/research_writing/router.py` | 修改 | `generate_section`：开关开启时先走 agentic，None → 回退 `SectionWriter` |
| `backend/tests/research_writing/test_section_router.py` | 修改 | agentic 命中与回退两条路由用例（monkeypatch 模块函数） |
<<<<<<< HEAD
| `docs/technical/211-agentic-writing.md` | 完成后新增 | 技术章节（win7 独立编号；main 为 §208） |
=======
| `docs/technical/208-agentic-writing.md` | 完成后新增 | 技术章节（main 编号合并时确认；win7 顺延） |
>>>>>>> origin/main
| `docs/plans/2026-12-11-agentic-writing.md` | 本文件 | 实施中勾选 |

## 技术方案

### 开关与预算（env，默认全关）

| 变量 | 默认 | 语义 |
|---|---|---|
| `SAGE_AGENTIC_WRITING` | 关 | `1/true/yes` 启用 agentic 分节写作 |
| `SAGE_AGENTIC_WRITING_MAX_ITERATIONS` | 6 | `run_loop` 迭代上限（与子代理默认一致） |
| `SAGE_AGENTIC_WRITING_TIMEOUT` | 180 | 整轮超时秒数（`asyncio.wait_for`，可取消） |

### `write_section_with_tools()`

1. 以现有 `build_section_writing_messages(...)`（含 claims/全文/摘要接地）为
   基础 messages；在 user 末尾追加「工具使用」指引：
   - 可用只读工具（read_file / list_dir / web_search / web_fetch）；
   - 引用只能来自白名单 `paper_key`，检索补充证据须能归因，无法归因不得编造；
   - 最终回复只输出章节正文（Markdown），不输出工具记录。
2. 构造只读注册表：`build_readonly_tool_registry(policy)`，
   `policy = ToolPolicy(workspace_root=session.workspace_path)`（工具预算沿用
   `_subagent_policy` 的实时解析）。
3. `agent = SageAgent(bare=True)`；注入 `tool_registry` 与
   `build_llm_client_from_settings()` 的 client（无 LLM → 返回 None）。
4. `asyncio.wait_for(run_loop(messages, max_iterations=N), timeout=T)`：
   - `done` → 取 `event.content`；`failed` → 记录 error；
   - 超时/异常/无 done/空内容 → 返回 `None`（调用方回退）。
5. 成功时复用 `verify_section_citations` + `count_words` 构造 `SectionDraft`
   （与单发 writer 同一核验口径）。
6. 可注入 `agent_factory(registry)` 供测试（不触碰真实 LLM/Agent）。

### 路由接线

`generate_section`：`agentic_enabled()` 为真时先 `write_section_with_tools(...)`
传入 brief/plan/template/papers/claims/fulltext_hits/workspace_path；返回 `None`
则回退现有 `writer.generate(...)`。默认关闭 → 行为与现状完全一致。

## 实施步骤（TDD）

- [x] 任务 1：`agent_writer.py`（先写 `test_agent_writer.py` 失败 → 实现 → 绿 → 提交）
- [x] 任务 2：路由接线 + 两条路由用例（命中 / 回退）→ 提交
<<<<<<< HEAD
- [x] 任务 3：文档（§208 main / §211 win7）+ 计划勾选 → 提交
=======
- [x] 任务 3：文档（§208）+ 计划勾选 → 提交
>>>>>>> origin/main
- [x] 任务 4：ruff / 架构 / 定向回归 / 代码审查 / PR / win7 同步

## 风险

| 风险 | 缓解 |
|---|---|
| 工具循环成本/时延 | 默认关闭；迭代 6、超时 180s、工具预算沿用既有策略；失败即回退 |
| 模型在循环中输出解释而非正文 | 提示词强约束 + 失败（空/超时）回退单发；后续可加「提取正文」后处理 |
| 只读工具越界 | `ToolPolicy.workspace_root` 边界 + 网络模式门禁（沿用子代理注册表） |
| 既有用例受影响 | 默认关闭；路由用例显式 monkeypatch 开关 |
| win7 | 纯 Python，py38 兼容；章号独立顺延 |
