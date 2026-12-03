# 科研流水线证据闭环（Research Pipeline Evidence Loop）

> 2026-12-03 新增。把文献调研流水线（`backend/literature/`）产出的**证据**，从"只能在 passport 里看到文件哈希"升级为"可分级、可追溯、可被下游写作直接消费"。核心目标：claim 语义分级 → passport 累积区 → research_project 与 research_writing 打通 → CLI 预览。

设计规格见 `docs/plans/2026-12-03_research-pipeline-evidence-loop.md`。

## 背景与定位

上一轮把文献流水线做成了完整的一等工具（见 [§186 文献调研流水线内核](./186-literature-pipeline-kernel.md)），但产物止步于"文件存在"：

1. **claim 判定只有方向性结论**。`verdict` 给出 `supported` / `flagged` / `unsupported`，但"引文说的事和 claim 说的事根本不是一回事"（语义不匹配）无法与"引文支持但范围更窄"（部分支撑）区分——两者都退化成 `weak`。
2. **passport 只是清单**。v1 schema 记录每个文件的 sha256，回答"材料有没有被改过"，不回答"这些材料是怎么来的、支撑了什么、哪些 claim 站不住"。
3. **调研产物与写作会话完全未接线**。`backend/research_project/` 有五阶段状态机（选题 → 文献调研 → 计划 → 实现 → 产出），但没有"写作"阶段；`backend/research_writing/` 能消费 `passport_dir`，却没有任何机制告诉它"这个护照对应哪个项目"。

本轮补齐这三段。

## 一、架构与边界

```
                 ┌─────────────────────────────────────────┐
  Layer 3c       │ claim 语义支撑确定性分级内核             │
  (semantics)    │ semantics.py：semantic_class + level     │
                 └───────────────────┬─────────────────────┘
                                     │ notes 标记 [semantic:*] [level:*]
                 ┌───────────────────▼─────────────────────┐
  Layer 3b       │ apply-claim-support → 强制 locator      │
  (support)      │ support.py：每条 claim 必须有证据定位符  │
                 └───────────────────┬─────────────────────┘
                                     │
                 ┌───────────────────▼─────────────────────┐
  Layer 3a       │ rubric 逻辑维度三级分级扣分             │
  (rubric)       │ rubric.py：contradicted > weak > ok     │
                 └───────────────────┬─────────────────────┘
                                     │
                 ┌───────────────────▼─────────────────────┐
  Layer 4        │ passport v2 证据累积区                   │
  (passport)     │ corpus.py → literature_corpus            │
                 │           → experiment_provenance        │
                 │           → claim_audit_results          │
                 └───────────────────┬─────────────────────┘
                                     │ passport_dir
                 ┌───────────────────▼─────────────────────┐
  Layer 5        │ research_project ↔ research_writing     │
  (bridge)       │ links.py / store.py / router.py          │
                 │ WRITING 阶段 + writing-session 端点      │
                 └───────────────────┬─────────────────────┘
                                     │
                 ┌───────────────────▼─────────────────────┐
  Layer 6        │ CLI：corpus-summary 预览                 │
  (cli)          │ cli.py：不导出护照也能看累积区           │
                 └─────────────────────────────────────────┘
```

依赖方向单向向下：`research_project` → `research_writing` 侧只通过 `links.py` 单点接触护照路径；`literature` 层不被 `research_project` 反向 import。

## 二、claim 语义分级（Layer 3）

### 语义问题分类

`backend/literature/semantics.py` 定义 `semantic_class`，把"引文与 claim 不匹配"细分为可诊断的类型：

| 分类 | 含义 | 典型场景 |
| --- | --- | --- |
| `none` | 语义无问题 | 引文直接支撑 claim |
| `partial_scope` | 引文支撑但范围更窄 | claim 说"普遍有效"，引文只覆盖单一场景 |
| `direction_mismatch` | 引文与 claim 方向相反 | claim 说"提升"，引文说"下降" |
| `no_support` | 引文与 claim 无支撑关系 | 引文谈的是别的问题 |
| `evidence_missing` | 缺少可判定的证据 | claim 没有绑定任何引文 |
| `unlocatable` | 证据存在但定位符不可用 | 证据没有 locator，无法核对 |

取值集合由 `semantics.SEMANTIC_CLASSES` 定义，是封闭集合。

### 支撑级别

`level_for_verdict(verdict)` 把 `verdict` 映射为三档 `support_level`（`semantics._VERDICT_TO_LEVEL`）：

- `supported` → `supported`
- `flagged` / `unclear` / `unresolved` / `unverified` → `weak`
- `unsupported` → `contradicted`
- 未知 verdict → `weak`（保守默认）

### 标记落盘位置

分级结果写入 `claim.notes`，格式为 `[semantic:<class>] [level:<level>]`。passport v2 的 `claim_audit_results` 从 `notes` 里正则提取这两个标记；没有标记的旧 claim 记为 `semantic_graded: false`，`support_level` 回退到 `level_for_verdict(verdict)`。

### 强制 locator（Layer 3b）

`apply-claim-support` 要求每条 claim 至少有一条带 `locator` 的证据支撑，否则命令失败。这保证了 `claim_audit_results[].locators` 不会大面积为空——审计区因此始终可回溯到页码 / 章节 / 段落。

### rubric 三级扣分（Layer 3a）

`rubric` 的"逻辑"维度改用三级：逻辑维度的扣分依据 claim 的 `support_level`，`contradicted` 扣分最重，`weak` 次之，`supported` 不扣。

## 三、passport v2 证据累积区（Layer 4）

### schema 版本

`PASSPORT_SCHEMA_VERSION` 从 `"1"` 升到 `"2"`。v1 的 `files[]`（路径 + sha256 + 字节数）与 `integrity` 摘要保持不变，v2 追加三个累积区。

### 三个累积区

| 累积区 | 来源 | 内容 |
| --- | --- | --- |
| `literature_corpus` | `papers.jsonl` + `query_log.jsonl` + `scope.json` | 每条文献的纳入判据、来源站点、检索式溯源（`discovered_by` 列出命中的 query id） |
| `experiment_provenance` | `provenance/<stage>/**/*.json` | 各阶段产物的 sha256 与字节数（含 `result.parts/` 分片） |
| `claim_audit_results` | `claims.jsonl` + `evidence.jsonl` | 每条 claim 的判定、语义分类、支撑级别、引文定位符 |

### 语料条目结构

```json
{
  "corpus_entry_id": "c1",
  "paper_key": "p1",
  "title": "示例论文",
  "year": "2024",
  "source_site": "demo",
  "source_query": "机器学习 综述",
  "inclusion_criterion": "聚焦大模型综述",
  "discovered_by": ["q1"]
}
```

条目按 `paper_key` 排序，保证同一份材料多次导出得到**字节级稳定**的 manifest。query id 按 `query_log.jsonl` 文件顺序分配（`q1`、`q2`…）。

检索式溯源的匹配规则：`paper.source_query` 与 `query.query` 文本一致，且若双方都有 `site_id` 则必须相同（任一方缺失视为不冲突）。

### claim 审计条目结构

```json
{
  "claim_id": "c0001",
  "verdict": "supported",
  "semantic_class": "none",
  "semantic_graded": true,
  "support_level": "supported",
  "citation_keys": ["k1"],
  "locators": [
    {"evidence_id": "e1", "paper_key": "k1", "locator": "p.5", "quote": "片段"}
  ]
}
```

### 缺失容错

三个累积区都只消费既有产物，**不产生新的运行目录字段**。文件缺失时返回空列表，保证流水线在早期阶段（只有 papers、没有 claims）就能生成护照。

## 四、research_project ↔ research_writing 桥接（Layer 5）

### WRITING 阶段

`ResearchPhase` 新增 `WRITING = "writing"`，位于 `IMPLEMENTATION` 与 `OUTPUT` 之间：

```
TOPIC_SELECTION → LITERATURE_REVIEW → PLANNING → IMPLEMENTATION → WRITING → OUTPUT
```

阶段推进规则由 `state_machine.validate_transition` 统一校验，无需改动。

### 绑定表

新增 SQLite 表：

```sql
CREATE TABLE IF NOT EXISTS research_writing_links (
    project_id TEXT NOT NULL,
    writing_session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, writing_session_id)
)
```

`ResearchProjectRepository` 相应增加两个方法：

- `bind_writing_session(project_id, writing_session_id)` — 幂等写入（`INSERT OR REPLACE`）
- `get_bound_writing_session(project_id)` — 按 `created_at DESC` 返回最新绑定，未绑定返回 `None`

### 护照目录解析

`backend/research_project/links.py` 的 `resolve_passport_dir(project, workspace_path)`：

1. 进入 `<workspace_path>/.sage/`；
2. 递归查找所有名为 `passport` 且含 `manifest.json` 的目录；
3. 按 mtime 倒序取最新；
4. 找不到返回 `None`，由调用方给出明确错误，而不是让用户手工拼路径。

### HTTP 端点

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/v1/research-projects/{project_id}/writing-session` | 请求体 `{workspace_path}`；解析护照 → 绑定 → 返回 `{project_id, writing_session_id, passport_dir}`；解析不到护照时 400 |
| `GET` | `/api/v1/research-projects/{project_id}/writing-session` | 返回 `{project_id, writing_session_id}` |

## 五、CLI 预览（Layer 6）

`corpus-summary` 子命令让使用者在**不导出护照**的前提下看到累积区内容：

```bash
python -m backend.literature.cli corpus-summary --run runs/<id>
```

输出 JSON：

```json
{
  "ok": true,
  "scope_answer": "聚焦大模型综述",
  "corpus": [ ... ],
  "claim_audit": [ ... ]
}
```

注意该子命令用 `--run-dir`（指向运行目录本身），而其他子命令用 `--run`（指向运行目录内的某个 id 目录）。

## 六、使用流程

典型的一次完整流转：

```bash
# 1. 调研阶段（既有 CLI）
python -m backend.literature.cli record-papers --run runs/<id> --json papers.json
python -m backend.literature.cli extract-claims --run runs/<id>
python -m backend.literature.cli apply-claim-support --run runs/<id> --json claim_support.json

# 2. 预览证据累积区（新增）
python -m backend.literature.cli corpus-summary --run-dir runs/<id>

# 3. 导出护照（v2，含三个累积区）
python -m backend.literature.cli passport --run runs/<id>

# 4. 项目侧绑定写作会话（HTTP）
POST /api/v1/research-projects/<project_id>/writing-session
{"workspace_path": "/path/to/workspace"}
```

第 4 步会自动在 `<workspace_path>/.sage/` 下定位第 3 步导出的护照，把 `passport_dir` 与写作会话 ID 绑定到项目。

## 七、相关文档

- [§186 文献调研流水线内核](./186-literature-pipeline-kernel.md) — 流水线本体（prepare/record/receipt、导航器、校验器）
- [§189 上下文管理优化](./189-context-management-optimization.md) — 上下文预算与压缩
- `backend/literature/README.md` — 文献模块的日常用法速查
