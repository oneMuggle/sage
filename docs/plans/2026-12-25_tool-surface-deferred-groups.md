# Agent 会话能力优化·第三轮（M10：重型工具组延迟加载）

> 日期：2026-12-25
> 分支：`feat/agent-tool-surface`
> 状态：实施中
> 前置：`docs/plans/2026-12-25_agent-session-optimization.md`（M1–M5，#4016）、
> `docs/plans/2026-12-25_agent-session-followups.md`（M6–M9，#4019）。M10 是两轮里唯一继续推迟的后续项。

## 背景与目标

实测默认注册表（standard、无 harness.yaml）**139 个工具 / 35,643 tokens**
（name+description+parameters，`estimate_tokens` 口径），约占真实会话平均
prompt（100k）的三分之一。家族分布：

| 家族 | 工具数 | tokens | 占比 |
| --- | --- | --- | --- |
| `office_*` | 44 | 15,223 | 43% |
| `browser_*` | 12 | 3,033 | 8.5% |
| `design_*` | 6 | 1,132 | 3.2% |
| `git_*` | 8 | 875 | 2.5% |
| 其余 60+ 家族 | 69 | 15,380 | 43% |

**目标**：默认延迟加载 `office` 与 `design` 两个重工具组（合计 50 个工具、
16,355 tokens，约占工具面 46%），普通会话每请求省 ~16k tokens；需要时由
模型显式调用 `load_tool_group`、或由确定性信号自动激活，**不牺牲可用性**。
（`browser` 组按同一机制可延迟，默认保持 eager——右栏浏览器面板与
literature-research 等技能直接引用 browser_*，先不冒进；env 可开启。）

对标：openclaw/opencode 的 per-agent toolset、claude-code 的 deferred tools /
tool search、hermes enabled_toolsets。

## 设计

### 1. 组定义与延迟解析（新 `backend/tools/tool_groups.py`）

```python
TOOL_GROUPS = {
    "office": ToolGroup(name="office",
        bundles=("office_core","office_pdf","office_template",
                 "office_analysis","office_journal","office_quality"),
        tool_prefixes=("office_", ...),
        description="Word/Excel/PPT/PDF 文档读写、生成与修复（office_* 等）",
        keywords=(...)),
    "design": ToolGroup(name="design", bundles=("design",),
        tool_prefixes=("design_",),
        description="HTML 幻灯片 deck / 原型设计（design_* 6 个工具）",
        keywords=(...)),
    "browser": ToolGroup(name="browser", bundles=("browser",),
        tool_prefixes=("browser_",), description=..., keywords=(...)),
}
DEFAULT_DEFERRED_GROUPS = ("office", "design")
ENV_DEFERRED_GROUPS = "SAGE_DEFERRED_TOOL_GROUPS"  # 逗号列表；"none"/空 关闭；非法组名忽略
```

- `resolve_deferred_groups()`：env 覆盖 > 默认；含未知组名时 warning 并忽略。
- `groups_for_tool_names(names)`：按组 `tool_prefixes` 反查（技能 allowed-tools /
  profile 白名单 → 应激活的组）。
- `groups_for_text(text)`：保守关键词匹配（小写子串/边界），如
  `docx/xlsx/pptx/.pdf/word 文档/excel/ppt/幻灯片/演示文稿/表格` → office；
  `design_deck/网页版幻灯片/landing page/原型设计` → design；
  `浏览器/browser_` → browser。宁可少激活（模型还能显式 load），不可误激活噪声。

**`DeferredToolGroupManager`**（挂在 `registry.deferred_tool_groups`）：

- 构造：`(registry, ctx, bundles_by_group)`（由 `install_default_bundles` 创建）。
- `available_groups()` / `loaded_groups()`；
- `load(group) -> (installed_names, status)`：`available` 且未加载 →
  `install_bundles(ctx, bundles, strict=False)` 后返回 `("loaded", names)`；
  已加载 → `("already_loaded", [])`；未知 → `("unknown", [])`。线程锁 + 幂等。
- `activate_for_tool_names(names)` / `activate_for_text(text)`：对候选组逐个 load，
  返回本轮新激活组名。

**会话级持久化**（同模块）：激活写入 `sessions.metadata` JSON 的
`"tool_groups": ["office", ...]`（`SessionRepository.get/update`；fail-open）。
新回合 `register_all_tools` 重装后按持久化清单重放激活 → 工具面跨轮稳定
（prompt 前缀缓存不抖动）；后端重启亦不丢。

### 2. 安装期拆分（`backend/tools/tool_bundles.py`）

`install_default_bundles`：在 `select_bundle_objects(harness)` 之后，把落在
`resolve_deferred_groups()` 组内、且 harness 未排除的 bundle 从 eager 安装列表
剔除，install_bundles 只装其余；随后把"组 → bundle 对象"映射交给
`DeferredToolGroupManager` 挂到 `registry.deferred_tool_groups`。
无延迟组（env 关闭 / harness 已排除全部）→ `deferred_tool_groups=None`，
行为与今天逐字节相同。

### 3. 元工具 `load_tool_group`（新 `backend/tools/tool_group_tool.py`）

- schema：`group`（enum=当前可用延迟组）；description 列出各组一句话说明并
  指引「用户任务需要这些工具时先调用本工具加载，加载后从下一步起可用」。
- `LoadToolGroupTool(registry=...)`：execute 时经 `current_tool_context()` 拿
  session_id → `manager.load(group)` → 持久化 → 返回
  `{group, status, loaded: [工具名...], message}`（模型据此知道下一步可用）。
- `risk = RiskClass.READ`（加载本身不改数据；被加载工具各自照常过权限门禁）。
- 注册：`register_all_tools`（`backend/tools/__init__.py`）在安装后若
  `registry.deferred_tool_groups` 有可用组 → 追加注册（排在末尾）。
  `domain/tool_names.py` 的 `ALL_BUILTIN_TOOL_NAMES` 与
  `tools/permissions.py` 的 `TOOL_CAPABILITIES` 同步补 `load_tool_group`
  （READ）。

### 4. 自动激活信号（chat 装配层 + SageAgent）

`backend/tools/tool_groups.py` 提供消费端：

```python
def activate_chat_deferred_groups(registry, session_id, *,
    text="", tool_names=(), office_scope=False) -> List[str]
```

按序汇总候选并 load + 持久化（只持久化本轮真正新激活的组）：

1. **会话持久化组**（`sessions.metadata.tool_groups`）——每轮重放；
2. **profile 白名单**：`SageAgent.__init__` 在 `register_all_tools` 后按
   `profile.tools` 反查组并激活（专家会话工具面完整）；
3. **R38 技能自动激活**：`legacy_routes` 技能激活块后，取
   `r38_activated_skill_list` 对应 `SkillMdDocument.allowed_tools` →
   `groups_for_tool_names`（如 office-ooxml → office、design-deck → design）；
4. **@office 文档**：`ToolExecutionContext.office_doc_scope` 非空 → office；
5. **用户消息关键词**：`groups_for_text(data.message)`；
6. **显式**：模型调 `load_tool_group`（见 §3）→ 持久化。

legacy_routes 接入点：agent 构造后（约 L880）调
`activate_chat_deferred_groups(agent.tool_registry, data.session_id, text=data.message or "", office_scope=bool(getattr(_tool_ctx, "office_doc_scope", None)))`；
R38 块后补 `tool_names=<激活技能 allowed-tools 并集>` 再调一次。全程 fail-open。

### 5. 测试与守卫

- 新 `backend/tests/unit/test_tool_groups.py`：组解析/env 覆盖/文本关键词/R38
  工具名反查/manager 幂等 load/load_tool_group 元工具/会话持久化 round-trip。
- `test_tool_bundles_parity.py`：黄金快照随默认延迟调整（= 原 133 列表减
  office_*/design_* 追加 `load_tool_group`，并新增「默认延迟组 == 差集」断言与
  env 关闭还原全量断言）。
- `test_tool_names.py` / `test_tool_capabilities.py`：补 `load_tool_group`；
  eager 集 + 延迟组工具名 == `ALL_BUILTIN_TOOL_NAMES`（一致性守卫）。
- 依赖"默认注册面含 office 工具"的存量测试（office 集成/专家白名单等）：改走
  `SAGE_DEFERRED_TOOL_GROUPS=none` 或经 manager 激活，逐个人工核对（不打包禁用）。

## 实施步骤

- [x] `tool_groups.py` 组定义 / 解析 / manager / 持久化 / 关键词
- [x] `tool_bundles.install_default_bundles` 拆分 + manager 挂载
- [x] `registry.py` 增 `deferred_tool_groups` 字段
- [x] `tool_group_tool.py` + `register_all_tools` 注册 + `tool_names`/`permissions` 登记（`TOOL_GROUP_TOOLS` / `load_tool_group: READ`）
- [x] `SageAgent.__init__` 非主助手专家 profile 白名单激活（primary 白名单是全量厨房清单 → 跳过，primary 走装配层信号/显式加载；primary 种子白名单补 `load_tool_group`）
- [x] `legacy_routes`（会话/文本/office_scope/R38 技能）+ hex `chat_service`/`InprocToolAdapter` 激活接线；`InprocSkillAdapter.allowed_tools_for`
- [x] 单测（新 `test_tool_groups.py` 11 例）+ 存量测试适配（bundles parity 黄金快照 / tool_names / risk / profiles_office / office 集成 ×4）+ 黄金快照 M10 用例
- [x] 回归：单测+集成 330 + 128 passed；ruff / import-linter / architecture-check（基线补账 6 文件）/ silent-exception 全通过
- [x] 实测：eager 面 139 工具 / 35,643 tokens → 89 工具 / 19,288 tokens（−16,355 ≈ −46%）

## 实施备注（与计划的差异）

- hex `ChatService._build_llm_tools` 是「循环外一次性快照」：hex 路径下`load_tool_group`
  的加载在**下一轮**才反映到工具面（同一轮内模型拿不到刚加载的工具）；legacy
  `/chat/stream`（桌面生产路径）的 run_loop 每迭代重拉 schema，同轮即生效。
  后续如需 hex 同轮生效，需把 `_build_llm_tools` 挪进循环或加注册表版本号缓存失效。
- `SageAgent.__init__` 的 profile 白名单激活仅对非 primary 专家生效（primary 白名单
  含全部 office_*/design_*，否则延迟在主对话完全失效）；primary 的
  `_PRIMARY_SEED_TOOLS` 末尾补 `load_tool_group`（存量 DB 经差集兜底自动补齐）。

## 风险

- **可用性**：模型若没想到先 `load_tool_group` 会「看不到」office/design 工具
  而改用 bash/python 兜底（如第一轮会话）；靠元工具描述、关键词/技能/scope
  自动激活三重兜底。`SAGE_DEFERRED_TOOL_GROUPS=none` 可一键回滚。
- **prompt 缓存**：默认加载集固定不变（持久化重放顺序稳定）；首次激活组会让
  tools 段变化一次（预期，跟换模型同量级）。
- **兼容**：新增 `load_tool_group` 改变默认注册面（黄金快照更新，属有意变更）；
  延迟组内工具有 `requires_tool_context` 等既有门禁，语义不变。
