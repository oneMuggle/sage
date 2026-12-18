# 侦察稳健性（P2）：scout 模型路由 + 缓存隐私 scope + 零事实回退 + 未检查负证据下沉

> 2026-12-18 · 第五轮对标（round5）剩余 P2 建议 —— 「预研侦察缺口」四项。

**Goal:** 让 lite scout 四方面更稳健：① 走模型目录自动路由（按 task_type + tool_use 能力）；② 侦察缓存键加入会话隐私 scope（不再跨会话串个性化记忆）；③ code 后端零事实时回退通用 explore scout；④ 「未检查 / 无法核实」（UNKNOWN_NOT_CHECKED）负证据单独解析并下沉到前端 FactReconBlock。

**Architecture:** 全部围绕现有 `plan_preflight` / `scout_cache` / `scout_facts` / `research_router` 做增量；缓存键与路由均为 fail-safe（无匹配/失败回落旧行为）；负证据走独立字段 `unchecked`（不混入 `facts`/`sections`）。

## 背景与目标

round5 调研对预研侦察的剩余 P2 建议（原文）：「侦察模型路由（scout client 未传 task_type）+ 缓存键加 session/隐私 scope（现仅 goal+fingerprint，可能串个性化记忆）」「code 零事实回退 explore」「coverage/UNKNOWN_NOT_CHECKED 负证据下沉 FactReconBlock」。

- 现状：`scout_client = build_utility_llm_client() or client`（不传 task_type → auto 路由不生效）；
  `compute_cache_key(goal, fingerprint)` 不含会话身份 → 同 goal 不同会话互相命中（记忆类个性化事实串扰）；
  code 后端专属 prompt 零事实时不重试（web+complex 已有 deep 升级）；
  scout 结构化输出只有正向小节，无「未检查」负证据且前端无展示位。

## 涉及文件与模块

| 文件                                        | 变更                                                                                                                                                                                                                                               |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `backend/orchestration/llm_factory.py`      | `apply_auto_routing_overlay(..., required_capabilities=None)` + `build_utility_llm_client(task_type=None, required_capabilities=None)` 透传能力过滤                                                                                                |
| `backend/orchestration/plan_preflight.py`   | ① `scout_client = build_utility_llm_client(task_type="analysis", required_capabilities=["tool_use"]) or client`；② `_scout` 缓存 get/put 传 `scope=session_id or "global"`；③ code 后端零事实 → 通用 explore scout 回退重试一次                    |
| `backend/orchestration/scout_cache.py`      | `compute_cache_key(goal, fingerprint="", scope="")`（scope 空保持旧键）；`ScoutCacheService.get(..., scope="")`；`put` 用传入 scope 进入 key                                                                                                       |
| `backend/orchestration/research_router.py`  | `SCOUT_STRUCTURED_OUTPUT_TEMPLATE` 增可选小节 `## 未检查`（负证据，没有可省略）                                                                                                                                                                    |
| `backend/orchestration/scout_facts.py`      | `未检查`（别名 `未检查范围`/`未覆盖`）小节单独解析为 `unchecked: [{text, source}]`，不进 `facts`/`sections`；`to_detail` 非空时附 `unchecked`；`build_client_meta_json` 允许仅 `unchecked` 的 detail                                               |
| `src/shared/api/types/chatAndEventTypes.ts` | `ScoutFactsMeta.unchecked?: ScoutFact[]`                                                                                                                                                                                                           |
| `src/features/send-message/planProgress.ts` | `PlanStageState.unchecked` + `parseUnchecked(detail)` + 单调合并                                                                                                                                                                                   |
| `src/widgets/chat/FactReconBlock.tsx`       | 新增「未检查（UNKNOWN_NOT_CHECKED）」子块（`fact-recon-unchecked`，amber 样式，实时优先回落落库）；early-return 纳入 unchecked                                                                                                                     |
| 测试                                        | `test_scout_robustness.py`（新增：路由参数/缓存 scope/零事实回退）、`test_scout_facts.py`（+未检查解析/隔离/落库允许）、`test_scout_cache*.py`（scope 隔离）、`test_llm_factory_utility.py`（能力透传）；前端 `planProgress`/`FactReconBlock` 测试 |
| 文档                                        | `docs/technical/235-scout-robustness.md`（win7 §236）+ README 行                                                                                                                                                                     |

## 技术方案

1. **scout 模型路由**：`resolve_routed_chat_model` 已支持 `required_capabilities`；在 `apply_auto_routing_overlay` / `build_utility_llm_client` 增可选参数透传（默认 None，既有调用不受影响）。preflight 传 `task_type="analysis"`（powerful 档位）与 `required_capabilities=["tool_use"]`（侦察需要工具调用；无匹配时 RoutingEngine 抛错被 fail-safe 吞掉 → 回落原模型）。非 auto 路由模式无叠加。
2. **缓存隐私 scope**：`compute_cache_key` 在 scope 非空时拼入 `\x00scope` 再 sha256（scope 为空与旧键逐字一致，既有单测 `compute_cache_key("Goal")==compute_cache_key("Goal","")` 保持）。`ScoutCacheService.put(goal, scope, payload, fingerprint)` 以同一 scope 进 key；`get(goal, fingerprint="", scope="")` 对称。`_scout` 统一 `scope = session_id or "global"`（有会话 → 会话隔离；无会话 → 全局桶）。旧缓存行自然失效（缓存是优化非正确性依赖）。
3. **code 零事实回退 explore**：preflight code 分支在 `facts` 为空时再用通用 scout（`_SCOUT_SYSTEM_PROMPT` + 结构化模板，不带 code prompt / seed）以同一 runner 重试一次（`run_planning_stage` 同 stage 第二次 emit）；拿到事实即作为最终 `facts`（detail 仍走 `_detail_builder`），仍空则保持原空结果。不触发 web 的 deep 升级逻辑（`should_escalate_to_deep` 仅 web）。
4. **未检查负证据下沉**：
   - `SCOUT_STRUCTURED_OUTPUT_TEMPLATE` 在末尾指令前加 `## 未检查\n- 未能核实/未覆盖的范围（确认无法检查时才写，不猜）`。
   - `parse_structured_scout`：`_UNCHECKED_TITLES = ("未检查", "未检查范围", "未覆盖")` 小节独立收集进 `unchecked`（bullet + 来源拆解同 facts），**不进入 `sections` 与 `facts`**；仅未检查（无正向事实）也返回结构化空结构 + unchecked；只有未知 `#` 行且无任何已识别小节时仍返回 None（旧行为不变）。
   - `to_detail`：`unchecked` 非空时附加；`build_client_meta_json` 的「可落库」判定纳入 `unchecked`。
   - 前端：`parseUnchecked`（复用 `sanitizeFact` 白名单校验，上限 60）；`FactReconBlock` 渲染 `fact-recon-unchecked` 子块（标题「未检查 / UNKNOWN_NOT_CHECKED」+ 逐条文本 + 来源 chip），仅当非空时出现。

## 实施步骤

- [x] 步骤 1：写计划文档（本文件）
- [x] 步骤 2：`llm_factory` 能力透传 + preflight `scout_client` 路由参数 + 单测
- [x] 步骤 3：`scout_cache` scope 进键 + `_scout` 传 scope + 单测
- [x] 步骤 4：code 零事实回退 explore + 单测
- [x] 步骤 5：负证据后端（template/解析/detail/client_meta）+ 单测
- [x] 步骤 6：负证据前端（types/planProgress/FactReconBlock）+ 测试
- [x] 步骤 7：门禁（ruff / py38 扫描 / tsc / eslint / prettier / architecture / 定向 vitest+pytest）+ 独立 code review 修复
- [ ] 步骤 8：技术章节（main §234 / win7 §236）+ README；双分支 PR → CI 绿 → squash 合并
- [ ] 步骤 9：计划删除 docs PR 双分支 + worktree/分支清理 + 记忆更新

## 风险评估与依赖

- **路由 overlay 风险**：要求 `tool_use` 能力；目录模型若缺该能力标记会被过滤，全被过滤时 `resolve_routed_chat_model` fail-safe 返回 None → 保持默认模型，不影响既有行为。
- **缓存键变化**：一次性缓存流失效，可接受（TTL 24h 且为优化）。
- **模板新增小节**：现有结构化解析测试需兼容（未知小节行为不变；新增「未检查」成为已知负向小节）；P2-Y 影响简报边界跳过逻辑仍优先。
- **回退成本**：code 零事实才多一次 lite scout（最多 4 迭代），有 `SCOUT_TIMEOUT_ENV` 兜底。
- **双分支**：win7 cherry-pick；章节号待 runaway-guard（sage-dd，main §233 / win7 §235）合并后确认。
