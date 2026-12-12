# agentic 端到端评测：写作 / 审稿工具循环

> 2026-12-12 feat/agentic-eval。计划文档：
> `docs/plans/2026-12-12-agentic-eval.md`。

## 背景

写作（§208）与审稿（§209）的 agentic 模式都有完整失败回落，但评测基准
（`research_pipeline/benchmark.py`）只覆盖纯函数门禁，无法验证
「工具循环 → 事件收口 → 确定性核验」这条端到端契约。本特性提供双模式
评测入口：CI 跑**确定性 fake**（不依赖 LLM），真实模式需配置 LLM 后手动运行。

## 模块（`backend/research_pipeline/agentic_eval.py`）

| 函数 | 说明 |
|---|---|
| `run_writing_case(*, workspace_path, agent_factory=None, fake_events=None, llm_client=None)` | 经 `write_section_with_tools` 走真实收口 + `verify_section_citations`；评分 = 有正文 ∧ 核验 ok ∧ 字数 > 0 |
| `run_review_case(*, workspace_path, agent_factory=None, fake_review_text=None, llm_call=None, llm_client=None)` | 经 `run_panel` → `agent_reviewer.review_with_tools` 走真实收口 + `bind_findings`；评分 = 3 份报告 ∧ `unbound_count=0` ∧ **每份报告** `bound_count ≥ 1` |
| `run_evaluation(*, fake, workspace_path=None)` | 组合两用例；real 模式两段在同一事件循环内串行、客户端用完即关；未配置 LLM → `SystemExit(2)`；未传入工作区时临时目录用后清理 |
| `main(argv)` | CLI 入口 |

工作区缺省用 `tempfile.mkdtemp()`（fake / real 一致，不触碰用户文件）。

### CLI

```bash
python -m backend.research_pipeline.agentic_eval [--fake] [--json]
```

- `--fake`：确定性假 Agent（done 事件 / 固定审稿文本），不依赖 LLM，供 CI；
  exit 0 表示全过；
- 默认 real：`build_llm_client_from_settings()` 构建客户端；未配置 → exit 2
  并提示配置路径；任一用例失败 → exit 1；
- `--json`：输出逐案明细（`writing` / `review` / `passed`）供人工研判。

## 评分与防伪

- 审稿 fake 文本的「证据」逐字取自稿件，绑定通过才有 `bound_count`；
  评分要求**每份报告** `bound_count ≥ 1`——防止单个审稿人循环失败产生
  空报告（`unbound_count` 同为 0）后，靠其他报告的绑定数「凑数」通过；
- fake 模式**不启用单发回落**（`llm_call` 抛错）：循环链路失效必须体现为
  失败，而不是被兜底文本掩盖；
- real 模式保留真实单发回落（与生产 `run_reviewer` 契约一致），结果逐案
  输出，供人工灰度研判。

## 测试

`backend/tests/unit/test_research_pipeline/test_agentic_eval.py`（9 项）：
fake 写作通过 / 写作循环失败 / 未知引用失败 / fake 审稿通过 / 未绑定证据
失败 / 输出不可解析失败 / 单角色失败（其余报告凑数也须失败）/
CLI fake 全过 / real 无 LLM exit 2。

## 边界与未做事项

- 真实模式不确定性大（网络 / 成本 / 模型漂移），刻意不挂 CI；
- fake 只验证契约（事件收口、引用核验、证据绑定），不评估真实写作 / 审稿质量；
- 与纯函数基准（8 类 36 例）互补：基准管「门禁语义」，本工具管「循环链路」。
