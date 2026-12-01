# Sage 智能体约束文件系统增强方案

> 日期: 2026-12-01  
> 分支: feat/constraint-system-enhancement  
> 状态: 进行中

## 1. 背景与目标

### 1.1 现状问题

Sage 项目内部的智能体约束系统存在以下问题：

| 问题 | 表现 | 影响 |
|------|------|------|
| **单文件扁平** | 一个 SAGE.md 装所有内容，无分层 | 大项目难以维护，信息过载 |
| **约束碎片化** | 约束散落：SAGE.md + DB constraints + 全局规则 + 项目资料 | 优先级混乱，可能冲突 |
| **缺少领域词汇** | 术语未形式化定义 | 沟通歧义 |
| **缺少架构导航** | 大项目没有"读这个前先读哪个"的引导 | 新开发者/AI 难以入手 |
| **无预算控制** | SAGE.md 可以无限大 | token 浪费，信噪比下降 |
| **触发模式简陋** | `trigger_pattern` 只按文件名 glob | 无法按上下文精准注入 |

### 1.2 参考项目分析

| 特性 | Claude Code | ZCode | deepseek-harness |
|------|-------------|-------|------------------|
| 分层约束 | ✓（全局/项目/目录） | ✓ | ✓（根/子树） |
| 领域词汇 | ✗ | ✓（CONTEXT.md） | ✗ |
| 架构导航 | ✗ | ✗ | ✓（architecture.md） |
| 决策记录 | ✗ | ✗ | ✓（Agent Notes） |
| 预算控制 | ✗ | ✗ | ✓（doc-budgets） |
| 子目录覆盖 | ✓ | ✗ | ✓ |

### 1.3 目标

1. **分层约束**：支持根 SAGE.md + 子目录 SAGE.md 覆盖
2. **领域词汇表**：支持 CONTEXT.md 定义项目术语
3. **架构导航**：支持 ARCHITECTURE.md 引导阅读顺序
4. **预算控制**：各类文档有字数上限
5. **约束增强**：scope 支持 always/file/conversation/skill

---

## 2. 技术方案

### 2.1 新增支持的指令文件类型

| 文件 | 用途 | 预算 |
|------|------|------|
| `SAGE.md` | 项目约束（已有，增强） | 8000 字/文件 |
| `CONTEXT.md` | 领域词汇表（新增） | 4000 字 |
| `ARCHITECTURE.md` | 架构导航图（新增） | 4000 字 |

### 2.2 注入顺序与优先级

```
1. user_sage_md（~/.sage/SAGE.md 全局）
2. sage_md_root（根 SAGE.md）
3. sage_md_subdir（子目录 SAGE.md，从外到内）
4. context_glossary（CONTEXT.md）
5. architecture_nav（ARCHITECTURE.md）
6. project_constraints（数据库结构化约束）
7. project_overview（项目 description + instructions）
8. project_materials（项目资料，标注"不可覆盖指令"）
```

### 2.3 涉及文件

| 文件 | 修改内容 |
|------|----------|
| `backend/chat/project_context.py` | 新增 CONTEXT.md/ARCHITECTURE.md 发现 + 渲染 |
| `backend/chat/context_sources.py` | 新增来源类型标记 |
| `backend/services/project_analysis_agent.py` | 生成 sage.md 草稿时考虑分层 |
| `backend/tests/unit/test_project_context.py` | 新增测试 |

### 2.4 数据结构

```python
# project_context.py 新增
_CANDIDATES: Tuple[Tuple[str, str], ...] = (
    ("SAGE.md", SOURCE_SAGE_MD),
    ("CLAUDE.md", SOURCE_CLAUDE_MD),
    ("AGENTS.md", SOURCE_AGENTS_MD),
    ("CONTEXT.md", SOURCE_CONTEXT_MD),      # 新增
    ("ARCHITECTURE.md", SOURCE_ARCH_MD),    # 新增
)

# 预算配置
BUDGET_PER_FILE = {
    "sage_md": 8000,
    "claude_md": 8000,
    "agents_md": 8000,
    "context_md": 4000,      # 新增
    "architecture_md": 4000, # 新增
}
```

---

## 3. 实施步骤

### Phase 1: 基础发现机制（M1）

- [x] M1.1: 扩展 `_CANDIDATES` 支持 CONTEXT.md / ARCHITECTURE.md
- [x] M1.2: 新增 `SOURCE_CONTEXT_MD` / `SOURCE_ARCH_MD` 常量
- [x] M1.3: 新增 `build_context_glossary_block()` 函数
- [x] M1.4: 新增 `build_architecture_nav_block()` 函数

### Phase 2: 预算控制（M2）

- [x] M2.1: 定义 `BUDGET_PER_FILE` 配置 (`CONTEXT_MD_CHAR_CAP=4000`, `ARCH_MD_CHAR_CAP=4000`)
- [x] M2.2: 独立预算控制（已在 M1 中实现）
- [x] M2.3: 分层预算（已在 M1 中实现）
- [x] M2.4: 截断标注统一格式（已在 M1 中实现）

### Phase 3: 上下文来源标记（M3）

- [x] M3.1: `context_sources.py` 新增 `SOURCE_MARKERS` 条目
- [x] M3.2: `SOURCE_ORDER` 新增 `context_glossary` / `architecture_nav`
- [ ] M3.3: 前端适配（可选，本期不做）

### Phase 4: 测试与文档（M4）

- [x] M4.1: 单元测试 `test_project_context.py`
- [ ] M4.2: 更新 `docs/technical/` 相关文档
- [ ] M4.3: 归档此方案到 `docs/technical/`

---

## 4. 风险评估

| 风险 | 概率 | 影响 | 缓解措施 |
|------|------|------|----------|
| 向后兼容 | 低 | 中 | 新增文件类型可选，不影响现有 SAGE.md |
| Token 超限 | 中 | 中 | 严格预算控制 + 截断标注 |
| 符号链接安全 | 低 | 高 | 复用现有 `_read_candidate_text()` 安全检查 |

---

## 5. 验收标准

1. 项目根目录有 CONTEXT.md 时，词汇表被注入 system prompt
2. 项目根目录有 ARCHITECTURE.md 时，架构导航被注入 system prompt
3. 各文件类型遵守预算上限
4. 现有 SAGE.md/CLAUDE.md/AGENTS.md 行为不变
5. 单元测试覆盖新增逻辑
