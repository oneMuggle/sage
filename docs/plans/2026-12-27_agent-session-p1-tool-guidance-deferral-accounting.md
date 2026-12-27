# 会话 0129a189 P1 批次：工具选择引导 + 工具面瘦身（延迟组扩容）+ 会话账目接线

> **For agentic workers:** 按任务顺序 TDD 实施（先写失败测试 → 最小实现 → 跑绿 → commit）。
> 步骤用 checkbox (`- [ ]`) 跟踪；每完成一项改为 `[x]`。

**Goal**：落实会话 `0129a189` 复盘中 P1 建议的三项可落地切片——
（1）工具选择引导与续读/截断提示（模型 39/41 次 bash、0 次结构化工具）；
（2）默认延迟工具组扩容（eager 工具面 15.3k → ~9k tokens，对标 hermes deferral）；
（3）会话账目接线（`sessions.total_tokens/total_cost` 恒 0 修复）。

**Architecture**：
- T1：`backend/tools/result_hints.py`（新，纯函数：read_file 续读/截断 hint、grep/glob 截断 hint）
  + `file_tool.py`/`search_tools.py` 接线 + `tool_bundles.py` 后置 `_apply_structured_tool_bash_guidance`
  （read_file+grep_search 在注册表时把「别用 shell 读/搜/改」追加到 bash 描述末尾，对标 hermes `_rewrite_terminal`）。
- T2：`backend/tools/tool_groups.py` 扩 `TOOL_GROUPS`（新增 7 组 + browser 关键词完善；
  `ToolGroup` 增 `tool_names` 精确名反查）+ 扩 `DEFAULT_DEFERRED_GROUPS`；更新 parity/tool_groups 测试。
- T3：`backend/services/session_usage_accounting.py`（新，独立 fail-open 累加）+ `usage_tracker._persist`
  单行接线；守 `usage_tracker.py` 1249 行棘轮（现 slack 1）。

**Tech Stack**：Python（py3.8 兼容 `typing` 命名类型）、pytest、ruff、架构棘轮脚本。

**Spec**：本文件（背景见 §背景；前置 P0 批次已合并 main `75c6ebafc`，win7 `d156809f5`，§256 文档）。

## Global Constraints

- 后端 Python：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- py3.8 兼容：改完跑 `python scripts/check_py38_compat.py`（0 violations）。
- 架构棘轮（`node scripts/architecture-check.mjs` 全绿）：
  - `backend/tools/file_tool.py` 873/877（slack 4）——接线段 ≤2 行，其余进 `result_hints.py`；若仍超需压缩既有注释。
  - `backend/services/usage_tracker.py` 1248/1249（slack 1）——只加 1 行调用（必要时压缩 1 行注释）。
  - `tool_bundles.py` 693/800（slack 107）、`tool_groups.py` 382/800、`search_tools.py` 399/800。
- Silent-exception 棘轮：宽泛 `except Exception` 需 `# noqa: BLE001 — 原因` 且不得只 `pass`（返回 None/空串）。
- ruff 全绿（`cd backend && python -m ruff check .`）。
- 失败语义 fail-open：引导追加 / hint 构造 / 账目累加任何异常不得阻断工具结果与用量落库。
- commit 规范：`fix(tools): ...` / `feat(tools): ...` / `fix(usage): ...`，每任务一个 commit。

---

## 背景（会话 0129a189 P1 建议摘录）

- 模型 39/41 次 bash、read_file/grep_search/glob_search 全可用 0 次使用；系统提示/工具描述无「优先专用工具」引导。
- 90 个 eager 工具 schema 53,381 字节 ≈ 15.3k tokens（占首步 prompt 73%）；tool_groups 机制已有 office/design 延迟组，
  `TOOL_GROUPS` 已定义 browser 但未进默认；multimodal/schedule/sage_config 等 6 组合计 ~4.0k tokens 未利用。
- `sessions.total_tokens/total_cost` 列恒 0（`usage_events` 有数据但会话行不累计）。

对标项目（`/home/fz/project/agent`）：
- pi `core/system-prompt.ts`（promptGuidelines 按工具可用性注入）/ opencode `read.ts`「[Showing lines a-b of N. Use offset=X to continue.]」；
- hermes `tools/schemas.py::_rewrite_terminal`（仅当文件工具可用时在 terminal 描述**末尾**追加「别用 shell 读/搜/改」，live A/B 证明别处无效）；
- hermes `tools/deferral.py`（延迟工具目录 + 预算降级）。

---

## 任务与文件结构

| # | 文件 | 责任 |
|---|---|---|
| T1 | 新 `backend/tools/result_hints.py` + `file_tool.py` + `search_tools.py` + `tool_bundles.py` (+tests) | 续读/截断 hint + bash 描述引导 |
| T2 | `backend/tools/tool_groups.py` (+新组/默认扩容) + `tests/unit/test_tool_groups.py` + `test_tool_bundles_parity.py` | 工具面瘦身 |
| T3 | 新 `backend/services/session_usage_accounting.py` + `usage_tracker.py` (+tests) | 会话账目接线 |

---

### Task 1: 续读/截断 hint + bash 结构化工具引导

**Files:**
- Create: `backend/tools/result_hints.py`
- Modify: `backend/tools/file_tool.py`（结果 content 加 `next_offset`/`hint`）
- Modify: `backend/tools/search_tools.py`（grep/glob 截断加 `hint`）
- Modify: `backend/tools/tool_bundles.py`（`_apply_structured_tool_bash_guidance` + `install_default_bundles` 末尾调用）
- Test: `backend/tests/unit/test_result_hints.py`（新）、`backend/tests/unit/test_file_tool.py`（追加）、
  `backend/tests/unit/test_search_tools.py`（追加）、`backend/tests/unit/test_tool_bundles_guidance.py`（新）

**Interfaces:**
```python
# backend/tools/result_hints.py
def read_page_hints(shown_start: int, shown_end: int, total_lines: int,
                    truncated: bool, max_bytes: int) -> Tuple[Optional[int], str]
    # start/end 为 0-based 切片边界（end 为排他）→ next_offset=end+1（end<total 时），
    # hint："已显示第 {start+1}-{end} 行（共 N 行）；用 offset={next_offset} 继续读取。"
    # 或字节截断且无后续行时："文件超过 {max_bytes} 字节已按字节截断；用 offset/limit 分页读取剩余内容。"
    # 否则 (None, "")
def grep_truncated_hint() -> str   # 引 GREP_CONTENT/FILES 上限 + 收窄/换 output_mode=files 建议
def glob_truncated_hint() -> str   # 引 GLOB_MAX_RESULTS + 收窄 path/pattern 建议

# backend/tools/tool_bundles.py
BASH_STRUCTURED_TOOL_GUIDANCE: str
def _apply_structured_tool_bash_guidance(registry: Any) -> None
    # {"read_file","grep_search"} ⊆ registry.list_names() 时：
    # registry.get("bash").schema.description += 引导（幂等：已含引导文本则跳过）
```

**实现要点**：
- `file_tool.py` 接线（守 slack）：`read_page_hints(start, end, len(lines), truncated, max_bytes)` 两行内拿到
  `next_offset`/`page_hint`，content 追加 `"next_offset": next_offset` 与
  `**({"hint": page_hint} if page_hint else {})`；如行数超 slack 就压缩相邻注释。
- `search_tools.py`：glob 截断 payload 加 `"hint": glob_truncated_hint()`；grep 截断 payload 加 `"hint": grep_truncated_hint()`（仅当 truncated）。
- `tool_bundles.py`：`install_default_bundles` 在 `install_bundles(ctx, eager, strict=strict)` 之后调用
  `_apply_structured_tool_bash_guidance(registry)`。
  引导文本（放描述**末尾**）：` 不要用本工具读/搜/改文本文件（cat/head/tail/sed -n/grep/find/heredoc/sed -i）——优先用 read_file、grep_search、glob_search、edit_file、write_file：它们被权限与审计追踪，输出带截断/续读提示。`

**测试**：
- `test_result_hints.py`：read 中间页 → next_offset=X 且 hint 含 offset；最后一页 → (None, "")；
  字节截断 → hint 含「分页」；grep/glob hint 含上限数字常量。
- `test_file_tool.py` 追加：3 行文件 limit=2 → content["next_offset"]==3 且 hint 含 offset=3；limit≥total → 无 hint 键且 next_offset None。
- `test_search_tools.py` 追加：现有 truncated 用例补断言 `hint` 非空（grep/glob 各一）。
- `test_tool_bundles_guidance.py`：stub registry 有 read_file+grep_search+bash → 描述末尾含引导；
  缺 grep_search → 不变；重复调用幂等（引导只出现一次）。

**验收**：`pytest backend/tests/unit/test_result_hints.py backend/tests/unit/test_file_tool.py backend/tests/unit/test_search_tools.py backend/tests/unit/test_tool_bundles_guidance.py backend/tests/unit/test_tool_bundles_parity.py -q` 全绿。

---

### Task 2: 默认延迟工具组扩容（工具面瘦身）

**Files:**
- Modify: `backend/tools/tool_groups.py`
- Test: `backend/tests/unit/test_tool_groups.py`、`backend/tests/unit/test_tool_bundles_parity.py`

**Interfaces:**
- `ToolGroup` 新增字段 `tool_names: Tuple[str, ...] = ()`（前缀不可表达的工具做精确名反查，
  `groups_for_tool_names` 同时匹配前缀与精确名）。
- `TOOL_GROUPS` 新增组（bundles 必须是 `tool_bundles.BUNDLES` 里的 bundle 名）：
  - `browser`（已存在）—— 扩 `keyword_pattern`：追加 `网页截图|打开网页|网页操作|网页登录|网页点击`。
  - `multimodal`：bundles=("multimodal",)，tool_names=(text_to_speech, speech_to_text, generate_image, ocr_image)，
    keywords：`语音|朗读|配音|语音识别|转文字|生成图片|画一张|画图|绘图|\bocr\b|文字识别|图片.*文字|识图`。
  - `schedule`：bundles=("schedule",)，tool_names=(list_scheduled_tasks, cancel_scheduled_task, wake_session_at)，
    prefixes=("schedule_",)；keywords：`定时|计划任务|每天.*(?:提醒|执行|跑)|每周|cron|schedule_task|wake_session_at|提醒我`。
  - `sage_config`：bundles=("sage_config",)，tool_names=(read_sage_config, update_sage_config, diagnose_sage_config)；
    keywords：`sage_config|update_sage_config|read_sage_config|diagnose_sage_config|修改.*配置|诊断.*配置`。
  - `literature_research`：bundles=("literature", "research_pipeline")，
    tool_names=(literature_pipeline, research_pipeline)；keywords：`literature_pipeline|research_pipeline|科研流水线|文献流水线`。
  - `document_parse`：bundles=("document_parse", "file_summary")，tool_names=(parse_document, file_summary)；
    keywords：`parse_document|file_summary|解析(?:这个)?文档|文档摘要|文件摘要`。
  - `self_status`：bundles=("self_status",)，tool_names=(sage_self_status, sage_doctor, sage_usage)；
    keywords：`sage_self_status|sage_doctor|sage_usage|自检|健康检查`。
  - `worklog`：bundles=("worklog",)，tool_names=(add_worklog, list_worklogs)；
    keywords：`worklog|工作日志|记录工作`。
- `DEFAULT_DEFERRED_GROUPS = ("office", "design", "browser", "multimodal", "schedule", "sage_config", "literature_research", "document_parse", "self_status", "worklog")`
  （eager 15.3k → ~9.0k tokens）。

**测试更新**：
- `test_tool_groups.py`：`test_default_deferred_groups` 断言新默认元组；新增
  `test_groups_for_text_new_groups`（如「帮我截图看看这个网页」→ browser；「生成一张图片」→ multimodal；
  「每天提醒我喝水」→ schedule；「把语音转文字」→ multimodal；「查一下 sage_doctor」→ self_status）；
  `test_default_install_defers_office_and_design` 改为断言 browser_navigate 不在 eager、load("browser") 后出现；
  `available_groups()` 集合断言同步。
- `test_tool_bundles_parity.py`：`_DEFERRED_PREFIXES` 改为 `("office_", "design_", "browser_")` + `_DEFERRED_NAMES`
  集合（multimodal/schedule/sage_config/literature_research/document_parse/self_status/worklog 的精确名）；
  `_expected_eager()` 同步；`test_default_deferral_snapshot` 的 available_groups 断言改为新 10 组；
  加载全部延迟组后仍等于 `_EXPECTED_ONLINE`。注意：`_EXPECTED_ONLINE` 全量列表不变。

**验收**：`pytest backend/tests/unit/test_tool_groups.py backend/tests/unit/test_tool_bundles_parity.py -q` 全绿 +
用测量脚本确认 eager 工具 schema 总量显著下降（记录数字入 commit message）。

---

### Task 3: 会话账目接线（sessions.total_tokens / total_cost）

**Files:**
- Create: `backend/services/session_usage_accounting.py`
- Modify: `backend/services/usage_tracker.py`（`_persist` 尾部 1-2 行调用，守 slack 1）
- Test: `backend/tests/unit/test_session_usage_accounting.py`（新）

**Interfaces:**
```python
# backend/services/session_usage_accounting.py
def accumulate_session_usage(session_id: Optional[str], total_tokens: int,
                             cost_usd: Optional[float]) -> None
    # session_id 为空直接返回；UPDATE sessions SET total_tokens=COALESCE(total_tokens,0)+?,
    # total_cost=COALESCE(total_cost,0)+COALESCE(?,0) WHERE id=?；任何异常 fail-open（debug 日志）
```

**实现要点**：
- `_persist` 在 usage_events INSERT+commit 之后：`if session_id: accumulate_session_usage(...)`
  （必要时把 import 提到顶部或本地，控制行数）；若超 slack：压缩 `_persist` 内既有注释 1 行（保持语义）。

**测试**（fixture 复用 `test_usage_persistence.py` 的内存库模式）：
- `SessionRepository().create(...)`（或 SQL insert）建会话 → `tracker.record("gpt-4o", 100, 50, session_id=sid)` 两次 →
  断言 `sessions.total_tokens == 300`、`total_cost > 0`；另一个会话不受影响。
- `session_id=None` 不报错不改任何行。
- 不存在的 session_id（UPDATE 0 行）不报错。
- `accumulate_session_usage` 在坏连接/缺表下 fail-open（monkeypatch 抛错 → 不抛）。

**验收**：`pytest backend/tests/unit/test_session_usage_accounting.py backend/tests/unit/test_usage_persistence.py backend/tests/unit/test_usage_tracker.py -q` 全绿。

---

## 实施步骤（跟踪）

- [x] T1 result_hints + read/grep/glob hint + bash 描述引导（`dfef501a1`）
- [x] T2 默认延迟组扩容（`cf775f38d`）：eager 工具面 **139 个 30.0k → 58 个 8,848 tokens**（实测 schema 字节 104,987→30,968）
- [x] T3 会话账目接线（`67f93a67e`）
- [x] 全量门禁：工具/用量相关 502 passed + tools 目录 11 passed + 编排集成 18 passed；ruff / py38 / silent-exceptions / architecture-check（usage_tracker 1249/1249 棘轮内）全绿
- [x] 代码评审（python-reviewer）→ 修复 `fcdf51c94` → push 分支 + 开 PR + 监控 CI

### 代码评审修复（2026-12-27）

- **H1** 字节截断提示改为真实可执行：`offset/limit` 无法越过 `max_bytes` 截断边界 →
  截断时提示「仅前 N 行为可读前缀；用 grep_search 定位目标行」，前缀内翻页注明截断；同步改测试。
- **H2** browser 关键词补齐自然表达缺口（`网页`/`网站`/`截图`/`打开.{0,6}链接`/`访问.{0,6}(页面|站点)`），
  补回归用例（打开这个网页 / 看看这个网页的内容 / 访问这个网站）。
- **M1** `split("\n")` 尾随换行幻影行：`_hint_total` 剔除尾项，`next_offset` 不再指向空行；补用例。
- **M2** 关键词误触发收紧（`修改 nginx 配置`/`每天…跑`/`每周例会`/`worklog_service.py` 不再误触），
  OCR 改 `(?<![A-Za-z0-9_])ocr(?![A-Za-z0-9_])`（中文相邻可触发）；标识符类关键词加词边界。
- **M3** bash 引导文案按注册表实际可用结构化工具动态生成（不宣传不存在的工具）+ 真实
  `register_all_tools`/`get_schemas_for_llm` 链路测试；general-purpose 子代理 bash 暂不追加（agent_tool 棘轮 0 slack，有意留待）。
- **M4** `total_cost` 口径文档化（按已知成本累加、None 记 0、不回填历史、跨事务容忍）+ unknown-cost 用例。
- **L1** `record_session_groups` 读改写无锁为 M10 既有，记 backlog 不改。

## 风险评估与依赖

- **行为变化**：T2 让 7 组工具默认延迟——依赖既有激活信号（会话持久化 / 技能白名单 /
  profile 前缀反查 / 用户关键词 / `load_tool_group` 工具描述枚举）；`SAGE_DEFERRED_TOOL_GROUPS=none`
  可一键回全量。关键词都为保守匹配并有单测锁定。
- **棘轮**：file_tool slack 4、usage_tracker slack 1 —— 新逻辑进 helper 模块，接线段尽量 ≤2 行；
  必要时压缩相邻注释（不改语义）。
- **兼容**：read/grep/glob 结果只增键（`next_offset`/`hint`），既有断言不比对全 dict；bash 描述只增后缀。
- **win7 同步**：合并后 cherry-pick（py3.8 兼容写法）。
