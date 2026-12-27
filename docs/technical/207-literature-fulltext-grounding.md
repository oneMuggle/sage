# 全文通道：护照全文索引与混合检索接地

> 2026-12-10 feat/grounding-fulltext-index。计划文档：
> `docs/plans/2026-12-10-fulltext-grounding.md`。

## 背景

批次 3 的证据接地只覆盖护照里的 **摘要与 claims**（词面选片）。文献运行目录
（`<run_dir>/pdf/`）里存在下载的 PDF 全文，但此前完全未利用；本特性补上
「全文通道」：PDF → 文本 → 本地索引（FTS5 关键词 + 可选的向量检索）→
作为 `fulltext` 证据单元进入写作与审稿的 grounding。

## 索引（`backend/literature/fulltext_index.py`）

- **run 定位**：`locate_run_dir` 接受 passport 目录（`<run>/export/passport`）、
  export 或 run 目录，向上找到含 `pdf/` / `export/` / `papers.jsonl` 的目录。
- **来源收集**：`collect_sources` 优先 `papers.jsonl.fulltext_path`，其后扫描
  `<run_dir>/pdf/**/*.pdf`，按文件名与 paper title 归一化包含匹配映射 `paper_key`
  （匹配不上保留 `None`），按 resolved 路径去重。
- **抽取**：PyMuPDF（fitz）懒加载逐页 `get_text()`；单文档失败跳过。
- **分块**：`chunk_text` 按段落聚合（目标 800 字符），超长段落滑窗（overlap 100）。
- **存储**：SQLite
  - `chunks(id, paper_key, text)`；
  - `chunks_fts(tokens)` FTS5，tokens = ASCII 词元 + **CJK 二元组**预分词
    （规避 FTS5 unicode61 对中文不切分的问题）；
  - `vectors(id, vector_json)`（配置了 embedding 端点时）；
  - `meta(manifest_hash, embed_model)`。
- **缓存**：用户级 `~/.sage/grounding-index/<sha1(run_dir)>/index.sqlite3`
  （`SAGE_GROUNDING_INDEX_ROOT` 可覆盖）；`manifest_hash = 路径+mtime+size+
  embed_model`，不变则复用，变化自动重建；重建先写 `.tmp` 再原子替换。
- **检索**：`search_fulltext` = FTS5（BM25 rank）+ 可选向量余弦，两路 id 序经
  `backend.agents.rrf.reciprocal_rank_fusion` 融合；任何异常返回 `[]`（fail-open）。

## 服务层（`backend/services/fulltext_retriever.py`）

- `retrieve`：确保护照索引 → 混合检索 → 可选 `allowed_keys` 白名单过滤；
- `aretrieve`：线程池执行 + 总超时 `SAGE_GROUNDING_RETRIEVE_TIMEOUT`（默认 8s），
  超时/异常返回 `[]`；
- `default_embedder`：读取 `app_settings.modelSelections.embeddingModel` 指向的
  OpenAI 兼容端点（复用 `workspace_index.load_embedding_config` 与 wiki 嵌入协议），
  未配置返回 `None`（纯关键词通道仍可用）。

## Grounding 合并（`backend/literature/grounding.py`）

- `EvidenceUnit.kind` 新增 `fulltext`；合并顺序 **claims（保障）→ fulltext 命中
  （保持检索顺序）→ abstracts（相关性补足）**，共用 `max_units/max_chars` 预算；
- 渲染 `- [paper_key] 片段（全文）`；证据块仍以 `<<EVIDENCE>>` 包裹并声明
  外部资料非指令。

## 接线

| 消费方 | 变更 |
|---|---|
| 分节写作 | `generate_section` 以「章节标题 + 要点」为查询 `aretrieve(...)`，`allowed_keys=plan.source_keys`（服务层 + prompts 双重白名单过滤），`SectionWriter.generate(fulltext_hits=...)` 透传 |
| 模拟审稿 | `/run` 在 `ground_with_passport` 且存在护照时，经 `passport_root` 定位目录并 `aretrieve(papers, 正文前 2000 字)`，并入摘录（共享语料、互盲输出不变） |

## 失败语义

无 PDF / 无护照 / 索引损坏 / 抽取失败 / 嵌入不可用 / 超时 → 全部退化为空命中，
写作与审稿行为与批次 3 完全一致（仅摘要 + claims 词面选片），不阻塞主流程。

## 测试

- `test_fulltext_index.py`（11）：run 定位（含生产形态护照目录）/ 分块 / 来源收集与
  标题映射（最短长度 + 最长匹配 + run 目录包含校验）/ 注入式抽取 / 中文 bigram FTS /
  查询特殊字符安全 / 向量通道与 RRF / 损坏索引 fail-open / manifest 缓存复用与
  变化重建 / 部分 PDF 抽取失败仍缓存命中；
- `tests/unit/services/test_fulltext_retriever.py`（6）：白名单过滤 / 无 PDF /
  默认 embedder 配置 / 超时与异常 fail-open；
- grounding 15 项（含 fulltext 排序、预算与 EVIDENCE 分隔符转义）、写作 97 项、
  审稿与产物链 59 项、全量定向回归（main env）；py38 定向复跑。

## 边界与未做事项

- 向量通道仅在用户配置 embedding 端点时启用；离线环境自动退化为 FTS5；
- FTS5 中文按二元组匹配（无词干/同义词扩展）；
- PDF 文件名→paper_key 映射依赖标题归一化包含匹配，无 key 的片段在写作侧被过滤、
  审稿侧可作为无引用摘录；
- 完整工具循环（多轮 LLM + 检索工具）仍为后续里程碑。
