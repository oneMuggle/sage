# 工具循环写作：可选 agentic 分节写作

> 2026-12-11 feat/agentic-writing。计划文档：
> `docs/plans/2026-12-11-agentic-writing.md`。

## 背景

分节写作此前是**单发补全**：一次 prompt（brief + 白名单文献卡片 + claims/全文/摘要
三级接地）→ 一次 LLM 调用 → 确定性引用核验。本特性提供**可选的多轮工具循环**：
复用子代理基础设施（`SageAgent(bare=True)` + 只读工具注册表 + `run_loop`），
让写作模型可以按需读取工作区文件或检索网络补充证据；失败/超时自动回退单发，
默认关闭。

## 开关与预算（环境变量，默认全关）

| 变量 | 默认 | 语义 |
|---|---|---|
| `SAGE_AGENTIC_WRITING` | 关 | `1/true/yes` 启用 agentic 分节写作 |
| `SAGE_AGENTIC_WRITING_MAX_ITERATIONS` | 6 | `run_loop` 迭代上限 |
| `SAGE_AGENTIC_WRITING_TIMEOUT` | 90s | 整轮超时（`asyncio.wait_for`，可取消） |

## 实现（`backend/research_writing/agent_writer.py`）

- `write_section_with_tools(...)`：
  1. 以现有 `build_section_writing_messages`（claims → 全文 → 摘要接地）为基础
     messages，追加「工具使用」指引：只读工具（read_file / list_dir /
     web_search / web_fetch）；引用只能来自白名单 `paper_key`；最终只输出正文；
  2. **窄只读工具集**（`_writing_registry`，刻意不复用子代理全集）：
     仅 `read_file` / `list_dir`（工作区边界）+ 网络模式允许时的
     `web_search` / `web_fetch`；不含浏览器写操作、`http_download`、
     `memory_search` 等子代理注册表附带的工具；
  3. `SageAgent(bare=True)` + `build_llm_client_from_settings()`；
  4. `asyncio.wait_for(run_loop(messages, max_iterations=N), timeout=T)`，
     收 `done/failed` 事件；
  5. 成功 → 复用 `verify_section_citations` + `count_words` 构造 `SectionDraft`
     （与单发 writer 同一核验口径）；无 LLM / 无工作区 / 超时 / 循环失败 /
     无 done / 空答案 → `None`。
- 路由 `generate_section`：开关开启时先走 agentic，`None` 则回退
  `SectionWriter.generate`。默认关闭时行为与之前完全一致。
- `agent_factory` 注入点便于测试（无需真实 LLM/Agent）。

## 安全与成本边界

- 窄只读工具集（无写/命令/浏览器写操作/下载/子代理）；
  `ToolPolicy.workspace_root` 限定文件访问，网络工具受网络模式门禁；
- **注入面提示**：工具输出（工作区文件、网页正文）属于不可信内容，会进入
  下一轮生成上下文。引用核验只能防伪造 `[cite:key]`，无法防内容投毒；
  需要更严格隔离时可把网络模式切到 INTRANET/OFFLINE，写作路径自动失去网络工具；
- 迭代上限 + 整轮超时（默认 90s）可取消 + 工具调用预算沿用既有策略；
- 失败一律回退单发（构造异常、超时、循环失败、空响应占位文案均返回 None），
  主流程可用性不受影响；默认关闭，可逐步灰度。

## 测试

- `test_agent_writer.py`（8）：done 事件收口与引用核验、failed/无 done/空答案/
  超时/缺工作区回退、注册表内容（含 read_file、不含 agent）、工具指引注入、
  环境变量解析与默认值；
- `test_section_router.py` 新增 2 例：开关开启时使用 agentic 结果；agentic 返回
  None 时回退单发 writer；全部既有路由用例（107 项）绿。
- py38 兼容（typing 注解 + `asyncio.TimeoutError` noqa 惯例）。

## 边界与未做事项

- 本轮仅覆盖**写作**；审稿人（3 路并发互盲）仍为单发提示词，agent 化留作后续；
- 模型在循环中若输出解释而非正文，当前依赖提示词约束 + 失败回退；后续可加
  正文提取后处理或结构化输出工具；
- 评测基准尚未覆盖 agentic 模式（需要真实 LLM 的端到端样例，留作后续）。
