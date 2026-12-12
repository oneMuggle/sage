# 审稿人 agent 化：可选工具循环审稿

> 2026-12-12 feat/agentic-review。计划文档：
> `docs/plans/2026-12-12-agentic-review.md`。

## 背景

「工具循环写作」（§208）验证了窄只读循环在生成侧的价值。本特性把它抽成
共享服务，并对称地接入审稿：每个审稿人可在开关开启时用只读工具核对事实，
失败自动回落现有单发互盲审稿。默认关闭。

## 共享只读循环（`backend/services/readonly_loop.py`）

- `build_evidence_registry(workspace_path)`：read_file / list_dir +
  网络模式允许时的 web_search / web_fetch（刻意不含浏览器写操作与下载工具）；
- `run_evidence_loop(messages, *, workspace_path, max_iterations, timeout, ...)`：
  `SageAgent(bare=True)` + `run_loop` 事件收口；无工作区 / 无 LLM / 构造异常 /
  超时 / failed / 无 done / 空内容 / 空响应占位文案 → `None`；
- `workspace_from_sage_path(path)`：从 `<ws>/.sage/...` 反推工作区根。
- 写作侧（`agent_writer`）已重构为调用该共享服务，行为不变。

## 审稿接入

| 开关（env） | 默认 | 语义 |
|---|---|---|
| `SAGE_AGENTIC_REVIEW` | 关 | 启用工具循环审稿 |
| `SAGE_AGENTIC_REVIEW_MAX_ITERATIONS` | 6 | 每审稿人迭代上限 |
| `SAGE_AGENTIC_REVIEW_TIMEOUT` | 90s | 每审稿人整轮超时 |

- `agent_reviewer.review_with_tools(role, prompt, *, workspace_path, ...)`：
  system = 通用审稿说明，user = 渲染后的评审 prompt（含角色细则、证据摘录、
  论文内容）；经共享循环收 done 文本。
- `run_reviewer(..., raw_call=None)`：优先 `raw_call(prompt)`，返回 `None`
  回落单发 `llm_call`；解析与证据绑定不变。`run_panel(..., raw_call_factory)`
  按角色构造。
- 路由 `/run`：`ground_with_passport` 且开关开启时，从护照目录反推工作区
  （`workspace_from_sage_path`），为每个审稿人构造 `raw_call`；不可反推 → 不启用。

## 互盲与安全

- 每个审稿人**独立**工具循环、独立输出，互不可见（互盲语义不变）；
- 工具面与写作相同：窄只读 + 工作区边界 + 网络模式门禁；
- 任一循环失败/超时只影响该审稿人（回落单发），面板不中断；
- 工具输出（工作区文件、网页）为不可信内容，注入面与 §208 相同；
  需要更强隔离时可切换网络模式为 INTRANET/OFFLINE。

## 测试

- `test_readonly_loop.py`（7）：窄注册表 / done 收口 / failed / 无 done /
  空内容 / 占位串 / 超时 / 缺工作区 / 构造异常 / 工作区反推；
- `test_peer_review_agentic.py`（7）：env 解析 / 循环输出 / 缺工作区 /
  raw_call 优先与回落 / 面板按角色分派 / 路由接线（3 审稿人、证据摘录、
  工作区反推）；
- 写作侧重构后既有 109 项测试照绿；审稿相关套件 56 项绿；py38 复跑。

## 边界与未做事项

- 同步器（editorial synthesizer）仍为单发——它综合的是审稿人输出，无检索需求；
- 真实 LLM 端到端评测（agentic 写作 + 审稿）尚未加入基准，需人工灰度。
