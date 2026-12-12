# 上下文管理 P2-E：选择性图片卸载 / cache warmer 观测

> 第三轮对标收尾批次：图片经济体（选择性图片卸载 + 两处媒体内容隐患修复）
> 与缓存经济学观测（TTL 过期机会统计，不做主动预热）。

## 背景与目标

### 目标 1：选择性图片卸载（layer 1.4）

sage 本轮请求最多 4 张用户图片（单张估算上限 4784 tokens，合计可达
~19k tokens），另有工具截图以临时 user 消息形式每轮重注入（同样计费）。
现有保护只有：单请求 10 MiB 字节预算（`_select_images_within_budget`）
与溢出（400/413）时的媒体剥离。缺少"压力升高时按 token 择旧卸载"。

新增上下文管线保结构层 **image_demotion**（microcompact 之后、first_aid
之前）：压力 ≥ 触发线时，把除最新 N 张外的图片 part 替换为文本占位；
暖缓存时提高门槛（≥0.85），避免为小幅回收改写缓存前缀。

**前提说明（调研结论）**：sage 的历史消息不持久化图片（messages/事件
只存文本），因此"跨轮旧图片"不存在；本层作用于**当前请求内的多图 +
临时截图反馈**。收益上限约 2×4784 tokens/请求（keep_recent=2 时）；
若未来图片持久化，本层自动覆盖。

配套修复（调研发现的两处媒体隐患）：
- `context_first_aid._compact_entry` 把 list content `str()` 后截断并
  **写回字符串**——会破坏图片 part（任何未被卸载的图片都会被毁）；
  改为跳过非 str content。
- `overflow_recovery.strip_media_for_retry` 对"只有媒体"的消息留空
  `content: []`，provider 可能 400；改为补文本占位。

### 目标 2：cache warmer 观测（不做主动预热）

hermes-agent 有 prompt cache warmer（TTL 前主动刷新）；sage P2-B 已有
证据化 CacheClock（proven/cold/assumed）。本批**只做观测**：从相邻
usage 事件对量化"TTL 过期导致的重编码机会"（次数 / token），作为是否
值得投入主动预热的决策输入；写路径零改动（不在每请求加字段/查询）。

统计口径（主链路 `task_id IS NULL`，最近 N=500 对，同 session）：
- 前提：`prev_hit > 0`（上一请求确证命中缓存；无缓存报告的 provider
  不被误判）；`curr_hit == 0`（本轮未命中）；`gap > TTL`；
- 排除：模型切换、窗口内 compaction、prompt 缩水 <80%（history
  rewrite）、prompt < 1024（低于可缓存下限）、gap ≤ 0；
- 指标：`ttl_expired_count`、`near_expiry_count`（`gap ≤ TTL +
  min(TTL,120)s`，一次 keep-alive 大概率可救）、`missed_tokens`
  （`max(0, min(prev.prompt,curr.prompt) - curr_hit)`）、
  `missed_tokens_near_expiry`；TTL 读 `SAGE_PROMPT_CACHE_TTL_SECONDS`。

## 技术方案

### A. 图片降级（`backend/chat/image_demotion.py` + 管线接线）

新模块（纯函数，叶子）：

```python
IMAGE_PART_TYPES = frozenset({"image", "image_url", "input_image"})
DEFAULT_KEEP_RECENT_IMAGES = 2
DEFAULT_TRIGGER_RATIO = 0.70
PLACEHOLDER_TMPL = "[早期图片已省略以节省上下文（保留最近 {keep} 张）。如需查看，请重新发送图片]"

def resolve_image_demotion_config() -> Tuple[bool, int, float]:
    # SAGE_IMAGE_DEMOTION（默认 1；0/false/off/no 关闭）
    # SAGE_IMAGE_DEMOTION_KEEP_RECENT（默认 2，非法回退）
    # SAGE_IMAGE_DEMOTION_THRESHOLD（默认 0.70，0<r<=1）

def demote_stale_images(messages, keep_recent=2) -> int:
    """就地降级：保留最新 keep_recent 张媒体 part，其余替换为文本占位。

    幂等；不增删消息/不改 role/tool_calls/tool_call_id；非 dict 消息、
    非 list content、非 dict part 原样保留；返回降级的图片数。
    """
```

管线接线（`context_pipeline._prepare_layers`，microcompact 之后、
first_aid 之前）：

```python
# Layer 1.4: image_demotion（P2-E）
if self._should_run_image_demotion(cache_warm, after):
    before, after = self._layer_image_demotion(messages)
    if after < before:
        report.layers_applied.append("image_demotion")
        report.layer_savings["image_demotion"] = before - after
```

- `_should_run_image_demotion`：配置关闭 / 窗口未知 → False；压力 ≥
  `trigger`（冷缓存）或 ≥ `max(trigger, 0.85)`（暖缓存，常量
  `_WARM_IMAGE_DEMOTION_PRESSURE`）→ True。
- `_layer_image_demotion`：`estimate_messages_tokens` 前后差即节省；
  降级 0 张时返回 `(before, before)`。
- 保结构（不增删消息），`preserve_structure=True` 下同样执行（与
  microcompact / first_aid 同级）。

### B. 两处媒体隐患修复

- `context_first_aid._compact_entry`：`content` 非 `str` → 直接返回
  False（不动 list content）。
- `overflow_recovery.strip_media_for_retry`：列表非空但过滤后为空 →
  `[{"type": "text", "text": "[媒体内容已在溢出恢复中移除]"}]`。

### C. warmer 观测（`backend/chat/cache_warm_observation.py` + usage_tracker）

新模块纯函数：

```python
def summarize_warm_opportunities(
    samples,                # [{model, prompt_tokens, cache_read_tokens,
                            #   cached_tokens, created_at_ms}, ...]
    compaction_times_ms,    # [int, ...]（升序）
    ttl_seconds,
    margin_seconds=None,    # 默认 min(ttl, 120)
    max_samples=500,
) -> Dict[str, Any]         # 见上文指标；fail-safe 返回零值骨架
```

`UsageTracker.cache_warm_observation(session_id, limit=500)`：
- 一条查询取该会话最近 limit 条主链路行（`task_id IS NULL`，按
  `created_at DESC` 后反转）；
- 一条查询取区间内 `compaction_events.created_at`（毫秒），二分判断
  `(prev, curr]`；
- 异常 fail-open 返回零值骨架。

`session_summary()` 注入 `"cache_warm_observation": ...`（`/usage/session`
自动带出，无新路由）。

### D. 前端展示

- `usageApi.ts`：`SessionUsage` 增加可选
  `cache_warm_observation?: { ttl_seconds; samples; ttl_expired_count;
  near_expiry_count; near_expiry_margin_seconds; missed_tokens;
  missed_tokens_near_expiry } | null`。
- `ContextMeter` 压缩统计块内：仅当 `ttl_expired_count > 0` 时渲染一行
  「缓存过期机会 N 次（近到期 M 次，约 X tokens 可省）」；无数据不渲染。

## 涉及文件

- New `backend/chat/image_demotion.py`
- Modify `backend/chat/context_pipeline.py`（layer 1.4 + 门控 + 常量）
- Modify `backend/core/legacy/context_first_aid.py`（list content 防护）
- Modify `backend/chat/overflow_recovery.py`（空媒体占位）
- New `backend/chat/cache_warm_observation.py`
- Modify `backend/services/usage_tracker.py`（观测方法 + summary 注入）
- Modify `src/shared/api/usageApi.ts`、`src/widgets/chat/ContextMeter.tsx`
- New `backend/tests/unit/chat/test_image_demotion.py`
- New `backend/tests/unit/chat/test_context_pipeline_image_demotion.py`
- New `backend/tests/unit/chat/test_cache_warm_observation.py`
- Modify `backend/tests/unit/test_context_first_aid.py`（list content 用例）
- Modify `backend/tests/unit/chat/test_overflow_recovery_v3.py`（空 content 占位）
- Modify `backend/tests/unit/api/test_usage_routes.py`（summary 新块）
- Docs `docs/technical/185-context-management-optimization.md` §8.16

## 实施步骤

### 任务 1：图片降级纯函数（TDD）

- [x] 先写 `test_image_demotion.py`：保留最新 N、占位文案、混合 part、
      纯图片消息、幂等、非 list content 不变、Anthropic 形 part、env 配置
      解析（开关/keep/阈值非法回退）
- [x] 实现 `image_demotion.py`
- [x] commit

### 任务 2：管线接线 + 两处修复（TDD）

- [x] 先写 `test_context_pipeline_image_demotion.py`：压力/暖缓存门控、
      层记录与节省、关闭开关直通、preserve_structure 生效、降级 0 张
      无变化；first_aid 保留 list content；strip_media 空占位
- [x] 接管线层 + first_aid/strip_media 修复
- [x] 相关回归（test_context_pipeline / microcompact / overflow）
- [x] commit

### 任务 3：warmer 观测（TDD）

- [x] 先写 `test_cache_warm_observation.py`：warm_kept / ttl_expired /
      near_expiry 边界 / compaction 排除 / 模型切换 / prompt 缩水 /
      小 prompt / 无证据 / 零间隙 / missed_tokens 公式 / 样本上限
- [x] 实现纯函数 + `UsageTracker.cache_warm_observation` + summary 注入
- [x] `test_usage_routes` 扩展：`/usage/session` 带新块；fail-open
- [x] commit

### 任务 4：前端 + 门禁 + 文档 + 收尾

- [x] `usageApi.ts` 类型 + `ContextMeter` 展示行（有数据才渲染）
- [x] ruff / py38 扫描 / 架构棘轮（usage_tracker 基线 → 1215）
- [x] 宽口径回归（`-k context|image|media|usage|warm` 1190 passed）
- [x] 技术文档 §8.16；计划勾选
- [ ] PR（main）→ CI 绿 → 合并；win7 cherry-pick + py38 回归 + PR 合并
- [ ] 归档计划删除（双分支 docs PR）+ worktree/分支清理 + 记忆更新

## 测试计划

- 单元：图片降级矩阵、管线门控、first_aid list 防护、溢出占位、warmer
  观测纯函数表驱动。
- 集成/API：`/usage/session` 新块（含 DB 种子与 fail-open）；前端渲染
  两态（有数据/无数据）。
- 回归：`test_context_pipeline`、`test_context_microcompact`、
  `test_overflow_recovery_*`、`test_usage_tracker`、`test_usage_persistence`、
  `test_prompt_cache_attribution`、`test_cache_clock`、
  `test_agent_media_budget`、`test_chat_images`。

## 风险评估与依赖

- **图片降级前提**：历史不持久化图片，收益限于单轮多图 + 临时截图；
  文档明确边界，不宣称跨轮卸载。
- **缓存影响**：改写图片 part 会破坏前缀；由压力门控 + 暖缓存 0.85
  门槛约束，且仅当存在可降级图片时发生。
- **provider 兼容**：占位为纯文本 part，所有 provider 可承载；
  Anthropic 形（`type=image` + source）同样识别。
- **warmer 观测口径**：`near_expiry` 是"一次 keep-alive 大概率可救"的
  启发式上界；不做收益承诺；不新增表、不改写路径。
- **依赖**：无新依赖；py38 兼容（typing 风格既有）。
