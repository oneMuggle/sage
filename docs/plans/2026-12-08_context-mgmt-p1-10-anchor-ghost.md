# P1-10：压缩锚点账本 + 幽灵技能防御

## 背景与目标

### 背景

第二轮对标调研列出的 P1 补强项之一（hermes 对标）：

> anchor index + ghost-skill 防御（hermes）

参照 hermes `agent/context_compressor.py` 的两个机制：

1. **Anchor Index（`_build_anchor_index`）**：压缩前用正则从被压缩段
   **LLM 无关**地收割精确标识符（PR/issue、commit SHA、分支、文件路径、
   错误行、URL），**每类限量 + 词频优先（last_seen 决胜）+ 总预算**，
   追加在摘要尾部。理由：摘要模型会把 SHA、编号、错误字符串这类"针尖
   事实"改写丢失，而它们恰恰是后续操作要逐字引用的。
2. **Ghost-skill 防御（`_collect_ghosted_skill_names` + `_reinject_*`）**：
   压缩前从**原始 turn 列表**确定性收集技能名（被裁剪的技能正文、
   `[SKILL_PRUNED]` 标记、脚手架加载的技能），摘要调用后**再注入**——
   LLM 摘要会把它们改写掉，但"这段历史加载过技能 X"必须保留，否则模型
   压缩后不知道自己用过什么技能。

sage 现状：

- `compaction_floor.py`（P1 批次已落地）已有确定性底座：最近用户原话、
  关键标识符（spill/URL/路径/PR/SHA/错误行）、最近回复。但标识符是
  **单预算 + 首见顺序**：路径类容易先行占满预算，把错误行/SHA 这类
  更高价值的"针尖事实"挤出；也没有词频信号（反复引用的标识符更重要）。
- 压缩摘要**不保留技能调用记录**：`skill` 工具的执行结果（技能正文）
  在被压缩段里，摘要一旦省略"用过什么技能"，模型压缩后无法按名重载。
- P1-7 明确后置的拦截缺口：`SkillTool._denial_for` 对"本会话技能清单
  中出现过、但当前已被移除/被当前作用域禁止"的技能只回泛化
  `unknown skill: 'x'`——模型会怀疑清单本身、反复试探甚至放弃可行路径。
  P1-7 的偏差公告已经告知"已移除"，但**工具侧的拦截不呼应公告**，
  模型在公告与工具错误之间得不到一致的语义。

### 目标

1. **锚点账本（anchor index）**：`compaction_floor` 的标识符提取升级为
   类别化的锚点账本——错误行 / PR 编号 / commit SHA / 文件路径 /
   链接（URL、spill locator）分门别类，**每类限量、词频优先、
   省略如实标注**，总预算不变。LLM 成功摘要路径与 floor 降级路径共用。
2. **压缩摘要保留技能调用记录（ghost-skill 保留侧）**：从被压缩段的
   assistant `tool_calls` 中确定性提取 `skill` 工具调用过的技能名
   （去重、首见顺序、限量），作为 floor 的独立小节追加——模型压缩后
   知道"这段历史用过这些技能"，可按名用 skill 工具重新加载。
3. **幽灵技能差异化拒绝（ghost-skill 拦截侧）**：`SkillTool` 拒绝
   调用时，若该技能出现在本会话的**冻结技能清单窗口**中（作用域键
   一致），返回明确的"曾在清单中出现、现已不可用、不要重试"提示，
   取代泛化的 `unknown skill`；窗口不存在/键不一致/无会话上下文时
   行为逐字不变（不泄漏技能存在性）。

### 明确的取舍（不做的事）

- **不改摘要 prompt**：锚点账本走确定性附录（与 hermes 相同姿态），
  不让 LLM 负责保真。
- **不做跨作用域幽灵提示**：冻结窗口的 `allowed_key` 不匹配（换专家）
  时不提示，防止向当前专家泄漏其他专家的私有技能名（M1 fail-closed
  语义不变）。
- **不改 hex 路径**（`chat_service.py`）：窗口只在 legacy `/chat/stream`
  建（P1-7 边界），幽灵提示自然只在有窗口的路径生效。
- **不引入 MCP 技能/MCP 工具的 ghost 化**：sage 的 `skill` 工具是
  唯一受冻结清单约束的调用面。

## 涉及文件与模块

### 修改

| 文件 | 改动 |
|---|---|
| `backend/chat/compaction_support.py` | 新增 `extract_skill_invocations(messages)`（从 assistant tool_calls 提取 `skill` 调用的技能名，去重+首见顺序） |
| `backend/chat/compaction_floor.py` | ① 标识符提取升级为类别化锚点账本（错误/编号/提交/路径/链接，每类限量+词频优先+省略标注）；② 新增"本段调用过的技能"小节 |
| `backend/tools/skill_tool.py` | `execute()` 拒绝路径接入 `_ghost_note()`：读冻结窗口（`current_tool_context().session_id` + `frozenset(skill_patterns)` 作用域键），命中则返回差异化幽灵提示 |
| `docs/technical/185-context-management-optimization.md` | 新增 §8.6 |

### 新增测试

| 文件 | 覆盖 |
|---|---|
| `backend/tests/unit/chat/test_compaction_floor.py`（扩展） | 词频排序、每类限量+省略标注、跨类去重、技能调用账本（去重/限量/降级正文含账本） |
| `backend/tests/unit/test_skill_tool.py`（扩展） | 幽灵提示命中（窗口含该技能）、窗口缺失时保持 `unknown skill`、作用域键不一致不提示（防泄漏） |

## 技术方案

### 1. 锚点账本（`compaction_floor._anchor_lines`）

`_IDENTIFIER_PATTERNS`（单预算、首见顺序）替换为类别表：

```python
_ANCHOR_CATEGORIES = (
    ("错误", re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):[^\n]{0,120}"), 6),
    ("编号", re.compile(r"#[0-9]{2,6}\b"), 12),
    ("提交", re.compile(r"\b[0-9a-f]{7,40}\b"), 8),
    ("路径", re.compile(r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"), 15),
    ("链接", re.compile(r"(?:https?|spill)://[^\s)>\"']+"), 8),
)
```

- 对每类：全量 `finditer` 统计词频与 last_seen，按 `(-count, -last_seen)`
  排序取前 cap；重复出现的渲染为 `(xN)`；
- **跨类去重**：先出现的类别（错误→编号→提交→路径→链接）优先占用
  标识符（例如 `spill://a/b.txt` 归"链接"，不再以"路径"重复列出）；
- 每行 `- {类别}: {标识符}`，沿用 `identifier_budget_chars` 总预算，
  放不下即停；
- 分类被限量截断时追加一行 `- {类别}:（另有 N 条同类锚点未列出）`
  ——与 P1-7 偏差公告同理，不让模型把"未列出"误读为"不存在"。

小节标题改为 `## 关键锚点（确定性提取，逐字引用）`。

### 2. 技能调用账本（`compaction_support.extract_skill_invocations`）

从被压缩段的 assistant `tool_calls` 中提取 `function.name == "skill"` 的
调用参数 `skill`（`arguments` 兼容 JSON 字符串与 dict，复用
`_extract_path_argument` 的解析姿态）：

- 去重 + 首见顺序；技能名剥控制字符/换行、单名 ≤60 字符；
- 上限 10 条、总预算 240 字符；
- floor 小节：`## 本段历史调用过的技能（如需继续可用 skill 工具按名称重新加载）`。

`build_compaction_floor` 新小节位于"关键锚点"之后、"最近回复"之前；
LLM 成功摘要附录与 `floor_summary_content` 降级正文自动同时获得
（两者都经 `build_compaction_floor`）。

### 3. 幽灵技能差异化拒绝（`SkillTool._ghost_note`）

```python
denial = self._denial_for(adapter, skill, allowed)
if denial is not None:
    ghost = self._ghost_note(skill)
    return ToolResult(success=False, error=ghost or denial)
```

`_ghost_note(skill)`：

1. `current_tool_context().session_id` 取会话（legacy `/chat/stream` 在
   请求期已绑定 `ToolExecutionContext`）；
2. 作用域键 = `frozenset(self.skill_patterns) if self.skill_patterns else None`
   ——与 `legacy_routes` 的 `_scope_key`（专家静态声明模式集合）同源
   （都来自 `agent.profile["skills"]`，P1-7 已定）；
3. `skill_catalog_windows().peek(session_id, allowed_key=键)`——只读、
   **键必须一致**（跨作用域返回 None → 不提示，防泄漏）；
4. 冻结清单含该技能 → 返回：

   > 技能 'X' 曾在本会话的技能清单中出现，但当前已不可用（已移除或被
   > 当前作用域禁止）。不要重复调用该技能；请改用其他方式完成任务，或
   > 告知用户该技能不可用。

   否则返回 None（保持原 `unknown skill` 文案，存在性不泄漏）。
5. 全路径 fail-safe：任何异常返回 None（绝不阻断工具拒绝路径）。

与 P1-7 偏差公告的语义对齐：公告说"已移除，除非后续公告恢复否则不要
加载"，工具错误现在给出同一结论。

## 实施步骤

- [x] 步骤 1：勘察现状（hermes `_build_anchor_index` / `_collect_ghosted_skill_names`；
      sage `compaction_floor` / `compaction_support` / `SkillTool` / 冻结窗口接线）
- [x] 步骤 2：编写本计划文档
- [x] 步骤 3：`extract_skill_invocations` + floor 锚点账本（先红：扩展
      `test_compaction_floor.py`）
- [x] 步骤 4：`SkillTool._ghost_note` + 单元测试（窗口命中/缺失/键不一致）
- [x] 步骤 5：ruff / py38 兼容扫描 / 架构棘轮 / 两轮 code review
- [x] 步骤 6：文档 §8.6（含 review 修正：精度过滤、`_tool_calls_list`
      生产行归一化、账本截断标注等）
<<<<<<< HEAD
- [ ] 步骤 7：提交 + PR + CI；cherry-pick 到 `release/win7` + 兼容适配 + win7 PR
=======
- [x] 步骤 7：提交 + PR + CI；cherry-pick 到 `release/win7` + 兼容适配 + win7 PR
      （main PR #3605 `d3c22dfa5`；win7 PR #3606 `d6056817e`，文档并入 win7
      `189-context-management-optimization.md` §8.6，py38 574 passed）
>>>>>>> origin/main

## 风险评估与依赖

| 风险 | 等级 | 缓解 |
|---|---|---|
| 锚点账本改变 floor 字节 → 既有断言/提示词漂移 | 低 | 小节结构保留（用户原话/最近回复不动），标识符仍按行列出；只在"多类别、高频"场景下排序/截断行为变化 |
| 技能账本暴露技能名给非授权范围 | 低 | 账本取自被压缩段里**模型已实际调用过**的技能名（本就出现在上下文中），且随摘要一并进入同一模型上下文 |
| 幽灵提示与运行中注册表竞态（技能刚被重新启用） | 低 | 提示只说"当前已不可用"；下一次调用注册表已恢复则正常执行（拒绝判定在后、执行判定在前） |
| 作用域键推导漂移（tool 侧 vs 路由侧） | 中 | 两侧同源 `agent.profile["skills"]`；键不一致时只是不提示（fail-closed 退回泛化文案），无功能风险 |
| 双分支差异 | 中 | win7 cherry-pick 后适配（Python 3.8 / pydantic 1.x）；`architecture-baseline.json` 两分支独立数值 |

### 依赖

- 依赖 P1-7 已合并的 `skill_catalog_window.peek`（main `f3ba0b610` /
  win7 `bc587e9af`）与 `ToolExecutionContext.session_id`（既有）。
- 无新增三方依赖。
