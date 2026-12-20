# 记忆系统优化方案（对标 Hindsight）

> 日期：2026-12-20 起草
> 参考：`/home/fz/project/agent/hindsight`（开源 agent memory，LongMemEval SOTA）
> 状态：**规划中**（不含实施）

## 0. 结论摘要

Sage 的记忆系统经过 145 文档 12 个批次（三层记忆、scope 轴、冲突消解、周反思、
质量评分、反馈闭环、归档恢复）已具备完整的「存、去重、治理」能力。对标 Hindsight 后，
差距不在存储和去重，而在**「记忆如何学习」**的六件事：

1. **缺证据化观察层（Observations）**：Sage 的 MERGE 是覆盖式重写，无证据链、
   无 proof_count、无演进史；Hindsight 的观察是「带出处引用的信念」，refine 而非覆盖。
2. **时间是单维**：只有 `created_at`（何时被告知），没有 `occurred_at`（事件何时发生）；
   「去年」「上个月」类查询无法按时间窗检索。
3. **排序是加性权重**：`0.40·relevance + 0.15·recency + 0.25·importance + 0.20·confidence`
   —— importance+confidence 占 45% 固定项，可压过相关性；Hindsight 是相关性主导 +
   ±10% 量级乘性微调（`final = CE × recency × temporal × proof`）。
4. **画像快照是手工冻结点**，缺「预写答案页」：问题固定、后台增量刷新、带
   provenance 且引用失效会自动 retraction（Hindsight 的 mental models / pages）。
5. **图是易失的标签共现图**：`tag_graph` 进程内构建、重启重建、boost ×0.1；
   Hindsight 是持久化实体图（实体的时间/语义/因果链接 + 多跳扩展）。
6. **整理无 triage 分流**：周反思整批喂 LLM；Hindsight 先用便宜判断把
   restates/chatter 直接结算（实测省约 40% LLM 调用）。

另有两个**落地级**缺口：(a) 默认 `HashEmbedder.is_semantic=False`，
语义去重（0.93 带）与向量召回整条关闭；(b) `recall_eval.py` 的
`evaluate_offline` 没有生产调用方——任何排序/阈值改动缺一把量尺。

方案分 **M1 量尺与排序 → M2 时间双维 → M3 观察层（核心）→ M4 实体图/页面/工具面**
四个里程碑推进，全部落在 SQLite + sqlite-vec + FTS5 既有栈上，不改部署形态。

---

## 1. 背景

### 1.1 Hindsight 核心设计（参考基线）

| 机制 | 要点 | 证据（hindsight 仓库内） |
|---|---|---|
| 分层记忆 | `fact(world/experience)` → `observation` → `mental model/page`，每层更便宜更稳定 | `engine/retain/fact_extraction.py`、`engine/consolidation/consolidator.py`、`docs/developer/observations.mdx`、`mental-models.mdx`、`pages.mdx` |
| Retain | LLM 抽取 what/when/where/who/why + 绝对日期 + 实体 + 因果；`world`/`experience` 按说话人定 | `fact_extraction.py`、`entity_processing.py`、`link_creation.py` |
| Recall 四路 | 语义(pgvector) / BM25 / 图(实体+时间+语义+因果) / 时间窗（查询含时间词时，窗内按相关性选并按时间桶铺开） | `engine/search/{retrieval,graph_retrieval,temporal_extraction}.py` |
| 融合与排序 | RRF(k=60) → 截断 ≤300 → cross-encoder → **乘性 boost**：`final = CE × recency × temporal × proof`（α=0.2/0.2/0.1，各约 ±10%）→ 按 rank 填 `max_tokens`（超长跳过继续、保底第一名） | `search/fusion.py`、`search/reranking.py: apply_combined_scoring`、`fact_budget.select_facts_within_budget`、`docs/developer/retrieval.md` |
| 预算二轴 | `budget(low/mid/high)`=搜索深度（100/300/1000 或 max_tokens×2.5/7.5/25%）；`max_tokens`=返回量，二者正交 | `docs/developer/retrieval.md` §Tuning |
| Consolidation | 新事实对相关 observation：restates→挂证据；chatter→丢；change→LLM 重写（保留「earlier …」演进史）；proof_count 累加；`observation_history` 每次改写留旧快照；连续相似度 ≥0.97 再让模型 merge/keep | `consolidation/{consolidator,triage,prompts}.py`、`observations.mdx` |
| Decision model | 小模型（0.8B）只做短判断：recall「是否有助于回答」、consolidation restates/chatter、reflect「证据够了没」、page「能否改变这页」；失败可回退 | `engine/decision_model.py`、`docs/developer/decision-models.mdx` |
| Mental models / Pages | 定义「问题」（name+source_query）；后台 `full/delta` 刷新，delta 用结构化块编辑（append/replace/remove 等）防整页漂移；`based_on` 溯源；源失效→retraction 改写 | `engine/mental_model_refresh.py`、`reflect/{structured_doc,delta_ops,retractions}.py` |
| 时间双维 | `occurred_start/end`（何时发生）+ `mentioned_at`（何时被告知） | `retain/fact_extraction.py`、`retrieval.md` §Understanding Time |
| 原文可展开 | `documents/chunks` 保留原文，`include_chunks`/reflect `expand` 取逐字上下文 | `retain/chunk_storage.py`、`reflect/tools.py` |
| 会话 watcher | 事件驱动检查「是否违背已记录的决策」，note 必须带逐字 quote + document_id，宁少勿错 | `engine/sessions/watch.py` |
| 安全 | Memory Defense 45 条正则 redact/block | `extensions/builtin/memory_defense_regex.py` |

### 1.2 Sage 现状（已具备）

- **三层记忆**：`backend/memory/{working,episodic,semantic}.py`；`MemoryManager`
  （`manager.py`）统一协调；`MemoryAdapter`（`backend/adapters/out/memory/adapter.py`）
  桥接 hex `MemoryPort`。
- **scope 轴**（`scope.py`：user/project/global + project_key）与 **agent 轴**
  （`agent_id` + `backend/agents/memory_policy.py`）。
- **写入链**：`extractor.py`（双向门槛 + HIGH_VALUE_KEYWORDS）→ `async_extractor.py`
  队列 → `admission.py` 批内去重 + 单轮 8 条/会话 24h 40 条配额 →
  `conflict.py` 三带判定（NOOP ≥0.97 同极性 / UPDATE 字面 [0.78,0.97) 或语义
  ≥0.93 / ADD）→ `safety.py` 扫描 → 落库（FTS 同步 + sqlite-vec 向量）。
- **检索链**：`manager.recall`（FTS5→LIKE 兜底 + `recall_pruner` 裁剪）+
  `vector_store.search`（软过滤同会话×1.5）→ `fusion.reciprocal_rank_fusion`（k=60）
  → `scoring.rank_by_composite` 四因子加性重排 → `tag_graph` 第三路（boost ×0.1）
  → 分层（core/episodic/semantic）→ `recall_eval.log_retrieval` 在线日志。
- **生命周期**：`scheduler/evolution.py` 的 Pruning / ImportanceReevaluation /
  Consolidation / Reflection（周）/ PreferenceLearning + `evolution_trigger.py`
  事件触发 + `evolution_maintenance.py` 桌面补跑。
- **画像**：`user_profile.py`（1400 字符冻结快照、会话级切面）、`project_profile.py`
  （1000 字符、按 project_key）、`summary.py`（session_summaries）。
- **注入**：legacy `get_context_with_hits` 分层预算（`chat/memory_layers.py`
  `LAYER_SHARES=0.20/0.35/0.15/0.15/0.15` + 空层回收）与 hex `MemoryContext.format`。
- **工具面**：`tools/memory_tool.py`（memory_search / memory_save）。
- **存储**：`backend/data/database.py`（v49，幂等迁移）；表：
  `memories_episodic / memories_semantic / *_fts / memories_vec(_512) /
  memories_feedback / memories_evolution_log / session_summaries /
  user_profile / project_profile / memory_recall_log / preferences`。
- **治理**：`quality_scorer.py`（五维 + 反馈修正 + 分位预算）、归档/恢复、治理面板。

### 1.3 差距矩阵

| 能力 | Hindsight | Sage 现状 | 差距 | 里程碑 |
|---|---|---|---|---|
| 观察/信念层（证据+proof+演进） | ✅ | ❌ MERGE 覆盖无证据链 | **结构性** | M3 |
| 时间双维 + 时间查询 | ✅ | ❌ 只有 created_at | **结构性** | M2 |
| 排序：相关性主导 + 乘性微调 | ✅ 乘性 ±10% | 加性 0.40/0.15/0.25/0.20 | 高 | M1 |
| 语义检索/去重默认可用 | ✅ 内置嵌入 | ❌ HashEmbedder 默认关闭语义 | 高（配置） | M1 |
| 持久化实体图 + 因果链接 | ✅ | 进程内标签共现图、×0.1、重启重建 | 高 | M4 |
| 预写答案页（自动刷新+溯源撤回） | ✅ | 手工冻结画像快照 | 中 | M4 |
| 整理 triage 分流（省 LLM） | ✅ −40% | ❌ 整批 LLM | 中 | M3 |
| 事实视角 world/experience | ✅ | ❌ 只有 category | 中 | M3 |
| 原文展开（chunks/expand） | ✅ | 有 source_message_id，无 expand 工具 | 中 | M4 |
| 离线召回评测 | ✅ evals | `evaluate_offline` 无调用方 | 中 | M1 |
| 主动提醒（watcher） | ✅ | 每轮被动 recall | 低/远期 | 可选 |
| 密钥/PII 扫描 | ✅ 45 条 | `safety.py` strict 级 | 已有 | 可选 |

---

## 2. 优化方案

### M1 量尺与排序（P0，约 1 周）

#### 1.1 离线召回评测基线（先量尺，后改任何东西）——已落地

- 新增 `backend/memory/eval/golden_set.json`：12 条合成记忆夹具 + 9 条
  标注 query（偏好/项目事实/改述/多类；含"高重要不相关干扰项"），不依赖生产数据。
- 新增 `backend/memory/eval/recall_benchmark.py`：临时 SQLite 库 → MemoryManager +
  MemoryAdapter（显式注入 HashEmbedder 走确定性关键词路径）→ 分别以
  `SAGE_MEMORY_RANK_V2=1/0` 跑 `RecallEvaluator.evaluate_offline`，输出
  v2 vs legacy 对照表（CLI：`python -m backend.memory.eval.recall_benchmark`）。
- 门禁测试 `backend/tests/unit/memory/test_memory_recall_golden.py`：
  v2 在 golden set 上不劣于 legacy 且达基线。**实测：v2 MRR 1.000 /
  recall@1 1.000 vs legacy MRR 0.833 / recall@1 0.667**
  （legacy 把高重要干扰项排到第一位，v2 修正）。
- 任何排序/阈值/嵌入改动都必须先跑这份对照，贴新旧指标再合入。
- **遗留观察**：golden set 干扰项 importance 需 <8 —— adapter 的 core 提升
  （importance≥8 → core 槽位）会把它们抬进 core，并在 `evaluate_offline`
  的 core→semantic→episodic 顺序里排到第一位；该 core 提升与「相关性主导」
  存在张力，本轮不改（不在 M1 范围）。

#### 1.2 排序改「相关性主导 + 乘性微调」——已落地（`SAGE_MEMORY_RANK_V2` 缺省启用）

- **问题**：`scoring.py` 四因子加性公式里 importance(0.25)+confidence(0.20) 是
  45% 固定项，一条与查询无关的高重要/高访问记忆靠固定项即可压过相关性命中；
  且非混合检索行 `relevance_factor` 返回 0.5 中性，进一步放大了固定项。
- **实现**（对标 `reranking.apply_combined_scoring`，`final_score` 字段）：

  ```
  relevance_rank = 1 / (1 + ln(rank))     # 按 rrf_score 排序的名次分
  final = relevance_rank
        × (1 + 0.20·(recency − 0.5))      # ±10%
        × (1 + 0.20·(importance − 0.5))   # ±10%
        × (1 + 0.10·(confidence − 0.5))   # ±5%
  ```

  - **为何不是 `rrf/(2/61)` 线性归一**：RRF 名次分差被 k=60 压得极扁
    （相邻名次 ~1.5%），±10% 的乘性微调会把它整个吞掉——secondary 又压过
    相关性。名次分 1/(1+ln rank) 对单路/加权双路 RRF 分数尺度不敏感，
    rank1→rank2 留足 2x 落差：微调只在相邻名次内洗牌，永远翻不过第 1 名，
    也无需额外相关性下限。
  - **FTS 主路径改 BM25 主排序**（`episodic._search_fts` / `semantic._search_fts`）：
    旧实现按 importance DESC / created_at DESC 静态排序——关键词路的 RRF
    名次其实是"重要性名次"，名次相关性无从谈起。现改为
    `ORDER BY bm25(fts) ASC, <旧静态键> DESC`（bm25 越小越相关，旧键做确定性
    tiebreak）。
  - **skip-vector 路径补 rrf_score**：HashEmbedder 路径此前直接沿用
    `keyword_items`（无 rrf_score → relevance 恒中性 0.5），现走单路
    `reciprocal_rank_fusion([keyword_items])` 把名次落成 rrf_score。
  - `composite_score` 字段仍照算（`domain/memory.py` 与前端仍读它），
    `rank_by_composite` 另打 `final_score` 并按它排序；`MemoryContext.format`
    排序键优先 `final_score`。`SAGE_MEMORY_RANK_V2=0` 逐位回退旧行为。
  - M3 上线后增加 `proof_count` boost（`0.5+ln(n)/10` 同类曲线，α=0.1）。
- **token 预算 packing 微规则**（对标 `select_facts_within_budget`）——已落地：
  `MemoryLayerBudget.pack_indexed`：按名次整条放得下才收、超长条目跳过自身
  继续填后面的短条目；全部放不下时保底截断第一名。manager 的
  working/episodic/semantic 三层接线。
- 验收：golden set 对照 + `test_scoring.py` / `test_memory_reflection_p4.py`
  按 v2 语义更新（legacy 断言加 `SAGE_MEMORY_RANK_V2=0` 覆盖）。

#### 1.3 默认启用语义嵌入——已落地（后端 auto-select）

- `create_embedder()` 在无显式偏好/settings/env 时，若本地 ONNX 模型文件
  就位（`onnx_model_ready(onnx_model_dir())`）**自动选择 onnx**；模型/依赖
  缺失时降级 HashEmbedder（无副作用）。此前缺省 hash 让语义去重带（0.93）
  与向量召回在默认配置下整条关闭。
- `MemoryAdapter.__init__` 新增可选 `embedder` 注入（离线评测确定性用）。
- 后续（未做）：设置页/首启引导把 `embedding_mode` 默认展示为 onnx +
  模型下载引导。

### M2 时间双维（P0/P1，约 1 周）——已落地（2026-12-20）

#### 2.1 Schema（migration v50）——已落地

```sql
-- memories_episodic / memories_semantic 各加（v50_memory_occurred_at）：
ALTER TABLE memories_episodic ADD COLUMN occurred_at INTEGER;          -- 事件发生时间 ms，NULL=偏好/未知
ALTER TABLE memories_episodic ADD COLUMN occurred_precision TEXT;      -- 'day' | 'month' | 'year' | NULL
-- semantic 表同构
```

- 语义约定：`created_at` 即 Hindsight 的 `mentioned_at`（不改名，避免大面积契约
  改动），文档中明确「被告知时间」；`occurred_at` 是「发生时间」。
- 实现：`backend/data/migrations/v50_memory_occurred_at.py` + runner 注册 v50 +
  `test_schema_migrations` 版本集更新；`EpisodicMemory.__init__` /
  `SemanticMemory._init_table` 另有同规则的幂等列补齐（绕过 init_db 的旧库/测试
  库同样安全）；`episodic.save` / `semantic.save` 新增可选
  `occurred_at` / `occurred_precision` 参数（秒级时间戳自动归一毫秒、非法 precision
  归一 NULL）；`manager.memorize` / `memorize_with_conflict_check` /
  `MemoryAdapter.store` 透传（仅显式给出时，保旧调用形态）。

#### 2.2 抽取（`extractor.py`）——已落地

- `EXTRACTION_PROMPT` 增加输出字段 `occurred_at`：事件型事实给**绝对日期**
  （prompt 注入 `today` 作参照，把「上周/去年春天」转绝对）；偏好/长期特征留 null；
  另加 `occurred_precision`（day|month|year）。
- 新增 `extractor._parse_occurred_at`：`YYYY-MM-DD`→day、`YYYY-MM`/`YYYY年M月`→
  month、`YYYY`/`YYYY年`→year、ISO datetime 取日期、数字时间戳兜底；
  不可解析返回 (None, None) 不中断提取。新字段仅在有效时进入 fact dict。
- `chat_service.extract_and_store_memory`：fact 带 `occurred_at` 且 store 签名
  支持时透传（`_store_supports_kwarg` 探测，与 title 同模式）。

#### 2.3 查询解析与检索（新模块 `backend/memory/temporal_query.py`）——已落地

- 中文时间表达解析 `parse_temporal_window(query, now_ms)`：
  显式 `YYYY年M月D日`/`YYYY-MM-DD`/`YYYY年M月`/`YYYY年` → 最近 N 天/周/月/年
  → 今年/去年/前年 → 上个月/本月/下个月 → 上周/本周/下周（周一为周起点）→
  今天/昨天/前天；无高置信表达返回 None。本地时区、纯函数。
- 信号函数：`temporal_proximity`（窗中心 1.0 / 边缘 0.0 线性）、
  `temporal_boost`（1 + 0.20·(proximity−0.5) → ±10%）、`bucket_index`、
  `spread_by_buckets`（时间桶铺开：每桶最强匹配优先，无 occurred_at 归"其余"）。
- 检索接线（`adapter.retrieve`）：query 命中时间表达时，窗内命中（按相关性选）
  乘 temporal_boost 后桶铺开排前；无 occurred_at / 窗外命中降级为兜底排在窗内
  之后（不丢弃——存量记忆 occurred_at 全 NULL）。
- 冲突消解与反思维持「最近陈述（created_at）才是当前值」；`occurred_at`
  只用于检索与展示，不参与 supersede 判定。
- 测试：`backend/tests/unit/memory/test_temporal_query.py`（11 解析 + 3 邻近/boost
  + 3 桶铺开 + 4 存储/迁移/manager + 2 extractor 解析 + adapter 窗内优先 = 全部通过）。

### M3 观察层与证据化整合（P1，核心，约 2–3 周）——后端已落地（2026-12-20），UI 未做

> **落地对照**：3.1 数据模型 = v51 迁移 `v51_memory_observations.py` +
> `backend/memory/observation.py::ObservationStore`（create/attach_evidence/
> refine+history/invalidate/remove_source_memories/search(FTS+bm25)/count_stale/
> is_stale）；3.2 整合流程 + 3.3 triage =
> `backend/memory/observation_consolidation.py`（`triage_fact` 复用 conflict
> 三带与否定极性；`ObservationConsolidator.consolidate_group` 四动作：attach
> 不调 LLM / refine 用 LLM 重写保留演进史 / LLM 缺失退化为 attach+stale
> （pending_refine）/ create；可选 `judge` 钩子与语义带；每组归属隔离），
> 由 `MemoryReflectionTask._reflect_observations` 在周反思 / 增量反思 / 冲突
> ADD 触发时接线（`observation_created/refined/attached/skipped/pending_refine`
> 统计并入 evolution_log metrics）；3.4 检索接线 = `MemoryContext.observations`
> 新字段 + `format()` 渲染【综合观察】（含 证据×N / [待整合]）+ adapter 观察层
> 检索 + `scoring.proof_factor` 乘性 boost（α=0.1，无证据行中性不变）；
> 3.5 perspective = extractor prompt + parser（缺省 world）+ 两张记忆表
> `perspective` 列 + 全链透传（仅显式给出）；3.6 = `/memory/governance` 增补
> `observations` / `observations_stale` 计数（老库缺表安全返回 0）；
> **未做**：前端记忆页观察层 UI、benchmark 第 9 类 observation op（后续批次）。
>
> **偏差说明**：create 观测文本 = 事实文本（不额外调 LLM 润色，省调用）；
> refine 的 LLM 调用逐条按簇触发；prefer_observations 去重开关未实现（后续）。

#### 3.1 数据模型（migration v51）

```sql
CREATE TABLE IF NOT EXISTS memories_observations (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,             -- 去重后的信念文本
    title TEXT,
    scope TEXT NOT NULL DEFAULT 'user',
    project_key TEXT,
    agent_id TEXT,
    category TEXT,                     -- 归属分组用（同反思的分组轴）
    proof_count INTEGER NOT NULL DEFAULT 0,
    source_memory_ids TEXT NOT NULL,   -- JSON [id, ...]
    source_quotes TEXT,                -- JSON [{memory_id, quote}]
    tags TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_evidence_at INTEGER,          -- > updated_at 即 stale（有新证据未整合）
    invalid_at INTEGER,                -- 软失效（与两层表同约定）
    supersedes_id TEXT
);
CREATE TABLE IF NOT EXISTS observation_history (   -- 每次改写留旧快照，上限 50 条/条
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT NOT NULL,
    content TEXT NOT NULL,
    source_memory_ids TEXT,
    replaced_at INTEGER NOT NULL
);
```

- 向量同步进 `memories_vec`（`memory_type='observation'`）；FTS5 虚表
  `memories_observations_fts` 与两层同构（jieba 分词）；scope/project/agent
  可见性规则复用 `scope.finalize_scope` / `is_row_visible`。

#### 3.2 整合流程（升级 `MemoryReflectionTask`，不是新起炉灶）

对标 `consolidation/consolidator.py` 的动作语义，落在现有周反思/事件触发链上：

1. **聚类**：窗口内活跃事实按 `(scope, project_key, agent_id, category)` 分组，
   组内按语义相似度聚类成信念簇（无嵌入器时按标签/字面聚类，效果降级不阻塞）。
2. **动作四选一**（由 triage 决定，见 3.3）：
   - `attach`（restates）：只挂证据——`proof_count+1`、`source_memory_ids`
     append、刷新 `last_evidence_at`，**不调 LLM**；
   - `chatter`：跳过（`admission` 已有准入，这里补「对观察无增量」判断）；
   - `refine`（change）：LLM 重写信念文本，**保留演进史**
     （「此前认为…，现已改为…」），旧文本写 `observation_history`，
     proof_count 重算、tags/时间边界合并；
   - `create`（new）：新簇写新 observation，带 source ids + quotes。
3. **不删原始事实**：observation 是「信念视图」，原始事实仍可被 recall 命中；
   新增开关 `prefer_observations`（默认关）：返回 observation 时抑制其
   source facts 的原始命中。
4. **纠错语义**：新事实否定旧事实时走 refine（历史保留），绝不静默覆盖。
5. **失效联动**：source 事实被 invalidate/删除 → 重算该 observation 的
   proof_count 与 source 集合；source 全失 → 软失效；由治理面板可一键
   「清观察重整合」。

#### 3.3 Triage 分流（Decision model 的桌面轻量替身）

- Hindsight 用 0.8B 决策模型把「restates / chatter」直接结算，实测省约 40%
  LLM 调用。桌面端不部署 GPU 小模型，用**两级替身**：
  1. 启发式：复用 `conflict.py` 三带（字面 ≥0.97 同极性 → restates；
     语义 ≥0.93 → refine 候选；无交集且无 embedding 命中 → chatter 待定），
     加 `reflection` 现有确定性近重复去重（0.97/0.92）；
  2. 可选：用户已配置本地小模型（ollama 等）时，发 typed yes/no 短问
     （「这条事实是否只是重申了已有观察？」），超时/非法输出回退启发式。
- **安全原则**：triage 只决定「能不能省 LLM 调用」，绝不成为唯一路径——
  失败一律回退现有 LLM 批量整合（与 `skipped_no_llm` 口径一致）。

#### 3.4 检索与注入接线

- observation 作为第四类结果进 `adapter.retrieve` 的 RRF 融合（单路列表），
  带 `proof_count` boost（乘性，α=0.1）。
- 注入格式：`MemoryContext` 新增 `observations` 段（【综合观察】标签），
  每条附证据条数；点击/展开可见 source 原文（复用 source 溯源字段）。
- **stale 语义**：`last_evidence_at > updated_at` 的 observation 在注入时标
  `[待整合]` 并优先排进下一轮整理窗口。

#### 3.5 抽取增强：事实视角（配合 M3）

- `extractor.py` 输出新增 `perspective ∈ {world, experience}`：
  按**说话人**判定——用户说「我买了 X」是 world（关于用户的事实）；助手
  自己的动作/结果（「我把构建脚本改成 …」）是 experience。与现有
  category 正交；注入时 experience 事实只在中相关场景出现（可选过滤）。
- 抽取内容保留理由/因果（「因为 Y 所以选 X」自然语言留在 content，不做
  结构化因果边——那是 M4 的事）。

#### 3.6 UI / 治理

- 记忆页新增「观察」层（筛选 + 卡片带 proof 徽章，展开可见证据与 history）。
- `/memory/governance` 增补 observations 计数 / stale 数 / 上次整合时间。
- `test_benchmark.py` 第 9 类增补 `observation` op（proof 重算 / stale 判定纯函数）。

### M4 实体图谱、预写答案页与工具面（P1/P2，约 2–3 周）——已落地（2026-12-20，MVP）

> **落地对照**（偏差：因果边存储表已建 `memory_links`，写入侧因果抽取/边创建未做，
> 图检索分 = tanh(共享实体数×0.5)；页面无 UI 编辑入口；markdown 投影未做）：
> - v52 迁移 `v52_memory_entities_pages.py`：`memory_entities` / `memory_entity_links` /
>   `memory_links` / `memory_pages` / `memory_page_history` + 索引。
> - `backend/memory/entity_graph.py::EntityGraphStore`：upsert_entity（规范化名/别名
>   精确归并，按 scope/project/agent 隔离）、link_memory（写入即链接，增量维护）、
>   query_memories（实体名子串命中查询 → tanh(共享实体数×0.5)，单字符实体不参与）、
>   remove_memory_links、entities_for_memory。
> - 写入接线：extractor prompt/parser 输出 `entities`（≤5，保留原文）→ chat_service
>   签名探测透传 → `MemoryAdapter.store(entities=...)` 在 ADD/UPDATE 返回路径调用
>   `_link_entities`。
> - 检索接线：`adapter.retrieve` 在 tag_graph 之后追加实体图召回（弱权重 ×0.1、
>   scope/agent 可见性过滤、已命中不重复）。
> - `backend/memory/pages.py::PagesStore`：upsert_page（幂等）/ensure_default_pages
>   （项目约定/架构决策/当前进行中三问）/refresh（delta：只读上次刷新后的新观察，
>   无新观察零 LLM 调用；有 LLM 增量改写 + history，无 LLM 确定性追加兜底）/
>   retract（来源观察失效 → 移出来源集 + `last_refreshed_at=NULL` 待刷新）/
>   list_for_project。
> - 注入：会话绑定工作区时 `adapter.retrieve` 把项目常驻页并入
>   `MemoryContext.observations`（kind=page，proof_count=来源观察数）→
>   `format()` 渲染进【综合观察】（读 DB 无检索无 LLM）。
> - 工具面：`MemoryExpandTool`（memory_expand：记忆全文 + `source_message_id`
>   对应 messages 原文片段）与 `MemoryReflectTool`（memory_reflect：分层证据包
>   页面→观察→原始事实 + citations，不做内部 LLM 循环）注册进 memory bundle，
>   工具黄金快照同步 137→139（focus 71→73 / headless 136→138 / offline 132→134）。
> - 测试：`backend/tests/unit/memory/test_entity_graph_pages.py`（14 例）。

#### 4.1 实体知识图谱（升级 `tag_graph`）

```sql
CREATE TABLE IF NOT EXISTS memory_entities (
    id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL,   -- 同 agent/scope 下小写唯一
    entity_type TEXT,                                     -- person/org/project/concept/tech
    aliases TEXT, scope TEXT, project_key TEXT, agent_id TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_entity_links (
    memory_id TEXT NOT NULL, entity_id TEXT NOT NULL,
    memory_layer TEXT NOT NULL, PRIMARY KEY (memory_id, entity_id, memory_layer)
);
CREATE TABLE IF NOT EXISTS memory_links (   -- 时间/语义/因果边（轻量）
    from_id TEXT, to_id TEXT, link_type TEXT,  -- temporal | semantic | causes
    weight REAL, created_at INTEGER
);
```

- 抽取：`extractor` 输出 `entities`（人物/组织/项目/概念/技术名词，中文专名
  保留原文不翻译）与最多 2 条 `causal` hint；别名归并（规范化 + 相似度 +
  共现，专名/标签类只做精确匹配不模糊合并——防误并）。
- 写入：`save()` 时 upsert 实体与链接（增量，不再重启重建）；历史事实
  lazy backfill。
- 检索：图路从「tag 共现 ×0.1 尾附」升级为实体种子扩展——
  `graph_score = tanh(共享实体数×0.5) + 语义链接权重 + 因果链接权重`，
  作为独立一路参与 RRF（hindsight `graph_retrieval.py` 简化版）；
  原 tag 共现路保留为回退。
- 删除/失效联动：清理孤儿实体与断边（对标 `graph_maintenance.py`）。

#### 4.2 预写答案页（Pages 简化版）

```sql
CREATE TABLE IF NOT EXISTS memory_pages (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'project', project_key TEXT, agent_id TEXT,
    name TEXT NOT NULL, question TEXT NOT NULL,      -- 常驻问题
    content TEXT NOT NULL,
    source_observation_ids TEXT,                     -- 溯源
    tags TEXT, structured_content TEXT,              -- 可选块结构
    last_refreshed_at INTEGER,
    invalid_at INTEGER,
    UNIQUE(scope, project_key, agent_id, name)
);
CREATE TABLE IF NOT EXISTS memory_page_history (...);  -- 历次版本
```

- 每工作区默认 3–5 个固定问题：项目约定 / 架构决策 / 当前进行中 / 常用命令。
  由 observation 合成（不读其它页，防反馈环）。
- **delta 刷新**：整合产生新 observation 后触发；只读取上次刷新后的新
  observation，用「编辑操作」小步改页（append/replace/remove 块）而非整页
  重写（防漂移，对标 `delta_ops.py`）；无新证据零 LLM 调用。
- **注入**：会话绑定工作区时页面随 core 层加载（读 DB，无检索无 LLM），
  增强现有 `project_profile` 手工条目；带 `last_refreshed_at` 新鲜度信号。
- **retraction**：page 记录 `source_observation_ids`；引用整体失效 →
  触发刷新重写去掉引用，basis 消失则整页重建。
- 可选导出：投影到工作区 `.sage/memory/pages/*.md` 供用户直读/编辑。

#### 4.3 工具面与原文展开

- `memory_search` 结果支持 `expand`：按 `source_message_id` 回 `messages` 表
  取原文片段（或 `include_chunks` 开关 + token 预算），回答「当时到底怎么
  说的」类问题；新增工具 `memory_expand`。
- 新增 `memory_reflect`：分层检索（pages → observations → raw facts）+
  有界循环（≤5 轮）+ 引用必须来自实际检索过的 id（对标 reflect agent，
  循环上限与 token 上限收紧）。面向研究/编码的深层问题；现有
  `memory_search` 保持简单直查不变。
- `memory_save` 工具/手工保存走 observation 证据挂接入口（新事实自动挂进
  相关观察，而非只进 raw 表）。

#### 4.4 可选 / 远期（不排期）

- **会话 watcher**：会话中用户新请求对已记录决策/约定的一致性检查
  （「违背记录」提醒），必须带逐字 quote，去重抑制，宁少勿错；可挂
  `notification coordinator`。
- **Memory Defense 扩充**：`safety.py` 正则扩展到覆盖信用卡/PII 等 45 条模式。
- **observation tree**：无 LLM 按实体分组的主题树（确定性）。

---

## 3. 明确的非目标（不照搬 Hindsight）

- ❌ 不迁 Postgres/pgvector/HNSW：SQLite + sqlite-vec + FTS5 满足单机桌面。
- ❌ 不自带决策模型/GPU 推理（hs-decide-0.8B/vLLM）：桌面 CPU 不现实 →
  启发式 triage + 可选用户本地小模型。
- ❌ 不做 multi-bank HTTP 服务 / MCP server 化：已有 scope + agent_id 轴。
- ❌ 不引入 disposition traits / mission 性格体系（对助手场景价值低）。
- ❌ 不复制 reflect 的 10 轮无界循环：有界 3–5 轮 + token 上限。

## 4. 实施步骤（里程碑清单）

- [x] **M1**（2026-12-20 完成）：golden set + 评测 runner（复用 `evaluate_offline`）→
      乘性排序（flag `SAGE_MEMORY_RANK_V2`）+ FTS BM25 主排序 →
      评测对照（v2 MRR 1.0 vs legacy 0.833）→ token packing 微规则 →
      ONNX auto-select 默认引导
- [x] **M2**（2026-12-20 完成）：v50 迁移（occurred_at/precision）→ extractor prompt →
      `temporal_query.py` → 检索时间窗/桶铺开/temporal boost
- [x] **M3**（2026-12-20 后端完成，UI/benchmark 未做）：v51 迁移（observations + history + perspective）→
      整合四动作 + history → triage 分流 → RRF/观察层接线 + proof boost + stale →
      perspective → 治理计数
- [x] **M4**（2026-12-20 MVP 完成）：v52 迁移 + 实体抽取/图检索路 → pages 表 +
      delta 刷新 + retraction + 注入 → memory_expand / memory_reflect 工具

## 5. 风险与兼容

| 风险 | 缓解 |
|---|---|
| 排序改动动既有断言（`test_scoring.py`、adapter 集成、`domain/memory.py` 读 `composite_score`） | flag 灰度 + `composite_score` 字段保留照算 + golden set 对照 |
| schema 迁移（v50/v51）双分支漂移 | 幂等迁移 + main/win7 同步清单；py38 无 `zip(strict=)` |
| 800 行棘轮 | 新模块拆分（`temporal_query.py` / `observation.py` / `entity_graph.py` / `triage.py`）+ 测试独立文件 |
| LLM 成本与无 LLM 退化 | triage 省调用 + 批处理上限（每批 ≤8 事实）+ `skipped_no_llm` 口径不变；triage 失败回退 LLM |
| 提示词变更破坏旧 parser | 新字段可选、parser 容错、prompt 版本记录 |
| 历史数据无 occurred_at/entities | lazy backfill（复用向量回填模式），不阻塞读写 |
| 观察层误合/漂移 | refine 保留 history；高风险阈值沿用 0.97/0.92；治理面板可清重整合 |
| 提示注入面扩大（观察/页面也是记忆） | 复用 `trust.UNTRUSTED_SNAPSHOT_PREFIX` 包裹与既有注入边界 |

## 6. 预期效果（验收口径）

| 指标 | 现状 | 目标 |
|---|---|---|
| 离线召回（golden set nDCG@5） | 无基线 | M1 建立基线；后续里程碑不回退 |
| 「去年/上个月」类时间查询命中 | 依赖字面命中 | 时间窗检索命中显著提升（M2） |
| 重复/碎片事实被合并后仍可追溯 | ❌（覆盖） | ✅ 证据 + history（M3） |
| 每轮整合 LLM 调用 | 全量 | −30~40%（triage，M3） |
| 跨记忆实体查询（「X 相关的所有事」） | 标签共现弱 | 实体图多跳（M4） |
| 项目知识注入 | 手工 project_profile | 自动刷新的答案页（M4） |
| 语义去重/向量召回生效 | 默认关闭 | 默认 ONNX 开启（M1） |

## 7. 参考

- Hindsight 概念文档：`hindsight-docs/docs/developer/{retain,retrieval,observations,mental-models,pages,reflect,decision-models}.md(x)`
- Hindsight 引擎：`hindsight-api-slim/hindsight_api/engine/{retain,search,consolidation,reflect,decision_model.py,mental_model_refresh.py,sessions}`；schema：`alembic/versions/o1a2b3c4d5e6_oracle_baseline.py`
- Sage：`docs/technical/{04-memory,39-memory-user-profile,145-memory-quality-optimization,158-memory-page-detail,184-memory-evolution-contract}.md`
- Sage 代码：`backend/memory/*`、`backend/adapters/out/memory/adapter.py`、`backend/scheduler/evolution*.py`、`backend/tools/memory_tool.py`、`backend/data/database.py`
