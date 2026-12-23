---
name: patent-disclosure
description: 中国专利技能（精简版）：12 条子技能路由 + 交底书 / 查新 / 解读 / 对照表 / 审查答复等能力。当用户要写专利交底书、做查新、读专利、做权利要求对照表或答复审查意见时使用。
license: Apache-2.0
compatibility: 确定性检查走 /api/v1/patent（/route、/novelty/gate、/disclosure/check、/chart/evaluate）；本技能为路由入口，细则在 references/
when_to_use: 当用户提到"专利""交底书""查新""实用新型""外观设计""专利检索""读专利""公开号""权利要求对照表""claim chart""FTO""审查意见""OA 答复""专利地图""专利布局""申请文件""分案""专利蒸馏""政策简报"等表达时使用
allowed-tools: read_file write_file web_fetch web_search ask_user_question skill_read_resource
triggers: []
---

# 中国专利技能（精简版）

> shipped 路由式技能：先查「路由判定表」定去向，再读对应 reference 按流程执行。
> **须点名**的能力只有用户明确说出触发词才进入；不点名就停下说明。

## 能力总览

| 能力 | 做什么 | 必读 reference |
|------|--------|----------------|
| 交底 | 挖专利点 → 查新 → D1 三态门禁 → 成稿（发明/实用新型/外观，默认发明） | `references/disclosure-template.md` + `references/novelty-protocol.md` |
| 检索 | 按发明人/申请人/分类号/名称/摘要查公布公告；**「查新」不进入检索包** | `references/patent-subskills.md` |
| 解读 | 公开号 / PDF / 全文 → 通俗笔记 + 稳定特征行（claim_features） | `references/patent-subskills.md` |
| 对照表（须点名） | 独权特征 vs 对比文件/产品/标准，逐格证据与强弱；**不出法律意见** | `references/claim-chart-protocol.md` |
| 申请文件 / 案卷 / 分案 / 蒸馏 / 地图 / OA 答复 / 政策简报（须点名） | 见 `references/patent-subskills.md` 对应段 | `references/patent-subskills.md` |

## 路由判定表

「**须点名**」= 只有用户明确说出该行触发词才进入，**禁止**由写交底或读专利自动进入。

| 用户这样说 | 前置门禁（不满足就停下说明） | 进入 |
|------------|------------------------------|------|
| 专利挖掘、交底书、查新、实用新型、外观设计、`/patent-disclosure` | 无（「查新」归交底包） | 交底 |
| 专利布局、专利围栏、族树、保护型 1+N（须点名） | 首篇交底已定稿（用户点名可强开） | 交底包旁路（围栏） |
| 发明分案、母案与分案规划（须点名） | 先列材料缺口；分案四件套须同案交底目录 | 分案 |
| 申请文件、申请底稿、申请四件套（须点名） | 须指定交底目录；缺 schema / 交底书则停下先补交底 | 申请文件 |
| 交底申请一起做、一条龙、案卷（须点名） | 缺事实问人、不编造 | 案卷 |
| 专利蒸馏、蒸文风、蒸思路（须点名） | 须有本地交底/申请文件/公开全文；只有公开号则停 | 蒸馏 |
| 检索、著录检索、`/patent-search` | 无（结果不写成交底查新） | 检索 |
| 读专利、解读、给出公开号或 PDF、`/patent-read` | 无（不自动进对照表） | 解读（优先） |
| 对照表、claim chart、无效对照、FTO 初筛、侵权对照（须点名） | 左列须有公开号/PDF/权要/特征清单；缺特征清单先派解读 | 对照表 |
| 专利地图、案例地图（须点名） | 需已有解读入库的案例 | 专利地图 |
| 审查意见、OA、驳回映射（须点名） | 库薄时先引导案例入库 | 审查答复 |
| 政策简报、政策雷达（须点名） | 无 | 政策简报 |

## 护栏

- **禁止假 D1**，禁止空喊「创新性强」；公开号、URL 只写召回结果或已打开页面里有的，**禁止编造**公布站 URL。
- 未披露部件写入 `uncertain`，不进入权要或说明书。
- 查新门禁「不过」**仍成文**，但创造性论述降级，并在 1.1 写明「未钉住最接近对比文件」（写 `D1=未钉住`）。
- 未点名不进入须点名的能力；对照表是技术底稿，**不构成法律意见**；审查答复草稿须复核后递交，不替代代理签字。
- 某条 Fk 的手段词在本轮检索里未被任何检索词覆盖 → 就该手段词补一轮再判门禁。
- 解读海外公开号不顺带做海外检索；「查新」不进入检索包。

## 确定性检查（后端 `/api/v1/patent`）

- `POST /route` `{text}` → 路由结果（含 `skill / explicit / requires_explicit / gate`）
- `POST /novelty/gate` → D1 三态门禁判定 + 定位稿 Markdown 渲染
- `POST /disclosure/check` `{text}` → 交底书六章结构自检（缺章/缺检索说明 block、缺来源 URL warn）
- `POST /chart/evaluate` `{scenario, rows}` → 对照表评估（空证据不得标强、无对应须无）

## 按需参考

- 12 项子技能的用途 / 输入 / 步骤 / 护栏 / 产出：`references/patent-subskills.md`
- 交底书六章模板与 D1 / Fk 出场：`references/disclosure-template.md`
- 查新两轮召回 + 精排 + D1 锁定 + 三态门禁：`references/novelty-protocol.md`
- 权利要求对照表格规与场景：`references/claim-chart-protocol.md`
- 修订对话记录（合并 / 纠正 + 时间戳）：`references/revision-log-protocol.md`
