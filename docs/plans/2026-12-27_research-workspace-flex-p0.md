# 科研工作区灵活性 P0：修订推进修复 + 构思轮次参数化/软着陆 + 修订轮次上限后端下发

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复修订阶段推进的 400 断点；把构思对话的固定 10 轮改为「可选 + 到顶可协商扩展」；把修订 2 轮上限从三处硬编码收敛为后端单一来源下发前端。

**Architecture:** 全部为小步增量：后端状态机补一条默认出边（POST_INTEGRITY）；构思会话 `max_turns` 从常量变为 `/start` 入参 + 新增 `/extend` 端点（store 的 `update` 补写 `max_turns` 列）；`RevisionSessionDTO` 增 `max_rounds` 字段供前端读取。前端对应补 IPC/API/store/UI 与测试。不动表结构（`ideation_sessions.max_turns` 列已存在）。

**Tech Stack:** FastAPI + pydantic（v2 main / v1 win7 兼容）+ SQLite（`backend/research_ideation/store.py`）；React + Zustand + Vitest；Electron IPC 路由（`electron/commandRoutes/` + `ipc-manifest.json`）。

**Spec:** 本计划第三章（背景与诊断）即 spec；诊断依据来自 2026-12-27 的代码探索（下节「诊断事实」带 file:line）。

## Global Constraints

- 后端 Python 命令必须用 `/home/fz/anaconda3/envs/sage-backend/bin/python`（不得用系统 python）。
- 后端代码需兼容 pydantic v1（release/win7 / Py3.8）——`Field(default=None, ge=..., le=...)` 兼容，不要用 v2-only API。
- ruff 规则含 ERA001（不许注释掉的代码）、UP038/UP045（py38 兼容，保留现有 `Optional[...]` 风格）。
- 新增 IPC 路由后必须 `npm run ipc:manifest` 并提交 `electron/ipc-manifest.json`。
- 架构棘轮：`node scripts/architecture-check.mjs` 不得因拆行增行破红线（遵循 `npm run verify:pre-push`）。
- 中文提交信息，conventional commits；不 amend 已 push 的 commit。
- 文档规范：本计划完成后把功能点并入 `docs/technical/` 对应章节，然后**删除**本计划文件。

---

## 诊断事实（背景）

用户反馈两个「死板」：
1. **环节衔接死板**（本期只修其中已确认 bug 一项，见 Task 1；素材探测入口等属 P1 后续）；
2. **单环节轮次死板**：构思固定 10 轮（`backend/research_ideation/models.py:160` `max_turns: int = 10`；`router.py` 的 `StartRequest` 无该字段；前端只显示 `{turns.length}/{maxTurns}` 无输入）；修订 2 轮上限在 3 处硬编码：
   - `backend/research_pipeline/pipeline_state_machine.py:47` `MAX_REVISION_ROUNDS = 2`
   - `backend/revision_coach/coach.py:19` 复用上者
   - `src/features/research-workspace/stages/RevisionStage.tsx:28` `const MAX_ROUNDS = 2`（另 L19/L159/L356 三处文案写死「2 轮」）

核实过的 bug（Task 1）：`get_next_stage(REVISION)` 因 REVISION 有两条合法出边（POST_INTEGRITY / REVIEW）走通用分支抛「有多个合法下一阶段，需显式指定」；前端 `StageGateBar` confirm 只传 `decision/note/integrityPassed`（`researchWorkspaceStore.ts:278-281`），`researchPipelineApi.advance` 传 `target_stage: null` → REVISION 的「确认修订完成，进入终检」按代码路径 400。

---

## 涉及文件与模块

| 层 | 文件 | 任务 |
|---|---|---|
| 状态机 | `backend/research_pipeline/pipeline_state_machine.py` | T1 |
| 状态机测试 | `backend/tests/unit/test_research_pipeline/test_state_machine.py`、`test_router.py` | T1 |
| 构思模型 | `backend/research_ideation/models.py` | T2 |
| 构思 agent | `backend/research_ideation/agent.py` | T2 |
| 构思仓储 | `backend/research_ideation/store.py` | T2 |
| 构思路由 | `backend/research_ideation/router.py` | T2 |
| 构思后端测试 | `backend/tests/research_ideation/test_agent.py`、`test_router.py`、`test_store.py` | T2 |
| IPC | `electron/commandRoutes/research_ideation.ts`、`electron/ipc-manifest.json` | T3 |
| 前端 API/store | `src/shared/api/researchIdeationApi.ts`、`src/features/research-ideation/ideationStore.ts` | T3 |
| 前端 UI | `src/features/research-workspace/stages/IdeationStage.tsx` | T3 |
| 前端测试 | `src/features/research-workspace/__tests__/IdeationStage.test.tsx`、新建 `src/features/research-ideation/__tests__/ideationStore.test.ts` | T3 |
| 修订 DTO | `backend/revision_coach/router.py`（+ `test_revision_coach.py`） | T4 |
| 修订前端 | `src/features/research-workspace/types.ts`、`stages/RevisionStage.tsx`、`__tests__/RevisionStage.test.tsx` | T4 |
| 文档 | `docs/technical/190`、`197`、`198`；删除本文件 | T5 |

## 技术方案

### T1：REVISION 默认推进 POST_INTEGRITY

`get_next_stage` 在 PRE/POST_INTEGRITY、REVIEW 三个特判之后加 REVISION 分支，默认走终检主路径；显式 `target_stage=review` 的重审路径不受影响（`_resolve_target_stage` 优先用 body.target_stage）。顺带修复 `next_stage_hint` 对 REVISION 为 null 的问题。

### T2：构思 max_turns 参数化 + extend

- `models.py` 增常量 `DEFAULT_MAX_TURNS = 10` / `MIN_MAX_TURNS = 4` / `MAX_MAX_TURNS = 40`；`IdeationSession.max_turns` 默认值引用 `DEFAULT_MAX_TURNS`。
- `agent.start(initial_direction, workspace_id=None, max_turns=None)`：None → 默认；越界抛 ValueError（HTTP 层另有 pydantic 422 兜底）。
- `agent.turn()` 达上限的 RuntimeError 文案改为提示可 extend。
- `agent.extend(session_id, additional_turns)`：延展 `max_turns`（`+additional_turns`），超 `MAX_MAX_TURNS` 或已 `brief_ready` 抛 RuntimeError（→409），不存在抛 ValueError（→404）；`repository.update` 持久化新增的 `max_turns` 写回。
- 路由：`StartRequest.max_turns: Optional[int] = Field(default=None, ge=4, le=40)`；新增 `POST /api/v1/research-ideation/extend` `{session_id, additional_turns: 1..40}`。

### T3：前端构思轮次选择 + 软着陆

- IPC 增 `research_ideation_extend`；`researchIdeationApi.start(direction, workspaceId?, maxTurns?)` + `extend(sessionId, additionalTurns)`。
- `ideationStore`：`start(direction, workspaceId?, maxTurns?)`、新增 `extend(additionalTurns)`（applySession 后 maxTurns 随之更新）。
- `IdeationStage`：
  - IdleView 增轮数选择 `<select>`（快速 4 / 标准 10 / 深入 20，默认 10）。
  - 对话到顶（`turns.length >= maxTurns` 且非 brief_ready）：输入框与发送禁用，提示「已达轮次上限（N 轮）」+ 两个按钮「再聊 5 轮」（调 extend）与「生成 RQ Brief」（调 finalize，≥3 轮已有该按钮，到顶时总是显示）。

### T4：修订上限单一来源

- `RevisionSessionDTO` 增 `max_rounds: int = MAX_REVISION_ROUNDS`；`_to_response` 写入（import 自 `pipeline_state_machine`，`coach.py` 已同源无环）。
- 前端 `RevisionSession` 类型加 `max_rounds: number`；`RevisionStage.tsx` 删除 `MAX_ROUNDS` 常量，L19/L159/L195/L144/L356 全部改读 `session.max_rounds`（无会话时描述不写数字）。

---

## 实施步骤

### Task 1：REVISION 默认推进 POST_INTEGRITY（后端）

**Files:**
- Modify: `backend/research_pipeline/pipeline_state_machine.py`
- Test: `backend/tests/unit/test_research_pipeline/test_state_machine.py`、`backend/tests/unit/test_research_pipeline/test_router.py`

**Interfaces:**
- Produces: `get_next_stage(PipelineStage.REVISION)` → `PipelineStage.POST_INTEGRITY`（无参数即可推断）

- [ ] **Step 1: 写失败测试（state machine）**

在 `test_state_machine.py` 末尾追加：

```python
def test_get_next_stage_revision_defaults_to_post_integrity():
    assert get_next_stage(PipelineStage.REVISION) == PipelineStage.POST_INTEGRITY
```

- [ ] **Step 2: 运行确认失败**

```bash
cd /home/fz/project/sage/.worktrees/feat-research-workspace-flex-p0
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/test_state_machine.py::test_get_next_stage_revision_defaults_to_post_integrity -q
```
Expected: FAIL（`InvalidPipelineTransition: 阶段 revision 有多个合法下一阶段…`）

- [ ] **Step 3: 实现**

`pipeline_state_machine.py` `get_next_stage` 在 REVIEW 特判块之后、通用 `allowed` 分支之前插入：

```python
    if current == PipelineStage.REVISION:
        # 默认走终检主路径；重审（→ REVIEW）需显式 target_stage
        return PipelineStage.POST_INTEGRITY
```

docstring 的 `decision` 参数说明下补一行：`REVISION 默认 → POST_INTEGRITY（重审路径须显式指定 target_stage）`。

- [ ] **Step 4: 运行确认通过**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/test_state_machine.py -q
```
Expected: PASS

- [ ] **Step 5: 写 router 级测试（全流程补修订推进）**

在 `test_router.py` 的 `test_full_flow_with_integrity_and_review_decision` 末尾（`assert review_cp[-1]["user_decision"] == "minor"` 之后）追加：

```python
    # REVISION 无需显式 target_stage：默认推进到终检（原先 400 断点）
    cp = _current_checkpoint(data)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "post_integrity"
```

再新增一个测试覆盖显式重审路径：

```python
def test_revision_explicit_review_target(client):
    _init(client, start_stage="revision")
    state = client.get("/api/v1/research-pipeline/p1").json()
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1", target_stage="review")
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "review"
```

（`start_stage="revision"` 时 `revision_round=0 < MAX_REVISION_ROUNDS`，REVISION→REVIEW 合法。）

- [ ] **Step 6: 运行 + 提交**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/ -q
git add backend/research_pipeline/pipeline_state_machine.py backend/tests/unit/test_research_pipeline/
git commit -m "fix(research): 修订阶段默认推进终检——get_next_stage(REVISION) 走 POST_INTEGRITY"
```

### Task 2：构思 max_turns 参数化 + extend 端点（后端）

**Files:**
- Modify: `backend/research_ideation/models.py`、`agent.py`、`store.py`、`router.py`
- Test: `backend/tests/research_ideation/test_agent.py`、`test_router.py`、`test_store.py`

**Interfaces:**
- Produces:
  - `models.DEFAULT_MAX_TURNS: int = 10`、`MIN_MAX_TURNS = 4`、`MAX_MAX_TURNS = 40`
  - `ResearchIdeationAgent.start(initial_direction, workspace_id=None, max_turns=None)`
  - `ResearchIdeationAgent.extend(session_id: uuid.UUID, additional_turns: int) -> IdeationSession`
  - `POST /api/v1/research-ideation/extend` body `{session_id: str, additional_turns: int}` → `SessionResponse`

- [ ] **Step 1: 写失败测试（agent）**

`test_agent.py` 追加（注意该文件既有 `_make_llm_client` / `repo` / `db` fixture 可复用；若未导入 `replace` 需补 `from dataclasses import replace`）：

```python
@pytest.mark.asyncio()
async def test_start_respects_max_turns(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向", max_turns=20)
    assert session.max_turns == 20
    loaded = repo.get(session.id)
    assert loaded is not None and loaded.max_turns == 20


@pytest.mark.asyncio()
async def test_extend_persists_new_max_turns(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向")
    assert session.max_turns == 10
    extended = await agent.extend(session.id, 5)
    assert extended.max_turns == 15
    loaded = repo.get(session.id)
    assert loaded is not None and loaded.max_turns == 15


@pytest.mark.asyncio()
async def test_extend_rejects_finalized_session(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向")
    finalized = replace(session, status=UserIntent.BRIEF_READY)
    repo.update(finalized)
    with pytest.raises(RuntimeError, match="finalized"):
        await agent.extend(session.id, 5)


@pytest.mark.asyncio()
async def test_extend_ceiling_rejected(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向", max_turns=40)
    with pytest.raises(RuntimeError, match="exceed"):
        await agent.extend(session.id, 5)
```

- [ ] **Step 2: 运行确认失败**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/research_ideation/test_agent.py -q -k "max_turns or extend"
```
Expected: FAIL（`start()` 不接受 `max_turns` / 无 `extend` 方法）

- [ ] **Step 3: 实现 models**

`backend/research_ideation/models.py` 顶部（`UserIntent` 等定义附近）加：

```python
DEFAULT_MAX_TURNS = 10  # 构思对话轮次默认上限（按 turn 计，含首条 agent 发言）
MIN_MAX_TURNS = 4
MAX_MAX_TURNS = 40
```

`IdeationSession.max_turns: int = 10` 改为 `max_turns: int = DEFAULT_MAX_TURNS`。

- [ ] **Step 4: 实现 store：update 写回 max_turns**

`store.py` `update()` 的 UPDATE 语句加列：

```python
            cursor = conn.execute(
                """UPDATE ideation_sessions
                   SET status = ?, turns_json = ?, brief_json = ?, max_turns = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    session.status.value,
                    turns_json,
                    brief_json,
                    session.max_turns,
                    datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
                    str(session.id),
                ),
            )
```

- [ ] **Step 5: 实现 agent**

`agent.py`：
1. 删除未使用的 `_MAX_TURNS = 10`；import `DEFAULT_MAX_TURNS, MAX_MAX_TURNS, MIN_MAX_TURNS`。
2. `start` 改为：

```python
    async def start(
        self,
        initial_direction: str,
        workspace_id: Optional[str] = None,
        max_turns: Optional[int] = None,
    ) -> IdeationSession:
        """开始一次新的选题对话，返回包含首轮 agent 响应的 session。"""
        resolved_max_turns = DEFAULT_MAX_TURNS if max_turns is None else max_turns
        if resolved_max_turns < MIN_MAX_TURNS or resolved_max_turns > MAX_MAX_TURNS:
            raise ValueError(
                f"max_turns 必须在 {MIN_MAX_TURNS}–{MAX_MAX_TURNS} 之间"
            )
        session_id = uuid.uuid4()
        session = IdeationSession(
            id=session_id,
            workspace_id=workspace_id,
            status=UserIntent.EXPLORING,
            initial_direction=initial_direction,
            turns=(),
            brief=None,
            max_turns=resolved_max_turns,
        )
```

（其余首轮 turn 逻辑不变。）

3. `turn()` 上限报错文案改为：

```python
        if len(session.turns) >= session.max_turns:
            raise RuntimeError(
                f"Maximum turns ({session.max_turns}) reached; "
                "extend the session or call finalize()"
            )
```

4. 新增方法（放在 `finalize` 之前）：

```python
    async def extend(
        self,
        session_id: uuid.UUID,
        additional_turns: int,
    ) -> IdeationSession:
        """延展会话轮次上限（上限协商：达顶后用户选择继续）。"""
        session = self.repository.get(session_id)
        if session is None:
            raise ValueError(f"Ideation session {session_id} not found")
        if session.status == UserIntent.BRIEF_READY:
            raise RuntimeError("Cannot extend a finalized session")
        if additional_turns < 1:
            raise ValueError("additional_turns 必须 ≥ 1")
        new_max = session.max_turns + additional_turns
        if new_max > MAX_MAX_TURNS:
            raise RuntimeError(
                f"max_turns would exceed ceiling {MAX_MAX_TURNS} "
                f"(current {session.max_turns})"
            )
        extended = replace(
            session,
            max_turns=new_max,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        self.repository.update(extended)
        return extended
```

- [ ] **Step 6: 实现 router**

`router.py`：
1. import 常量：`from backend.research_ideation.models import (..., MAX_MAX_TURNS, MIN_MAX_TURNS)`。
2. `StartRequest` 与新增 `ExtendRequest`：

```python
class StartRequest(BaseModel):
    initial_direction: str
    workspace_id: Optional[str] = None
    max_turns: Optional[int] = Field(default=None, ge=MIN_MAX_TURNS, le=MAX_MAX_TURNS)


class ExtendRequest(BaseModel):
    session_id: str
    additional_turns: int = Field(ge=1, le=MAX_MAX_TURNS)
```

3. start handler 传 `max_turns=body.max_turns`。
4. 新增端点（放在 `/turn` 之后）：

```python
    @router.post("/extend", response_model=SessionResponse)
    async def extend(body: ExtendRequest):
        """达轮次上限后延展会话（上限协商，替代直接 409 硬停）。"""
        try:
            session_id = uuid.UUID(body.session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"无效的 session_id: {body.session_id}",
            ) from exc
        agent = agent_factory()
        try:
            session = await agent.extend(session_id, body.additional_turns)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _session_to_response(session)
```

- [ ] **Step 7: router 测试**

`test_router.py`：`mock_agent` fixture 补 `agent.extend = AsyncMock()`，追加：

```python
def test_start_passes_max_turns(client, mock_agent):
    session = _session()
    mock_agent.start.return_value = session
    response = client.post(
        "/api/v1/research-ideation/start",
        json={"initial_direction": "方向", "max_turns": 20},
    )
    assert response.status_code == 200
    assert mock_agent.start.call_args.kwargs["max_turns"] == 20


def test_start_rejects_out_of_range_max_turns(client):
    response = client.post(
        "/api/v1/research-ideation/start",
        json={"initial_direction": "方向", "max_turns": 3},
    )
    assert response.status_code == 422


def test_extend_success(client, mock_agent):
    session = _session()
    mock_agent.extend.return_value = session
    response = client.post(
        "/api/v1/research-ideation/extend",
        json={"session_id": str(session.id), "additional_turns": 5},
    )
    assert response.status_code == 200
    mock_agent.extend.assert_awaited_once()


def test_extend_conflict_returns_409(client, mock_agent):
    mock_agent.extend.side_effect = RuntimeError("Cannot extend a finalized session")
    response = client.post(
        "/api/v1/research-ideation/extend",
        json={"session_id": str(uuid.uuid4()), "additional_turns": 5},
    )
    assert response.status_code == 409


def test_extend_invalid_uuid_400_and_range_422(client):
    assert (
        client.post(
            "/api/v1/research-ideation/extend",
            json={"session_id": "not-a-uuid", "additional_turns": 5},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/research-ideation/extend",
            json={"session_id": str(uuid.uuid4()), "additional_turns": 0},
        ).status_code
        == 422
    )
```

（`_session()` 工厂在现文件已存在。）

- [ ] **Step 8: store 测试补一条**

`test_store.py`（已有 `loaded.max_turns == 10` 断言附近）追加一个 update 往返断言：构造会话 → `repo.update(replace(session, max_turns=15))` → `repo.get(...).max_turns == 15`（按该文件既有 fixture/helper 命名调整）。

- [ ] **Step 9: 运行 + 提交**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/research_ideation/ -q
git add backend/research_ideation/ backend/tests/research_ideation/
git commit -m "feat(research): 构思对话 max_turns 参数化 + extend 端点（达顶可协商扩展）"
```

### Task 3：前端构思轮次选择 + 软着陆 UI

**Files:**
- Modify: `electron/commandRoutes/research_ideation.ts`、`electron/ipc-manifest.json`（脚本生成）
- Modify: `src/shared/api/researchIdeationApi.ts`、`src/features/research-ideation/ideationStore.ts`、`src/features/research-workspace/stages/IdeationStage.tsx`
- Test: `src/features/research-workspace/__tests__/IdeationStage.test.tsx`、新建 `src/features/research-ideation/__tests__/ideationStore.test.ts`

**Interfaces:**
- Consumes: T2 的 `POST /extend` 与 `start.max_turns`
- Produces:
  - IPC `research_ideation_extend` → `POST /api/v1/research-ideation/extend`
  - `researchIdeationApi.start(initialDirection, workspaceId?, maxTurns?)`
  - `researchIdeationApi.extend(sessionId, additionalTurns)`
  - `useIdeationStore.start(direction, workspaceId?, maxTurns?)`、`useIdeationStore.extend(additionalTurns)`

- [ ] **Step 1: IPC 路由 + manifest**

`electron/commandRoutes/research_ideation.ts` 的 map 里加：

```ts
  research_ideation_extend: {
    method: 'POST',
    path: () => '/api/v1/research-ideation/extend',
  },
```

然后 `npm run ipc:manifest`（更新 `electron/ipc-manifest.json`）。

- [ ] **Step 2: API client**

`researchIdeationApi.ts`：`start` 加第三参 `maxTurns?: number` 并在 body 传 `max_turns: maxTurns ?? null`；新增：

```ts
  async extend(sessionId: string, additionalTurns: number): Promise<IdeationSession> {
    try {
      return await invoke<IdeationSession>('research_ideation_extend', {
        session_id: sessionId,
        additional_turns: additionalTurns,
      });
    } catch (error) {
      throw handleApiError(error);
    }
  },
```

- [ ] **Step 3: store**

`ideationStore.ts`：接口加 `extend: (additionalTurns: number) => Promise<void>;`，`start` 签名加 `maxTurns?: number` 并传参；新增：

```ts
  async extend(additionalTurns: number) {
    const { sessionId } = get();
    if (!sessionId) return;
    set({ isLoading: true, error: null });
    try {
      const session = await researchIdeationApi.extend(sessionId, additionalTurns);
      set({ ...applySession(session), isLoading: false });
    } catch (error) {
      set({
        isLoading: false,
        error: error instanceof Error ? error.message : '扩展轮次失败',
      });
    }
  },
```

- [ ] **Step 4: IdeationStage UI**

`IdeationStage.tsx` 改动四点：
1. `IdeationStage` 组件里取 `extend`；`handleStart(direction, maxTurns)` 调 `start(direction, activeProjectId ?? undefined, maxTurns)`；`handleExtend = () => extend(5)`。
2. `IdleView`：`const [maxTurnsChoice, setMaxTurnsChoice] = useState(10);` 与三档 `<select aria-label="构思轮数">`（4 快速 / 10 标准 / 20 深入）；`onStart: (direction: string, maxTurns: number) => Promise<void>`，按钮 onClick 传 `(direction.trim(), maxTurnsChoice)`。
3. `ConversationView` 增加 props `maxTurns: number; onExtend: () => Promise<void>`；传给 `TurnInput`。
4. `TurnInput` 增加 `maxTurns` / `onExtend`；`const atCap = turnCount >= maxTurns;`：
   - 输入框与发送按钮 `disabled={isLoading || atCap}`；
   - `atCap` 时渲染提示条 + 扩展按钮：

```tsx
      {atCap && (
        <div className="flex items-center justify-between gap-2 rounded border border-warning/40 bg-warning/5 px-2 py-1.5 text-xs text-text">
          <span>已达轮次上限（{maxTurns} 轮），可继续扩展或现在生成 Brief。</span>
          <button
            className="rounded border border-primary px-2 py-1 text-primary hover:bg-primary/5 disabled:opacity-50"
            disabled={isLoading}
            onClick={() => void onExtend()}
          >
            再聊 5 轮
          </button>
        </div>
      )}
```

   - 生成 Brief 按钮条件 `turnCount >= 3 || atCap`。

- [ ] **Step 5: 前端测试（stage）**

`IdeationStage.test.tsx` 追加（需 import `fireEvent`、`waitFor`）：

```tsx
describe('IdeationStage 轮次上限软着陆', () => {
  function setupConversation(overrides: Record<string, unknown> = {}) {
    useIdeationStore.setState({
      sessionId: 's1',
      status: 'exploring',
      turns: Array.from({ length: 10 }, (_, i) => ({
        role: i % 2 === 0 ? 'agent' : 'user',
        content: `turn ${i}`,
        turn_number: i + 1,
        detected_intent: null,
      })),
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      ...overrides,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    return render(<IdeationStage />);
  }

  it('到顶时禁用输入并展示扩展/生成入口', () => {
    setupConversation();
    expect(screen.getByText(/已达轮次上限（10 轮）/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '再聊 5 轮' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '生成 RQ Brief' })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('输入你的想法...')).toBeDisabled();
  });

  it('未到顶时不显示扩展入口', () => {
    setupConversation({ turns: [] });
    expect(screen.queryByRole('button', { name: '再聊 5 轮' })).not.toBeInTheDocument();
  });

  it('IdleView 选择轮数后以所选值启动', async () => {
    const startSpy = vi.fn().mockResolvedValue(undefined);
    useIdeationStore.setState({
      sessionId: null,
      status: 'idle',
      turns: [],
      brief: null,
      isLoading: false,
      error: null,
      maxTurns: 10,
      start: startSpy,
    });
    useResearchWorkspaceStore.setState({ activeProjectId: 'p1' });
    render(<IdeationStage />);

    fireEvent.change(screen.getByPlaceholderText(/例如：我想研究/), {
      target: { value: '方向A' },
    });
    fireEvent.change(screen.getByRole('combobox', { name: '构思轮数' }), {
      target: { value: '20' },
    });
    fireEvent.click(screen.getByRole('button', { name: '开始构思' }));
    await waitFor(() => expect(startSpy).toHaveBeenCalledWith('方向A', 'p1', 20));
  });
});
```

- [ ] **Step 6: store 测试（新建）**

`src/features/research-ideation/__tests__/ideationStore.test.ts`：

```ts
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { researchIdeationApi } from '../../../shared/api/researchIdeationApi';
import { useIdeationStore } from '../ideationStore';

vi.mock('../../../shared/api/researchIdeationApi', () => ({
  researchIdeationApi: {
    start: vi.fn(),
    turn: vi.fn(),
    finalize: vi.fn(),
    extend: vi.fn(),
    getSession: vi.fn(),
  },
}));

const mockApi = vi.mocked(researchIdeationApi);

function makeSession(overrides: Record<string, unknown> = {}) {
  return {
    id: 's1',
    workspace_id: 'p1',
    status: 'exploring',
    initial_direction: '方向',
    turns: [],
    brief: null,
    max_turns: 10,
    created_at: '',
    updated_at: '',
    ...overrides,
  };
}

describe('ideationStore 轮次扩展', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useIdeationStore.setState({ sessionId: null, maxTurns: 10, error: null, isLoading: false });
  });

  it('start 透传 maxTurns 并应用服务端返回值', async () => {
    mockApi.start.mockResolvedValue(makeSession({ max_turns: 20 }) as never);
    await useIdeationStore.getState().start('方向', 'p1', 20);
    expect(mockApi.start).toHaveBeenCalledWith('方向', 'p1', 20);
    expect(useIdeationStore.getState().maxTurns).toBe(20);
  });

  it('extend 更新 maxTurns', async () => {
    useIdeationStore.setState({ sessionId: 's1' });
    mockApi.extend.mockResolvedValue(makeSession({ max_turns: 15 }) as never);
    await useIdeationStore.getState().extend(5);
    expect(mockApi.extend).toHaveBeenCalledWith('s1', 5);
    expect(useIdeationStore.getState().maxTurns).toBe(15);
  });

  it('extend 失败写 error', async () => {
    useIdeationStore.setState({ sessionId: 's1' });
    mockApi.extend.mockRejectedValue(new Error('已达上限'));
    await useIdeationStore.getState().extend(5);
    expect(useIdeationStore.getState().error).toBe('已达上限');
  });
});
```

- [ ] **Step 7: 运行前端测试 + 类型检查 + manifest 校验**

```bash
npx vitest run src/features/research-workspace/__tests__/IdeationStage.test.tsx src/features/research-ideation/__tests__/ideationStore.test.ts
npm run typecheck
npm run ipc:manifest:check
```
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add electron/commandRoutes/research_ideation.ts electron/ipc-manifest.json \
  src/shared/api/researchIdeationApi.ts src/features/research-ideation/ \
  src/features/research-workspace/stages/IdeationStage.tsx \
  src/features/research-workspace/__tests__/IdeationStage.test.tsx
git commit -m "feat(research): 构思阶段轮数可选 + 达顶软着陆（再聊 5 轮 / 生成 Brief）"
```

### Task 4：修订轮次上限后端下发（单一来源）

**Files:**
- Modify: `backend/revision_coach/router.py`
- Test: `backend/tests/unit/test_research_pipeline/test_revision_coach.py`
- Modify: `src/features/research-workspace/types.ts`、`src/features/research-workspace/stages/RevisionStage.tsx`
- Test: `src/features/research-workspace/__tests__/RevisionStage.test.tsx`

**Interfaces:**
- Produces: `RevisionSessionDTO.max_rounds: int`（= `MAX_REVISION_ROUNDS`）；前端 `RevisionSession.max_rounds: number`

- [ ] **Step 1: 写后端失败测试**

`test_revision_coach.py`（按该文件现有 client / `_to_response` 用法选其一）：

```python
def test_session_response_exposes_max_rounds():
    from backend.revision_coach.router import _to_response
    from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS
    # 用该文件既有 RevisionSession 构造 helper make_session(...) 造会话
    resp = _to_response(make_session())
    assert resp.max_rounds == MAX_REVISION_ROUNDS
```

- [ ] **Step 2: 运行确认失败，然后实现**

`backend/revision_coach/router.py`：
- import：`from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS`
- `RevisionSessionDTO` 增 `max_rounds: int = MAX_REVISION_ROUNDS`
- `_to_response` 增 `max_rounds=MAX_REVISION_ROUNDS`

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/test_revision_coach.py -q
```

- [ ] **Step 3: 前端类型 + 组件**

`types.ts` `RevisionSession` 增 `max_rounds: number;`（`current_round` 后）。

`RevisionStage.tsx`：
- 删除 `const MAX_ROUNDS = 2;`
- `STATUS_LABELS` 删 `max_rounds_reached` 条目；渲染处改：

```tsx
<span>
  {session.status === 'max_rounds_reached'
    ? `已达 ${session.max_rounds} 轮上限`
    : (STATUS_LABELS[session.status] ?? session.status)}
</span>
```

- `session.current_round < MAX_ROUNDS` → `< session.max_rounds`
- description → `session ? \`教练以苏格拉底式提问引导你逐条回应审稿意见，最多 ${session.max_rounds} 轮。\` : '教练以苏格拉底式提问引导你逐条回应审稿意见。'`
- `第 {session.current_round} / {MAX_ROUNDS} 轮` → `第 {session.current_round} / {session.max_rounds} 轮`
- `已完成 2 轮修订，可进入终检。` → `已完成 {session.max_rounds} 轮修订，可进入终检。`

- [ ] **Step 4: 前端测试**

`RevisionStage.test.tsx`：
- `makeSession` fixture 增 `max_rounds: 2,`
- 追加：

```tsx
it('轮次上限读自 session.max_rounds（动态渲染）', () => {
  setup(makeSession({ max_rounds: 3 }));
  expect(screen.getByText('第 1 / 3 轮')).toBeInTheDocument();
  expect(screen.getByText(/最多 3 轮/)).toBeInTheDocument();
});
```

- [ ] **Step 5: 运行 + 提交**

```bash
/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest backend/tests/unit/test_research_pipeline/test_revision_coach.py -q
npx vitest run src/features/research-workspace/__tests__/RevisionStage.test.tsx
npm run typecheck
git add backend/revision_coach/router.py backend/tests/unit/test_research_pipeline/test_revision_coach.py \
  src/features/research-workspace/types.ts src/features/research-workspace/stages/RevisionStage.tsx \
  src/features/research-workspace/__tests__/RevisionStage.test.tsx
git commit -m "feat(research): 修订轮次上限单一来源——RevisionSessionDTO 下发 max_rounds，前端去硬编码"
```

### Task 5：文档归档 + 删除计划

- [ ] `docs/technical/190-research-pipeline-state-machine.md` §一 转换规则处补一句：REVISION 默认推进 POST_INTEGRITY（重审须显式 target_stage）。
- [ ] `docs/technical/197-revision-patch-loop.md` 的 REST/契约处补：`RevisionSessionDTO.max_rounds`（= MAX_REVISION_ROUNDS 单一来源，前端轮次显示读它）。
- [ ] `docs/technical/198-ideation-real-literature.md` 新增一节（§九）：构思轮次参数化（`/start.max_turns` 4–40 默认 10）+ `/extend`（1–40，409 语义）+ 前端三档选择与达顶软着陆（再聊 5 轮 / 生成 Brief）。
- [ ] `docs/technical/188-research-workspace-ui.md`「修订教练对话（2 轮苏格拉底）」改为「（轮次上限由后端下发）」；IdeationStage 备注轮数选择。
- [ ] 删除 `docs/plans/2026-12-27_research-workspace-flex-p0.md`。
- [ ] 提交：

```bash
git add docs/
git commit -m "docs(technical): 科研工作区灵活性 P0 并入 §188/§190/§197/§198，删除计划文档"
```

---

## 风险评估与依赖

| 风险 | 影响 | 缓解 |
|---|---|---|
| `get_next_stage(REVISION)` 改默认 | 若有调用方依赖「必须显式」报错 | 已 grep 全仓测试/工具无此断言；显式 target_stage 路径保留；router 测试覆盖两条路径 |
| `store.update` 增写 max_turns 列 | 老库表已有该列（DEFAULT 10），无需迁移 | `CREATE TABLE IF NOT EXISTS` 含列；回读测试 |
| pydantic v1/v2 双版 | `Field(ge/le)` 两版行为一致 | 仅用通用参数 |
| IPC manifest 未更新 → CI check 红 | 阻断 | T3 内 `npm run ipc:manifest` + `ipc:manifest:check` 验证 |
| `RevisionSession` 类型加必填字段 | 既有 mock 编译失败 | 已确认仅 `RevisionStage.test.tsx` 一处构造；T4 同步更新 |
| 构思测试 mock 文案变化 | `turn()` 409 文案改动可能命中既有断言 | T2 实施前先 grep `Maximum turns` 全仓再改 |
| win7（py38/pydantic v1）同步 | 后续 cherry-pick | 代码只用 py38 兼容语法；落地 main 后按惯例开 win7 sync PR |

**依赖**：无新依赖。Task 1 独立可先行；Task 3 依赖 Task 2 的 `/extend`；Task 4 独立。
