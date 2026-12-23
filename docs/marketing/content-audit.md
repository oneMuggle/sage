# 产品页内容审计报告（2026-12-23）

审计对象：`docs/marketing/landing-page.html`
事实基准：`release/win7` 分支当前代码与文档（`README.md`、`CHANGELOG.md`（至 v0.4.9-alpha.98-win7）、
`PHILOSOPHY.md`、`docs/technical/` 244 篇技术专题、`docs/user-manual/` 68 篇手册、`package.json`、`backend/requirements*.txt`）。

本报告只陈述发现与建议，**不修改页面文案**；待确认后再另行更新。

---

## 一、事实核对：过时 / 失实（应优先修）

| # | 位置 | 页面声称 | 代码/文档事实 | 建议 |
|---|---|---|---|---|
| 1 | Hero badge | `Beta 版本 · 持续迭代中` | 最新发布 `v0.4.9-alpha.98(-win7)` 均为 Pre-release；`CHANGELOG.md` 发布档位定义 alpha=贡献者档、beta=公开测试档（beta tag 仅历史 v0.4.5/v0.4.6-win7 出现过） | 改为「Alpha 版本 · 持续迭代中」或中性的「早期预览 · 持续迭代中」 |
| 2 | 架构层 · 桌面客户端 | `Vite 5` | `package.json`: `"vite": "^7.3.6"`（Electron 21.4.4、React 18.2 均正确） | 改「Vite 7」或去掉版本号只写 Vite |
| 3 | 架构层 · 数据层 | `ChromaDB 向量检索` | `backend/` 已无 chromadb 引用；现为 `sqlite-vec` 虚拟表（`requirements.txt: sqlite-vec>=0.1.9`）+ 本地 embedding（ONNX bge-small-zh-v1.5 512 维 / Hash 256 维，`requirements-optional.txt`） | 改「SQLite + sqlite-vec 向量检索（本地 ONNX embedding）—— 全部本地，无云端依赖」 |

> ⚠️ 根 `README.md` 的「架构一览」里 Vite 5 / ChromaDB 同样过时（本页是照它抄的）。本页修正时可顺带同步 README，但属另一改动。

核对通过（无需改）：

- 标题/描述定位句「本地优先的记忆型 AI 桌面助手 · 能按格式要求直接交稿的 Office 写作代理」——与 README 一致
- 平台矩阵 Win10+/macOS/Linux + Windows 7 LTS——与 README 双轨发布一致
- 「核心能力」8 卡与 README「Sage 能做什么」表逐字一致，逐条抽查均属实（LSP 符号搜索 `backend/tools/symbol_search_tool.py`、Telegram 网关 `docs/technical/32-telegram-gateway.md`、可插拔更新源 §56、剪藏扩展 `extension/wiki-clipper` 等均存在）
- 设计原则 4 条与 `PHILOSOPHY.md` 核心原则一致（记忆优先 / 渐进式自演化 / 透明可控 / 简单胜于复杂）
- 透明可控 slide 的「自我改进需人批准」与自演化实现一致

低优先级观察：

- 页脚「文档」链接指向 **main** 分支 `docs/README.md`；页面只在 win7 分支，若在意分支一致性可指到本分支同路径（main 上该路径同样存在，当前不断链）。
- 演示视频 `assets/sage-demo.mp4` 缺失（有 toast 兜底，不算 bug；补上视频是内容完善项）。

---

## 二、缺漏：页面未覆盖的当前旗舰能力

按对外传播价值排序。依据均为仓库现存文档/代码，不是设想。

1. **科研流水线（最大缺漏）**——`docs/user-manual/68-research-pipeline.md`、技术专题 §190–213、§244 能力矩阵；CHANGELOG alpha.97/98 连续三批 M1–M3。
   选题→文献→写作→审稿→定稿的完整论文工作流：PRISMA 系统综述双筛（kappa/PABAK）、引用存在性门（arXiv/DOI/标题相似度）、审稿 grounding 与校准、fact-check、完整性门、修订防漂移、Scoop Check 新颖性核验、GB/T 7714 + LaTeX 导出、期刊模板、定稿汇报 PPT 与 AI 使用声明、27 类 140 例 benchmark。
   页面目前只有 Office 写作的泛泛一句，完全没提。**这是「能按格式要求直接交稿」定位最强的证据。**

2. **多代理编排**——`docs/user-manual/57-agent-orchestration.md`、技术专题 §42/§215–242、§48 任务中心。
   子代理并行与容量治理、持久化协作任务板（自动续跑）、运行中双向消息（steer/queue）、审批租约与权限快照、计划漂移审计、runaway 守卫、stall 分级、泳道时间线、非阻塞定时提问、影响简报（Impact Brief）。
   页面只在「编码与本地代理」卡里带了半句「子代理并行编排」。

3. **记忆系统真实形态升级**——技术专题 §243；alpha.97/98。
   页面仍停留在「三层记忆 + 用户画像」；现行还有观察层（observations + 浏览 UI）、实体图与 `memory_links` 因果/时间边、BM25 乘性排序 + 相关性门控、本地 ONNX embedding 首启引导。对外可说「三层记忆 + 观察层 + 实体图」比「三层记忆」有记忆点。

4. **Win7 LTS 完全离线部署**——README 双轨发布表（Win7 SP1 x64 完全离线部署、EOL 2027-12-13、离线组件包 `.sagepkg`、内网自检修）。
   Hero 仅列了「Windows 7 LTS」四字；在 AI 桌面工具里「还能装 Windows 7 且完全离线」是稀缺卖点，值得一句展开。

5. **本地 AI 能力**——`user-manual/50-local-ai-models.md`、§29 本地 OCR；sqlite-vec + ONNX embedding + RapidOCR 全部本地可跑。
   可强化「完全本地存储」的语义：不只数据本地，向量化/OCR 也能纯本地模型跑（离线可用）。

6. **Sage Console 终端兜底 REPL / doctor CLI**——§214、`user-manual/67-sage-console.md`。
   前端失联时的终端 REPL + `doctor --fix` 自检修复，是差异化但更适合放功能卡二级文案。

7. **内网 Web 访问 / 自托管**——`user-manual/19-web-access.md`、§49 web-fallback、§61 selfhosted-services、§46 内网 Web 访问。
   局域网内其他设备浏览器访问桌面端、网络模式门禁。属中长尾。

8. **科研周边**——Zotero → LLM 集成（§103）、LaTeX 语义预览（§105、手册 §27/28）、PDF 图引用（§52）、文献检索 skill（手册 §56）。

9. **主动性与深调研**——LLM 定时任务工具（§92）、自主目标（autonomous goals）、深调研任务持久化 + 断点续跑（alpha.96）。

10. **小彩蛋**——桌面宠物（手册 §26）。不建议进正式版位，可酌情进 showcase。

---

## 三、特色与差异化评估

**成立且应保留的独特卖点**：

- 定位句「能按格式要求直接交稿的 Office 写作代理」——不是「聊天 AI」，是「交付工具」，区分度强。
- 「人类在环的自演化」+ 透明可控 slide——多数产品没有审批租约/审计故事的讲法。
- 「本地优先 · 数据不出本机」——并已被本地 OCR/ONNX 能力坐实。
- Win7 LTS 完全离线——极稀缺，页面只有平台名没有故事。

**特色不足 / 结构问题**：

- 8 张功能卡里「远程网关（Telegram）」「可插拔更新源」「本地知识库」是次级能力，与竞品区分度低，占了头排视觉位；而科研流水线、多代理编排这两个真正的旗舰能力缺席。
- 亮点轮播 4 tab（Office 全链路 / 持久记忆 / 透明可控 / 产品演示）：前三者成立，第四 tab 目前**没有视频**，只剩占位封面。建议扩为 5–6 tab 时顺便补视频，或先合并。
- 全页无任何可验证的数字背书（如 benchmark 27 类 140 例、244 篇技术专题、Win7 EOL 2027、离线可跑）——可信度锚点缺位。
- Hero 副标题「三层记忆 · 渐进式自演化 · 完全本地存储 · 透明可控」与设计原则重复度高，可把其中之一换成「科研流水线 / 交付型写作」。

**结论**：内容完整度 ~60%。「写作 + 本地 + 可控」立住了，但没有覆盖近半年真正的差异化主航道（科研流水线、多代理编排），且 2 处事实过时（Vite/ChromaDB）+ 1 处档位失实（Beta）。建议按下面清单修订后再对外使用。

---

## 四、修改建议清单（待确认后实施）

优先级 P0（事实修正，必改）：

1. Hero badge：`Beta 版本 · 持续迭代中` → `Alpha 版本 · 持续迭代中`（或中性词）。
2. 架构层：`Vite 5` → `Vite 7`。
3. 架构层：`ChromaDB 向量检索` → `sqlite-vec 向量检索（本地 ONNX embedding）`。

优先级 P1（补齐旗舰，建议改）：

4. 「核心能力」卡：把「远程网关」「可插拔更新源」两卡之一替换为 **科研流水线**——
   建议文案：「从选题、文献综述（PRISMA 双筛）、写作、审稿到定稿的全流程科研工作台；引用存在性核验、GB/T 7714 + LaTeX 导出、审稿校准与 fact-check。」
5. 「核心能力」卡：新增或替换一张 **多代理编排**——
   建议文案：「子代理并行与任务板协作、运行中双向消息、审批租约与权限快照、停滞守卫与泳道视图——复杂任务自动拆解、可观测、可干预。」
6. 亮点轮播：新增 tab「科研流水线」（建议配一个论文工作流 mock 画面，复用现有 `.mock` 组件）；如加视频，补 `assets/sage-demo.mp4`，否则先把「产品演示」tab 与 CTA 合并。
7. Hero 副标题或平台徽章：把「Windows 7 LTS」展开为「Windows 7 LTS · 完全离线部署」，凸显稀缺卖点。

优先级 P2（可选增强）：

8. 记忆卡/记忆 slide 补「观察层 + 实体图」一句，替代泛化表述。
9. 增加一行数字背书（如「27 类 140 例科研评测」），放在 principles 或 architecture 区。
10. 页脚「文档」链接同步为当前分支 docs 路径（低优先）。
11. 顺带把根 README 的 Vite 5 / ChromaDB 过时描述同步修正（独立 PR）。

实施前需再确认：新卡/新 slide 的最终文案（属对外用语，逐条过目后再落）。

---

## 五、实施记录

**2026-12-23：P0 全部 + P1 全部已落地**（本分支同 PR）：

- P0-1 Hero badge → 「Alpha 版本 · 持续迭代中」
- P0-2 架构层 → `Vite 7`
- P0-3 架构层 → `sqlite-vec 向量检索（本地 ONNX embedding）`
- P1-4/5 功能卡：移除「可插拔更新源」，新增「科研流水线」「多代理编排」两卡（现 9 张，3×3）
- P1-6 轮播：新增「科研流水线」tab/slide（5 tab，`totalSlides = 5`）；「产品演示」tab 保留（视频仍未提供，toast 兜底）
- P1-7 Hero 平台徽章 → 「Windows 7 LTS · 完全离线部署」

**2026-12-23：P2 全部落地（同日后续 PR）**：

- P2-8 记忆卡与记忆 slide 补「观察层 · 实体图」（slide mock 增加「实体图与观察」块）
- P2-9 数字背书：科研流水线卡与 slide 标签加入「27 类 140 例评测基准」
- P2-10 页脚「文档」链接改为 `blob/release/win7/docs/README.md`（页面所属分支）
- P2-11 根 README 同源过时修正（Vite 5→7、ChromaDB→sqlite-vec，两处）；main 分支另行同步

至此本报告的建议项已全部实施。
