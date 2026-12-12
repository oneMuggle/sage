# agentic 端到端评测工具（写作/审稿工具循环）

> 科研究线收官件：为 `SAGE_AGENTIC_WRITING` / `SAGE_AGENTIC_REVIEW` 提供
> 可重复的端到端评测入口。CI 跑**确定性 fake 模式**（不依赖 LLM）；
> 真实模式需用户配置 LLM 端点后手动运行，输出通过率与逐案明细。

## 背景与事实

- 写作/审稿 agentic 路径已有完整失败回退（§208/§209），但评测基准
  （`research_pipeline/benchmark.py`）只覆盖纯函数门禁，无法验证
  「循环 → 收口 → 核验」这条端到端契约；
- 真实 LLM 不可进 CI（网络/成本/不确定性），故采用双模式：
  `--fake` 用确定性假 Agent 验证契约（CI）；默认模式使用
  `build_llm_client_from_settings()`（未配置 → exit 2）。

## 涉及的文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/research_pipeline/agentic_eval.py` | 新增 | 写作/审稿评测用例 + 确定性评分 + fake/real 双模式 CLI |
| `backend/tests/unit/test_research_pipeline/test_agentic_eval.py` | 新增 | fake 模式全过 / 未知引用失败 / 审稿证据绑定评分 / 无 LLM exit 2 |
| `docs/technical/213-agentic-eval.md` | 完成后新增 | 技术章节（main 为 §210；win7 顺延 §213） |
| `docs/plans/2026-12-12-agentic-eval.md` | 本文件 | 实施中勾选 |

## 技术方案

### 用例

- **写作**：一个章节（plan.source_keys=("p1",)，papers 含 p1 摘要）；
  评分 = `draft 非空` ∧ `verification.ok` ∧ `word_count > 0`。
- **审稿**：一段含逐字证据的论文正文；3 个默认角色；
  评分 = 报告数 == 3 ∧ 全部 `unbound_count == 0`（证据全部绑定）。

### 运行

```python
def run_writing_case(*, agent_factory=None, workspace_path, fake_events=None) -> dict
def run_review_case(*, workspace_path, agent_factory=None, fake_review_text=None) -> dict
def run_evaluation(*, fake: bool, workspace_path=None) -> dict  # {"passed", "writing", "review"}
def main(argv=None) -> int  # --json / --fake
```

- fake 模式：构造确定性 Agent（done 事件，内容引用 p1）/ 审稿 raw_text
  （SUMMARY + 证据取自正文），经 `write_section_with_tools` /
  `agent_reviewer.review_with_tools` 走完真实收口与核验链路；
- real 模式：`agent_factory=None`；若 `build_llm_client_from_settings()`
  返回 None 则 `raise SystemExit(2)` 并打印配置提示；
- 工作区：`tempfile.mkdtemp()` 临时目录（fake/real 一致，避免触碰用户文件）。

### CLI

`python -m backend.research_pipeline.agentic_eval [--fake] [--json]`
- fake：CI 冒烟（exit 0 应全过）；
- real：需设置页配置 chat 模型端点（exit 2 未配置；exit 1 有失败用例）。

## 实施步骤（TDD）

- [x] 任务 1：`agentic_eval.py` + `test_agentic_eval.py`（fake 通过 / ghost 引用失败 / 审稿绑定评分 / 无 LLM exit 2）
- [x] 任务 2a：文档 §213（win7 编号）+ 计划勾选 + ruff/架构/回归
- [ ] 任务 2b：PR + CI 全绿

## 风险

| 风险 | 缓解 |
|---|---|
| 真实模式不确定性 | 明确为手动门控工具，不挂 CI；输出逐案明细供人工研判 |
| fake 与真实契约漂移 | fake 走真实 `write_section_with_tools`/`review_with_tools` 收口链路，只替换 Agent 层 |
| 评测依赖 LLM 配置 | 未配置时 exit 2 并提示配置路径 |
