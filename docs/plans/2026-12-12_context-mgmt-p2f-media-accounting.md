# 上下文管理 P2-F：媒体/预算口径一致性

> 收口 P2-E 调研发现的两处既有口径缺口：
> ① 管线层门控的 before/after 混杂纯文本估算（list content 被 `str()`
> 按小字符串计），媒体密集消息在层后会被误判低压力而提前停止；
> ② `context_breakdown` 的媒体计价固定 1000/块，与 P0 维度化估算
> （85–4784）不一致，ContextMeter 分类明细失真。

## 背景与根因

- `context_microcompact`（经 `context_first_aid.estimate_messages_tokens`）
  与 `first_aid` 的返回值是**纯文本**口径：`str(list)` 只按 repr 字符数
  估算。P2-E 已把 image_demotion 挪到 microcompact 之前用管线统一估算
  门控，但其后的 microcompact / first_aid / tail_demotion 仍以各自返回的
  `after` 触发 `_should_stop`——媒体密集会话（图片占大头）会被误判为
  "压力很低"而提前返回，跳过 first_aid / sliding_window 等后续层。
- `context_breakdown._content_tokens` 对 `image_url`/`image` 固定 +1000，
  且未识别 `input_image`；`token_estimator` 已按图片维度计价
  （`estimate_image_tokens_from_data_url`，85–4784，P0），两处口径漂移
  使 ContextMeter 的媒体占比/预留估算失真。

## 技术方案

### A. `backend/chat/token_estimator.py`：公开媒体 part 计价助手

```python
def estimate_media_part_tokens(part: Any) -> int:
    """单个媒体 part 的维度化估算；无法解析尺寸时回退固定 MEDIA_PART_TOKENS。"""
```

内部复用现有 `_part_media_url` + `estimate_image_tokens_from_data_url`；
`_media_tokens` 改调该助手（行为逐字节不变）；加入 `__all__`。

### B. `backend/chat/context_breakdown.py`：媒体计价对齐

`_content_tokens` 对 `image_url` / `image` / `input_image` 改调
`estimate_media_part_tokens`；删除 `_IMAGE_PART_TOKENS` 固定常量；
`measure_request_reserve` 自动受益（与统一估算器同口径）。

### C. `backend/chat/context_pipeline.py`：层门控统一估算

`_prepare_layers` 改为**携带权威 token 数**：

- 维护 `current_tokens`（初始 / inject_budget 后 / 每层后）；
- 每层执行后重算 `after = estimate_messages_tokens(messages)`
  （维度化口径），与 `current_tokens` 比较记录 `layer_savings`，
  并用 `after` 做 `_should_stop` 门控；
- 各层自身返回值不再参与门控（仅作为"是否变化"的兼容返回）；
- `report.final_tokens` 统一为权威估算值。

文本会话逐字节行为不变（first_aid/microcompact 的文本估算本就委托
`token_estimator`，数值一致）；媒体多模态会话门控修正为真实压力。

### D. 不做的事

- 不统一各层**内部**的截断阈值口径（first_aid 的字符阈值、microcompact
  的字符 cap 与 token 估算本就不同口径，属层内设计）；本批只统一
  "层间压力判定"。
- 不改 hex 路径（无图片）。

## 涉及文件

- Modify `backend/chat/token_estimator.py`（新助手 + `_media_tokens` 复用）
- Modify `backend/chat/context_breakdown.py`（媒体计价对齐）
- Modify `backend/chat/context_pipeline.py`（层门控统一估算）
- Modify `backend/tests/unit/chat/test_token_estimator_visual.py`（助手用例）
- Modify `backend/tests/unit/chat/test_context_breakdown.py`（媒体明细断言）
- New `backend/tests/unit/chat/test_context_pipeline_media_gating.py`
- Docs `docs/technical/185-context-management-optimization.md` §8.18

## 实施步骤

### 任务 1：媒体 part 计价助手（TDD）

- [x] 先写单测：维度化解析（2000×2000 → 上限 4784）、解析失败回退 1000、
      `input_image` / `image`（Anthropic 形）识别、非媒体 part 返回兜底
- [x] 实现 `estimate_media_part_tokens` 并让 `_media_tokens` 复用它
- [x] commit

### 任务 2：context_breakdown 对齐（TDD）

- [x] 更新测试：带 2000×2000 图片的明细与 `estimate_messages_tokens`
      的媒体部分同口径；`input_image` 计入；文本明细黄金值不变
- [x] 实现对齐
- [x] commit

### 任务 3：管线门控统一（TDD）

- [x] 先写 `test_context_pipeline_media_gating.py`：
      - 媒体密集会话（图片占大头、文本很短）在 microcompact 后不被
        文本口径误判为低压力：后续层照常执行，`report.final_tokens ==
        estimate_messages_tokens(out)`
      - 文本会话 `layer_savings` / `final_tokens` 黄金值不变
      - `preserve_structure=True` 下同样使用权威门控
- [x] 实现 `_prepare_layers` 统一估算
- [x] commit

### 任务 4：门禁 + 文档 + 收尾

- [x] ruff / py38 扫描 / 架构棘轮（context_pipeline 799 行，无需基线）
- [x] 宽口径回归（`-k pipeline|breakdown|token_estimator|media|overflow` 799 passed）
- [x] 技术文档 §8.18；计划勾选
- [ ] PR（main）→ CI 绿 → 合并；win7 cherry-pick + py38 回归 + PR 合并
- [ ] 归档计划删除（双分支 docs PR）+ worktree/分支清理 + 记忆更新

## 测试计划

- 单元：媒体助手矩阵、breakdown 对齐、管线媒体门控、文本黄金值。
- 回归：`test_context_pipeline`、`test_context_pipeline_cache_warm`、
  `test_context_pipeline_image_demotion`、`test_context_breakdown`、
  `test_token_estimator_visual`、`test_token_estimation_v7`、
  `test_agent_media_budget`、perf 投影预算。

## 风险评估与依赖

- **文本会话零变化**：估算委托链相同，数值一致；若有测试断言旧层
  返回值差异将暴露并说明。
- **估算开销**：每层后增加一次 `estimate_messages_tokens`（媒体头部
  解析有 64KB 上限）；层数有限，可接受；必要时后续用增量估算优化。
- **breakdown 数值变化**：ContextMeter 媒体占比可能变化（更准确），
  属预期；前端仅展示数值，无结构变化。
- **依赖**：P0 维度化估算与 P2-E 降级层已就绪；无新依赖。
