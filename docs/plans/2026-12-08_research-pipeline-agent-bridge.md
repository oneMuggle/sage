# 科研流水线与智能体能力整合方案

> 执行者注意：实施时按任务顺序逐项执行，完成后把对应步骤勾选为 `[x]`。
> 本计划覆盖「批次 1（后端工具接线）+ 批次 2（文献阶段对话化）」的完整实现；
> 批次 3–5 仅列里程碑，不在本计划实施范围内。

## 背景与目标

**诊断结论**（2026-12-08 代码核查）：

- `backend/research_pipeline/`（9 阶段状态机 + checkpoint + 产物链）是一个以 REST
  + 独立工作区为中心的平行栈。`orchestration/`、`tools/`、`scheduler/` 中
  grep `research_pipeline` 结果为 0 —— 智能体的计划系统、任务中心、事件总线
  完全不知道流水线存在。
- 流水线各阶段的 LLM 调用是 `LLMCallable = Callable[[str], Awaitable[str]]`
  单发补全（`research_pipeline/models.py:22`；`main.py` 的
  `_research_llm_call()`），没有工具、记忆、事实账本、多轮核对。
- 智能体 → 流水线方向没有入口：工具注册表里没有任何流水线/选题/写作/审稿
  工具（唯一例外是 `LiteraturePipelineTool`）。
- 工作区 → 智能体方向只有一个断点：`LiteratureStage.tsx` 头注释
  「LLM 步骤由智能体按 next 指引执行，UI 提供『复制执行指令』」——用户需要
  手动把指令复制到别处的对话里执行。

**本计划目标**（分层、可独立验收）：

1. **批次 1（本次实施）**：新增 `research_pipeline` 一等智能体工具，让对话里的
   智能体可以查询/初始化/推进 9 阶段状态机、登记与读取产物链。工具与 REST
   工作区共用同一 SQLite 仓储，状态双向可见。
2. **批次 2（本次实施）**：把文献阶段的「复制执行指令」升级为「在对话中执行」
   —— 一键创建绑定当前项目的会话并带着指令跳转到聊天页，消除复制粘贴断点。
3. **批次 3–5（本计划仅列里程碑，另行立项）**：写作/审稿 agent 化（工具循环 +
   检索接地）、流水线接入任务中心可观测性、三条学术调研链路来源/事实池统一。

## 涉及的文件与模块

### 批次 1：后端工具

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/tools/research_pipeline_tool.py` | 新增 | 一等工具（status/init/confirm/skip/advance/artifacts/record_artifact） |
| `backend/tests/unit/test_research_pipeline_tool.py` | 新增 | 工具行为测试（临时 SQLite 夹具） |
| `backend/tools/__init__.py` | 修改 | 懒加载映射 + `__all__` |
| `backend/tools/tool_bundles.py` | 修改 | `_install_research_pipeline` + BUNDLES（literature 之后、off_peak 之前） |
| `backend/domain/tool_names.py` | 修改 | `RESEARCH_PIPELINE_TOOLS` + 全量并集 + `__all__` |
| `backend/tools/permissions.py` | 修改 | `"research_pipeline": ToolCapability.WRITE` |
| `backend/agents/profiles.py` | 修改 | primary 种子加 `*RESEARCH_PIPELINE_TOOLS`（同步 architecture-baseline.json 补账） |
| `architecture-baseline.json` | 修改 | `backend/agents/profiles.py` 行数按实施后实际值补账（ratchet 只升不降） |
| `backend/tests/unit/test_tool_bundles_parity.py` | 修改 | `_EXPECTED_ONLINE` / `_EXPECTED_BUNDLE_NAMES` / `_FOCUS_BUNDLES` 同步 |
| `backend/tests/unit/test_risk.py` | 修改 | 内置工具风险验收表加 `research_pipeline: WRITE_LOCAL` |
| `backend/tests/unit/test_specialist_tool_packs_drift.py` | 修改 | `_INTENTIONALLY_UNPACKED` 加 `research_pipeline`（primary 专用，不进专家能力包） |
| `backend/skills/skill_md/shipped/research-project/SKILL.md` | 修改 | 增加「可用工具」段：research_pipeline / literature_pipeline |
| `backend/skills/skill_md/shipped/research-ideation/SKILL.md` | 修改 | 增加「与工作区联动」段 |
| `backend/skills/skill_md/shipped/literature-research/SKILL.md` | 修改 | 增加 literature_pipeline 工具指引（如尚未提及） |

### 批次 2：前端对话化

| 文件 | 动作 | 说明 |
|---|---|---|
| `src/features/research-workspace/stages/LiteratureStage.tsx` | 修改 | 指令生成抽出 `buildInstruction()`；新增 `handleRunInChat`（createSession + store + navigate） |
| `src/features/research-workspace/components/literature/RunsPanel.tsx` | 修改 | llm_step 区新增「在对话中执行」按钮（可选 prop） |
| `src/features/research-workspace/__tests__/LiteratureStage.test.tsx` | 修改 | mock `react-router-dom`、`projectApi.createSession`；新增用例 |

### 文档

| 文件 | 动作 |
|---|---|
| `docs/plans/2026-12-08_research-pipeline-agent-bridge.md` | 本文件（实施中勾选） |
<<<<<<< HEAD
| `docs/technical/208-research-pipeline-agent-bridge.md` | 完成后新增技术章节 |
=======
| `docs/technical/204-research-pipeline-agent-bridge.md` | 完成后新增技术章节 |
>>>>>>> origin/main
| `docs/technical/README.md` | 完成后追加索引行 |

## 技术方案

### 批次 1：`research_pipeline` 一等工具

**动作面与语义**（与 REST 路由逐项对齐，共用领域函数）：

| action | 语义 | 风险 |
|---|---|---|
| `status` | 查询流水线状态；未初始化返回 `initialized: false`（不报错，便于智能体决定是否 init） | READ 语义 |
| `init` | 幂等初始化（已存在返回 `created: false`） | 写 |
| `confirm` | 确认当前阶段 checkpoint（decision/note 透传） | 写（代表用户决策） |
| `skip` | 跳过 checkpoint（reason 必填；MANDATORY 阶段拒绝） | 写 |
| `advance` | 推进阶段；`target_stage` 优先，否则 `get_next_stage(decision/integrity_passed)` 推断 | 写 |
| `artifacts` | 列出产物链（可按 stage 过滤） | READ 语义 |
| `record_artifact` | 登记产物（`validate_stage_kind` 白名单校验） | 写 |

**数据面**：直接构造 `PipelineStateRepository` / `PipelineArtifactRepository`
（`backend/data/database.py` 的 `get_database()` 单例），调用 `ensure_schema()`；
与 REST 工作区同库同表。写动作统一走 `PipelineStateRepository.mutate()`：单一
`BEGIN IMMEDIATE` 事务内重读-校验-落库，REST 与工具并发时不丢更新（复审后补齐，
REST 端点同步改用同一 mutate）。

**project_id 解析**：显式参数优先；缺省回退
`backend.services.virtual_fs.current_project_id()`（会话 → workspace 绑定 →
projects 表，与工作区 `activeProjectId` 同源）。两者都拿不到时返回
`project_id_unavailable`。

**风险与权限**：类级 `risk = RiskClass.WRITE_LOCAL`（同 `LiteraturePipelineTool`），
并在 `permissions.py` 显式映射 `ToolCapability.WRITE`。工具描述中写明
「confirm/skip 代表用户决策，仅在用户明确要求时调用」。

**不做的事（YAGNI）**：不封装 `integrity-check`（需要异步 LLM judge，批次 3 处理）；
不新增 REST/IPC；不改前端调用链。

### 批次 2：文献阶段「在对话中执行」

1. 抽出 `buildInstruction()`（现有 `handleCopyInstruction` 中的文案）。
2. 新增 `handleRunInChat`：
   - 前置：`activeProjectId` 非空（否则按钮禁用）；
   - `projectApi.createSession(activeProjectId)` 创建绑定同工作区的会话；
   - `useStore.getState().addSession(session)` + `setCurrentSessionId(session.id)`
     （侧栏即时可见，同 Welcome 页 2026-11-19 实时排序修复的模式）；
   - `navigate('/chat', { state: { pendingMessage: instruction } })` —— 复用
     Chat 页既有的 pendingMessage 自动发送通道（`Chat.tsx:285-484`）。
3. `RunsPanel` 的 llm_step 区并排展示「在对话中执行」（主按钮）与
   「复制执行指令」（次按钮）；提示文案同步更新。
4. 测试：mock `react-router-dom` 的 `useNavigate`；断言 createSession 参数、
   store 会话写入、navigate 的 pendingMessage 含 run_id。

## 实施步骤

### 任务 1：`ResearchPipelineTool` 实现（TDD）

**文件：**
- 新增：`backend/tools/research_pipeline_tool.py`
- 新增：`backend/tests/unit/test_research_pipeline_tool.py`

**接口（后续任务依赖）：**
- `ResearchPipelineTool(policy=None, db_getter=None, project_id_getter=None)`
- `execute(action="status"|"init"|"confirm"|"skip"|"advance"|"artifacts"|"record_artifact", **kwargs) -> ToolResult`
- 成功内容形状：`status` → `{initialized, project_id, state?, current_checkpoint?}`；
  `init` → `{created, state}`；`confirm/skip/advance` → `{state}`；
  `artifacts` → `{artifacts: [...]}`；`record_artifact` → `{artifact: {...}}`。

- [x] **步骤 1：先写失败测试**

`backend/tests/unit/test_research_pipeline_tool.py`：

```python
# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具的行为测试。

覆盖：未初始化 status、幂等 init、confirm→advance 正常路径、未确认不可推进、
MANDATORY 阶段不可跳过、REVIEW 决策推断、产物登记白名单、project_id 缺省解析。
"""
from __future__ import annotations

from pathlib import Path

from backend.data.database import Database
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.tools.research_pipeline_tool import ResearchPipelineTool


def _tool(tmp_path: Path, project_id: str = "proj-1") -> ResearchPipelineTool:
    db = Database(str(tmp_path / "test.db"))
    return ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: project_id,
    )


def _current_checkpoint(tool: ResearchPipelineTool) -> dict:
    result = tool.execute(action="status")
    assert result.success, result.error
    return result.content["current_checkpoint"]


def _confirm_and_advance(tool: ResearchPipelineTool, **advance_kwargs) -> None:
    cp = _current_checkpoint(tool)
    confirmed = tool.execute(action="confirm", checkpoint_id=cp["id"], decision="ok")
    assert confirmed.success, confirmed.error
    advanced = tool.execute(action="advance", **advance_kwargs)
    assert advanced.success, advanced.error


def test_risk_is_write_local() -> None:
    assert ResearchPipelineTool.risk == RiskClass.WRITE_LOCAL


def test_status_before_init(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="status")
    assert result.success
    assert result.content["initialized"] is False


def test_init_is_idempotent(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    first = tool.execute(action="init")
    assert first.success, first.error
    assert first.content["created"] is True
    assert first.content["state"]["current_stage"] == "ideation"

    second = tool.execute(action="init")
    assert second.success, second.error
    assert second.content["created"] is False


def test_confirm_and_advance(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success

    _confirm_and_advance(tool)

    state = tool.execute(action="status").content["state"]
    assert state["current_stage"] == "literature"
    assert state["checkpoints"][-1]["status"] == "pending"


def test_advance_requires_confirmed_checkpoint(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="advance")
    assert not result.success
    assert "尚未确认" in (result.error or "")


def test_skip_mandatory_stage_rejected(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    # ideation → literature → planning → writing → pre_integrity
    for _ in range(4):
        _confirm_and_advance(tool)
    assert tool.execute(action="status").content["state"]["current_stage"] == "pre_integrity"
    cp = _current_checkpoint(tool)
    result = tool.execute(action="skip", checkpoint_id=cp["id"], reason="赶时间")
    assert not result.success
    assert "强制确认阶段" in (result.error or "")


def test_skip_requires_reason(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    cp = _current_checkpoint(tool)
    result = tool.execute(action="skip", checkpoint_id=cp["id"], reason="  ")
    assert not result.success
    assert "理由" in (result.error or "")


def test_advance_review_uses_decision(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    for _ in range(4):  # → pre_integrity
        _confirm_and_advance(tool)
    _confirm_and_advance(tool, integrity_passed=True)  # pre_integrity → review
    assert tool.execute(action="status").content["state"]["current_stage"] == "review"
    _confirm_and_advance(tool, decision="accept")  # review → finalize
    assert tool.execute(action="status").content["state"]["current_stage"] == "finalize"


def test_record_artifact_and_list(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    recorded = tool.execute(
        action="record_artifact", stage="ideation", kind="rq_brief", path="brief.json"
    )
    assert recorded.success, recorded.error
    assert recorded.content["artifact"]["kind"] == "rq_brief"

    listed = tool.execute(action="artifacts", stage="ideation")
    assert listed.success, listed.error
    assert [a["kind"] for a in listed.content["artifacts"]] == ["rq_brief"]


def test_record_artifact_rejects_wrong_kind(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="record_artifact", stage="ideation", kind="passport")
    assert not result.success
    assert "不允许" in (result.error or "")


def test_record_artifact_requires_init(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    result = tool.execute(
        action="record_artifact", stage="ideation", kind="rq_brief", path="brief.json"
    )
    assert not result.success
    assert "not_initialized" in (result.error or "")


def test_missing_project_id(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    tool = ResearchPipelineTool(
        policy=ToolPolicy(),
        db_getter=lambda: db,
        project_id_getter=lambda: None,
    )
    result = tool.execute(action="status")
    assert not result.success
    assert "project_id" in (result.error or "")
```

- [x] **步骤 2：运行测试确认失败**

```bash
cd /home/fz/project/sage/.worktrees/feat-research-pipeline-agent-bridge
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline_tool.py -q
```

预期：`ModuleNotFoundError: No module named 'backend.tools.research_pipeline_tool'`。

- [x] **步骤 3：实现工具**

`backend/tools/research_pipeline_tool.py`：

```python
# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具。

action = status | init | confirm | skip | advance | artifacts | record_artifact

工具层只做参数解析 + 领域错误到 ``ToolResult`` 的映射；流水线语义
（checkpoint 确认 / 阶段转换 / 产物 handoff 白名单）全部由
``backend.research_pipeline`` 提供。数据面与 REST 路由共用同一 SQLite
仓储（``PipelineStateRepository`` / ``PipelineArtifactRepository``），
智能体在对话里推进的状态，工作区刷新后即时可见。

导入方向单向：``backend.tools`` 可依赖 ``backend.research_pipeline``，
反之不允许。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from backend.domain.risk import RiskClass
from backend.research_pipeline.artifacts import PipelineArtifactRepository
from backend.research_pipeline.checkpoints import (
    CheckpointError,
    advance_pipeline,
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    skip_stage_checkpoint,
)
from backend.research_pipeline.handoff import validate_stage_kind
from backend.research_pipeline.models import PipelineStage, PipelineState
from backend.research_pipeline.pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
)
from backend.research_pipeline.store import PipelineStateRepository

from .base import BaseTool, ToolResult, ToolSchema

_ACTIONS = (
    "status",
    "init",
    "confirm",
    "skip",
    "advance",
    "artifacts",
    "record_artifact",
)


class _NotInitialized(Exception):
    """流水线尚未初始化（各写动作的前置失败）。"""


def _default_db() -> Any:
    from backend.data.database import get_database

    return get_database()


def _default_project_id() -> Optional[str]:
    from backend.services.virtual_fs import current_project_id

    return current_project_id()


class ResearchPipelineTool(BaseTool):
    """科研流水线一等工具（confirm/skip/advance 会改写流水线状态）。"""

    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self,
        policy: Optional[Any] = None,
        db_getter: Optional[Callable[[], Any]] = None,
        project_id_getter: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        super().__init__(policy=policy)
        self._db_getter = db_getter or _default_db
        self._project_id_getter = project_id_getter or _default_project_id

    def _build_schema(self) -> ToolSchema:
        stages = [stage.value for stage in PipelineStage]
        return ToolSchema(
            name="research_pipeline",
            description=(
                "科研流水线一等工具（9 阶段：选题→文献→规划→写作→完整性→审稿→"
                "修订→终检→终稿）。status/init/artifacts 查询类；confirm/skip/"
                "advance 修改状态 —— confirm/skip 代表用户决策，仅在用户明确要求时调用。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "project_id": {
                        "type": "string",
                        "description": "缺省时取当前会话绑定的项目",
                    },
                    "checkpoint_id": {"type": "string"},
                    "target_stage": {"type": "string", "enum": stages},
                    "start_stage": {"type": "string", "enum": stages},
                    "decision": {"type": "string"},
                    "note": {"type": "string"},
                    "reason": {"type": "string"},
                    "stage": {"type": "string", "enum": stages},
                    "kind": {"type": "string"},
                    "path": {"type": "string"},
                    "sha256": {"type": "string"},
                    "metadata": {"type": "object"},
                    "integrity_passed": {"type": "boolean"},
                },
                "required": ["action"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:  # noqa: PLR0911
        action = str(kwargs.get("action", ""))
        if action not in _ACTIONS:
            return ToolResult(success=False, error=f"未知 action: {action!r}")

        project_id = str(kwargs.get("project_id") or "").strip()
        if not project_id:
            project_id = self._project_id_getter() or ""
        if not project_id:
            return ToolResult(
                success=False,
                error="project_id_unavailable: 未指定 project_id 且当前会话未绑定项目",
            )

        db = self._db_getter()
        state_repo = PipelineStateRepository(db)
        state_repo.ensure_schema()

        try:
            if action == "status":
                return self._do_status(state_repo, project_id)
            if action == "init":
                return self._do_init(state_repo, project_id, kwargs)
            if action == "confirm":
                return self._do_confirm(state_repo, project_id, kwargs)
            if action == "skip":
                return self._do_skip(state_repo, project_id, kwargs)
            if action == "advance":
                return self._do_advance(state_repo, project_id, kwargs)
            if action == "artifacts":
                return self._do_artifacts(db, project_id, kwargs)
            return self._do_record_artifact(db, state_repo, project_id, kwargs)
        except _NotInitialized as exc:
            return ToolResult(success=False, error=f"not_initialized: {exc}")
        except CheckpointError as exc:
            return ToolResult(success=False, error=f"checkpoint_error: {exc}")
        except InvalidPipelineTransition as exc:
            return ToolResult(success=False, error=f"invalid_transition: {exc}")
        except ValueError as exc:
            return ToolResult(success=False, error=f"invalid_argument: {exc}")
        except Exception as exc:  # noqa: BLE001 — 工具错误必须转成 ToolResult 形状
            return ToolResult(success=False, error=f"unexpected: {exc}")

    # ── 帮助函数 ─────────────────────────────────────────────

    @staticmethod
    def _parse_stage(raw: str) -> PipelineStage:
        try:
            return PipelineStage(raw)
        except ValueError as exc:
            raise ValueError(f"未知流水线阶段: {raw}") from exc

    @staticmethod
    def _state_content(state: PipelineState) -> Dict[str, Any]:
        data = state.to_dict()
        try:
            data["next_stage_hint"] = get_next_stage(state.current_stage).value
        except InvalidPipelineTransition:
            data["next_stage_hint"] = None
        return data

    @staticmethod
    def _require_state(
        repo: PipelineStateRepository, project_id: str
    ) -> PipelineState:
        state = repo.get(project_id)
        if state is None:
            raise _NotInitialized(
                f"流水线未初始化: {project_id}（先调用 action=init）"
            )
        return state

    # ── 各 action ────────────────────────────────────────────

    def _do_status(
        self, repo: PipelineStateRepository, project_id: str
    ) -> ToolResult:
        state = repo.get(project_id)
        if state is None:
            return ToolResult(
                success=True,
                content={"initialized": False, "project_id": project_id},
            )
        current = find_current_checkpoint(state)
        return ToolResult(
            success=True,
            content={
                "initialized": True,
                "project_id": project_id,
                "state": self._state_content(state),
                "current_checkpoint": current.to_dict() if current else None,
            },
        )

    def _do_init(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        existing = repo.get(project_id)
        if existing is not None:
            return ToolResult(
                success=True,
                content={"created": False, "state": self._state_content(existing)},
            )
        start = self._parse_stage(str(kwargs.get("start_stage") or "ideation"))
        state = init_pipeline(project_id=project_id, start_stage=start)
        repo.save(state)
        return ToolResult(
            success=True,
            content={"created": True, "state": self._state_content(state)},
        )

    def _do_confirm(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        checkpoint_id = str(kwargs.get("checkpoint_id") or "").strip()
        if not checkpoint_id:
            return ToolResult(success=False, error="checkpoint_id 必填")
        state = self._require_state(repo, project_id)
        decision = kwargs.get("decision")
        note = kwargs.get("note")
        updated = confirm_stage_checkpoint(
            state,
            checkpoint_id,
            decision=str(decision) if decision is not None else None,
            note=str(note) if note is not None else None,
        )
        repo.save(updated)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_skip(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        checkpoint_id = str(kwargs.get("checkpoint_id") or "").strip()
        if not checkpoint_id:
            return ToolResult(success=False, error="checkpoint_id 必填")
        state = self._require_state(repo, project_id)
        updated = skip_stage_checkpoint(
            state,
            checkpoint_id,
            reason=str(kwargs.get("reason") or ""),
        )
        repo.save(updated)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_advance(
        self,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        state = self._require_state(repo, project_id)
        current_cp = find_current_checkpoint(state)
        decision = kwargs.get("decision")
        if decision is None and current_cp is not None:
            decision = current_cp.user_decision

        if kwargs.get("target_stage"):
            target = self._parse_stage(str(kwargs["target_stage"]))
        else:
            integrity = kwargs.get("integrity_passed")
            target = get_next_stage(
                state.current_stage,
                decision=str(decision) if decision is not None else None,
                integrity_passed=bool(integrity) if integrity is not None else None,
            )
        updated = advance_pipeline(state, target)
        repo.save(updated)
        return ToolResult(success=True, content={"state": self._state_content(updated)})

    def _do_artifacts(
        self, db: Any, project_id: str, kwargs: Dict[str, Any]
    ) -> ToolResult:
        stage: Optional[str] = None
        if kwargs.get("stage"):
            stage = self._parse_stage(str(kwargs["stage"])).value
        artifact_repo = PipelineArtifactRepository(db)
        artifact_repo.ensure_schema()
        records = artifact_repo.list(project_id, stage=stage)
        return ToolResult(
            success=True,
            content={"artifacts": [record.to_dict() for record in records]},
        )

    def _do_record_artifact(
        self,
        db: Any,
        repo: PipelineStateRepository,
        project_id: str,
        kwargs: Dict[str, Any],
    ) -> ToolResult:
        self._require_state(repo, project_id)
        stage_raw = str(kwargs.get("stage") or "")
        kind = str(kwargs.get("kind") or "")
        if not stage_raw or not kind:
            return ToolResult(success=False, error="stage 与 kind 必填")
        stage = validate_stage_kind(stage_raw, kind)
        artifact_repo = PipelineArtifactRepository(db)
        artifact_repo.ensure_schema()
        metadata = kwargs.get("metadata")
        record = artifact_repo.record(
            project_id=project_id,
            stage=stage.value,
            kind=kind,
            path=(str(kwargs["path"]) if kwargs.get("path") else None),
            sha256=(str(kwargs["sha256"]) if kwargs.get("sha256") else None),
            metadata=(metadata if isinstance(metadata, dict) else {}),
        )
        return ToolResult(success=True, content={"artifact": record.to_dict()})
```

- [x] **步骤 4：运行测试确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline_tool.py -q
```

预期：全部通过（约 12 项）。

- [x] **步骤 5：提交**

```bash
git add backend/tools/research_pipeline_tool.py backend/tests/unit/test_research_pipeline_tool.py
git commit -m "feat(tools): research_pipeline 一等工具（智能体可查询/推进科研流水线）"
```

### 任务 2：注册链接线与一致性测试

**文件：**
- 修改：`backend/tools/__init__.py`（懒加载映射 + `__all__`）
- 修改：`backend/tools/tool_bundles.py`
- 修改：`backend/domain/tool_names.py`
- 修改：`backend/tools/permissions.py`
- 修改：`backend/agents/profiles.py` + `architecture-baseline.json`
- 测试：`backend/tests/unit/test_tool_bundles_parity.py`、`test_risk.py`、`test_specialist_tool_packs_drift.py`

- [x] **步骤 1：改 `backend/tools/__init__.py`**

懒加载映射（按字母序，`ReplTool` 之后）：

```python
    "ResearchPipelineTool": ".research_pipeline_tool",
```

`__all__`（`"ReplTool"` 之后）：

```python
    "ResearchPipelineTool",
```

- [x] **步骤 2：改 `backend/tools/tool_bundles.py`**

导入区（`from .literature_pipeline_tool import LiteraturePipelineTool` 之后）：

```python
from .research_pipeline_tool import ResearchPipelineTool
```

安装函数（`_install_literature` 之后）：

```python
def _install_research_pipeline(ctx: ToolInstallContext) -> None:
    # 科研流水线一等工具：对话内查询/推进 9 阶段状态机（与 REST 工作区同库）。
    ctx.registry.register(ResearchPipelineTool(policy=ctx.policy))
```

`BUNDLES`（`ToolBundle("literature", ...)` 之后、`ToolBundle("off_peak", ...)` 之前）：

```python
    ToolBundle("research_pipeline", _install_research_pipeline),
```

- [x] **步骤 3：改 `backend/domain/tool_names.py`**

`LITERATURE_TOOLS` 定义之后新增：

```python
# 科研流水线一等工具（2026-12-08 feat/research-pipeline-agent-bridge）：
# 单一工具 ``research_pipeline`` 承载 status/init/confirm/skip/advance/
# artifacts/record_artifact；与 REST 工作区共用同一 SQLite 状态。
RESEARCH_PIPELINE_TOOLS = ("research_pipeline",)
```

并集（`| set(LITERATURE_TOOLS)` 之后）：

```python
        | set(RESEARCH_PIPELINE_TOOLS)
```

`__all__` 加 `"RESEARCH_PIPELINE_TOOLS",`。

- [x] **步骤 4：改 `backend/tools/permissions.py`**

能力映射（`"literature_pipeline": ToolCapability.WRITE,` 之后）：

```python
    "research_pipeline": ToolCapability.WRITE,
```

- [x] **步骤 5：改 `backend/agents/profiles.py`**

导入区加 `RESEARCH_PIPELINE_TOOLS,`（与 `LITERATURE_TOOLS,` 同处）；
primary 种子 `*LITERATURE_TOOLS,` 之后加：

```python
    # 2026-12-08 feat/research-pipeline-agent-bridge: 科研流水线一等工具 ——
    # 对话内查询/推进 9 阶段状态机（与科研工作区 REST 同库），WRITE_LOCAL；
    # coordinator-only，子代理白名单不纳入（与 LITERATURE_TOOLS 同模式）。
    *RESEARCH_PIPELINE_TOOLS,
```

- [x] **步骤 6：基线补账**

```bash
wc -l backend/agents/profiles.py
```

把 `architecture-baseline.json` 中 `"backend/agents/profiles.py"` 的值改为实际行数
（ratchet 协议：只改这一条，不做批量收缩）。

- [x] **步骤 7：同步一致性测试**

`backend/tests/unit/test_tool_bundles_parity.py`：
- `_EXPECTED_ONLINE`：`"literature_pipeline"` 之后加 `"research_pipeline"`；
- `_EXPECTED_BUNDLE_NAMES` 与 `_FOCUS_BUNDLES`：`"literature"` 之后加
  `"research_pipeline"`。

`backend/tests/unit/test_risk.py` 风险验收表：`"literature_pipeline": RiskClass.WRITE_LOCAL,`
之后加 `"research_pipeline": RiskClass.WRITE_LOCAL,`。

`backend/tests/unit/test_specialist_tool_packs_drift.py`：

```python
_INTENTIONALLY_UNPACKED = {
    "office_delete", "literature_pipeline", "research_pipeline", "report", "enqueue_off_peak",
}
```

- [x] **步骤 8：运行定向测试**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest \
  backend/tests/unit/test_research_pipeline_tool.py \
  backend/tests/unit/test_tool_names.py \
  backend/tests/unit/test_tool_bundles_parity.py \
  backend/tests/unit/test_risk.py \
  backend/tests/unit/test_specialist_tool_packs_drift.py -q
node scripts/architecture-check.mjs
```

预期：全绿；架构守卫通过（profiles.py 基线已补账）。

- [x] **步骤 9：提交**

```bash
git add backend/tools/__init__.py backend/tools/tool_bundles.py \
  backend/domain/tool_names.py backend/tools/permissions.py \
  backend/agents/profiles.py architecture-baseline.json \
  backend/tests/unit/test_tool_bundles_parity.py \
  backend/tests/unit/test_risk.py \
  backend/tests/unit/test_specialist_tool_packs_drift.py
git commit -m "feat(tools): 注册 research_pipeline 工具面（bundle/names/permissions/profile）"
```

### 任务 3：技能文档桥接

**文件：**
- 修改：`backend/skills/skill_md/shipped/research-project/SKILL.md`
- 修改：`backend/skills/skill_md/shipped/research-ideation/SKILL.md`
- 修改：`backend/skills/skill_md/shipped/literature-research/SKILL.md`

- [x] **步骤 1：先读三个技能文件，确认现有内容与工具提及情况**

```bash
grep -n "literature_pipeline\|research_pipeline\|科研工作区" \
  backend/skills/skill_md/shipped/{research-project,research-ideation,literature-research}/SKILL.md
```

- [x] **步骤 2：在 research-project / research-ideation 的 SKILL.md 增加「与科研工作区联动」段**

内容要点（按各技能语境微调）：
- 项目已建科研工作区时，用 `research_pipeline` 工具 `action=status` 查询当前阶段；
- 阶段推进必须由用户明确确认后，才 `confirm` + `advance`；
- 文献阶段用 `literature_pipeline` 工具（`create/next/prepare/record/run`）；
- 不要在工作区之外另建一套状态。

- [x] **步骤 3：literature-research SKILL.md 若无 `literature_pipeline` 指引则补充一节**

同上，指向工具名与 action 枚举。

- [x] **步骤 4：提交**

```bash
git add backend/skills/skill_md/shipped/research-project/SKILL.md \
  backend/skills/skill_md/shipped/research-ideation/SKILL.md \
  backend/skills/skill_md/shipped/literature-research/SKILL.md
git commit -m "docs(skills): 科研技能接入 research_pipeline / literature_pipeline 工具"
```

### 任务 4：文献阶段「在对话中执行」

**文件：**
- 修改：`src/features/research-workspace/stages/LiteratureStage.tsx`
- 修改：`src/features/research-workspace/components/literature/RunsPanel.tsx`
- 测试：`src/features/research-workspace/__tests__/LiteratureStage.test.tsx`

**接口：**
- `RunsPanel` 新增可选 prop：`onRunInChat?: () => void`。
- `LiteratureStage` 新增内部函数 `buildInstruction(): string | null` 与
  `handleRunInChat(): Promise<void>`。

- [x] **步骤 1：先改测试（失败）**

在 `LiteratureStage.test.tsx`：
1. 顶部加路由 mock（组件内将使用 `useNavigate`）：

```tsx
const mockNavigate = vi.fn();
vi.mock('react-router-dom', () => ({
  useNavigate: () => mockNavigate,
}));
```

2. `projectApi` mock 增加 `createSession: vi.fn()` 与 `getLocation` 现有项并列；
3. `beforeEach` 里 `mockProject.createSession.mockResolvedValue({ project: {}, session: { id: 'session-1' } })`；
4. 新增用例：

```tsx
it('llm_step 可一键在对话中执行（创建会话并携带指令跳转）', async () => {
  mockLiterature.nextStep.mockResolvedValue(
    makeStep({
      step_id: 'llm_draft',
      kind: 'llm_step',
      stage: 'draft',
      title: '生成草稿',
      prompt_path: 'provenance/draft/prompt.md',
    }),
  );
  await openFirstRun();

  fireEvent.click(await screen.findByRole('button', { name: '在对话中执行' }));

  await waitFor(() =>
    expect(mockProject.createSession).toHaveBeenCalledWith('project-1'),
  );
  expect(mockNavigate).toHaveBeenCalledWith('/chat', {
    state: expect.objectContaining({
      pendingMessage: expect.stringContaining(`run_id: ${RUN_ID}`),
    }),
  });
  expect(useStore.getState().currentSessionId).toBe('session-1');
});
```

（`useStore` 从 `../../../shared/lib/store` 导入。）

- [x] **步骤 2：运行测试确认失败**

```bash
cd /home/fz/project/sage/.worktrees/feat-research-pipeline-agent-bridge
npm run test -- --run src/features/research-workspace/__tests__/LiteratureStage.test.tsx
```

预期：新用例失败（找不到「在对话中执行」按钮）。

- [x] **步骤 3：实现**

`LiteratureStage.tsx`：
- 顶部 import：`useNavigate`、`useStore`；
- 把 `handleCopyInstruction` 里的文案抽成：

```tsx
const buildInstruction = (): string | null => {
  if (!workspacePath || !selectedRunId || !step) return null;
  return [
    '请使用 literature_pipeline 工具继续执行文献调研流水线。',
    `workspace: ${workspacePath}`,
    `run_id: ${selectedRunId}`,
    `当前步骤: ${step.title}（stage=${step.stage}）`,
    `流程：action=prepare（stage=${step.stage}）→ 按 provenance/${step.stage}/prompt.md`,
    '生成 result（{request_id, artifacts}）→ action=record。完成后刷新此处查看下一步。',
  ].join('\n');
};
```

- `handleCopyInstruction` 改为使用 `buildInstruction()`；
- 新增：

```tsx
const navigate = useNavigate();

const handleRunInChat = async () => {
  const instruction = buildInstruction();
  if (!instruction || !activeProjectId) return;
  setError(null);
  try {
    const { session } = await projectApi.createSession(activeProjectId);
    const store = useStore.getState();
    store.addSession(session);
    store.setCurrentSessionId(session.id);
    navigate('/chat', { state: { pendingMessage: instruction } });
  } catch (err) {
    setError(err instanceof Error ? err.message : '创建会话失败');
  }
};
```

- 传给 `RunsPanel`：`onRunInChat={handleRunInChat}`。

`RunsPanel.tsx`：
- 组件 props 增加 `onRunInChat?: () => void`；
- llm_step 按钮行改为：

```tsx
{onRunInChat && (
  <button
    className="rounded bg-primary px-2 py-1 text-xs text-white hover:opacity-90"
    onClick={onRunInChat}
  >
    在对话中执行
  </button>
)}
<button ... onClick={onCopyInstruction}>复制执行指令</button>
```

- 说明文案更新为「点击『在对话中执行』会创建绑定当前项目的会话并自动发送指令；
  也可复制指令到已有对话」。

- [x] **步骤 4：运行前端定向测试**

```bash
npm run test -- --run src/features/research-workspace/__tests__/LiteratureStage.test.tsx
npm run typecheck   # 若项目脚本名不同，用 package.json 中的实际脚本
```

预期：全绿。

- [x] **步骤 5：提交**

```bash
git add src/features/research-workspace/stages/LiteratureStage.tsx \
  src/features/research-workspace/components/literature/RunsPanel.tsx \
  src/features/research-workspace/__tests__/LiteratureStage.test.tsx
git commit -m "feat(research-workspace): 文献阶段支持一键在对话中执行指令"
```

### 任务 5：技术文档与计划收尾

<<<<<<< HEAD
- [x] **步骤 1：新增 `docs/technical/208-research-pipeline-agent-bridge.md`**
=======
- [x] **步骤 1：新增 `docs/technical/204-research-pipeline-agent-bridge.md`**
>>>>>>> origin/main

章节内容：背景（诊断结论摘要）、`research_pipeline` 工具动作表与数据面、
注册链六处、Frontend「在对话中执行」流程、风险与边界（primary-only、WRITE 审批、
confirm/skip 语义）、未做事项（批次 3–5）。

<<<<<<< HEAD
- [x] **步骤 2：`docs/technical/README.md` 追加索引行（208）**
=======
- [x] **步骤 2：`docs/technical/README.md` 追加索引行（204）**
>>>>>>> origin/main

- [x] **步骤 3：勾选本计划所有已完成步骤**

- [x] **步骤 4：提交**

```bash
<<<<<<< HEAD
git add docs/technical/208-research-pipeline-agent-bridge.md docs/technical/README.md \
=======
git add docs/technical/204-research-pipeline-agent-bridge.md docs/technical/README.md \
>>>>>>> origin/main
  docs/plans/2026-12-08_research-pipeline-agent-bridge.md
git commit -m "docs(technical): 科研流水线智能体桥接（工具面 + 对话化）"
```

## 后续里程碑（本计划不实施，另行立项）

| 批次 | 内容 | 理由/前置 |
|---|---|---|
| 3 | 写作/审稿 agent 化：SectionWriter / peer-review 提供工具循环（文献检索、web 检索、知识库检索）替代单发补全 | 依赖本批次工具面先落地；需要设计 grounding 契约 |
| 4 | 流水线接入任务中心：阶段推进以 Job 形式出现，获得统一可见性、后台/闲时执行、中断续跑 | 需要 JobRegistry 与流水线状态机的生命周期映射设计 |
| 5 | 学术调研三链路（scout_deep / literature kernel / pipeline 文献阶段）来源与事实池统一 | 跨模块数据协议设计，风险最高 |

## 风险评估与依赖

| 风险 | 影响 | 缓解 |
|---|---|---|
| 智能体代用户 confirm/skip 违背 user-in-the-loop 语义 | 阶段门禁被绕过 | 工具描述显式约束；WRITE_LOCAL + PermissionEngine 审批；技能文档再次强调 |
| 工具与 REST 并发写同一 SQLite | `database is locked` / 状态丢失 | 仓储已有 `_SQLITE_LOCK` + `BEGIN IMMEDIATE`；工具复用同一仓储，不另建连接 |
| `current_project_id()` 解析不到（会话未绑定项目） | 工具报 `project_id_unavailable` | 提供显式 `project_id` 参数；错误信息给出修复指引 |
| `backend/agents/profiles.py` 触发行数棘轮 | CI 架构守卫红灯 | 同 PR 补账 `architecture-baseline.json`（只改该条） |
| 前端新按钮依赖 `projectApi.createSession` | 会话创建失败时指令无法执行 | 错误就地展示；复制按钮作为兜底保留 |
| win7 分支需同步 | 功能不对齐 | 本批次代码全部 py3.8 兼容（typing 注解 + noqa）；合并 main 后 cherry-pick 到 release/win7，按 win7 独立编号/baseline 处理（research_writing 在 win7 不存在，但 research_pipeline 与 tools 层存在，可同步） |

## 依赖

- 后端：`backend/research_pipeline`（已存在）、`backend/data/database.py`、
  `backend/tools` 工具基类与 bundle 机制。
- 前端：既有 `projectApi.createSession` IPC、`useStore`、Chat 页 pendingMessage
  自动发送通道（`Chat.tsx:285-484`）。
