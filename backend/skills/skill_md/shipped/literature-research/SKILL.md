---
name: literature-research
description: 文献调研与综述最小闭环——选站点、检索、筛选、证据表、大纲、分节写作、引用门禁与导出，并交接给 paper-writing 生成 docx。当用户要做文献调研、写文献综述、literature review、或"找资料并整理成综述"时使用；单纯写论文正文请用 paper-writing。
license: Apache-2.0
compatibility: 需要 browser_* 与 web_fetch 工具、execute_code、write_file/read_file、office_parse_bibtex/office_create、literature_pipeline（流水线 create/next/prepare/record/run 全部经此工具，不得手改运行目录）；站点 profile 由用户在 ~/.sage/literature_sites 或 <项目>/.sage/literature_sites 配置，示例模板见 docs/templates/literature-sites
when_to_use: 当用户要做文献调研、文献综述、literature review、systematic review，或说"找资料并整理成综述""帮我调研某主题的文献"时使用
allowed-tools: browser_launch browser_navigate browser_snapshot browser_interact browser_downloads browser_cookies browser_login web_fetch ask_user_question execute_code bash write_file read_file skill_read_resource office_parse_bibtex office_create office_lint_word profile_record_note profile_discover_backends literature_pipeline
triggers: []
---

# 文献调研与综述

> 你是研究者的副驾驶，不是自动投稿机。引用只允许来自本次运行的文献池
> （`papers.jsonl`）；不要编造文献、作者、年份或 DOI。所有阶段产物落盘到
> 运行目录，用户可随时检查、暂停、重跑。

本技能是**薄封装**：流水线的「下一步做什么、产物落盘、质量门禁、导出」全部由
`literature_pipeline` 一等工具完成。你只负责三件事：

1. 向工具问「下一步」（`action="next"`）；
2. 按返回步骤的 `kind` **照做**（问用户 / 检索与写作 / 跑确定性阶段 / 收尾）；
3. 再问「下一步」，直到 `kind="terminal"`。

**不要**手写运行目录、**不要**用 `execute_code` 直接调流水线的 run_store / gates /
verify / export / rubric 等函数，**不要**用命令行脚本补步。手改目录或绕开
工具会破坏事务契约（request_id、输入哈希、provenance 回执），流水线会拒绝发布。

> 若你此前把本技能拷贝到 `~/.sage/skills/literature-research/`，运行时优先使用你
> 的副本。要拿到本新版，请删除该副本或重新安装（随产品分发的 shipped 版本会更新）。

## 运行目录契约

```
<workspace>/.sage/literature_runs/<run_id>/
  meta.json          # run_id / topic / site_id / created_at / status / contract_version
  scope.json         # 范围确认答案 {"answer": "..."}
  query_log.jsonl    # 每次检索：query / site_id / result_count / note / at
  papers.jsonl       # PaperRecord（paper_key 唯一）
  evidence.jsonl     # evidence_id / paper_key / kind / text / locator / quote
  claims.jsonl       # claim_id / section / text / citation_keys / verdict / notes
  outline.json       # title / sections[{id,title,summary,source_keys}]
  draft_sections/    # 各分节草稿 <sid>.md
  draft.md           # 正文，引用用 [cite:KEY] 或 [cite:KEY1, KEY2]
  provenance/        # 各阶段 prompt.md / request.json / result.json / receipt.json / findings.json
  verification.json  # 门禁报告
  metadata_verification.json  # 外部元数据 2-of-3 核验
  ledger.json        # EvidenceLedger（evidence / claim / 外部引用）
  export/            # final.md / references.json / papers.bib
                     # verification_report.{md,json} / rubric_review.{md,json}
```

`meta.json` / `papers.jsonl` / `evidence.jsonl` / `claims.jsonl` / `outline.json` /
`draft.md` / `verification.json` 的字段定义见 `{baseDir}/references/pipeline.md`，
需要时用 `skill_read_resource` 读取
（`skill="literature-research", path="references/pipeline.md"`）。

运行目录一律由 `literature_pipeline` 读写。你看的是它，改的也是它——通过工具。

## 0. 选择站点与确认合规

- 先用 `execute_code` 列出已配置站点，从中选一个 `status: ready` 的 `<site_id>`：

  ```python
  from backend.literature.profile_store import get_default_store
  print(get_default_store().list_ids())
  ```

  用户级站点放在 `~/.sage/literature_sites/`，项目级放 `<项目>/.sage/literature_sites/`。
  没有合适站点时，引导用户从 `docs/templates/literature-sites/` 复制示例并填写选择器。
- 读取该 profile 的 `search` / `pdf` / `rate_limit` / `compliance` 配置驱动流程，
  **不要**把某个站点的主机名或选择器写死在工作流里。
- 需要登录时调用 `browser_login`，让用户在自己的可见窗口完成登录；
  **不要代填密码、不要导出 cookie、不要绕过付费墙**；验证码/滑块交还用户。
- 第三方站点默认禁用，用户显式同意后再使用。

## 主循环：问 next → 照做 → 再问 next

### 创建运行

```
literature_pipeline(action="create", payload={"topic": "<主题>", "site_id": "<site_id>"})
  → {"run_id": ..., "run_dir": ..., "contract_version": 1}
```

牢记返回的 `run_id`；后续每一步都带 `run_id`。中断后想续跑，先
`literature_pipeline(action="list")` 找回历史 run，或用 `action="status"` 看进度与恢复状态。

### 取下一步

```
literature_pipeline(action="next", run_id=<run_id>)
  → {"kind": ..., "stage": ..., "title": ..., "prompt_path": ..., "output_path": ...,
     "question_spec": ..., "command": ..., "terminal_state": ..., "needs_work": [...]}
```

`next` 只返回**恰好一步**。按 `kind` 分派：

| kind | next 的关键字段 | 你该做什么 |
|---|---|---|
| `user_step` | `question_spec={"type":"confirm_scope","topic_key":"topic"}`、`answer_path="scope.json"` | 问用户 → 写答案 → `next` |
| `llm_step` | `prompt_path="provenance/<stage>/prompt.md"`、`output_path="provenance/<stage>/result.json"` | 读 prompt → 照做 → `prepare` → `record` → `next` |
| `command` | `command={"action":"run","stage":"<stage>"}` | `run` → `next` |
| `terminal` | `terminal_state ∈ {done, completed_degraded, failed, do_not_generate, legacy_unsupported}` | 收尾（见下） |

以下是各 `kind` 的「照做」，以及全部工具调用形状（照抄，不要自创参数名）：

```
literature_pipeline(action="create",   payload={"topic": "<主题>", "site_id": "<site_id>"})
literature_pipeline(action="next",     run_id=<run_id>)
literature_pipeline(action="prepare",  run_id=<run_id>, payload={"stage": "<stage>"})
literature_pipeline(action="record",   run_id=<run_id>, payload={"stage": "<stage>",
        "result": {"request_id": "<request_id>", "artifacts": { "<相对路径>": <内容> }}})
literature_pipeline(action="run",      run_id=<run_id>, payload={"stage": "assemble|gates|export"})
literature_pipeline(action="validate", run_id=<run_id>, payload={"stage": "<stage>"})  # 可选：重跑该校验器
literature_pipeline(action="status",   run_id=<run_id>)
literature_pipeline(action="list")
```

### user_step：问用户，写答案

`next.kind == "user_step"` 时（`answer_path` 通常是 `scope.json`）：

1. 用 `ask_user_question` 问清：研究问题、时间/语言范围、纳入/排除标准、目标篇幅、期望章数。
2. 用 `write_file` 把答案落成 JSON 到 `<run_dir>/<answer_path>`（`<run_dir>` 取自 `create` 返回值），形如：

   ```json
   {"answer": "研究问题……；范围……；纳入……；排除……；目标篇幅……"}
   ```

   `answer` 必须非空，否则该阶段不算完成。
3. 再次 `next`。

### llm_step：读 prompt → 照做 → prepare → record

`next.kind == "llm_step"` 时：

1. **读** `next.prompt_path`（相对运行目录，如 `provenance/<stage>/prompt.md`），按其中的格式要求完成本阶段工作。
   `stage` 即 `next.stage`，各阶段应交付的产物（写入 `record` 的 `artifacts` 键集合）：

   | stage | 产物（artifacts 键） |
   |---|---|
   | `search` | `query_log.jsonl`（list of dict：query / site_id / result_count …）+ `papers.jsonl`（每行一条 PaperRecord，`paper_key` 唯一） |
   | `evidence` | `evidence.jsonl`（每行：evidence_id / paper_key / kind / text，可选 locator / quote；至少 3 条、覆盖 ≥ 2 篇） |
   | `outline` | `outline.json`（`{"title": "...", "sections": [{"id","title","summary","source_keys"}]}`；`id` 仅字母数字下划线短横线） |
   | `draft_section_<sid>` | `draft_sections/<sid>.md`（本节正文；引用只写 `[cite:KEY]` / `[cite:KEY1, KEY2]`，不手写 `[1]`） |

   检索阶段的真实抓取见下文「检索子流程」。
2. **prepare** 拿 `request_id`：

   ```
   literature_pipeline(action="prepare", run_id=<run_id>, payload={"stage": <next.stage>})
     → {"request_id": ...}
   ```
3. **record** 交结果。`artifacts` 的键是**相对运行目录的路径**，值是 dict 或 list；
   `.jsonl` 的值必须是 **list of dict**（工具逐行落盘）：

   ```
   literature_pipeline(action="record", run_id=<run_id>, payload={"stage": <next.stage>,
       "result": {"request_id": "<request_id>",
                  "artifacts": {"papers.jsonl": [{"paper_key": "...", "title": "..."}], ...}}})
   ```
4. 读懂 `record` 的返回（`ok` / `code` / `findings` / `published`）：

   - `ok=true`（`code` 为 `ok` 或 `idempotent`）→ `next`。
   - `code="contract_rejected"`：契约没过、**未落盘**。按 `findings` 修正（如 `stale_inputs`
     输入已变、`request_id_mismatch`）后**重新 prepare**（发新 request_id）再 record。
   - `code="published_failed_validation"`：产物已落盘但质量校验没过。按 `findings` 修订，
     **重新 prepare → record**；预算内 `next` 会重发同一步。
   - `code="degraded"`：质量预算耗尽，已标记降级。继续 `next` 收尾，最终按终态降级话术告知用户。
5. 再次 `next`。

### command：跑确定性阶段

`next.kind == "command"` 时，`next.command` 形如 `{"action":"run","stage":"<stage>"}`：

```
literature_pipeline(action="run", run_id=<run_id>, payload={"stage": "<command.stage>"})
```

- `assemble`：按大纲顺序拼接 `draft_sections/*.md` → `draft.md`。
- `gates`：生成门禁与核验产物（`verification.json` / `claims.jsonl` /
  `metadata_verification.json` / `ledger.json` / `export/rubric_review.{md,json}`），
  返回摘要含 `ok` / `errors` / `warnings` / `degraded`。若 `ok=false` 且未降级，
  `next` 会重发本步——按 `errors` / `warnings` 修订正文或 claims 后再 `run`。
- `export`：产出 `export/final.md`、`export/references.json`、`export/papers.bib`
  与 `export/verification_report.{md,json}`。

跑完 `run` 后再次 `next`。

### terminal：收尾

`next.kind == "terminal"` 时按 `terminal_state` 处理：

- `done`：读取 `export/final.md` 与 `export/references.json`，按 `paper-writing` 的约定用
  `office_create` 生成 GB/T 7714 引用的 docx，再 `office_lint_word` 自检。不要在本技能里重复实现 docx 排版。
- `completed_degraded`：**仍然交付** `export/final.md`（可以交接 paper-writing），
  但必须明确告诉用户「本次运行已降级」，具体失败校验器见 `verification.json.failed_validators`；
  `export/verification_report.md` 首行是统一警示横幅，其后才是报告正文。
- `failed`：停下，向用户报告失败原因（可读 `verification.json` / `provenance/*/findings.json`），
  不要伪造产物、不要交付。
- `do_not_generate`：运行已被放弃/标记为不生成，停止，不产出文档。
- `legacy_unsupported`：该运行目录不是本内核创建的（无 `contract_version`），不接管；
  如确需继续，从 `create` 重新开一个 run。

## 检索子流程（`search` 步的「照做」）

检索属于**另一个子系统**（站点 profile + 受控浏览器），在 `execute_code` 里通过
`SageToolDriver(sage.call)` 调用；检索子系统**不写流水线产物**（`query_log.jsonl` /
`papers.jsonl` 只经 `prepare` / `record` 落盘）。下载的 PDF 建议放 `<run_dir>/pdf/`
仅作过程缓存，不属于流水线产物。

1. 取检索指导：

   ```python
   from backend.literature.profile_store import get_default_store
   from backend.literature.guidance import render_search_guidance
   profile = get_default_store().get("<site_id>")
   print(render_search_guidance(profile, "机器学习 综述", limit=20))
   ```

2. 取页面内容——**优先快路径**：
   - profile 是 `search.mode: url`（有 `search.url_template`）→ 先用 `web_fetch`
     直接取该 URL 的正文（自动带该域登录态，比开浏览器快一个数量级）。
     返回登录墙 / 反爬 / 空正文 → 立刻升级到 `browser_navigate`（带 `wait_for`）
     → `browser_snapshot`，不要反复重试 `web_fetch`。
   - profile 是 `search.mode: interactive` → 必须走浏览器（要在真实页面里输入检索词）。
   - `web_fetch` 报 `login_wall` / `login_required` 时，先 `browser_login` 登录该域，
     登录态入库后 `web_fetch` 会自动带上，不要手动传 cookie。

   也可直接在 `execute_code` 里用真实驱动（`search_with_profile` 内部对 `url` 模式会先试
   `web_fetch` 快路径，失败自动回落浏览器）：

   ```python
   from backend.literature.profile_store import get_default_store
   from backend.literature.search import search_with_profile
   from backend.literature.sage_driver import SageToolDriver

   profile = get_default_store().get("<site_id>")
   obs = search_with_profile(profile, "机器学习 综述", SageToolDriver(sage.call), limit=20)
   print(obs.guidance)
   print(obs.snapshot[:3000])
   ```

   驱动会自动：打开入口页 → 尝试 `search.input_selectors` → `press Enter` →
   等待 `wait_after_s` → 抓取快照。下载时点击结果条目里 profile 声明的 PDF 入口
   元素本身（selector 优先），**不要**用快照里可能截断的 URL 直连——部分站点的
   真实链接还带额外参数，截断直连会报错；点击后 `browser_downloads` 等待并校验
   `%PDF-` 与题名。部分站点下载完成后新标签可能显示错误页，以浏览器下载目录为准。

3. 下载单篇（推荐用 helper，不要手点站点弹窗——`window.open` 弹窗对工具不可见）：

   ```python
   from pathlib import Path
   from backend.literature.profile_store import get_default_store
   from backend.literature.search import download_pdf
   from backend.literature.sage_driver import SageToolDriver

   profile = get_default_store().get("<site_id>")
   res = download_pdf(
       profile, SageToolDriver(sage.call), expected_title="论文题名",
       dest_dir=Path("<run_dir>/pdf"),
       entry_selector="",  # 留空：使用 profile 里声明的 pdf.entry 选择器
   )
   print(res.ok, res.path, res.errors)
   ```

   - profile 声明 `pdf.interstitial` 时，helper 会：读取该行元素完整 `href` → 新标签打开下载入口 →
     等中间页跳转 → 按 `host_fallbacks` 逐个重写主机（原域最后兜底）→ 等下载并校验
     `%PDF-` 与题名；成功后关闭标签。
   - 无 `interstitial` 配置的站点仍走原「点击入口」路径（`download_pdf` 自动选择）。
   - 失败时把 `res.errors` 反馈给用户，不要反复重试。
   - 站点级经验（查询构造、两段式下载、主机回退等）见 `references/sites.md`。

4. 从 snapshot / 检索结果解析文献列表为 JSON；每条必须有 `paper_key`（DOI / arXiv ID /
   站点导出 ID / 规范化标题+作者+年份）与 `title`。随后用 `prepare` / `record`
   交 `query_log.jsonl` 与 `papers.jsonl`（见上文「llm_step」）。

## 边界

- 不编造引用；引用 key 不在文献池 → 停下来补文献或删句子。
- 不把全文塞进上下文；用证据表与 PaperRecord 摘要。
- 不自动点击下载未知/危险文件；只点 profile 声明的 PDF 入口。
- 新站点的搜索 URL 模板与结果选择器若未验证（`status: draft`），首次使用先做一次
  dry-run 检索记录观测，或让用户确认选择器后再纳入正式检索。
- 站点改版时，先用一次 dry-run 检索（上文检索子流程）定位选择器问题，必要时请用户
  修正其站点 profile；**不要**改流水线代码。
- 合规红线：仅用本人账号/机构授权；不绕过付费墙；验证码/滑块交还用户；不做高频抓取。

## HTTP 快路径（下载优先走 HTTP）

检索页必须用浏览器（JS 渲染 + WAF，不可 HTTP 化）。**下载**可以走 HTTP：

1. 浏览器读结果行的元素 href —— 用 `browser_interact action=attr attr_name=href`，
   不要用快照里被截断的 URL。
2. `browser_cookies action=export` 把登录态写入 vault。
3. HTTP 取 `doDownload` 入口（带 Referer）→ 解析中间页的 `downurl` →
   按 profile 的 `pdf.interstitial.host_fallbacks` 换主机 → 下载并校验 magic + 题名。
4. HTTP 失败**自动回退浏览器路径一次**，并在 `query_log` 记 `fallback_reason`。

## 经验沉淀（把坑点固化下来）

一次失败且根因已定位时，调用 `profile_record_note` 把经验写进 profile 的
`notes` sidecar。下次运行时该经验会自动出现在检索指导文本的「站点经验」段里
（按严重度排序，blocker 在前）—— 不用重蹈覆辙。

## 文献库枚举（多后端）

站点的可用文献库在 `profile.backends` 里；`status` 取值：
`ready`（可用）/ `blocked`（需人工完成滑块或验证码，**不自动重试**，请用户在
可见窗口操作）/ `unavailable`（站点侧报错）/ `unknown`（未探测）。

库清单**只能在登录态下枚举**：用 `browser_snapshot` 拿库清单页快照，再调用
`profile_discover_backends` 解析并写回 `backends` sidecar。已存在的条目**保留**
人工判定的状态。

## 快速命令（仅人类本地调试）

以下 CLI 仅供人类在终端手动排查，**agent 不使用**——agent 的全部动作走
`literature_pipeline` 工具，不要用 bash 跑流水线或用命令行脚本补步。

```bash
python -m backend.literature.cli init --root runs --topic 主题 --site <site_id>
python -m backend.literature.cli guidance --site <site_id> --query 机器学习
python -m backend.literature.cli gate --run runs/<id>
python -m backend.literature.cli report --run runs/<id>
python -m backend.literature.cli rubric --run runs/<id>
python -m backend.literature.cli export --run runs/<id> [--style ieee]
```

## 附录：站点 profile 示例

`docs/templates/literature-sites/` 提供可复制的示例 profile（如浏览器登录+检索+PDF
下载的 `<site>.yaml`）。这些模板**不参与运行时自动加载**，仅供理解 profile 字段
形态和快速创建新站点：

```bash
mkdir -p ~/.sage/literature_sites
cp docs/templates/literature-sites/<site>.yaml ~/.sage/literature_sites/
```

> `bash` 仅用于这一件事——把站点 profile 拷贝到用户级目录（工作区之外，`write_file`
> 写不进去）。**不要**用 `bash` 跑流水线或用命令行脚本补步。

字段完整清单见 `backend/literature/README.md` 与 `backend/literature/models.py`。
