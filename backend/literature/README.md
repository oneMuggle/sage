# 文献站点 profile（SiteProfile）

新增站点 = 新增一份 YAML，不改流水线代码。

## 三级目录（后者覆盖前者）

| 层 | 目录 |
|---|---|
| 内置 | `backend/literature/sites/*.yaml` |
| 用户 | `~/.sage/literature_sites/*.yaml`（可用 `SAGE_LITERATURE_SITES_DIR` 覆盖） |
| 项目 | `<workspace>/.sage/literature_sites/*.yaml` |

同 `id` 的 profile 以更高层为准，便于用户或项目覆盖随包配置。

## 必填字段

`id` / `display_name` / `home_url` / `domains` / `search.url_template`（含 `{query}`）。

## 可选字段

`access`（登录方式与登录态判定）、`search.wait_for`、`search.pagination`、
`search.result_fields`、`detail`、`pdf`、`rate_limit`、`compliance`、
`status`（`ready` / `draft`）、`last_verified_at`（`YYYY-MM-DD`）。

## 交互式检索（`search.mode: interactive`）

适合"入口页 → 点击/跳转 → 输入关键词 → Enter 提交"的站点：

```yaml
search:
  mode: interactive
  url_template: "https://example.org/entry"   # 入口页（无需 {query}）
  entry_url: "https://example.org/entry"
  entry_click: "检索入口"                     # 可选，点击入口按钮
  input_selectors:
    - "input[placeholder*='检索词']"
  submit_key: Enter
  wait_after_s: 5
  result_hint: 结果条目结构说明
```

`SageToolDriver`（`backend/literature/sage_driver.py`）把 driver 调用映射到
`sage.call("browser_*")`，可在 `execute_code` 中使用。

对 `search.mode: url` 的 profile，`search_with_profile` 会先走快路径
`sage.call("web_fetch")`（自动带该域登录态，比开浏览器快一个数量级）；
登录墙 / 反爬 / 空正文时自动回落浏览器通道。`search.mode: interactive`
必须走浏览器（需在真实页面输入检索词），不启用快路径。

## 中间页下载（`pdf.interstitial`）

中间页下载采用「两段式」：先请求下载入口，得到一个含最终下载地址的中间页，
再解析出最终地址并下载。最终地址的主机名可能与入口不一致 —— 需按 profile
声明的 `pdf.interstitial.host_fallbacks` 逐个回退，直到拿到通过 magic 与题名校验的文件。
具体站点的回退主机列表写在该站 profile 里，不要写进本文件。

## Claims 账本与核验（M2a）

每次核验生成 `claims.jsonl`，每行一条 claim：

```json
{
  "claim_id": "c0001",
  "section": "body",
  "text": "带 [cite:p1] 的段落原文",
  "citation_keys": ["p1"],
  "verdict": "supported",
  "notes": "",
  "metadata_schema_ok": true
}
```

- `extract-claims`：从 `draft.md` 按段落抽取带 `[cite:KEY]` 的主张。
- `verify-claims`：跑 Layer 1+2a 核验：
  - `unresolved`：引用 key 不在文献池；
  - `unsupported`：claim 无引用；
  - `supported`：引用 key 都在文献池；
  - `flagged`：引用存在，但引用论文没有任何 evidence 记录（Layer 3a）。
  - 退出码 1 表示存在 unresolved/unsupported。
- 外部 DOI/元数据 2-of-3 共识（Layer 2b）：
  - `verify-metadata` 对每篇有 DOI/arXiv 的文献查询 Crossref / OpenAlex / Semantic Scholar；
  - 至少 2 家标题/年份/作者匹配 → `verified`；1 家 → `partial`；0 → `unverified`；
    无 DOI/arXiv → `skipped`；
  - 报告写入 `metadata_verification.json`。
- 语义 claim support（Layer 3b：被引段落是否真的支持该句，含 PDF 页定位）留 M2c。

```bash
python -m backend.literature.cli extract-claims --run runs/<id>
python -m backend.literature.cli verify-claims --run runs/<id>
python -m backend.literature.cli verify-metadata --run runs/<id>
```

## 语义 claim support（M2c）

LLM 阅读 `claims.jsonl` 与 `evidence.jsonl` 后输出 `claim_support.json`：

```json
[
  {
    "claim_id": "c0001",
    "support": "supported",
    "rationale": "证据 e1 的发现直接支持该句",
    "evidence_refs": ["e1"]
  }
]
```

`support` 取值：`supported` / `flagged` / `unsupported` / `unclear`。
`apply-claim-support` 做确定性校验并合并；`unresolved` / `unsupported` 的 claim
不会被覆盖。

## EvidenceLedger 与核验报告

- `build-ledger`：把 papers / evidence / claims（以及 `--external` JSON entries）
  收敛为 `ledger.json`；外部来源通过 `source_type/source_id/locator/quote`
  接入。
- `report`：生成 `export/verification_report.md` / `.json`，按
  supported / flagged / unsupported / unclear 分组，并带元数据与 ledger 统计。

```bash
python -m backend.literature.cli apply-claim-support --run runs/<id> --json claim_support.json
python -m backend.literature.cli build-ledger --run runs/<id> [--external citations.json]
python -m backend.literature.cli report --run runs/<id>
```

## Rubric 评审与引用样式（M2c 收尾）

- `rubric`：确定性四维评分（方法 / 覆盖 / 逻辑 / 写作，各 0–5 分，总分 20），
  读取 query_log / papers / evidence / claims / outline / draft / gate / metadata，
  不调用 LLM，输出 `export/rubric_review.md` / `.json`。
  评分是**模拟评审/写作自检**，不是同行评审；`band` 为 优/良/及格/待改进，
  每个维度带可读的 `issues` 清单。
- 引用样式：`build_references(..., style="gbt7714" | "ieee")`；
  `export --style ieee` 时 `references.json.style = "ieee"`。
  IEEE 行格式：`[1] A. Author, "Title," Venue, Year.`（英文名缩写首字母，
  超过 3 位作者用 `et al.`；中文名保持原样）。APA/CSL 未实现。

```bash
python -m backend.literature.cli rubric --run runs/<id>
python -m backend.literature.cli export --run runs/<id> --style ieee
```

## 材料护照 v2 证据累积区（M7）

`passport` 导出的 manifest 在 v2（`schema_version: "2"`）除文件哈希清单外，追加三个证据累积区：

- `literature_corpus`：每条文献的纳入判据、来源站点、检索式溯源（`discovered_by` 列出命中的 query id）。
- `experiment_provenance`：`provenance/<stage>/` 下各阶段产物的 sha256 与字节数。
- `claim_audit_results`：每条 claim 的判定、语义分类（`semantic_class`）、支撑级别（`support_level`）与引文定位符。

三个累积区只消费既有产物，缺文件时返回空列表，流水线早期阶段也能导出护照。

`corpus-summary` 子命令可在**不导出护照**的前提下预览语料与 claim 审计：

```bash
python -m backend.literature.cli corpus-summary --run-dir runs/<id>
```

注意该子命令用 `--run-dir`，其他子命令用 `--run`；两者指向的都是 `runs/<id>/` 这个运行目录本身。

<<<<<<< HEAD
详细说明见 `docs/technical/190-research-pipeline-evidence-loop.md`。
=======
详细说明见 `docs/technical/186-research-pipeline-evidence-loop.md`。
>>>>>>> origin/main

## 设计规则

- 站点差异只写在 profile（`notes` / `backends` / `pdf.*` / `search.*`）；通用机制写在本文件与 skill `references/`
- 选择器未实测前用空字符串 + `status: draft`，由"录制模式"补齐。
- 第三方站点默认 `compliance.default_enabled: false`，用户显式启用。
- 不代填密码、不导出 cookie、不绕过付费墙；验证码交还用户。
- `home_url` 与渲染出的检索 URL 必须落在 `domains` 内（含子域名），防止
  profile 把请求指向任意主机。

## 站点 profile 示例

内建站点目录 `backend/literature/sites/` 保持中立（不携带具体站点）。示例 profile
见 `docs/templates/literature-sites/`，复制到 `~/.sage/literature_sites/` 或
`<项目>/.sage/literature_sites/` 后生效；加载优先级 builtin < 用户级 < 项目级。
具体站点的选择器与实测要点写在该站点 profile 注释与模板 README 中。
