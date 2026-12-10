# 上下文管理 P2-A 批次：缓存温热经济学与媒体急救

> 对标来源：第三轮 8 项目复盘中 hermes/openclaw 的"缓存已冷才允许改写前缀"与 opencode 的"溢出时优先剥离媒体"。P0 / P1-A / P1-B 已双分支合并。

## 1. 背景与目标

1. **缓存温热门控 tail_demotion**：`ContextPipeline` 的 Layer 1.6（tail_demotion）会把 tail 中旧工具结果改写为单行提示——每次改写都会让 prompt cache 的消息前缀失效。当上一轮响应仍在缓存 TTL（默认 300s）内、且压力尚不接近上限时，这类"小回收"不值得打断缓存命中（openclaw 的高 reclaim 门槛 / hermes 的冷缓存门控）。目标：**暖缓存 + 压力 <85% 窗口时跳过 tail_demotion**；冷缓存或高压时保持旧行为。
2. **溢出时媒体优先剥离**：`overflow_recovery.strip_media_for_retry` 早已实现但**从未接线**（全仓无生产调用方）。图片/视频块是请求体量的重量级消耗；CONTEXT_OVERFLOW 时先剥离媒体（保留全部文本）通常一次即可恢复，比直接进入消息截断阶梯损失更小。目标：溢出急救第 0 档 = 媒体剥离（每轮限一次），失败再走既有 6/2/1 救灾阶梯。

**非目标**：不引入 provider 逐路由 TTL 观测（cache clock 仍留后续）；不改摘要/压缩主链；不改 schema。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 修改 | `backend/chat/prompt_cache_attribution.py` | `resolve_cache_ttl_seconds()`（env `SAGE_PROMPT_CACHE_TTL_SECONDS` > 默认 300） |
| 修改 | `backend/chat/context_pipeline.py` | `cache_warm` 参数 + `_should_run_tail_demotion()` 门控 |
| 修改 | `backend/chat/overflow_recovery.py` | `contains_media(messages)` 纯函数 |
| 修改 | `backend/core/legacy/agent.py` | 记录上次响应时刻、`_cache_likely_warm()`、接线 pipeline；溢出媒体优先剥离 |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档 §8.10 |
| 测试 | `test_context_pipeline_cache_warm.py`（新）、扩展 `test_overflow_recovery_v2.py` / `test_agent_run_loop.py` / 缓存归因测试 | 见 §5 |

## 3. 技术方案

### 3.1 缓存温热门控（context_pipeline）

- `_WARM_TAIL_DEMOTION_PRESSURE = 0.85`。
- `prepare(..., cache_warm: bool = False)` / `_prepare_layers(..., cache_warm=False)` / `prepare_async(..., cache_warm=False)` 透传。
- `_should_run_tail_demotion(cache_warm, current_tokens)`：
  - 冷缓存 / 窗口未知 → True（旧行为）；
  - 暖缓存 → 压力（`current_tokens / 有效窗口`）≥ 0.85 才执行。
- agent 维护 `self._last_response_monotonic`（每次成功响应后更新）；`_cache_likely_warm()` = 距上次响应 < `resolve_cache_ttl_seconds()`；`_compact_if_over_budget` 调 pipeline 时传入。

### 3.2 溢出媒体优先剥离（agent + overflow_recovery）

- `contains_media(messages)`：content 列表中是否存在 `image/image_url/input_image/video` 块。
- agent 溢出分支（CONTEXT_OVERFLOW 且未下发增量）在急救阶梯之前：
  - `_media_strip_attempts < 1` 且 `contains_media(messages)` → `strip_media_for_retry` 就地替换 → digest 变化则记日志并重试；
  - 不触达消息截断，文本全保留；失败自动落到既有 6/2/1 阶梯与溢出恢复。

## 4. 实施步骤

- [ ] 步骤 1：`resolve_cache_ttl_seconds` + pipeline `cache_warm` 门控 + 测试。
- [ ] 步骤 2：agent `_last_response_monotonic` / `_cache_likely_warm` 接线 + 测试（pipeline 传参）。
- [ ] 步骤 3：`contains_media` + 溢出媒体优先剥离 + 测试（含 agent 端到端）。
- [ ] 步骤 4：定向回归 + ruff + 架构棘轮。
- [ ] 步骤 5：技术文档 §8.10 + 计划勾选；PR main + win7；CI 绿后合并。

## 5. 测试计划

| 文件 | 要点 |
|---|---|
| `test_context_pipeline_cache_warm.py` | 冷缓存执行 tail_demotion；暖缓存 + 低压力跳过；暖缓存 + ≥85% 压力执行；窗口未知保持旧行为；`prepare`/`prepare_async` 参数透传 |
| `test_overflow_recovery_v2.py`（扩展） | `contains_media`：纯文本 False、OpenAI image_url True、Anthropic image True、video True |
| `test_agent_run_loop.py`（扩展） | 含图消息首次溢出 → 媒体剥离后重试成功（第二次调用无媒体块、文本保留）；无媒体时行为与旧阶梯一致 |
| 缓存归因测试（扩展） | `resolve_cache_ttl_seconds` env 覆盖 / 非法值回退 / 默认 300 |

## 6. 风险评估与依赖

- 暖缓存门控只跳过 tail_demotion 一层（可选的预算回收层），microcompact/first_aid 仍保证压力下降；压力 ≥85% 窗口时照常执行，避免带着临界上下文空转。
- 媒体剥离只改 content 中的媒体块，文本、role、tool 配对不变；每轮最多一次，digest 守卫保证不空重试。
- py38 兼容；双分支：main 合并后 cherry-pick win7。
