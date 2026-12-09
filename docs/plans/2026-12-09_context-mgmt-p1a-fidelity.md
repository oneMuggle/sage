# 上下文管理 P1-A 批次：压缩保真与鲁棒性

> 对标来源：第三轮 8 项目复盘（`sage-context-mgmt-agent-projects-survey.md` 末段）的 P1 建议中，压缩保真/鲁棒性核心五项。P0 批次已双分支合并（main `cf3847508` / win7 `47ec93bcc`）。

## 1. 背景与目标

P0 解决了缓存断点、压缩风暴拦截、运行态携带与核算精度。P1-A 聚焦"压缩本身的质量与失败治理"：

1. **摘要质量审计 + 一次纠错重试**（openclaw `compaction-safeguard-quality.ts`）：小节完整性 + 关键标识符逐字覆盖；不达标重试一次，仍有问题只告警不阻断。
2. **压缩产物 final admission**（minimax `final admission` 的 sage 化）：每级压缩结果落盘前重测预算，不达准入则降级下一级，最后兜底机械截断。
3. **摘要输入采样细化**（openclaw `conversation-serialization.ts`）：中间段优先保留老 user 消息；超长单行按预算裁剪而非直接丢弃。
4. **失败冷却阶梯**（hermes `_TIMEOUT_COOLDOWN_LADDER`）：熔断冷却 60s→300s→900s 阶梯 + 失败分类（timeout/rate_limit/terminal/other）。
5. **prepared compaction 门控**（opencode）：仅最近活动在缓存 TTL 内才启动后台预计算；换入时 tail ≤ 准入预算 40%；连续失败 2 次后停到下次压缩成功。

**目标**：摘要不丢针尖事实且模板可校验；压缩后必定真正回到预算内；长对话中段的用户意图不因采样丢失；provider 故障不会引发无休止重试；后台预计算不做无效 LLM 花费。

**非目标**：不做候选阶梯 Hmid/Hmin、不做 cache clock/warmer、不做通用增量公告/工具按需披露（留 P1-B）；不改 schema。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 新增 | `backend/chat/summary_audit.py` | 审计纯函数 + 一次纠错重试编排 |
| 修改 | `backend/chat/compaction_floor.py` | 暴露 `anchor_tokens_for_audit`（复用锚点统计） |
| 修改 | `backend/chat/compaction.py` | 两条摘要路径接入审计/重试；采样细化；失败分类接线 |
| 修改 | `backend/chat/prepared_compaction.py` | 预计算审计；失败预算；`note_compaction_completed` |
| 修改 | `backend/chat/compaction_breaker.py` | 冷却阶梯 + `classify_failure` |
| 修改 | `backend/api/chat_session_lifecycle.py` | final admission + prepared 缓存门控/tail 上限/成功通知 |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档 §8.8（win7 §189） |
| 测试 | `test_summary_audit.py`、`test_compaction_sampling.py`、`test_compaction_breaker_ladder.py`、`test_prepared_gating.py`，扩展 `test_compaction_floor.py` / 集成 `test_chat_auto_compaction.py` | 见 §5 |

## 3. 技术方案

### 3.1 摘要质量审计（`summary_audit.py`）

- 必需小节：全量 7 节（目标/决策/涉及文件与代码/错误与修复/关键事实/待办事项/当前状态与下一步）；增量摘要 4 节（目标/决策/关键事实/待办事项）。
- 审计项：`missing_sections`（必需小节缺失）、`duplicated_sections`（同名小节重复）、`missing_anchors`（关键标识符未逐字出现）。
- 标识符来源：`compaction_floor.anchor_tokens_for_audit(messages, limit=10)` —— 复用现有类别化锚点统计，只取「编号 / 提交 / 路径 / 链接」四类（跳过错误长句与技能账本），类内按词频+近期排序，每类 ≤4、总数 ≤10、长度 ≤120 字符。
- 纠错：`audit_with_repair(digest, messages, *, incremental, repair_call)`——审计不通过时构造修正指令（列出缺失小节/重复小节/必须逐字保留的标识符），调用 `repair_call` 一次；新稿违规数更少才采用，否则保留原稿。任何异常/空稿 → 保留原稿。**审计永不阻断压缩**（fail-open）。
- 接入：`compact_messages`（字符串路径）与 `compact_messages_with_prefix`（chat 路径：追加 assistant 草稿 + user 修正指令）以及 prepared 后台 pass 共用同一编排。

### 3.2 压缩产物 final admission

- `_compact_session_messages(..., admission_limit)`：每级结果满足 `estimate(result) <= admission_limit` 且 `estimate(result) < estimate(messages)` 才提交；否则记 warning 并降级下一级。
- 三级链路变为：prefix（准入失败→）字符串（失败→）floor（失败→）机械截断；新增模式 `"mechanical"`，压缩事件层名 `mechanical_fallback`。
- `_try_splice_prepared` 同样做准入校验（预计算命中不等于可提交）。
- `admission_limit` 传压缩阈值（`threshold`）；未传（0/None）保持旧行为。

### 3.3 采样细化（`sample_messages_for_summary`）

- 中间段（25% 预算）先按 `[user]:` 行保留老 user 消息（最多占中间段预算的 50%），剩余预算做均匀采样——长对话中段的用户意图不再被均匀采样吞掉。
- 超长单行：各段预算装不下时按"头 60% + 尾部 40%"裁剪后尝试装入（最小 80 字符），尾部保留诊断信息（traceback/error/exit code 等常在末尾）；装不下才丢弃。
- 返回结构与省略计数口径不变。

### 3.4 失败冷却阶梯（`compaction_breaker.py`）

- `COOLDOWN_LADDER = (60, 300, 900)`：第 N 次熔断使用 `ladder[min(N-1, 2)]`；显式 `cooldown_seconds` 构造参数保持旧行为（测试兼容）。
- `classify_failure(exc) -> "timeout" | "rate_limit" | "terminal" | "other"`：按异常类型名与消息关键词（timeout/429/overload/rate limit/401/403/auth/quota）分类，仅用于日志与后续策略，不改变熔断阈值。
- 半开成功后 `record_success()` 重置失败数与阶梯计数；半开探测失败会再次累计 3 次进入下一档冷却。
- `compaction.py` 两处 `record_failure()` 改为传分类结果。

### 3.5 prepared compaction 门控（`prepared_compaction.py` + lifecycle）

- 缓存有效性：`_maybe_auto_compact_session` 启动后台 pass 前检查会话最近一条消息时间；距现在 ≤ `SAGE_PREPARED_CACHE_TTL_SECONDS`（默认 300s）才启动（近似 provider 前缀缓存仍温热），否则跳过并记日志。
- 失败预算：连续失败 2 次后 `should_prepare` 恒 False，直到 `note_compaction_completed()`（任何一次压缩成功落盘后调用）重置。
- 失败退避：60s 起，按失败次数指数退避到 300s 上限。
- 换入 tail 上限：`_try_splice_prepared` 要求保留尾部估算 ≤ `admission_limit * 0.4`，超出则丢弃候选、退回同步压缩。

## 4. 实施步骤

- [ ] 步骤 1：summary_audit（含 `anchor_tokens_for_audit` 重构）+ 两条路径接入 + 测试。
- [ ] 步骤 2：final admission（lifecycle + `_try_splice_prepared` + mechanical 模式）+ 测试。
- [ ] 步骤 3：采样细化 + 测试。
- [ ] 步骤 4：冷却阶梯 + 失败分类 + 接线 + 测试。
- [ ] 步骤 5：prepared 门控（缓存 TTL / tail 40% / 失败预算 / 成功通知）+ 测试。
- [ ] 步骤 6：定向全量回归 + ruff + 架构棘轮。
- [ ] 步骤 7：技术文档 §8.8 + 计划勾选；PR main + win7 cherry-pick；CI 绿后合并（延续本会话委托）。

## 5. 测试计划

| 文件 | 要点 |
|---|---|
| `test_summary_audit.py` | 7/4 节完整性与重复检测；编号/SHA/路径/链接缺失检出；普通文本不误报；修复稿更优才采用；修复异常/空稿保留原稿 |
| `test_compaction_sampling.py` | 中间段老 user 行优先保留；超长行裁剪后装入（含省略号/尾部保留）；预算上限；小输入不裁剪 |
| `test_compaction_breaker_ladder.py` | 60→300→900 阶梯；成功后重置；`classify_failure` 四类；显式 cooldown 参数保持旧语义 |
| `test_prepared_gating.py` | 缓存 TTL 门控（新旧消息）；连续失败 2 次停用、成功通知后恢复；tail >40% 准入拒绝 |
| 扩展 `test_chat_auto_compaction.py` / lifecycle 测试 | final admission 拒绝时降级并最终机械截断（mode=mechanical）；成功压缩后 prepared 失败计数清零 |

## 6. 风险评估与依赖

- 审计/重试只增加"失败时的一次 LLM 调用"，且不阻断压缩；修复稿采用条件为"违规更少"，不会让质量变差。
- final admission 的准入线用压缩阈值本身，避免引入新预算口径；估算失败按通过处理（fail-open）。
- 采样细化只调整中间段内部优先级与单行裁剪，省略计数语义不变。
- 冷却阶梯对首轮故障更激进（60s vs 旧 300s），半开探测失败后才升级；显式参数路径完全保留旧行为，既有测试不受影响。
- prepared 门控以"最近消息时间"近似缓存温热，保守方向（宁可少预计算，不多花 LLM）；失败预算由成功压缩重置，避免永久停用。
- py38 兼容；双分支：main 合并后 cherry-pick 到 release/win7（baseline 按各分支实测）。
