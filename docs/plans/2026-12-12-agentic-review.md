# 审稿人 agent 化（agentic reviewers，复用工具循环）

> 工具循环写作的对称扩展：把写作切片里的窄只读工具循环抽成共享服务，
> 审稿人开关开启时走同一循环（web 检索/读工作区补充事实核对），
> 失败回退现有单发互盲审稿。

## 背景与事实

- 写作侧已有 `agent_writer.write_section_with_tools`（`SageAgent(bare=True)` +
  窄证据注册表 + `run_loop` 事件收口 + 占位串识别 + 失败回退，§208）。
- 审稿侧 `run_reviewer(role, paper_content, llm_call, paper_keys, timeout,
  evidence_digest)` 为单发提示词；3 路 `asyncio.gather` 并发互盲
  （`peer_review/reviewers.py`）；路由已有护照目录（`artifacts.passport_root`）。
- 期望：**互盲语义不变**（每个审稿人独立 agent 循环，仍不接触彼此输出）；
  证据摘录（claims/全文/摘要）继续注入提示词；工具循环仅补充探索能力。

## 涉及的文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/services/readonly_loop.py` | 新增 | `build_evidence_registry()`（窄注册表：read_file/list_dir + 网络门禁下的 web_search/web_fetch）+ `run_evidence_loop()`（构造/超时/失败/占位串统一回退为 None）+ `workspace_from_sage_path()`（从 `<ws>/.sage/...` 反推工作区） |
| `backend/research_writing/agent_writer.py` | 重构 | `_writing_registry`/循环体改为调用共享服务（行为不变，现有测试照绿） |
| `backend/peer_review/agent_reviewer.py` | 新增 | `SAGE_AGENTIC_REVIEW` 开关/预算；`review_with_tools(role, prompt, *, workspace_path, ...)` → 事件收口返回原始评审文本或 None |
| `backend/peer_review/reviewers.py` | 修改 | `run_reviewer(..., raw_call=None)`：优先 `raw_call(prompt)`，返回 None 回落 `llm_call`；`run_panel(..., raw_call_factory=None)` 按角色构造 |
| `backend/peer_review/router.py` | 修改 | 开关开启且有护照时：`passport_root` → `workspace_from_sage_path` → 每角色 `raw_call=agent_reviewer.review_with_tools(...)`；失败即回落单发 |
| `backend/tests/unit/services/test_readonly_loop.py` | 新增 | 注册表/事件收口/失败/超时/占位串/工作区反推 |
| `backend/tests/unit/test_research_pipeline/test_peer_review_agentic.py` | 新增 | raw_call 注入与回落、路由接线（monkeypatch 开关） |
<<<<<<< HEAD
| `docs/technical/212-agentic-review.md` | 完成后新增 | 技术章节（win7 独立编号；main 为 §209） |
=======
| `docs/technical/209-agentic-review.md` | 完成后新增 | 技术章节（main 编号合并时确认；win7 顺延） |
>>>>>>> origin/main
| `docs/plans/2026-12-12-agentic-review.md` | 本文件 | 实施中勾选 |

## 技术方案

### 共享只读循环（`backend/services/readonly_loop.py`）

```python
def build_evidence_registry(workspace_path, policy=None) -> ToolRegistry
async def run_evidence_loop(
    messages, *, workspace_path, max_iterations, timeout,
    llm_client=None, agent_factory=None, policy=None,
) -> Optional[str]
def workspace_from_sage_path(path) -> Optional[str]  # 向上找 ".sage" 目录 → 其父
```

`run_evidence_loop` 与 `agent_writer` 当前循环体逐行等价：
无工作区 / 构造异常 / 超时 / failed / 无 done / 空内容 /
空响应占位文案（`EMPTY_RESPONSE_FALLBACK_TEXT`）→ `None`；
done 且非占位 → 返回 strip 后正文。写作侧改为调用它（行为保持）。

### 审稿接入

- `SAGE_AGENTIC_REVIEW`（默认关）/ `..._MAX_ITERATIONS`（6）/ `..._TIMEOUT`（90）。
- `review_with_tools(role, prompt, *, workspace_path, ...)`：
  messages = system（通用审稿人说明）+ user（渲染后的评审 prompt，含证据摘录）；
  `run_evidence_loop` 拿原始输出文本；解析/证据绑定仍由 `run_reviewer` 完成。
- `run_reviewer(raw_call=None)`：`raw = await raw_call(prompt)`；`None` →
  回落 `llm_call(prompt)`。互盲不变（每 reviewer 独立提示与输出）。
- 路由：`SAGE_AGENTIC_REVIEW` 开启且 `passport_root` 可定位工作区时，
  `run_panel(..., raw_call_factory=lambda role: partial(review_with_tools, role, ...))`。

### 预算与安全

- 每审稿人独立循环：迭代 6 / 超时 90s；3 路已由 `gather` 并发，整体墙钟约等于单路上限；
- 工具面与写作相同（窄只读 + 网络门禁 + 工作区边界）；`paper_keys` 证据绑定不变；
- 默认关闭；任一循环失败只影响该审稿人（回落单发），面板不中断。

## 实施步骤（TDD）

- [x] 任务 1：`readonly_loop.py` + 测试；`agent_writer` 重构为调用共享服务（现有 109 项写作测试照绿）
- [x] 任务 2：`agent_reviewer.py` + `run_reviewer/run_panel` raw_call 注入 + 测试
- [x] 任务 3：路由接线（开关 + 工作区反推）+ 路由测试
<<<<<<< HEAD
- [x] 任务 4：文档 §209 main / §212 win7 + 计划勾选 + ruff/架构/回归 + 代码审查 + PR + win7 同步
=======
- [x] 任务 4：文档 §209 + 计划勾选 + ruff/架构/回归 + 代码审查 + PR + win7 同步
>>>>>>> origin/main

## 风险

| 风险 | 缓解 |
|---|---|
| 3 路循环成本翻倍 | 默认关闭；每路 6 轮/90s；失败回退单发 |
| 互盲被破坏 | 不共享任何 reviewer 输出；仅共享既有证据摘录与公共工具 |
| 工作区不可推导 | 无护照/无 `.sage` 路径 → 不启用 agentic，回落单发 |
| 重构回归 | 任务 1 先跑既有写作/路由全部测试对拍 |
