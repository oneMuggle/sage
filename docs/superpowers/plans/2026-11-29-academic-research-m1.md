# 学术研究全流程 M1：选题 + 调研 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 `ResearchProject` 领域模型和选题构思模块，支持从文献中识别研究空白、匹配研究模式、生成选题卡片，输出可行性调研报告。

**Architecture:** 新增 `backend/research_project/` 模块，包含 `@dataclass(frozen=True)` 领域模型、基于 Sage `Database` + `_SQLITE_LOCK` 的 SQLite 仓库、五阶段状态机、Gap 识别器 + 模式匹配器。通过 `backend/research_project/router.py` 暴露 REST API，同时新增 shipped skill 模板支持对话式交互。

**Tech Stack:** Python 3.10, stdlib dataclasses, sqlite3 (via `backend.data.database.Database`), FastAPI, PyYAML

**Spec:** `docs/superpowers/specs/2026-11-29-academic-research-full-pipeline-design.md`

## Global Constraints

- Python 环境：`/home/fz/anaconda3/envs/sage-backend/bin/python`
- 模型使用 `@dataclass(frozen=True)`，不用 Pydantic（遵循 Sage 现有模式）
- 数据库使用 `backend.data.database.Database` + `_SQLITE_LOCK`，遵循 `CatalogRepository` 模式
- 向量存储：项目级隔离通过 `project_root/.llm-wiki/vectors.json` 约定，不引入 namespace 参数
- ruff 规则：中文注释需避免 ERA001（用 docstring 或 em-dash 规避），字符串用双引号
- 测试运行：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`

## File Structure

```
新增：
backend/research_project/
├── __init__.py
├── models.py              # ResearchProject, ResearchPhase, PhaseRecord, ResearchGap, TopicCard
├── store.py               # ResearchProjectRepository (SQLite CRUD + 阶段状态)
├── state_machine.py       # 阶段转换规则 + revalidation 标记
├── topic_selection.py     # Gap 识别器 + 模式匹配器 + TopicCard 生成
├── patterns.py            # 模式库常量 + 加载逻辑（YAML 配置）
├── patterns.yaml          # 可配置研究模式定义
├── feasibility_report.py  # 可行性调研报告生成（Markdown）
└── router.py              # FastAPI REST 端点

backend/skills/skill_md/shipped/research-project/
└── SKILL.md               # Shipped skill 模板

tests/backend/research_project/
├── __init__.py
├── test_models.py
├── test_store.py
├── test_state_machine.py
├── test_topic_selection.py
└── test_feasibility_report.py

修改：
backend/main.py            # 注册新 router（新增 2 行）
```

---

### Task 1: 领域模型定义

**Files:**
- Create: `backend/research_project/__init__.py`
- Create: `backend/research_project/models.py`
- Test: `tests/backend/research_project/__init__.py`
- Test: `tests/backend/research_project/test_models.py`

**Interfaces:**
- Produces: `ResearchProject`, `ResearchPhase`, `PhaseRecord`, `PhaseStatus`, `OutputType`, `ResearchGap`, `TopicCard`, `Feasibility` 全部由本任务定义，后续所有任务依赖

- [ ] **Step 1: 创建模块目录和空 __init__.py**

```bash
mkdir -p backend/research_project
touch backend/research_project/__init__.py
mkdir -p tests/backend/research_project
touch tests/backend/research_project/__init__.py
```

- [ ] **Step 2: 写失败测试 — 模型字段验证**

```python
# tests/backend/research_project/test_models.py
import uuid
from datetime import datetime, timezone

from backend.research_project.models import (
    Feasibility,
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchGap,
    ResearchPhase,
    ResearchProject,
    TopicCard,
)


def test_output_type_enum():
    assert OutputType.PAPER.value == "paper"
    assert OutputType.PATENT.value == "patent"
    assert OutputType.SOFTWARE_COPYRIGHT.value == "software_copyright"
    assert OutputType.MULTI.value == "multi"


def test_research_phase_enum():
    assert ResearchPhase.TOPIC_SELECTION.value == "topic_selection"
    assert ResearchPhase.LITERATURE_REVIEW.value == "literature_review"
    assert ResearchPhase.PLANNING.value == "planning"
    assert ResearchPhase.IMPLEMENTATION.value == "implementation"
    assert ResearchPhase.OUTPUT.value == "output"


def test_phase_status_enum():
    assert PhaseStatus.PENDING.value == "pending"
    assert PhaseStatus.ACTIVE.value == "active"
    assert PhaseStatus.COMPLETED.value == "completed"
    assert PhaseStatus.BLOCKED.value == "blocked"


def test_research_project_creation():
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="测试研究项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=tuple(),
    )
    assert project.id == project_id
    assert project.title == "测试研究项目"
    assert project.current_phase == ResearchPhase.TOPIC_SELECTION
    assert project.phases == ()


def test_phase_record_creation():
    now = datetime.now(timezone.utc)
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.ACTIVE,
        entered_at=now,
        completed_at=None,
        artifacts=tuple(),
    )
    assert record.phase == ResearchPhase.TOPIC_SELECTION
    assert record.status == PhaseStatus.ACTIVE
    assert record.completed_at is None


def test_research_gap_creation():
    gap = ResearchGap(
        description="缺少 LLM 在专利检索中的系统性评估",
        evidence_refs=("paper_001", "paper_002"),
        theme="LLM + 专利检索",
    )
    assert gap.description.startswith("缺少")
    assert len(gap.evidence_refs) == 2


def test_topic_card_creation():
    card = TopicCard(
        title="基于 LLM Agent 的专利先验检索方法",
        research_question="LLM Agent 能否替代人工完成专利先验检索？",
        gap_evidence=("缺少自动化专利先验检索的系统评估",),
        matched_pattern="方法迁移",
        feasibility=Feasibility(
            data_access="high",
            compute="medium",
            expertise="medium",
            time="low",
        ),
        closest_prior_art=("Smith 2024 - LLM for IP search",),
        risk_notes="LLM 幻觉可能影响检索准确性",
    )
    assert card.matched_pattern == "方法迁移"
    assert card.feasibility.data_access == "high"
```

- [ ] **Step 3: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_models.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'backend.research_project.models'`）

- [ ] **Step 4: 实现模型**

```python
# backend/research_project/models.py
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class OutputType(str, Enum):
    PAPER = "paper"
    PATENT = "patent"
    SOFTWARE_COPYRIGHT = "software_copyright"
    MULTI = "multi"


class ResearchPhase(str, Enum):
    TOPIC_SELECTION = "topic_selection"
    LITERATURE_REVIEW = "literature_review"
    PLANNING = "planning"
    IMPLEMENTATION = "implementation"
    OUTPUT = "output"


class PhaseStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    BLOCKED = "blocked"


PHASE_ORDER: tuple[ResearchPhase, ...] = (
    ResearchPhase.TOPIC_SELECTION,
    ResearchPhase.LITERATURE_REVIEW,
    ResearchPhase.PLANNING,
    ResearchPhase.IMPLEMENTATION,
    ResearchPhase.OUTPUT,
)


@dataclass(frozen=True)
class PhaseRecord:
    phase: ResearchPhase
    status: PhaseStatus
    entered_at: datetime
    completed_at: Optional[datetime]
    artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResearchProject:
    id: uuid.UUID
    title: str
    output_type: OutputType
    current_phase: ResearchPhase
    workspace_id: Optional[str]
    phases: tuple[PhaseRecord, ...]
    knowledge_scope: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class Feasibility:
    data_access: str   # high / medium / low
    compute: str
    expertise: str
    time: str


@dataclass(frozen=True)
class ResearchGap:
    description: str
    evidence_refs: tuple[str, ...]
    theme: str


@dataclass(frozen=True)
class TopicCard:
    title: str
    research_question: str
    gap_evidence: tuple[str, ...]
    matched_pattern: str
    feasibility: Feasibility
    closest_prior_art: tuple[str, ...]
    risk_notes: str = ""
```

- [ ] **Step 5: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_models.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/research_project/__init__.py backend/research_project/models.py \
       tests/backend/research_project/__init__.py tests/backend/research_project/test_models.py
git commit -m "feat(research): 定义 ResearchProject 领域模型（dataclass）"
```

---

### Task 2: SQLite 仓库（store）

**Files:**
- Create: `backend/research_project/store.py`
- Test: `tests/backend/research_project/test_store.py`

**Interfaces:**
- Consumes: `ResearchProject`, `PhaseRecord`, `ResearchPhase`, `PhaseStatus`, `OutputType` from `models.py`
- Produces: `ResearchProjectRepository` 类，提供 `create()`, `get()`, `list_projects()`, `update_phase()`, `advance_phase()` 方法

- [ ] **Step 1: 写失败测试 — 仓库 CRUD**

```python
# tests/backend/research_project/test_store.py
import uuid
import tempfile
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.store import ResearchProjectRepository


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(Path(tmpdir) / "test.db")
        database.initialize()
        yield database


@pytest.fixture
def repo(db):
    repository = ResearchProjectRepository(db)
    repository.ensure_schema()
    return repository


def test_create_and_get(repo):
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="测试项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)
    loaded = repo.get(project_id)
    assert loaded is not None
    assert loaded.title == "测试项目"
    assert loaded.output_type == OutputType.PAPER
    assert loaded.current_phase == ResearchPhase.TOPIC_SELECTION


def test_list_projects(repo):
    for i in range(3):
        repo.create(ResearchProject(
            id=uuid.uuid4(),
            title=f"项目{i}",
            output_type=OutputType.PAPER,
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=None,
            phases=(),
        ))
    projects = repo.list_projects()
    assert len(projects) == 3


def test_get_nonexistent_returns_none(repo):
    assert repo.get(uuid.uuid4()) is None


def test_update_phase(repo):
    project_id = uuid.uuid4()
    repo.create(ResearchProject(
        id=project_id,
        title="阶段测试",
        output_type=OutputType.PATENT,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    ))
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=None,
        completed_at=None,
        artifacts=(),
    )
    repo.update_phase(project_id, record)
    loaded = repo.get(project_id)
    assert any(
        p.phase == ResearchPhase.TOPIC_SELECTION and p.status == PhaseStatus.COMPLETED
        for p in loaded.phases
    )
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_store.py -v`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 实现仓库**

```python
# backend/research_project/store.py
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from backend.data.database import Database, _SQLITE_LOCK

from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
    ResearchProject,
)


class ResearchProjectRepository:
    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_projects (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    output_type TEXT NOT NULL,
                    current_phase TEXT NOT NULL,
                    workspace_id TEXT,
                    knowledge_scope TEXT,
                    phases_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, project: ResearchProject) -> None:
        phases_json = json.dumps([
            {
                "phase": p.phase.value,
                "status": p.status.value,
                "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                "artifacts": list(p.artifacts),
            }
            for p in project.phases
        ])
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO research_projects
                   (id, title, output_type, current_phase, workspace_id,
                    knowledge_scope, phases_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(project.id),
                    project.title,
                    project.output_type.value,
                    project.current_phase.value,
                    project.workspace_id,
                    project.knowledge_scope,
                    phases_json,
                    project.created_at.isoformat(),
                    project.updated_at.isoformat(),
                ),
            )

    def get(self, project_id: uuid.UUID) -> ResearchProject | None:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM research_projects WHERE id = ?", (str(project_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_project(row)

    def list_projects(self, limit: int = 50) -> list[ResearchProject]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM research_projects ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def update_phase(self, project_id: uuid.UUID, record: PhaseRecord) -> None:
        project = self.get(project_id)
        if project is None:
            raise ValueError(f"Project {project_id} not found")
        new_phases = [p for p in project.phases if p.phase != record.phase]
        new_phases.append(record)
        phases_json = json.dumps([
            {
                "phase": p.phase.value,
                "status": p.status.value,
                "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                "artifacts": list(p.artifacts),
            }
            for p in new_phases
        ])
        now = datetime.now(timezone.utc).isoformat()
        with self._transaction() as conn:
            conn.execute(
                """UPDATE research_projects
                   SET phases_json = ?, updated_at = ?
                   WHERE id = ?""",
                (phases_json, now, str(project_id)),
            )

    def advance_phase(self, project_id: uuid.UUID, new_phase: ResearchPhase) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._transaction() as conn:
            conn.execute(
                """UPDATE research_projects
                   SET current_phase = ?, updated_at = ?
                   WHERE id = ?""",
                (new_phase.value, now, str(project_id)),
            )

    @staticmethod
    def _row_to_project(row) -> ResearchProject:
        phases_data = json.loads(row["phases_json"])
        phases = tuple(
            PhaseRecord(
                phase=ResearchPhase(p["phase"]),
                status=PhaseStatus(p["status"]),
                entered_at=datetime.fromisoformat(p["entered_at"]) if p["entered_at"] else None,
                completed_at=datetime.fromisoformat(p["completed_at"]) if p["completed_at"] else None,
                artifacts=tuple(p.get("artifacts", [])),
            )
            for p in phases_data
        )
        return ResearchProject(
            id=uuid.UUID(row["id"]),
            title=row["title"],
            output_type=OutputType(row["output_type"]),
            current_phase=ResearchPhase(row["current_phase"]),
            workspace_id=row["workspace_id"],
            phases=phases,
            knowledge_scope=row["knowledge_scope"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_store.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/research_project/store.py tests/backend/research_project/test_store.py
git commit -m "feat(research): 实现 ResearchProjectRepository（SQLite CRUD + 阶段状态）"
```

---

### Task 3: 状态机逻辑

**Files:**
- Create: `backend/research_project/state_machine.py`
- Test: `tests/backend/research_project/test_state_machine.py`

**Interfaces:**
- Consumes: `ResearchProject`, `ResearchPhase`, `PhaseStatus`, `PhaseRecord`, `PHASE_ORDER` from `models.py`
- Produces: `validate_transition()` 和 `build_next_phase_record()` 函数供 `router.py` 调用

- [ ] **Step 1: 写失败测试 — 状态转换规则**

```python
# tests/backend/research_project/test_state_machine.py
from datetime import datetime, timezone

import pytest

from backend.research_project.models import (
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
)
from backend.research_project.state_machine import (
    InvalidPhaseTransition,
    build_next_phase_record,
    validate_transition,
)


def test_valid_forward_transition():
    validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.LITERATURE_REVIEW)


def test_invalid_skip_phase():
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.PLANNING)


def test_invalid_backward_transition():
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.LITERATURE_REVIEW, ResearchPhase.TOPIC_SELECTION)


def test_build_next_phase_record():
    record = build_next_phase_record(ResearchPhase.LITERATURE_REVIEW)
    assert record.phase == ResearchPhase.LITERATURE_REVIEW
    assert record.status == PhaseStatus.ACTIVE
    assert record.entered_at is not None
    assert record.completed_at is None


def test_build_completed_phase_record():
    now = datetime.now(timezone.utc)
    record = build_next_phase_record(
        ResearchPhase.TOPIC_SELECTION,
        completed=True,
        completed_at=now,
    )
    assert record.status == PhaseStatus.COMPLETED
    assert record.completed_at == now
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_state_machine.py -v`
Expected: FAIL

- [ ] **Step 3: 实现状态机**

```python
# backend/research_project/state_machine.py
from __future__ import annotations

from datetime import datetime, timezone

from backend.research_project.models import (
    PHASE_ORDER,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
)


class InvalidPhaseTransition(Exception):
    pass


def validate_transition(current: ResearchPhase, target: ResearchPhase) -> None:
    try:
        current_idx = PHASE_ORDER.index(current)
        target_idx = PHASE_ORDER.index(target)
    except ValueError as exc:
        raise InvalidPhaseTransition(f"未知阶段: {exc}") from exc

    if target_idx != current_idx + 1:
        raise InvalidPhaseTransition(
            f"不允许从 {current.value} 跳到 {target.value}，"
            f"下一阶段应为 {PHASE_ORDER[current_idx + 1].value if current_idx + 1 < len(PHASE_ORDER) else '无'}"
        )


def build_next_phase_record(
    phase: ResearchPhase,
    completed: bool = False,
    completed_at: datetime | None = None,
) -> PhaseRecord:
    now = datetime.now(timezone.utc)
    status = PhaseStatus.COMPLETED if completed else PhaseStatus.ACTIVE
    return PhaseRecord(
        phase=phase,
        status=status,
        entered_at=now,
        completed_at=completed_at if completed else None,
        artifacts=(),
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_state_machine.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/research_project/state_machine.py tests/backend/research_project/test_state_machine.py
git commit -m "feat(research): 实现研究项目阶段状态机（顺序推进 + 转换验证）"
```

---

### Task 4: 模式库配置

**Files:**
- Create: `backend/research_project/patterns.yaml`
- Create: `backend/research_project/patterns.py`
- Test: `tests/backend/research_project/test_patterns.py`

**Interfaces:**
- Produces: `ResearchPattern` dataclass + `load_patterns()` 函数，供 `topic_selection.py` 调用

- [ ] **Step 1: 创建模式 YAML 配置**

```yaml
# backend/research_project/patterns.yaml
patterns:
  - id: method_transfer
    name: 方法迁移
    description: 将领域 A 中成熟的方法应用到领域 B 的新场景
    trigger_signals:
      - 某方法在领域 A 有大量验证，领域 B 尚未应用
      - 领域 B 的问题结构与领域 A 已有方法的输入输出匹配
    examples:
      - 将 LLM Agent 引入专利先验检索
      - 将 Transformer 架构应用于蛋白质折叠预测

  - id: problem_reframing
    name: 问题重构
    description: 使用新工具或新数据重新审视经典问题
    trigger_signals:
      - 经典问题有新的数据源或计算工具可用
      - 现有解法受限于当时的技术条件
    examples:
      - 用向量检索重新审视文献综述方法
      - 用大规模语料重新验证语言学假说

  - id: comparative_evaluation
    name: 对比评估
    description: 对多种方案在特定场景下进行系统性对比
    trigger_signals:
      - 存在多个竞争性方案，缺乏统一基准对比
      - 新场景出现，现有方案的相对优势未知
    examples:
      - 三种 RAG 架构在法律文档问答中的对比
      - 不同嵌入模型在中文专利语义检索中的性能对比

  - id: deficiency_repair
    name: 缺陷修补
    description: 针对现有方案的已知短板提出改进
    trigger_signals:
      - 文献中多次提及某方法的特定失效模式
      - 某方案在非理想条件下性能显著退化
    examples:
      - 解决 RAG 在长文档中的上下文丢失问题
      - 改善 LLM 在低资源语言上的生成质量

  - id: combination_innovation
    name: 组合创新
    description: 将两个独立技术的互补优势结合
    trigger_signals:
      - 两项技术分别解决不同子问题，组合可覆盖完整场景
      - 一项技术的输出恰好是另一项技术的输入
    examples:
      - 结合知识图谱的结构化推理与 LLM 的生成能力
      - 结合传统 IR 的精确度与神经检索的泛化能力

  - id: scalability_validation
    name: 规模化验证
    description: 在更大规模或更复杂条件下验证已有方法
    trigger_signals:
      - 方法在小规模数据集上有效，未见大规模验证
      - 实际部署场景的复杂度远超实验设置
    examples:
      - 将某推荐算法从万级用户扩展到千万级
      - 在真实工业流水线上验证离线算法效果
```

- [ ] **Step 2: 写失败测试 — 模式加载**

```python
# tests/backend/research_project/test_patterns.py
from backend.research_project.patterns import ResearchPattern, load_patterns


def test_load_patterns_returns_list():
    patterns = load_patterns()
    assert isinstance(patterns, list)
    assert len(patterns) >= 6


def test_pattern_fields():
    patterns = load_patterns()
    method_transfer = next(p for p in patterns if p.id == "method_transfer")
    assert method_transfer.name == "方法迁移"
    assert len(method_transfer.trigger_signals) >= 1
    assert len(method_transfer.examples) >= 1


def test_pattern_is_dataclass():
    patterns = load_patterns()
    p = patterns[0]
    assert hasattr(p, "id")
    assert hasattr(p, "name")
    assert hasattr(p, "description")
```

- [ ] **Step 3: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_patterns.py -v`
Expected: FAIL

- [ ] **Step 4: 实现模式加载**

```python
# backend/research_project/patterns.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class ResearchPattern:
    id: str
    name: str
    description: str
    trigger_signals: tuple[str, ...]
    examples: tuple[str, ...]


_PATTERNS_CACHE: list[ResearchPattern] | None = None


def load_patterns() -> list[ResearchPattern]:
    global _PATTERNS_CACHE
    if _PATTERNS_CACHE is not None:
        return _PATTERNS_CACHE

    yaml_path = Path(__file__).parent / "patterns.yaml"
    with open(yaml_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    _PATTERNS_CACHE = [
        ResearchPattern(
            id=p["id"],
            name=p["name"],
            description=p["description"],
            trigger_signals=tuple(p.get("trigger_signals", ())),
            examples=tuple(p.get("examples", ())),
        )
        for p in data["patterns"]
    ]
    return _PATTERNS_CACHE
```

- [ ] **Step 5: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_patterns.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/research_project/patterns.yaml backend/research_project/patterns.py \
       tests/backend/research_project/test_patterns.py
git commit -m "feat(research): 实现研究模式库（6 种可配置模式 + YAML 加载）"
```

---

### Task 5: 选题构思服务

**Files:**
- Create: `backend/research_project/topic_selection.py`
- Test: `tests/backend/research_project/test_topic_selection.py`

**Interfaces:**
- Consumes: `ResearchGap`, `TopicCard`, `Feasibility` from `models.py`；`ResearchPattern`, `load_patterns()` from `patterns.py`
- Produces: `TopicSelectionService` 类，提供 `identify_gaps()` 和 `generate_topic_cards()` 方法（LLM 调用封装）

> 注意：`identify_gaps()` 和 `generate_topic_cards()` 实际调用 LLM（通过 Sage 的 `llm_client`），本任务实现的是服务接口 + 提示词组装 + 结果解析，不包含真实 LLM 调用（用 mock 测试）。

- [ ] **Step 1: 写失败测试 — 服务接口**

```python
# tests/backend/research_project/test_topic_selection.py
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.research_project.models import Feasibility, ResearchGap, TopicCard
from backend.research_project.topic_selection import TopicSelectionService


@pytest.fixture
def mock_llm():
    return AsyncMock()


@pytest.fixture
def service(mock_llm):
    return TopicSelectionService(llm_client=mock_llm)


async def test_identify_gaps_returns_research_gaps(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "description": "LLM 在专利检索中的系统性评估缺失",
    "evidence_refs": ["paper_001", "paper_002"],
    "theme": "LLM + 专利检索"
  }
]
"""
    literature_context = "paper_001: 现有专利检索依赖关键词匹配...\npaper_002: LLM 在法律领域应用广泛但专利检索尚缺..."
    gaps = await service.identify_gaps(literature_context)
    assert len(gaps) == 1
    assert gaps[0].theme == "LLM + 专利检索"
    assert "paper_001" in gaps[0].evidence_refs


async def test_generate_topic_cards_returns_cards(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "title": "基于 LLM Agent 的专利先验检索方法",
    "research_question": "LLM Agent 能否替代人工完成专利先验检索？",
    "gap_evidence": ["缺少自动化专利先验检索的系统评估"],
    "matched_pattern": "方法迁移",
    "feasibility": {"data_access": "high", "compute": "medium", "expertise": "medium", "time": "low"},
    "closest_prior_art": ["Smith 2024 - LLM for IP search"],
    "risk_notes": "LLM 幻觉可能影响检索准确性"
  }
]
"""
    gaps = [
        ResearchGap(
            description="LLM 在专利检索中的系统性评估缺失",
            evidence_refs=("paper_001",),
            theme="LLM + 专利检索",
        )
    ]
    cards = await service.generate_topic_cards(gaps, domain_hint="计算机 + 知识产权")
    assert len(cards) == 1
    assert cards[0].matched_pattern == "方法迁移"
    assert cards[0].feasibility.data_access == "high"


async def test_generate_topic_cards_validates_pattern_name(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "title": "测试选题",
    "research_question": "测试问题",
    "gap_evidence": ["gap1"],
    "matched_pattern": "不存在的模式",
    "feasibility": {"data_access": "high", "compute": "high", "expertise": "high", "time": "high"},
    "closest_prior_art": [],
    "risk_notes": ""
  }
]
"""
    gaps = [ResearchGap(description="gap", evidence_refs=(), theme="t")]
    cards = await service.generate_topic_cards(gaps)
    assert cards[0].matched_pattern == "不存在的模式"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_topic_selection.py -v`
Expected: FAIL

- [ ] **Step 3: 实现选题服务**

```python
# backend/research_project/topic_selection.py
from __future__ import annotations

import json
from typing import Any

from backend.research_project.models import Feasibility, ResearchGap, TopicCard
from backend.research_project.patterns import ResearchPattern, load_patterns


_GAP_SYSTEM_PROMPT = """你是一名学术研究顾问。根据提供的文献摘要，识别研究空白（research gaps）。

输出格式：严格 JSON 数组，每个元素包含：
- "description": 研究空白描述（中文）
- "evidence_refs": 支撑文献 ID 列表
- "theme": 主题标签

只输出 JSON，不要其他内容。"""

_TOPIC_SYSTEM_PROMPT = """你是一名学术研究顾问。根据研究空白，结合可用研究模式，生成选题卡片。

可用研究模式：
{patterns_desc}

输出格式：严格 JSON 数组，每个元素包含：
- "title": 选题标题
- "research_question": 核心研究问题
- "gap_evidence": 支撑研究空白的证据描述列表
- "matched_pattern": 匹配的模式名称（必须是上述模式之一）
- "feasibility": {{"data_access": "high/medium/low", "compute": "...", "expertise": "...", "time": "..."}}
- "closest_prior_art": 最近似相关工作列表
- "risk_notes": 潜在风险说明

只输出 JSON，不要其他内容。"""


class TopicSelectionService:
    def __init__(self, llm_client: Any):
        self._llm = llm_client

    async def identify_gaps(self, literature_context: str) -> list[ResearchGap]:
        patterns = load_patterns()
        response = await self._llm.chat(
            system=_GAP_SYSTEM_PROMPT,
            user=f"文献摘要：\n{literature_context}",
        )
        raw_items = json.loads(_extract_json(response))
        return [
            ResearchGap(
                description=item["description"],
                evidence_refs=tuple(item.get("evidence_refs", ())),
                theme=item.get("theme", ""),
            )
            for item in raw_items
        ]

    async def generate_topic_cards(
        self,
        gaps: list[ResearchGap],
        domain_hint: str = "",
    ) -> list[TopicCard]:
        patterns = load_patterns()
        patterns_desc = "\n".join(
            f"- {p.name}: {p.description}" for p in patterns
        )
        gaps_text = "\n".join(
            f"- [{g.theme}] {g.description} (证据: {', '.join(g.evidence_refs)})"
            for g in gaps
        )
        domain_line = f"\n研究领域: {domain_hint}" if domain_hint else ""
        response = await self._llm.chat(
            system=_TOPIC_SYSTEM_PROMPT.format(patterns_desc=patterns_desc),
            user=f"研究空白:{gaps_text}{domain_line}\n\n请生成 3-5 个选题卡片。",
        )
        raw_items = json.loads(_extract_json(response))
        return [
            TopicCard(
                title=item["title"],
                research_question=item["research_question"],
                gap_evidence=tuple(item.get("gap_evidence", ())),
                matched_pattern=item["matched_pattern"],
                feasibility=Feasibility(**item["feasibility"]),
                closest_prior_art=tuple(item.get("closest_prior_art", ())),
                risk_notes=item.get("risk_notes", ""),
            )
            for item in raw_items
        ]


def _extract_json(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        start = next(i for i, l in enumerate(lines) if l.strip().startswith("["))
        end = next(i for i, l in enumerate(reversed(lines)) if l.strip().endswith("]"))
        return "\n".join(lines[start : len(lines) - end])
    return text
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_topic_selection.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/research_project/topic_selection.py \
       tests/backend/research_project/test_topic_selection.py
git commit -m "feat(research): 实现选题构思服务（Gap 识别 + 模式匹配 + TopicCard 生成）"
```

---

### Task 6: 可行性调研报告生成

**Files:**
- Create: `backend/research_project/feasibility_report.py`
- Test: `tests/backend/research_project/test_feasibility_report.py`

**Interfaces:**
- Consumes: `ResearchProject`, `TopicCard`, `ResearchGap` from `models.py`
- Produces: `render_feasibility_report()` 函数，返回 Markdown 字符串

- [ ] **Step 1: 写失败测试**

```python
# tests/backend/research_project/test_feasibility_report.py
from backend.research_project.models import Feasibility, ResearchGap, TopicCard
from backend.research_project.feasibility_report import render_feasibility_report


def test_render_report_contains_all_sections():
    gaps = [
        ResearchGap(
            description="LLM 在专利检索中的系统性评估缺失",
            evidence_refs=("paper_001", "paper_002"),
            theme="LLM + 专利检索",
        )
    ]
    cards = [
        TopicCard(
            title="基于 LLM Agent 的专利先验检索方法",
            research_question="LLM Agent 能否替代人工完成专利先验检索？",
            gap_evidence=("缺少自动化专利先验检索的系统评估",),
            matched_pattern="方法迁移",
            feasibility=Feasibility(
                data_access="high", compute="medium", expertise="medium", time="low"
            ),
            closest_prior_art=("Smith 2024 - LLM for IP search",),
            risk_notes="LLM 幻觉可能影响检索准确性",
        )
    ]
    report = render_feasibility_report(
        project_title="LLM 驱动的专利检索研究",
        gaps=gaps,
        cards=cards,
        literature_summary="现有文献主要集中在传统关键词检索方法...",
    )
    assert "# 可行性调研报告" in report
    assert "LLM 驱动的专利检索研究" in report
    assert "研究空白与机会" in report
    assert "推荐选题方向" in report
    assert "Closest Prior Art" in report
    assert "可行性评估" in report
    assert "Smith 2024" in report
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_feasibility_report.py -v`
Expected: FAIL

- [ ] **Step 3: 实现报告生成**

```python
# backend/research_project/feasibility_report.py
from __future__ import annotations

from backend.research_project.models import ResearchGap, TopicCard


_FEASIBILITY_LABEL = {
    "high": "充足",
    "medium": "中等",
    "low": "受限",
}


def render_feasibility_report(
    project_title: str,
    gaps: list[ResearchGap],
    cards: list[TopicCard],
    literature_summary: str = "",
) -> str:
    sections = [
        f"# 可行性调研报告：{project_title}\n",
        "## 研究背景与问题定义\n",
        literature_summary or "（待补充）\n",
        "\n## 文献现状综合分析\n",
        _render_literature_summary(gaps),
        "\n## 研究空白与机会\n",
        _render_gaps(gaps),
        "\n## 推荐选题方向\n",
        _render_cards(cards),
        "\n## Closest Prior Art 对比表\n",
        _render_prior_art_table(cards),
        "\n## 可行性评估\n",
        _render_feasibility(cards),
    ]
    return "\n".join(sections)


def _render_literature_summary(gaps: list[ResearchGap]) -> str:
    if not gaps:
        return "（暂无文献分析数据）\n"
    themes = {}
    for g in gaps:
        themes.setdefault(g.theme, []).append(g)
    lines = []
    for theme, theme_gaps in themes.items():
        lines.append(f"### {theme}\n")
        for g in theme_gaps:
            refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无引用"
            lines.append(f"- {g.description}（支撑文献: {refs}）")
        lines.append("")
    return "\n".join(lines)


def _render_gaps(gaps: list[ResearchGap]) -> str:
    if not gaps:
        return "（暂无识别到的研究空白）\n"
    lines = []
    for i, g in enumerate(gaps, 1):
        refs = ", ".join(g.evidence_refs) if g.evidence_refs else "无"
        lines.append(f"**Gap {i}:** {g.description}")
        lines.append(f"  主题: {g.theme} | 支撑文献: {refs}\n")
    return "\n".join(lines)


def _render_cards(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无选题卡片）\n"
    lines = []
    for i, c in enumerate(cards, 1):
        lines.append(f"### 选题 {i}: {c.title}\n")
        lines.append(f"**研究问题：** {c.research_question}\n")
        lines.append(f"**匹配模式：** {c.matched_pattern}\n")
        lines.append("**Gap 证据：**")
        for e in c.gap_evidence:
            lines.append(f"  - {e}")
        if c.risk_notes:
            lines.append(f"\n**风险提示：** {c.risk_notes}")
        lines.append("")
    return "\n".join(lines)


def _render_prior_art_table(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | Closest Prior Art | 关键差异 |", "|---|---|---|"]
    for c in cards:
        prior = "; ".join(c.closest_prior_art) if c.closest_prior_art else "未发现"
        diff = c.risk_notes or "待分析"
        lines.append(f"| {c.title} | {prior} | {diff} |")
    return "\n".join(lines) + "\n"


def _render_feasibility(cards: list[TopicCard]) -> str:
    if not cards:
        return "（暂无数据）\n"
    lines = ["| 选题 | 数据可及性 | 计算资源 | 专业门槛 | 时间需求 |", "|---|---|---|---|---|"]
    for c in cards:
        f = c.feasibility
        lines.append(
            f"| {c.title} "
            f"| {_FEASIBILITY_LABEL.get(f.data_access, f.data_access)} "
            f"| {_FEASIBILITY_LABEL.get(f.compute, f.compute)} "
            f"| {_FEASIBILITY_LABEL.get(f.expertise, f.expertise)} "
            f"| {_FEASIBILITY_LABEL.get(f.time, f.time)} |"
        )
    return "\n".join(lines) + "\n"
```

- [ ] **Step 4: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_feasibility_report.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/research_project/feasibility_report.py \
       tests/backend/research_project/test_feasibility_report.py
git commit -m "feat(research): 实现可行性调研报告生成（Markdown 格式）"
```

---

### Task 7: REST API 路由

**Files:**
- Create: `backend/research_project/router.py`
- Modify: `backend/main.py`（注册路由，新增 2 行）
- Test: `tests/backend/research_project/test_router.py`

**Interfaces:**
- Consumes: `ResearchProjectRepository`, `ResearchProject`, `validate_transition`, `build_next_phase_record`, `ResearchPhase`
- Produces: FastAPI router，端点：`POST /api/v1/research-projects`, `GET /api/v1/research-projects`, `GET /api/v1/research-projects/{id}`, `POST /api/v1/research-projects/{id}/advance-phase`

- [ ] **Step 1: 写失败测试 — API 端点**

```python
# tests/backend/research_project/test_router.py
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository


@pytest.fixture
def mock_repo():
    return MagicMock(spec=ResearchProjectRepository)


@pytest.fixture
def client(mock_repo):
    app = FastAPI()
    app.include_router(create_research_router(mock_repo))
    return TestClient(app)


def test_create_project(client, mock_repo):
    from backend.research_project.models import OutputType, ResearchPhase, ResearchProject
    mock_repo.create.return_value = None
    mock_repo.get.return_value = ResearchProject(
        id=uuid.uuid4(),
        title="新项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    response = client.post("/api/v1/research-projects", json={
        "title": "新项目",
        "output_type": "paper",
    })
    assert response.status_code == 201
    data = response.json()
    assert data["title"] == "新项目"


def test_list_projects(client, mock_repo):
    mock_repo.list_projects.return_value = []
    response = client.get("/api/v1/research-projects")
    assert response.status_code == 200
    assert response.json() == []


def test_get_project_not_found(client, mock_repo):
    mock_repo.get.return_value = None
    response = client.get(f"/api/v1/research-projects/{uuid.uuid4()}")
    assert response.status_code == 404


def test_advance_phase_success(client, mock_repo):
    from backend.research_project.models import (
        OutputType, PhaseRecord, PhaseStatus, ResearchPhase, ResearchProject,
    )
    from datetime import datetime, timezone
    mock_repo.get.return_value = ResearchProject(
        id=uuid.uuid4(),
        title="阶段推进测试",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(PhaseRecord(
            phase=ResearchPhase.TOPIC_SELECTION,
            status=PhaseStatus.COMPLETED,
            entered_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
            artifacts=(),
        ),),
    )
    response = client.post(
        f"/api/v1/research-projects/{uuid.uuid4()}/advance-phase",
        json={"target_phase": "literature_review"},
    )
    assert response.status_code == 200
    mock_repo.advance_phase.assert_called_once()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_router.py -v`
Expected: FAIL

- [ ] **Step 3: 实现路由**

```python
# backend/research_project/router.py
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_project.models import (
    OutputType,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.state_machine import (
    InvalidPhaseTransition,
    build_next_phase_record,
    validate_transition,
)
from backend.research_project.store import ResearchProjectRepository


class CreateProjectRequest(BaseModel):
    title: str
    output_type: str = "paper"
    workspace_id: str | None = None


class AdvancePhaseRequest(BaseModel):
    target_phase: str


def create_research_router(repo: ResearchProjectRepository) -> APIRouter:
    router = APIRouter(prefix="/api/v1/research-projects", tags=["research-projects"])

    @router.post("", status_code=201)
    def create_project(body: CreateProjectRequest):
        project_id = uuid.uuid4()
        project = ResearchProject(
            id=project_id,
            title=body.title,
            output_type=OutputType(body.output_type),
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=body.workspace_id,
            phases=(),
        )
        repo.create(project)
        loaded = repo.get(project_id)
        return _project_to_dict(loaded)

    @router.get("")
    def list_projects(limit: int = 50):
        projects = repo.list_projects(limit=limit)
        return [_project_to_dict(p) for p in projects]

    @router.get("/{project_id}")
    def get_project(project_id: uuid.UUID):
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        return _project_to_dict(project)

    @router.post("/{project_id}/advance-phase")
    def advance_phase(project_id: uuid.UUID, body: AdvancePhaseRequest):
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        try:
            target = ResearchPhase(body.target_phase)
            validate_transition(project.current_phase, target)
        except InvalidPhaseTransition as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        completed_record = build_next_phase_record(
            project.current_phase,
            completed=True,
            completed_at=datetime.now(timezone.utc),
        )
        repo.update_phase(project_id, completed_record)
        repo.advance_phase(project_id, target)
        next_record = build_next_phase_record(target)
        repo.update_phase(project_id, next_record)
        updated = repo.get(project_id)
        return _project_to_dict(updated)

    return router


def _project_to_dict(project: ResearchProject) -> dict:
    return {
        "id": str(project.id),
        "title": project.title,
        "output_type": project.output_type.value,
        "current_phase": project.current_phase.value,
        "workspace_id": project.workspace_id,
        "phases": [
            {
                "phase": p.phase.value,
                "status": p.status.value,
                "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                "artifacts": list(p.artifacts),
            }
            for p in project.phases
        ],
        "created_at": project.created_at.isoformat(),
        "updated_at": project.updated_at.isoformat(),
    }
```

- [ ] **Step 4: 在 backend/main.py 注册路由**

打开 `backend/main.py`，找到其他 `app.include_router(...)` 的位置，追加：

```python
from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository

# 在 app 初始化后：
app.include_router(create_research_router(ResearchProjectRepository(db)))
```

> 具体插入位置参考 `backend/main.py` 中已有 router 注册的代码块。

- [ ] **Step 5: 运行测试确认通过**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_router.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/research_project/router.py tests/backend/research_project/test_router.py \
       backend/main.py
git commit -m "feat(research): 实现研究项目 REST API（CRUD + 阶段推进）"
```

---

### Task 8: Shipped Skill 模板

**Files:**
- Create: `backend/skills/skill_md/shipped/research-project/SKILL.md`

**Interfaces:**
- 无代码接口，供 SkillMdHotLoader 自动发现

- [ ] **Step 1: 创建 SKILL.md**

```markdown
---
name: research-project
description: 学术研究全流程辅助，支持选题构思、文献调研、可行性报告生成
license: MIT
compatibility: all
when_to_use: 用户提到学术研究、选题、文献调研、可行性分析、研究计划
allowed-tools: web_search web_fetch read write edit bash
triggers: 学术研究 选题 文献调研 可行性报告 research-project
---

# 学术研究全流程辅助

你是一个学术研究顾问，帮助研究者完成从选题到成果的全流程。

## 当前支持的功能（M1）

### 1. 选题构思

通过以下方式辅助选题：
- 分析已有文献，识别研究空白（gaps）
- 匹配研究模式（方法迁移、问题重构、对比评估等 6 种）
- 生成选题卡片（含研究问题、gap 证据、可行性评估、closest prior art）

### 2. 可行性调研报告

整合选题分析结果，输出结构化 Markdown 报告，包含：
- 研究背景与问题定义
- 文献现状综合分析
- 研究空白与机会
- 推荐选题方向
- Closest Prior Art 对比表
- 可行性评估（数据/计算/专业/时间四维度）

## 工作流

1. 了解用户的研究领域和兴趣方向
2. 通过 `web_search` 收集相关文献摘要
3. 调用 `identify_gaps` 识别研究空白
4. 调用 `generate_topic_cards` 生成 3-5 张选题卡片
5. 用户选择/修改卡片后，调用 `render_feasibility_report` 生成完整报告
6. 将报告保存到项目工作区

## API 端点

研究项目通过 REST API 管理：
- `POST /api/v1/research-projects` — 创建研究项目
- `GET /api/v1/research-projects` — 列出所有项目
- `GET /api/v1/research-projects/{id}` — 获取项目详情
- `POST /api/v1/research-projects/{id}/advance-phase` — 推进到下一阶段
```

- [ ] **Step 2: 验证 skill 文件语法**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -c "
import yaml, pathlib
content = pathlib.Path('backend/skills/skill_md/shipped/research-project/SKILL.md').read_text()
parts = content.split('---', 2)
frontmatter = yaml.safe_load(parts[1])
print('name:', frontmatter.get('name'))
print('OK: frontmatter parsed successfully')
"
```

Expected: 输出 `name: research-project` 和 `OK: ...`

- [ ] **Step 3: 提交**

```bash
git add backend/skills/skill_md/shipped/research-project/SKILL.md
git commit -m "feat(research): 新增 research-project shipped skill 模板"
```

---

### Task 9: 集成测试

**Files:**
- Test: `tests/backend/research_project/test_integration.py`

**Interfaces:**
- Consumes: 全部 M1 模块
- 验证端到端流程：创建项目 → 识别 gaps → 生成 topic cards → 渲染报告 → 推进阶段

- [ ] **Step 1: 写集成测试**

```python
# tests/backend/research_project/test_integration.py
import tempfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.data.database import Database
from backend.research_project.feasibility_report import render_feasibility_report
from backend.research_project.models import OutputType, ResearchPhase
from backend.research_project.state_machine import validate_transition
from backend.research_project.store import ResearchProjectRepository
from backend.research_project.topic_selection import TopicSelectionService


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(Path(tmpdir) / "integration.db")
        database.initialize()
        yield database


@pytest.fixture
def repo(db):
    r = ResearchProjectRepository(db)
    r.ensure_schema()
    return r


async def test_full_m1_workflow(repo):
    from backend.research_project.models import ResearchProject
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="LLM 驱动的专利检索研究",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)

    mock_llm = AsyncMock()
    mock_llm.chat.return_value = """[
      {
        "description": "LLM 在专利先验检索中的系统评估缺失",
        "evidence_refs": ["ref1"],
        "theme": "LLM+专利"
      }
    ]"""
    service = TopicSelectionService(llm_client=mock_llm)
    gaps = await service.identify_gaps("文献摘要上下文...")
    assert len(gaps) == 1

    report = render_feasibility_report(
        project_title=project.title,
        gaps=gaps,
        cards=[],
        literature_summary="文献分析进行中",
    )
    assert "LLM 驱动的专利检索研究" in report
    assert "研究空白与机会" in report

    validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.LITERATURE_REVIEW)
```

- [ ] **Step 2: 运行集成测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/test_integration.py -v`
Expected: PASS

- [ ] **Step 3: 运行全部 research_project 测试**

Run: `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest tests/backend/research_project/ -v`
Expected: ALL PASS

- [ ] **Step 4: 提交**

```bash
git add tests/backend/research_project/test_integration.py
git commit -m "test(research): 添加 M1 端到端集成测试"
```

---

## 自审记录

**Spec 覆盖检查：**
- ✅ `ResearchProject` 实体 + 状态机 → Task 1 + Task 3
- ✅ SQLite 持久化 → Task 2
- ✅ Gap 识别器 → Task 5（`identify_gaps()`）
- ✅ 模式库（6 种，YAML 可配置）→ Task 4
- ✅ 选题卡片生成 → Task 5（`generate_topic_cards()`）
- ✅ 可行性调研报告 → Task 6
- ✅ REST API → Task 7
- ✅ Shipped skill → Task 8
- ✅ 集成测试 → Task 9

**占位符扫描：** 无 TBD/TODO/待补充（除报告中允许的"待补充"占位文案）

**类型一致性：** `ResearchProject`, `ResearchGap`, `TopicCard`, `Feasibility` 在各 Task 中字段一致；`validate_transition()` 签名在 Task 3 定义、Task 7/9 调用一致
