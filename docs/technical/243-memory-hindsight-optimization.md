# 243 — 记忆系统优化（对标 Hindsight）

> 日期：2026-12-20（M1–M4） / 2026-12-21（后续批次 1–3：观察层 UI + benchmark + 文档归档；core 门控 + ONNX 首启引导）
> 分支：main PR #3947 `5923bac7d` / release/win7 PR #3948 `06993644c`
> 状态：**已完成**（原计划文档 `docs/plans/2026-12-20_memory-optimization-hindsight.md` 已归档入本文并删除）

参考 `/home/fz/project/agent/hindsight`（开源 agent memory，LongMemEval SOTA）。
既有记忆系统见 [04-memory.md](./04-memory.md) / [39-memory-user-profile.md](./39-memory-user-profile.md) /
[145-memory-quality-optimization.md](./145-memory-quality-optimization.md)。

## 1. 差距诊断

Sage 已有三层记忆 + scope/冲突消解/周反思/质量治理，对标后差距在「记忆如何学习」：

1. **缺证据化观察层**：MERGE 覆盖式重写，无证据链 / proof_count / 演进史；
2. **时间单维**：只有 `created_at`（何时被告知），无 `occurred_at`（事件何时发生）；
3. **排序加性**：`0.40·rel + 0.15·rec + 0.25·imp + 0.20·conf`，importance+confidence
   共 45% 固定项可压过相关性（hindsight 是相关性主导 + ±10% 乘性微调）；
4. **画像只有手工冻结点**，缺「预写答案页」（常驻问题 + 后台增量刷新 + provenance/retraction）；
5. **图是进程内易失的标签共现图**（重启重建、boost ×0.1），非持久化实体图；
6. **整理无 triage 分流**（hindsight 用便宜判断结算 restates/chatter，实测省 ~40% LLM 调用）。

落地级缺口：默认 `HashEmbedder.is_semantic=False` 把语义去重/向量召回整条关掉；
`recall_eval.evaluate_offline` 无生产调用方（排序改动缺量尺）。

## 2. M1 — 量尺与排序

- **离线评测基线**：`backend/memory/eval/golden_set.json`（12 条合成夹具 + 9 条标注
  query，含"高重要不相关干扰项"）+ `recall_benchmark.py`（临时 SQLite → MemoryManager +
  MemoryAdapter(HashEmbedder) → `SAGE_MEMORY_RANK_V2=1/0` 对照）。门禁测试
  `test_memory_recall_golden.py`：**v2 MRR 1.000 / recall@1 1.000 vs legacy 0.833 / 0.667**。
  任何排序/阈值/嵌入改动先跑这份对照。
- **v2 乘性排序**（`scoring.py::final_score`，`SAGE_MEMORY_RANK_V2` 缺省启用、`=0` 回退）：

  ```
  relevance_rank = 1 / (1 + ln(rank))     # 按 rrf_score 排序的名次分
  final = relevance_rank × (1+0.20(recency−0.5)) × (1+0.20(importance−0.5))
                        × (1+0.10(confidence−0.5)) × (1+0.10(proof−0.5))
  ```

  - 为何不用 `rrf/(2/61)` 线性归一：RRF 相邻名次差 ~1.5%，被 ±10% 微调整个吞掉；
    名次分对单路/双路 RRF 尺度不敏感，rank1→rank2 留足 2x 落差。
  - `composite_score` 仍照算（UI/旧调用方读取）；`rank_by_composite` 另打
    `final_score` 并按它排序；`MemoryContext.format` 排序键优先 `final_score`。
  - `proof_factor`：观察行证据强度 `0.5+ln(proof_count)/10`（无证据行中性，boost=1）。
- **FTS 主路径改 BM25 主排序**（`episodic._search_fts` / `semantic._search_fts`）：
  旧实现按 importance/created 静态排序，关键词路名次不含相关性；现
  `ORDER BY bm25(fts) ASC, <旧静态键> DESC`。
- **skip-vector 补 rrf_score**：HashEmbedder 路径走单路 `reciprocal_rank_fusion([keyword_items])`。
- **token 预算 packing 微规则**：`MemoryLayerBudget.pack_indexed`（整条放得下才收、
  超长跳过继续、全放不下保底截断第一名），manager working/episodic/semantic 接线。
- **onnx 自动选择**：`create_embedder` 在无显式偏好/settings/env 且模型文件就位时缺省
  选 `onnx`（缺失仍降级 hash）；`MemoryAdapter` 支持 `embedder` 注入（评测确定性）。
- ~~遗留观察~~（后续批次 3 已解决）：adapter 的 core 提升（importance≥8 → core 槽位）与
  「相关性主导」有张力（golden set 干扰项需 importance<8 规避）—— 批次 3 在 v2 下改为
  「相关性前缀门控」：只有融合排序头部连续的高重要命中可提升进 core（遇到低重要命中
  即停止），干扰项恢复 importance 9 后 v2 仍 MRR/recall@1 = 1.000（见 §6.2）。

## 3. M2 — 时间双维

- **迁移 v50**：`memories_episodic/semantic` 新增 `occurred_at INTEGER`（ms，
  NULL=偏好/未知）与 `occurred_precision TEXT`（day|month|year）；store `__init__` 同规则
  幂等列补齐；`save` 秒级时间戳自动归一毫秒、非法 precision 归一 NULL。
- **抽取**：`EXTRACTION_PROMPT` 注入 `today` 参照 + occurred_at/occurred_precision 字段；
  `_parse_occurred_at` 支持日期字符串/时间戳/ISO。
- **`temporal_query.py`**：中文时间表达 → 时间窗（显式年月日/年月/年 → 最近 N 天/周/月/年
  （含中文数字 十/二十/二十五）→ 今年/去年/前年 → 上个月/本月/下个月 → 上周/本周/下周
  （周一为周起点）→ 今天/昨天/前天）；极值年份不抛异常返回 None。
  `temporal_proximity`（中心 1/边缘 0）、`temporal_boost`（±10%）、`spread_by_buckets`
  （时间桶铺开：每桶最强匹配优先）。
- **检索接线**：`adapter.retrieve` 命中时间词时窗内命中按相关性 + 桶铺开排前，窗外/NULL
  命中降级为兜底（不丢弃）；冲突消解/反思仍以 created_at（陈述时间）为当前值判据。

## 4. M3 — 观察层（证据化信念）

- **迁移 v51**：`memories_observations`（content/title/scope/project_key/agent_id/category/
  proof_count/source_memory_ids/source_quotes/tags/created_at/updated_at/last_evidence_at/
  invalid_at/supersedes_id）+ `observation_history`（每次 refine 旧文本快照，上限 50/条）+
  `memories_observations_fts`；两记忆表补 `perspective` 列（world|experience）。
- **`observation.py::ObservationStore`**：create / attach_evidence（restates：只挂证据，
  last_evidence_at 前移、updated_at 不动 → stale）/ refine（重写 + history + updated_at
  前移清 stale，证据并集）/ invalidate / remove_source_memories（证据清空→软失效）/
  observations_sourced_from / search（FTS bm25 + LIKE 兜底，scope/project_key/agent 过滤）/
  list_paged / count_stale / `is_stale`（last_evidence_at > updated_at）。
- **`observation_consolidation.py`**：`triage_fact`（复用 conflict 三带+否定极性：
  字面 ≥0.97 同极性 → attach；[0.78,0.97) 或否定翻转 → refine；语义余弦 ≥0.93 → refine；
  否则 create）+ `ObservationConsolidator.consolidate_group`：按 `(scope, project_key,
  agent_id)` 归属隔离（候选池只含同 agent：None=共享）；attach 不调 LLM；refine 用 LLM
  重写并保留演进史，LLM 缺失/超预算退化为 attach+stale（pending_refine）；create 内容=事实
  文本；`llm_budget` 上限 + `should_cancel` 取消响应。
- **反思接线**：`MemoryReflectionTask._reflect_observations`（只消费活跃行
  `_filter_active_rows`——去重/LLM 合并失效的行不复活；`observation_llm_max_calls` 默认 10
  含页面刷新；`EvolutionTaskCancelled` 透传）；stats `observation_created/refined/attached/
  skipped/pending_refine/pages_refreshed` 并入 evolution_log。
- **检索与注入**：`MemoryContext.observations` 新字段 + `format()` 渲染【综合观察】
  （证据×N / [待整合]）；adapter 观察层检索（`limit*4` 候选 + agent 下推 + `is_row_visible`
  过滤防饥饿）。
- **perspective**：extractor 输出（按说话人判定，缺省 world）+ 全链透传（仅显式给出）。
- **治理**：`/memory/governance` 增补 `observations` / `observations_stale` 计数。
- **失效联动** `linkage.py::on_memory_invalidated`：episodic/semantic 的
  delete/invalidate → 观察证据重算 → 页面 retract → 实体图清链接（best-effort）。

## 5. M4 — 实体图、预写答案页与工具面

- **迁移 v52**：`memory_entities` / `memory_entity_links` / `memory_links` /
  `memory_pages` / `memory_page_history` + 索引。
- **`entity_graph.py::EntityGraphStore`**：实体 upsert（规范化名/别名精确归并，按
  scope/project/agent 隔离；专名不做模糊合并防误并）、link_memory（写入即链接，增量维护）、
  query_memories（实体名子串命中 → `tanh(共享实体数×0.5)`，单字符实体不参与）、
  remove_memory_links。写入接线：extractor `entities`（≤5 保留原文）→ chat_service 探测
  透传 → `MemoryAdapter.store(entities=)` → `_link_entities`；检索接线：adapter 在 tag_graph
  后追加实体图召回（弱权重 ×0.1、可见性过滤）。
- **`pages.py::PagesStore`**：常驻问题页（默认三问：项目约定/架构决策/当前进行中）——
  upsert_page 幂等 / ensure_default_pages / refresh（delta：最近活动时间 > 上次刷新；
  无新观察零 LLM 调用；有 LLM 增量改写 + history；无 LLM 确定性追加兜底）/ retract
  （来源观察失效 → 移出来源集 + last_refreshed_at=NULL 待刷新）/ list_for_project。
  注入：会话绑定工作区时项目页并入 `MemoryContext.observations`（kind=page）。
  反思接线：`_reflect_observations` 对项目归属整合后 delta 刷新页面。
- **工具面**：`MemoryExpandTool`（`memory_expand`：记忆全文 + source_message_id 对应
  messages 原文；上下文+失效行拒绝+可见性校验 fail-closed）、`MemoryReflectTool`
  （`memory_reflect`：分层证据包 页面→观察→事实 + citations，不做内部 LLM 循环，可见性
  过滤）。注册进 memory bundle；工具黄金快照 137→139（focus 71→73 / headless 136→138 /
  offline 132→134）；`TOOL_CAPABILITIES` / `tool_names` / `toolCapabilities.ts` 同步。
  未做：`memory_links` 因果边写入侧、pages markdown 投影（后续批次 2 已补：见 §6.1）。

## 6. 后续批次（2026-12-21）

- **观察层前端 UI**：后端 `backend/api/legacy_memory_observation_routes.py`
  （`GET /memory/observations` 分页 + `GET /memory/observations/{id}` 详情：sources 回查
  episodic/semantic + history；老库缺表按空/503）；Electron `get_observations` /
  `get_observation_detail` 路由；`memoryApi.getObservations/getObservationDetail`（类型
  `ObservationRecord/ObservationsResponse/ObservationDetailResponse`）；前端
  `src/widgets/memory/ObservationBrowser.tsx`（记忆页挂 ProjectProfileCard 与
  MemoryBrowser 之间：证据×N 徽章 + 待整合徽章 + 展开证据来源/演进史、详情按 id 缓存、
  无观察静默不渲染）。
- **benchmark 第 9 类 observation op**：`_eval_memory_governance` 新增 `op="observation"`
  （stale_flags / proof_gt_half / triage_kind / triage_target 纯函数）；
  `benchmark_cases.json` 新增 4 条用例（stale+proof、triage attach/refine/create）；
  `_check_expected` known 键扩充。
- **文档归档**：本文件（取代 `docs/plans/2026-12-20_memory-optimization-hindsight.md`）。

### 6.1 后续批次 2（2026-12-21）

- **`prefer_observations` 去重开关**：`SAGE_PREFER_OBSERVATIONS=1`（缺省关）。
  `adapter.retrieve` 返回 observation 时，按 `source_memory_ids` 抑制其证据来源原始
  事实在 episodic/semantic/core 的重复命中（信念+原文不双份注入）。
- **`memory_links` 因果/时间边**：`EntityGraphStore.link_memories`（幂等替换）/
  `links_for_memory`（出/入边）；`query_memories` 在实体打分后追加 memory_links 一跳
  扩展（`CAUSAL_LINK_TYPES = causes/caused_by/temporal`，邻居分 = weight × 0.5 ×
  max(seed_score, 0.2)，新邻居标 `via_links`）。写入侧：冲突消解 UPDATE 写 `temporal`
  边（new→old，`conflict.apply_update`，best-effort）；extractor 输出可选 `caused_by`
  短语（prompt/parser，null 忽略）→ chat_service 探测透传 → `adapter._link_causal`
  用 `recall(caused_by)` 解析最相关既有记忆写 `caused_by` 边（weight 0.5，解析不到跳过）。
- **预写答案页 markdown 投影**：`PagesStore.refresh` 成功后 `project_markdown` 把页面写到
  `<project_key>/.sage/memory/pages/<name>.md`（YAML frontmatter：name/question/
  updated_at/sources + 正文；文件名安全化保留中文）；项目目录不存在/未绑定静默跳过
  （不制造垃圾目录）。

### 6.2 后续批次 3（2026-12-21）

- **core 提升相关性前缀门控（M1 遗留修正）**：`adapter.retrieve` 的
  importance≥8 → core 提升在 v2 排序下只作用于**融合排序头部连续的高重要命中
  前缀**（从第一名起；遇到第一条 importance<8 的命中即停止提升）
  —— core 层在注入/评测顺序上先于 episodic/semantic，无条件硬提升会把弱相关
  高重要干扰项抬到相关性第一名之前，与「相关性主导」冲突。其余高重要命中留在
  原层按 `final_score` 排（importance 已有 ±10% 乘性微调）；legacy
  （`SAGE_MEMORY_RANK_V2=0`）保持旧行为。golden set 三个干扰项 importance 7→9
  恢复「高重要不相关干扰项」原意：v2 仍 MRR 1.000 / recall@1 1.000（修复前
  0.889 / 0.778）。新增单测 `TestCorePromotionRelevanceGate`（4 例：v2 前缀
  全量提升 / 遇低重要命中即停止 / 弱相关干扰项不越级 / legacy 旧行为）。
- **ONNX 首启引导**：`settingsRegistry.embedding_mode` 缺省值 `'hash'`→`'onnx'`
  （与 M1 后端 auto-select 一致）+ 描述/选项更新；设置页 `MemoryTab`：
  `semantic===false` 时展示引导（模型未就绪 → 下载约 90 MB 自动启用；已就绪 →
  点击「启用语义嵌入」），下载/本地导入成功后自动 `embedder_select('onnx')`
  （下载→启用闭环）；首启向导 `OnboardingWizard` 完成页在 Electron 下载桥
  （`modelDownload`）可用时提供可选「下载语义模型」入口（成功即尝试
  `embedder_select('onnx')`）；zh/en i18n 补齐（`settings.memory.embedder_onnx_guide_*`
  / `wizard.embedder.*`）。

## 7. 测试与关键文件

- 新增：`backend/tests/unit/memory/{test_memory_recall_golden,test_temporal_query,
  test_observation,test_entity_graph_pages}.py`、`backend/tests/api/
  test_memory_observation_routes.py`、`src/widgets/memory/__tests__/ObservationBrowser.test.tsx`。
- 更新：`test_scoring.py`（TestRankV2）、`test_memory_reflection_p4.py`（v2 + legacy flag
  回退）、`test_memory_layers.py`（TestPackIndexed）、`test_embedder_factory.py`（onnx
  auto-select）、`test_schema_migrations.py`（v50-52）、`test_tool_bundles_parity.py`
  （黄金快照）、`test_retrieval_tuning.py`（skip-vector 单路 RRF 语义）；
  批次 3：`test_memory_adapter.py`（TestCorePromotionRelevanceGate）、
  `MemoryTab.embedderOnnx.test.tsx`、`OnboardingWizard.test.tsx`（ONNX 首启引导）。
- 核心模块：`backend/memory/{scoring,temporal_query,observation,observation_consolidation,
  entity_graph,pages,linkage,extractor,episodic,semantic,manager}.py`、
  `backend/adapters/out/memory/adapter.py`、`backend/scheduler/evolution.py::
  MemoryReflectionTask._reflect_observations`、`backend/data/migrations/v50/v51/v52`、
  `backend/memory/eval/`（golden set + runner）。
- 兼容与约束：v50-52 幂等迁移（老库安全）；`SAGE_MEMORY_RANK_V2=0` 回退旧排序；双分支
  main + release/win7 同步（win7 基线对齐 v49，迁移编号一致）；py38 兼容（import
  from __future__ / isinstance tuple / 无 zip strict）；架构 800 行棘轮基线按协议登记
  （adapter.py、episodic/semantic/manager/evolution 等）；
  `memory_layers.memory_budget` 分层预算等既有能力交互保持。
