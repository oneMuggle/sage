# 上下文管理 P2-B 批次：缓存证据化与摘要输入裁剪阶梯

> 对标来源：hermes 的 cache clock（proved/declared 置信度）与 minimax 的压缩候选阶梯（Htrim/Hall）在 sage 的落地。P0 / P1-A / P1-B / P2-A 已双分支合并。

## 1. 背景与目标

1. **证据化缓存温热（`backend/chat/cache_clock.py`）**：P2-A 用"距上次响应 < TTL"近似温热；若 provider 从不缓存，跳过 tail_demotion 只会白白推迟压缩。本批按 hermes 口径记录每次响应 usage 的缓存证据：
   - `proven`：观测到 `cached_tokens > 0`（确实命中）；
   - `cold`：曾有缓存证据、但最近一次响应命中为 0（TTL 内检测到 break）；
   - `assumed`：provider 从未报告过命中字段（沿用 P2-A 的 TTL 假设）；
   - `unknown`：从未观测到任何响应 usage。
   `_cache_likely_warm()` 改为读时钟窗口：`proven/assumed` 且 TTL 内 → 暖；`cold` → 冷（照常修剪）。
2. **摘要输入裁剪阶梯（`backend/chat/summary_input_trim.py`）**：`compact_messages_with_prefix` 有输入上限（默认 60k），超限时当前直接退回字符串采样路径。按 minimax 的 H0→Htrim→Hall 阶梯：
   - H0：原消息（≤ 上限时现状）；
   - Htrim：把较早 70% 轮次的工具结果替换为占位（保留最近 30%）后重测；
   - Hall：清除全部工具结果内容为占位后重测；
   任一候选 ≤ 上限即可继续走"复用真实前缀"的压缩路径（摘要基于裁剪后的输入生成），失败才退回字符串/floor。

**非目标**：不做 cache warmer / provider 逐路由 TTL 表 / surface shadowing v8；不改 schema。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 新增 | `backend/chat/cache_clock.py` | `CacheClock` / `CacheWindow`（proven/cold/assumed/unknown） |
| 新增 | `backend/chat/summary_input_trim.py` | `trim_tool_results`（Htrim）/ `clear_all_tool_results`（Hall） |
| 修改 | `backend/core/legacy/agent.py` | 响应后 `cache_clock.observe(usage)`；`_cache_likely_warm` 读时钟窗口 |
| 修改 | `backend/api/chat_session_lifecycle.py` | prefix 候选阶梯（H0→Htrim→Hall） |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档 §8.11 |
| 测试 | `test_cache_clock.py`（新）、`test_summary_input_trim.py`（新）、扩展 `test_auto_compaction_prefix.py` / `test_agent_run_loop.py` | 见 §5 |

## 3. 技术方案

### 3.1 CacheClock（cache_clock.py）

- `observe(usage, *, now_monotonic=None)`：读取 `cached_tokens`（兼容 `cache_read` / `cache_read_input_tokens` / `prompt_tokens_details.cached_tokens`）；记录 `last_touch`、`last_read`、`ever_had_evidence`。
- `cache_window(now_monotonic=None) -> CacheWindow`：
  - `proven`：`ever_had_evidence` 且 `last_read > 0` 且在 TTL 内；
  - `cold`：`ever_had_evidence` 且 `last_read == 0`（TTL 内检测到 break）→ 暖=False；
  - `assumed`：无任何命中证据但 TTL 内 → 暖=True（P2-A 旧语义）；
  - `unknown`：从未 observe → 暖=False。
  - `guaranteed_until = last_touch + ttl`（暖时）。
- TTL 取 `prompt_cache_attribution.resolve_cache_ttl_seconds()`（可构造覆盖）。
- agent：`self._cache_clock = CacheClock()`；每次成功响应 `observe(response.usage)`；`_cache_likely_warm()` 返回 `cache_window().warm`。移除 P2-A 的 `_last_response_monotonic` 字段（其测试随之更新）。

### 3.2 摘要输入裁剪阶梯（summary_input_trim.py + lifecycle）

- `trim_tool_results(messages, retain_recent_ratio=0.3)`：保留最近 30% 消息不动；更早的 `role="tool"` 内容替换为 `[工具结果已在摘要输入中裁剪]`；条数/顺序/role/tool_call_id/assistant 不变（ORM 行转 dict 供摘要请求）。
- `clear_all_tool_results(messages)`：全部工具结果替换为占位。
- `_compact_session_messages` 的 prefix 分支：
  - `before ≤ 上限` → 原消息（H0）；
  - 否则 Htrim 候选 ≤ 上限 → 用 Htrim；
  - 否则 Hall 候选 ≤ 上限 → 用 Hall；
  - 逐候选尝试 `compact_messages_with_prefix` + admission 校验；全部失败才进入字符串/floor。
- 摘要由裁剪后的输入生成（模型少看旧工具细节），但落盘的前缀替换与 removed_count 仍基于原始消息，完全兼容既有持久化。

## 4. 实施步骤

- [x] 步骤 1：`CacheClock`（含 usage 归一与窗口判定）+ 测试。
- [x] 步骤 2：agent 接线（observe + `_cache_likely_warm` 改读时钟）+ 更新 P2-A 测试。
- [x] 步骤 3：`summary_input_trim`（Htrim/Hall）+ lifecycle 候选阶梯 + 测试。
- [x] 步骤 4：定向回归 + ruff + 架构棘轮。
- [ ] 步骤 5：技术文档 §8.11 + 计划勾选；PR main + win7；CI 绿后合并。

## 5. 测试计划

| 文件 | 要点 |
|---|---|
| `test_cache_clock.py` | 无观测 unknown 冷；proven 暖/超 TTL 冷；cold break（上次 0）冷；assumed 暖；usage 字段三种形态归一；guaranteed_until 正确 |
| `test_summary_input_trim.py` | Htrim 保留最近 30%、旧工具结果占位、条数/配对不变；Hall 全清；非工具消息与 assistant tool_calls 不动；ORM 行（SimpleNamespace）转换 |
| `test_auto_compaction_prefix.py`（扩展） | 超上限时 Htrim 候选走 prefix；Htrim 不足时 Hall 候选走 prefix；两者都不足退回 string |
| `test_agent_run_loop.py`（更新） | `_cache_likely_warm` 由 clock 窗口驱动（proven 暖 / cold 冷 / assumed 暖） |

## 6. 风险评估与依赖

- `assumed` 保留 P2-A 行为，只有"曾命中、近来未命中"才判冷，避免把从不缓存的 provider 误判为暖而推迟压缩。
- Htrim/Hall 只影响摘要请求的输入视图，不改持久化与 removed_count；占位文本明确标注，不会让摘要模型误以为内容真实存在。
- py38 兼容；双分支：main 合并后 cherry-pick win7。
