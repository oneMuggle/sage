# 嵌入检索接地（全文通道）：passport 全文索引 + 混合检索接入写作/审稿

> 「科研流水线与智能体能力整合」的后续里程碑第 1 项首切片。
> 批次 3 的词面选片（摘要/claims）已双分支落地；本计划补上**全文通道**：
> 从文献运行目录的 PDF（`<run_dir>/pdf/`）抽取文本建索引，按查询做
> FTS5 关键词检索，配置了 embedding 端点时叠加向量检索（RRF 融合），
> 结果作为新的 `fulltext` 证据单元进入写作与审稿的 grounding（预算内、
> 白名单约束、fail-open 回退到现有词面选片）。

## 背景与事实（调研结论）

- 文献技能约定 PDF 下载到 `<run_dir>/pdf/`（`literature-research/SKILL.md`）；
  `PaperRecord.fulltext_path` 字段存在但生产链路未写入——从 run 目录扫描
  `pdf/**/*.pdf` 更可靠，`papers.jsonl` 的 `fulltext_path` 命中时优先。
- PDF 文本抽取：PyMuPDF 双分支可用（main `>=1.25,<2`；win7 `1.24.11`）。
  `office/pdf.read_pdf` 偏重（表格/图片/预算），本模块用 fitz 轻量直取 `page.get_text()`。
- 嵌入与索引范式：`backend/tools/workspace_index.py` 已实现
  SQLite + FTS5 + 嵌入（OpenAI 兼容 `/embeddings`，配置取
  `app_settings.modelSelections.embeddingModel`）+ 加权 RRF；本计划复用
  同样的存储与嵌入调用方式，但不共用其 workspace 目录假设。
- 检索器注入：`backend/agents/rrf.reciprocal_rank_fusion(rankings, k, top_k)`。
- 离线/未配置 embedding 时：FTS5 关键词检索仍可用（确定性）；嵌入失败
  fail-open 只走 FTS。

## 涉及的文件

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/literature/fulltext_index.py` | 新增 | run 定位 / PDF 收集 / 文本抽取 / 分块 / SQLite(FTS5+向量) 索引 / 混合检索（纯逻辑 + 可注入 extractor/embedder） |
| `backend/tests/unit/test_fulltext_index.py` | 新增 | 分块、索引、FTS、向量 RRF、缓存重建、fail-open |
| `backend/literature/grounding.py` | 修改 | `EvidenceUnit` 增 `fulltext` kind；`build_grounding_block/build_review_digest` 接受 `fulltext_hits`（claims → fulltext → abstracts 预算合并；白名单过滤在调用侧） |
| `backend/tests/unit/test_literature_grounding.py` | 修改 | fulltext 单元排序/预算/渲染测试 |
| `backend/services/fulltext_retriever.py` | 新增 | 组装默认 embedder（workspace_index 配置 + wiki 嵌入协议，懒加载）；`aretrieve(passport_dir, papers, query, allowed_keys, top_k)`（线程池执行、fail-open） |
| `backend/tests/unit/services/test_fulltext_retriever.py` | 新增 | 注入 fake extractor/embedder；无 PDF/无配置回退；缓存复用 |
| `backend/research_writing/section_writer.py` | 修改 | `generate(..., fulltext_hits=())` 透传 |
| `backend/research_writing/prompts.py` | 修改 | 分节写作 grounding 合并 fulltext 单元（白名单内 key） |
| `backend/research_writing/router.py` | 修改 | 生成章节前 `await aretrieve(...)`，失败静默回退 |
| `backend/peer_review/reviewers.py` / `router.py` | 修改 | 审稿摘录合并 fulltext 单元（passport 目录经新 helper 取得） |
| `backend/research_pipeline/artifacts.py` | 修改 | 新增 `passport_root(store, project_id) -> Optional[Path]`（复用 `_passport_dir`） |
| `backend/tests/**` | 补充 | 写作/审稿路由注入 fake retriever 的既有提示词包含全文片段 |
<<<<<<< HEAD
| `docs/technical/210-literature-fulltext-grounding.md` | 完成后新增 | 技术章节（win7 独立编号；main 为 §207） |
=======
| `docs/technical/206-literature-fulltext-grounding.md` | 完成后新增 | 技术章节（win7 顺延编号） |
>>>>>>> origin/main
| `docs/technical/README.md` | 完成后追加索引行 | main 编号合并时确认 |

## 技术方案

### 索引（`backend/literature/fulltext_index.py`）

- `locate_run_dir(path)`：接受 passport 目录（`<run>/export/passport`）或 run 目录；
  向上找到含 `pdf/` 或 `export/` 的 run 目录；找不到返回 None。
- `collect_documents(papers, run_dir, extractor=None)`：优先 `papers.jsonl` 的
  `fulltext_path`（存在且可读）；否则扫描 `<run_dir>/pdf/**/*.pdf`，按 PDF 文件名与
  paper title 的归一化包含匹配映射 `paper_key`（匹配不上 → None）。每个文档
  `(paper_key, text)`，抽取失败跳过并记 warning。
- `extract_pdf_text(path)`：fitz 懒加载；`with fitz.open(...)` 拼接 `page.get_text()`；
  空文本返回 ""。
- `chunk_text(text, chunk_chars=800, overlap=100)`：按段落聚合，超长段落滑窗；
  空白归一。返回 `List[str]`。
- `build_fulltext_index(index_path, documents, *, embedder=None)`：
  - SQLite 表：`chunks(id INTEGER PK, paper_key TEXT, text TEXT)`、
    `chunks_fts`（FTS5）、`meta(key,value)`（`manifest_hash`、`embed_model`）；
    有 embedder 时 `vectors(id, vector_json)`。
  - documents 统一分块后批量嵌入（embedder 返回空向量的条目只入 FTS）。
  - `manifest_hash` = 文档来源清单（路径+mtime+size）+ embedder 标识；变化即重建。
  - 全流程异常清理临时库（先写 `.tmp` 再原子 rename）。
- `search_fulltext(index_path, query, *, top_k=5, embedder=None)`：
  - FTS：`SELECT rowid, paper_key, text FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?`
    （查询词安全化：引号转义，CJK 交由 FTS5 unicode61 tokenizer）。
  - 有 embedder 且库内有向量：查询嵌入 → numpy 余弦 top_k。
  - 两路 id 序 → `reciprocal_rank_fusion`（k=60/30）→ 取前 top_k 映射回 chunk。
  - 返回 `FulltextHit(paper_key, text, score)`；任何异常返回 `[]`（fail-open）。
- `ensure_passport_index(passport_dir, papers, *, embedder=None, index_root=None)`：
  用户级缓存 `~/.sage/grounding-index/<sha1(run_dir)>/index.sqlite3`
  （`SAGE_GROUNDING_INDEX_ROOT` 可覆盖，测试用 tmp）；manifest 未变直接复用。

### 服务层（`backend/services/fulltext_retriever.py`）

- `default_embedder()`：`workspace_index.load_embedding_config()` → 适配
  `Callable[[List[str]], List[List[float]]]`（嵌入 HTTP 细节用
  `wiki.embeddings.build_embed_request/parse_embed_response` 实现；配置来源复用
  `load_embedding_config`，懒加载避免导入环）。
- `retrieve(passport_dir, papers, query, *, allowed_keys=None, top_k=5)`（同步，
  供线程池执行）：`ensure_passport_index` → `search_fulltext` → 若 `allowed_keys`
  给出则过滤（key 为 None 或不在集合内的丢弃）。
- `async def aretrieve(...)`：`loop.run_in_executor`；总超时
  `SAGE_GROUNDING_RETRIEVE_TIMEOUT`（默认 8s）→ 超时/异常返回 `[]`。

### Grounding 合并

- `EvidenceUnit.kind` 增加 `"fulltext"`；`_KIND_ORDER`：claim=0、fulltext=1、abstract=2。
- `build_grounding_block(..., fulltext_hits=(), ...)`：claims 保障 → fulltext
  命中（保持检索顺序；score 递减合成保证排序稳定）→ abstracts 补足；
  统一受 `max_units/max_chars` 约束。
- 渲染：`- [paper_key] 片段（全文）`；无 key 时 `- 片段（全文）`。
- 写作调用侧：`allowed_keys=set(plan.source_keys)`（服务层过滤 + prompts 二次过滤）；
  审稿：不过滤（摘录共享语料）。

### 路由接线

- 写作 `generate_section`：query = `plan.title + plan.summary`；
  `hits = await aretrieve(inputs.passport.passport_dir, inputs.passport.papers, query, allowed_keys=plan.source_keys)`；
  `writer.generate(..., fulltext_hits=hits)`。
- 审稿 `/run`：`root = await passport_root(store, project_id)`；
  `hits = await aretrieve(root, papers, body.paper_content[:2000])`；
  `build_review_digest(..., fulltext_hits=hits)`。
- 所有失败（无 PDF/无索引/抽取失败/嵌入不可用/超时）→ `[]`，行为与现状一致。

## 实施步骤（TDD）

- [x] 任务 1：`fulltext_index.py`（先写 `test_fulltext_index.py` 失败→实现→绿→提交）
- [x] 任务 2：grounding `fulltext` 单元（测试→实现→绿→提交）
- [x] 任务 3：`services/fulltext_retriever.py` + 测试（含 fake embedder/超时/fail-open）
- [x] 任务 4：写作接入（section_writer/prompts/router + 测试）
- [x] 任务 5：审稿接入（artifacts.passport_root/reviewers/router + 测试）
<<<<<<< HEAD
- [x] 任务 6：文档（技术章节 §207 main / §210 win7）+ 计划勾选 + PR + 代码审查 + 双分支
=======
- [x] 任务 6：文档（技术章节 §206 main / win7 顺延）+ 计划勾选 + PR + 代码审查 + 双分支
>>>>>>> origin/main

## 风险

| 风险 | 缓解 |
|---|---|
| PDF 抽取慢/损坏 | 懒建索引 + 用户级缓存 + manifest 复用 + 单文档失败跳过 |
| 嵌入端点未配置/不可用 | FTS5 关键词通道独立可用；embedder 失败只丢向量路 |
| 索引与护照不一致 | manifest_hash（路径+mtime+size）变化自动重建 |
| 提示词变长 | 命中数 `top_k=5`、片段 ≤800 字符、与现有预算共用 |
| 白名单泄漏 | 调用侧 `allowed_keys` 过滤 + prompts 侧二次过滤 |
| win7 | fitz 1.24.11 可用；FTS5 在 workspace_index 已用；py38 typing 纪律 |
