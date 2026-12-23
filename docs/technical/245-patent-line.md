# 专利线扩展：子技能路由 + 查新两轮召回 / D1 三态门禁 + 交底自检 + 对照表

> 2026-12-22 新增（科研流水线对标优化 P2-7 可选边界项，参考 `academic/patent-disclosure-skill/`）。
> 对齐 M4 批次：`backend/patent/`（确定性底座）+ shipped skill `patent-disclosure`（路由与规程）
> + benchmark `patent_line`（28 类 163 例中的 23 例）+ `/api/v1/patent` 四端点。

## 一、定位与边界

**做什么**：把 `patent-disclosure-skill`（10 个子技能的中国专利技能套件）的核心机制**精简移植**
进 sage——子技能路由（含「须点名」门控）、查新两轮召回 + D1 三态门禁、交底书结构自检、
权利要求对照表、修订对话记录。

**明确不做**（边界）：法律意见、CNIPA 爬虫 / 过 WAF、向量库 / Obsidian 入库、
专利地图 3D、政策雷达抓取、Word/xlsx 导出、前端 UI。全部为确定性纯函数，无 LLM / 网络。

## 二、后端模块（`backend/patent/`）

### 2.1 `routing.py` —— 子技能路由（含须点名门控）

- `PATENT_SUBSKILLS`：12 条元数据（id / name / requires_explicit / gate / summary）——
  `disclosure`（交底）、`fence`（保护型 1+N 围栏）、`divisional`（分案）、`application`
  （申请文件四件套）、`docket`（案卷）、`distill`（专利蒸馏）、`search`（著录检索）、
  `reader`（解读）、`chart`（对照表）、`map`（专利地图）、`oa`（审查答复）、`exam_policy`
  （政策简报）。
- `route_patent_request(text)`：归一化 → **显式触发词优先**（docket → application →
  divisional → chart → map → oa → exam_policy → distill → fence）→ 开放路由
  （「查新」优先归交底、不进入检索包；公开号 `CN\d{6,}[A-Z]\d?` / 读专利 → 解读；
  检索 → search）→ 未命中 `skill=None`。须点名子技能只有显式命中才返回 `explicit=True`。

### 2.2 `novelty.py` —— 查新两轮召回 + D1 三态门禁

对标 `prior_art_search.md`：

- `merge_two_round_pool(round1, round2, class_codes=())`：按 `pub_number`（回退 `link`）
  去重；标 `same_class`（`ipc_codes`/`loc_codes` ∩ `class_codes`）；排序
  同分类号优先 → 最早轮次 → 原序；去重时后一轮补上的字段（abstract/pub_date/…）保留。
- `select_pool(candidates, scores, top=8)`：按摘要精排 0–5 打分；**无摘要封顶 2 分**；
  稳定排序取 Top（精排池 6–8）。
- `select_d1(top_candidates, case_date)`：**日期门**——候选须 `pub_date` 非空、
  `case_date` 非空且 `pub_date <= case_date` 才可作 D1；合格集为空 →
  `pinned=False`（`D1=未钉住`）。
- `evaluate_d1_gate(pinned, features, evidence_level, two_equally_close, far_field,
  pioneering)` → **三态**：`过 / 带疑点过 / 不过`。未钉住或无落到对比文件的**实质区别**
  （对比侧与本案侧均非空且文本不同）→ `不过` + `creative_downgrade=True`（**不过仍成文
  但创造性降级**）；有实质区别但证据级别非 full / 任一不稳标记 → `带疑点过`。
- `check_feature_rows`：F 编号 `^F\d+$`、同号口径唯一（D2 补行允许复述）、本案非空。
- `parse_feature_table(markdown)` 五列表 ↔ `render_d1_report(...)` 定位稿（首行
  `**门禁状态**：… · 证据级别：… · D1：…` + 门禁依据 + 选定理由 + 逐特征表 + 特征一览）。

### 2.3 `disclosure_check.py` —— 交底书结构自检

- 六章缺章 → block；1.1 缺「检索说明」→ block；
- 现有技术条目（含 CN 公开号的行）同行/后 3 行无 http(s) URL → warn
  （同一公开号文内任一出现位置有 URL 即视为已给来源）；缺 1.1/1.2 小节 → warn；
- `D1=未钉住` 与逐特征表 D1 行并存 → warn；提到 D1 但无表 → warn。

### 2.4 `claim_chart.py` —— 权利要求对照表

- 场景 `infringement / invalidity / fto / oa`；映射 `相同 / 实质相同 / 不同 / 无对应`；
  强弱 `强 / 中 / 弱 / 无`。
- **空证据不得标强**（`强/中` 无证据 → 降 `弱` + `strong_without_evidence`）；
  `无对应` 强弱须 `无`（否则 `mapping_strength_conflict`）；`summary` / `weak_cells` /
  `gaps` + 固定免责声明「本对照表为技术底稿，不构成法律意见。」；`render_chart_markdown`。

### 2.5 `revision_log.py` —— 修订对话记录

`append_revision_entry(existing, kind=merge|correct, user_summary, delivery_summary,
artifacts, local_time, utc_time)`：**append-only**（既有内容原样保留）；header
`# 交底书修订对话记录` 缺失自动补；条目含本地 + UTC 时间、kind 标签、说明、交付文件、摘要。

### 2.6 `router.py` —— `/api/v1/patent` 薄端点（main.py 挂载）

| 端点 | 说明 |
|---|---|
| `POST /route` | `{text}` → 路由结果（skill / explicit / requires_explicit / gate / note） |
| `POST /novelty/gate` | D1 三态门禁判定 + 定位稿 Markdown 渲染（`{gate, report}`） |
| `POST /disclosure/check` | `{text}` → 交底书结构自检（findings / ok） |
| `POST /chart/evaluate` | `{scenario, rows}` → 对照表评估（summary / weak_cells / gaps / disclaimer） |

## 三、shipped skill `patent-disclosure`（路由式 + references 按需）

`backend/skills/skill_md/shipped/patent-disclosure/SKILL.md`（67 行，≤95 预算）：
能力总览 + 路由判定表（须点名标注 + 前置门禁）+ 护栏（禁止假 D1 / 空喊创新性强 /
未点名不进须点名包 / 不出法律意见 / 补检手段词）+ 确定性检查端点说明 +「按需参考」。

references（`skill_read_resource` 按需加载，资源索引自动收录）：

| 文件 | 内容 |
|---|---|
| `patent-subskills.md` | 12 项子技能（用途 / 输入 / 步骤 / 护栏 / 产出） |
| `disclosure-template.md` | 交底书六章模板 + 1.1 要素 + D1 / Fk 出场纪律 + 三态与成文关系 |
| `novelty-protocol.md` | 两轮召回 / 精排 / D1 锁定 / 三态门禁 / 来源链接规则 |
| `claim-chart-protocol.md` | 对照表场景 / 表结构 / 确定性纪律 / 免责声明 |
| `revision-log-protocol.md` | 修订对话记录格式与 append-only 纪律 |

## 四、评测（benchmark `patent_line`，23 例）

`backend/research_pipeline/benchmark_ext_m4.py` 的 `eval_patent_line` 按 `op` 分派：
`route`（7）/ `merge_rounds`（1）/ `pool`（1）/ `d1`（2）/ `gate`（4）/
`features`（2）/ `disclosure`（2）/ `chart`（2）/ `revision`（2）。
`EXT_EXPECTED_KEYS["patent_line"]` 收在 `benchmark_ext.py`；总计 **28 类 163 例**。

## 五、测试

- `backend/tests/unit/test_patent_line.py`：路由 / 两轮合并 / 精排封顶 / D1 日期门 /
  三态门禁 / 特征表冲突与 D2 复述 / 交底自检 / 对照表降强 / 修订记录 append-only /
  TestClient 四端点。
- `test_shipped_skill_layering.py` 纳入 `patent-disclosure`（按需参考 + 行数预算 95）。

## 六、兼容性

- py38 原生 typing（`Dict` / `List` / `Optional` / `Tuple`）+ `from __future__ import annotations`；
  win7 守卫拒 `X | Y` 注解——本包无 PEP 604/585。
- 架构棘轮：router 独立模块；`main.py` 仅 +6 行（include + import，基线按棘轮协议更新）；
  `benchmark.py` +3 行。
- 与 M3-7 草稿多版本互不依赖（那是写作会话 SQLite 表；本包修订记录是纯文本函数）。
