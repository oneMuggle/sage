# 答案级引用接地（P2-4）

> 2026-12-12 · 第三轮四维对标 P2 体验批（第 4 批）
> 对标：hermes-agent 内置技能 `grounded-citations`（检索时登记来源、
> 逐字 quote 校验、coverage、`[unverified]` 声明）。

## 背景与目标

sage 已有统一参考来源链路（R81-R99）：检索类工具（web_search /
web_fetch / wiki / MCP）命中经 `sources_extractor` 解析为结构化来源，
`done` 前推 `sources_used` 事件并随 assistant 行落库 —— **来源被展示，
但答案正文里的引用本身没有被核对**：模型可以写出虚构 URL、把未检索过的
页面当依据，用户只能肉眼比对来源区块。

目标：DONE 时对最终答案做**确定性引用接地校验**（零 LLM）：

1. 抽取答案中的 URL 引用（Markdown 链接 + 裸 URL，跳过代码围栏）；
2. 与**本轮实际检索来源**（`r81_turn_sources` 的 web 条目）按归一化
   URL 比对 —— 未登记 URL 报「可能虚构/未检索」；
3. 计算**引用覆盖率**：含已登记 URL 或 `[unverified]` 声明的句子 /
   全部实质句（中英混排按句读切分）；
4. 报告随 `citation_report` 流事件下发并落 `client_meta`（重载可见），
   前端在答案下方显示「引用接地 N%」徽章与展开明细。

配套提示词规则（system prompt 追加）：依赖检索来源的句子附
`[标题](URL)`（URL 必须来自工具结果），模型自身知识/推断用
`[unverified]` 标注、不得编造 URL。

## 技术方案

### 后端

- 新模块 `backend/chat/grounded_citations.py`（纯函数，fail-safe）：
  - `normalize_citation_url(url)`：去 fragment / 尾斜杠（query 保留），
    与 hermes 同语义；仅接受 http(s)。
  - `_match_key(text)`：空白/大小写/Markdown 标记不敏感（逐字比对复用，
    为未来 quote 校验留接口）。
  - `extract_citations(prose)`：Markdown 链接与裸 URL，围栏代码跳过，
    去重、上限（≤20）。
  - `verify_answer_citations(answer, sources, *, min_coverage=None)` →
    report dict：coverage / sentences / covered / registered_count /
    cited_count / unknown_citations（≤10）/ unverified_count /
    over_cited（单句 >3 引用）/ warnings / at；无 web 来源或空答案返回
    None。句子切分：中英句读（。！？!?.;换行），中文句按字符数 ≥8、
    英文句按词数 ≥4 计为实质句；任何异常降级 None。
- `backend/api/legacy_routes.py`（流 producer）：
  - system prompt 追加上面的引用规则块（`CITATION_GROUNDING_PROMPT`）。
  - DONE 收尾（sources_used 推送附近）：`verify_answer_citations(
    done_content, r81_turn_sources)`，非 None 时：
    - 推 `citation_report` 流事件；
    - 合并写入终稿 assistant 行的 `client_meta.citation_report`
      （与既有 scout_facts 首写语义不冲突 —— 终稿行独立）。

### 前端

- 类型（chatAndEventTypes / llmStream）：`CitationReportPayload` +
  `AgentState 'citation_report'` + `MessageDisplayMeta.citation_report`。
- `chatStreamRuntime`：主路径与重接路径处理 `citation_report` →
  合并进 assistant 消息 `client_meta`（形状校验，畸形丢弃）。
- 新组件 `src/widgets/chat/CitationReportChip.tsx`：答案来源区块旁
  「引用接地 N%」徽章（unknown 引用存在 → 警示色），展开列出
  unknown_citations / unverified 计数 / warnings；挂到 `Message.tsx`
  来源折叠区附近。
- i18n zh/en 补文案键。

## 实施步骤

- [x] 步骤 1：`grounded_citations.py` 纯函数 + 单测
- [x] 步骤 2：legacy_routes 接线（prompt 规则 + DONE 报告/事件/落库）
- [x] 步骤 3：前端类型 + runtime + CitationReportChip + 测试
- [x] 步骤 4：定向测试 + ruff/py38/tsc/eslint/prettier/架构门禁
- [x] 步骤 5：评审代理 + 修复（WARNING：4 MEDIUM + 8 LOW 全修）
- [ ] 步骤 6：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- 纯增强：校验/上报失败一律 fail-open，绝不影响对话主流程（与
  sources_extractor 同款降级铁律）。
- URL 比对可能把「合法但本轮未检索的引用」（如用户给的链接）报为
  unknown —— warnings 措辞用「未在本轮检索来源中」，不判错。
- 无 web 来源的回合不生成报告（纯知识问答不受影响）。
- win7 py38：纯 Python 3.8 兼容写法（无 3.9+ 语法）。
- 依赖：R81 `r81_turn_sources` / `sources_used` 链路、message.client_meta。
- 评审补充：裸 URL 尾随句号不再吞句边界（防 coverage 虚高）；带 URL 的
  短句/`[unverified]` 短句计入实质句；逗号相连 URL 拆分、Markdown 嵌套
  括号完整抽取；`isValidCitationReport` 校验 chip 消费的全部数值字段；
  chip 对回读载荷加数组兜底；计算+合并收敛到
  `build_citation_client_meta`（legacy_routes 只留一行调用）；移除死代码
  `_match_key`/死 nonlocal。
