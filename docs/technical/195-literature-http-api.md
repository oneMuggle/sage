# 文献调研 HTTP API 与科研工作区接管（P0-2）

> 2026-12-05 新增。把 literature 流水线内核（§186）暴露为一等 REST API，并让科研工作区「文献」阶段接管真正的调研 run。
> 计划：`docs/plans/2026-12-05_research-pipeline-literature-api.md`（已完成）。

## 一、背景

P0-1（§193）之后 9 阶段流水线可端到端推进，但「文献」阶段仍是项目资料管理（贴文本），
内核（五契约 / 8 校验器 / 护照 v2）只能通过 `literature_pipeline` agent 工具使用。
本 PR 补上 HTTP 面与 UI 接管。

## 二、REST 契约（`/api/v1/literature-runs`）

运行目录固定 `<workspace_path>/.sage/literature_runs/<run_id>`（与工具层一致）。

| 端点 | 说明 |
|---|---|
| `POST ""` | `{workspace_path, topic, site_id?}` 创建 run；site_id 缺省时仅当恰好一个 profile 可用才自动选取，否则 400（站点中立性） |
| `GET ""` | `?workspace_path=&limit=` 列出 run（含 `updated_at`） |
| `GET "/{run_id}"` | `run_status` + `recovery` + `lock`（run.lock 状态）+ `stale_stages`（失效传播清单） |
| `GET "/{run_id}/next"` | 导航器 `Step`（command / llm_step / user_step / terminal） |
| `POST "/{run_id}/scope"` | `{answer}` 写 `scope.json`（内核用户答案格式：`answer` 非空） |
| `POST "/{run_id}/prepare"` | LLM 阶段 prepare → `ProvenanceRequest` |
| `POST "/{run_id}/record"` | LLM 阶段 record（五契约校验，拒绝以 `ok=false` 返回） |
| `POST "/{run_id}/run"` | 确定性阶段 assemble / gates / export |
| `POST "/{run_id}/auto"` | LLM/命令步骤自动执行（`{max_steps: 1-8}`；next_step 驱动，无 LLM 503；锁被占 409） |
| `POST "/{run_id}/validate"` | 校验器报告 |
| `POST "/{run_id}/passport"` | 护照 v2 manifest（含 counts / integrity / paths） |
| `POST "/{run_id}/prisma/screen"` | `{workspace_path, criteria?, overrides?}` → PRISMA 筛选 + 落盘报告（空池 409） |
| `GET "/{run_id}/prisma"` | 读取已落盘的 PRISMA 筛查报告（未运行 404） |
| `POST "/{run_id}/prisma/decisions"` | 记录人工纳入/排除覆盖并重算（未先运行 409） |

另有 `GET /api/v1/literature-sites` → `{sites: [{id, name}]}`（profile 列表，供 UI 选择）。

安全与错误映射：
- `workspace_path` 必须为已存在目录；`run_id` 须匹配 `^[A-Za-z0-9._-]+$` 且 resolve 后不越出运行根。
- `PipelineError` → 400（`path_escape` / 未知 stage / 契约拒绝）；`invalid_run` / 缺目录 → 404；护照异常 → 500。
- 站点字面量不得出现在 `backend/literature/`（`test_literature_no_site_literals.py` 守卫）。

## 三、内核复用

- `run_store.create_run_with_retry(root, topic, site_id)`：工具与路由共用的同秒撞目录重试（`run_id_base` 参数保留工具层测试的固定时钟缝）。
- 路由只调用内核公开函数（navigator / transactions / commands / validators / passport），不复制语义、不直接改产物。
- scope 确认写 `{"answer": ..., "confirmed_at": ..., "source": "ui"}`，与 `phases._scope_ok` 契约一致。

## 四、前端

- `src/shared/api/literatureApi.ts`：13 + 1（站点列表）个 IPC 客户端。
- `projectApi.getLocation(id)` → IPC `projects_location` → 既有只读端点
  `GET /api/v1/projects/{id}/location`（不建会话、不刷新最近打开时间）。
- `LiteratureStage` 两标签页：
  - **调研运行**（`components/literature/RunsPanel.tsx`）：选择/新建 run（含站点下拉）、
    状态卡（queries/papers/evidence/claims + 核验指示灯 + 降级横幅）、
    user_step 范围确认、llm_step 执行指引 + 「复制执行指令」、command 步一键执行、
    terminal 状态 +「生成护照」+ manifest 摘要。
  - **项目资料**（`components/literature/MaterialsPanel.tsx`）：原资料管理功能保留。
- StageGateBar：文献阶段 `disabledReason` = `next.kind !== terminal` 或终态为失败类时
  「文献流水线尚未完成：<步骤>」；`done / completed_degraded` 才允许确认推进。

## 五、非目标（后续）

- LLM 步骤自动执行（后端 auto-executor）—— 当前由智能体按「复制执行指令」走
  prepare → prompt → record。
- PDF 全文解析、claim 跳转定位。
- 文献 run ↔ research_project 护照自动绑定（P0-3）。

## 六、PRISMA 系统综述筛选与书目核验 Tier-0（2026-12-17）

评估 P1-5 前两项：系统综述筛选（PRISMA 流程计数）与书目核验字段级比对规则。

### PRISMA 系统综述筛选（`backend/literature/screening.py`）

- 确定性纯函数（无 LLM）：`screen_papers(papers, criteria, overrides)` →
  `{criteria, overrides, flow, items, generated_at}`；候选 = run 的 `papers.jsonl`。
- `ScreeningCriteria{include_keywords, exclude_keywords, min_year, max_year}`（均可选，
  `from_dict` 容错字符串/数字）；`OverrideDecision{paper_key, decision(include|exclude), reason}`。
- 判定顺序：人工覆盖 → 年份区间（缺失年份视为超界 `year_out_of_range`）→
  标题+摘要命中排除词 `excluded_keyword:<kw>`（大小写不敏感）→ 纳入词非空且全未命中
  `no_include_keyword` → 纳入。
- 去重：DOI（小写 + 剥离 `https://doi.org/` / `doi:` 前缀，缺 doi 回退 `paper_key` 的
  `doi:`）优先、其次规范化标题（`\W` 去除+小写）；保留首条，其余标 `duplicate`
  （`duplicate_of`）。重复条目携带的其余键也归并到规范首条（传递性去重）。
- `flow`：`records_identified / duplicates_removed / records_screened / records_excluded /
  exclusion_reasons / studies_included`。
- 落盘 `<run_dir>/prisma_screening.json`（`persist_report` / `load_report`）。
- 工具：`literature_pipeline` 新增 action `prisma`（payload `{criteria, overrides?}`），
  读文献池 → 筛选 → 落盘 → 返回报告；空池 `invalid_state`。
- 前端：`literatureApi.getPrisma`（404 → null）/ `prismaScreen` / `prismaDecide` +
  3 个 IPC（manifest 527 → 530）；`components/literature/PrismaPanel.tsx` 挂在
  `RunsPanel` 选中 run 下方（criteria 输入 / 流程计数 / 排除原因 / 条目列表 +
  人工「纳入/排除」覆盖按钮）。加载报告后回填 criteria 输入；重跑筛选时沿用已有
  `report.overrides`（`/screen` 的 `overrides` 为显式全量，`/decisions` 为合并）。

### 书目核验 Tier-0 字段级比对（`backend/literature/verify.py`）

- `FieldMatch{title_exact, first_author_match, year_match, matched}` +
  `compare_metadata(paper, candidate)`：
  - `title_exact`：规范化标题（`\W` 去除+小写）完全相等；
  - `first_author_match`：第一作者**姓**一致（`Surname, Given` 取逗号前，否则最后一个空白词）；
    任一侧无作者信息时按不阻断（True）；
  - `year_match`：两侧都有且不同 → False（不匹配）；任一侧缺失 → None（不阻断）；
  - `matched = title_exact and first_author_match and (year_match is not False)`。
- `metadata_matches` 委托 `compare_metadata(...).matched`（布尔语义兼容既有调用）；
  `verify_paper_metadata` 的逐源 checks 增 `fields`（字段级结果）。
- 修复旧 `_author_overlap`（全名集合重叠）的两处缺陷：仅第二作者相同会被误判为匹配；
  `Zhang, Alice` 与 `Alice Zhang` 因书写顺序不同被判不匹配。

### 测试

- `test_literature_screening.py`（6 例）：去重 / 四类排除原因 / 覆盖 / 非法覆盖 / 容错解析 / 落盘 round-trip。
- `test_literature_router.py` +5（PRISMA 端点全路径）；`test_literature_pipeline_kernel_tool.py` +2（prisma action）。
- `test_literature_claims.py` +3（Tier-0 姓变体 / 年份与缺失字段 / fields 记录）。
- 前端 `PrismaPanel.test.tsx`（5 例）+ `LiteratureStage.test.tsx` mock 同步。

## 七、测试

- 后端 `tests/unit/test_literature_router.py`（16 例）：创建/列表/状态/导航、scope 必填与推进、
  prepare request、record 契约拒绝、未知 stage、run_id 穿越、未知 run、assemble 集成、护照 manifest、
  站点自动选取 / 站点列表。
- 前端 `__tests__/LiteratureStage.test.tsx`（5 例）：工作区解析、范围确认、命令步执行、终态门控。
- IPC contract 覆盖新增 11 个命令；`test_literature_no_site_literals.py` 回归通过。

## 八、相关文档

- [§186 文献调研流水线内核](./186-literature-pipeline-kernel.md)
- [§190 科研流水线证据闭环](./190-research-pipeline-evidence-loop.md)
- [§193 科研流水线状态机与 checkpoint 推进闭环](./193-research-pipeline-state-machine.md)

## 九、对标优化 P1：PRISMA 双人盲筛 QC + 引用存在性门补强（2026-12-21）

> 对标 ARS sr-screener / 四索引存在性门（M2 批次）

- 新 `backend/literature/dual_screen.py`（纯函数）：
  - `merge_dual_decisions`：一致（include/exclude）定案；分歧 → `disagreement`、
    双方 unclear → `both_unclear`、任一侧缺失 → `missing_screen:b`
    （`unclear` 待裁定，**无静默默认**）；
  - `agreement_metrics`：po / Cohen's kappa / PABAK 三报（pe=1 时 kappa None，
    `prevalence_extreme` 标注，n=0 同形状）；`select_qc_sample`（排除条目可复现抽样，
    默认 ≥20、seed 固定）；`near_miss_items`（排除但命中纳入关键词的边界条目）；
    `apply_dual_overrides`（校验 include/exclude，保留 `pre_override`）；
    `build_dual_report` 汇总。
  - `POST /api/v1/literature-runs/{run_id}/prisma/dual`：`decisions_a` 省略时按
    criteria 确定性生成第一筛（duplicate 记 exclude）；`decisions_b` 必填
    （独立第二筛，供调用方/LLM 提供）；落盘 `prisma_dual_screen.json`。
- `verify.py` 补强：新增 `ArxivLookup`（export.arxiv.org Atom 正则解析、fail-soft；
  `_arxiv_of` 兼容 `/pdf/*.pdf` 与 `cs/xxxx`；`default_lookups` 变四索引）；
  `title_similarity` + DOI 标题相似度门（`< 0.70 → doi_mismatch`）；
  `PaperMetadataVerdict.lookup_verified` 三值（`true` / `false` 仅全 doi_mismatch /
  `unresolvable` / `skipped`）；`TTLMetadataCache`（JSON 文件、90 天 TTL、30 天 stale、
  原子写）与 `CachedLookup`（`lookup_with_age`）/ `default_lookups_cached`（只缓存
  非空候选）；`verify_run_metadata` 默认走缓存 lookups，报告增 `lookup_verified` 分布。
- 评测：benchmark 新类 `prisma_dual`（4 例）与 `citation_verification`（6 例）。
