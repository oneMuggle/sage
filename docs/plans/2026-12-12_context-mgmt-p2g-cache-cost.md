# 上下文管理 P2-G：缓存成本保真 / 端点感知归因 / 技能名称永不丢

> 2026-12-12 · 分支 `feat/context-mgmt-p2g-cache-cost-context` · 双分支交付（main + release/win7）

## 背景与目标

P2-E（cache warmer 观测）与 P2-F（媒体/预算口径）落地后，复盘仍有三处成本/发现面
口径缺口：

1. **写入缓存（cache-write）token 未进计费**：`usage_events.cache_creation_tokens`
   列早已存在、`UsageTracker.record()` 也已有入参，但 `llm_client` 从未从各 provider
   usage 中提取并传入 → 写溢价（Anthropic 5m ephemeral 写 = 输入价 1.25×）在成本
   估算中完全缺失，`cache_hit_rate` 分母也失真。
2. **缓存归因不感知路由**：`prompt_cache_attribution` / `CacheClock` / warmer 观测都
   假设同一缓存域；同一会话切换端点或模型（缓存域独立）时，新路由的"未知"会被
   误归因为 TTL 过期/压缩，甚至沿用旧路由的冷/暖证据做出错误门控。
3. **技能目录超预算整条丢失**：`render_catalog_block` 超 20 条或 2000 字符时把后续
   技能整条省略，模型因此误以为技能不存在；名称行成本远低于描述行，没有理由连
   名字都不给。

目标：补齐这三处口径，成本统计与缓存归因在"写缓存 + 多路由"场景下保真；技能
发现面在超预算时仍保留可调用性。不改冻结窗口/摘要等既有契约。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/core/legacy/llm_client.py` | 新增 `extract_cache_write_tokens`；三处 `record()` 调用点传 `cache_creation_tokens` |
| `backend/services/usage_tracker.py` | `estimate_cost_usd` 写溢价；`record()` 兼容分支修正；归因 `route_changed`；warmer 样本携带 endpoint |
| `backend/chat/cache_clock.py` | `observe(route_key=)` 路由键重置证据 |
| `backend/chat/cache_warm_observation.py` | 跨 endpoint 样本对跳过 |
| `backend/core/legacy/agent.py` | `_cache_route_key()` 并接线到 `observe` |
| `backend/chat/skill_catalog_window.py` | 超预算 name-only 降级 |
| `src/shared/api/usageApi.ts` / `src/widgets/chat/ContextMeter.tsx` | `route_changed` 类型 + 展示 |
| `architecture-baseline.json` | agent 4812 / llm_client 1863（棘轮协议） |

## 技术方案

### 1. cache-write token（提取 → 落库 → 计价）

- `extract_cache_write_tokens(usage)` 归一化四种形态（OpenAI 扩展
  `prompt_tokens_details.cache_write_tokens`、Anthropic 原生
  `cache_creation_input_tokens`、网关顶层 `cache_write_tokens`、Anthropic 分档
  `cache_creation.ephemeral_5m/1h_input_tokens`），解析失败 fail-open 返回 0。
- `estimate_cost_usd(..., cache_creation_tokens=)`：`prompt = uncached + cached +
  creation`，写部分按输入价 ×`CACHE_WRITE_PRICE_FACTOR`(1.25) 计，读命中 0.1×，
  三者互斥且不重复计费（creation 折入 `prompt - cached` 剩余区间）。
- **回归修正**：`UsageTracker.record()` 旧兼容分支 `if cached and not read and not
  creation` 在 creation>0 时跳过读命中回填 → 多断点请求（读命中+写缓存并存）会把
  `cache_read_tokens` 落 0。改为 `if cached and not read`（`cached_tokens` 是读命中
  别名，与写缓存互斥）。

### 2. 端点感知归因（route_changed）

- 路由键 `provider|base_url|model`；`CacheClock.observe` 检测到键变化先清空
  `_last_touch/_last_read_tokens/_ever_had_evidence`（不同缓存域证据不可沿用）。
- `prompt_cache_attribution`：相邻两次主链路请求 model/endpoint 不同 →
  `{"kind": "route_changed", 前后 model/endpoint}`，不再进入 TTL/压缩归因。
- warmer 观测：跨 endpoint 的相邻样本对直接跳过（避免把路由切换误计为 TTL 机会）。
- 前端类型加 `route_changed` 与前后路由字段；ContextMeter 展示一行"缓存上下文已
  重置：端点或模型切换"。

### 3. 技能名称永不丢

- 完整描述行仍受 `SKILLS_MAX_COUNT=20` / `SKILLS_MAX_CHARS=2000` 约束；超出条数或
  字符预算的技能降级 `- /name`；名称也放不下才省略并追加"其余技能已省略"。
- name-only 行后追加说明行"（N 个技能仅列出名称；需要描述时可调用 skill 查看）"。
- 冻结窗口契约不变：窗口内渲染结果仍逐字节稳定（窗口在压缩事件处结束重冻）。

## 实施步骤

- [x] 步骤 1：cache-write 提取器 + 三处 `record()` 接线 + 写溢价计价（commit `c48667748`）
- [x] 步骤 2：端点感知归因/时钟 + warmer endpoint 过滤 + 前端展示（commit `8a54e7c4b`）
- [x] 步骤 3：技能目录 name-only 降级 + 测试更新（commit `14235bb0c`）
- [x] 步骤 4：读命中+写缓存并存回归测试（先红后绿）+ `record()` 兼容分支修正
- [x] 步骤 5：ContextMeter route_changed 展示用例；架构棘轮基线更新
- [x] 步骤 6：技术归档 §8.19；ruff / py38 / 架构门禁全绿
- [ ] 步骤 7：推送分支 → PR（main），CI 绿后 squash 合并
- [ ] 步骤 8：cherry-pick 到 release/win7（py38 适配 + 基线/文档编号核对），PR → 合并
- [ ] 步骤 9：删除本计划（双分支 docs PR）；记忆系统更新

## 验证

- 后端定向：`test_usage_cache_write` / `test_usage_tracker` / `test_usage_routes` /
  `test_cache_clock` / `test_cache_warm_observation` / `test_skill_catalog_window` /
  `test_env_context` 共 **164 passed**。
- 前端：`ContextMeter.test.tsx` 12 passed（含新 route_changed 用例）。
- `ruff` 通过；`check_py38_compat.py` 0 违规；`architecture-check.mjs` 全绿
  （agent 4812 / llm_client 1863，usage_tracker 压回 1249）。

## 风险与后续

- **计价口径**：写溢价按 5m ephemeral 1.25× 保守估算，1h 写（2×）未分档；分档需要
  provider 标注 ephemeral_1h 的请求级数据，暂不做。
- **快照计价路径**：`price_snapshot` 分支本就无缓存折扣（含读/写），维持现状，属
  既有模型目录计价的已知限制。
- **技能目录注入体积**：name-only 后块体积略增（多出名称行），仍受 2000 字符硬预算
  约束；仅在技能数/描述超预算时生效。
- 后续候选：v8 fork 视图、投影 checkpoint cache、Office 超大 schema 瘦身。
