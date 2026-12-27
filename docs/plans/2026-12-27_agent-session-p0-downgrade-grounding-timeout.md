# 会话 0129a189 P0 批次：编排降级不静默 + 侦察路由 + 事实接地 + bash 超时契约

> **For agentic workers:** 按任务顺序 TDD 实施（先写失败测试 → 最小实现 → 跑绿 → commit）。
> 步骤用 checkbox (`- [ ]`) 跟踪；每完成一项改为 `[x]`。

**Goal**：修复会话 `0129a189-6665-48f0-bfdb-39c2db51ffdc` 实测暴露的 4 个 P0 缺陷——
编排判 multi 后拆解 ≤1 任务被静默降级为 single（84s 预检事实/澄清答案/事实账本全部丢弃）、
本地仓库分析被路由到 web 侦察、最终报告出现未接地的事实错误、bash 超时契约失配（120s 白等且零部分输出）。

**Architecture**：新增 `backend/orchestration/downgrade_context.py` 承载降级时的重试反馈 /
预检事实注入块 / 进度事件；`legacy_routes.py` 仅做薄接线（架构棘轮 slack 48 行）。
路由在 `research_router.py` 增加本地路径确定性判据。接地规则加在
`specialist_prompt_composer.py` 的 system prompt 分层（`agents/profiles.py` 棘轮仅剩 1 行，不动）。
bash 超时在 `bash_tool.py` 内实现「内层 `timeout N` 自动抬外层 + 超时返回已捕获部分输出 + 可操作 hint」，
`core/legacy/agent.py` 失败信封在 `content.timed_out` 时透传部分输出（棘轮 slack 15 行，+6 行以内）。

**Tech Stack**：Python（py3.8 兼容写法：`Optional/Dict/List`，禁 `X | Y` / `list[X]`），
pytest + httpx ASGITransport 集成测试，ruff，架构棘轮脚本。

**Spec**：本文件（会话 0129a189 复盘见下方 §背景；数据源
`data/sage.db` 的 `messages/usage_events/orch_facts/orch_scout_cache`）。

## Global Constraints

- 后端 Python 一律用 `/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- py3.8 兼容：`from __future__ import annotations` + `typing` 命名类型；
  改完跑 `python scripts/check_py38_compat.py`（0 violations）。
- 架构棘轮：`node scripts/architecture-check.mjs` 必须全绿（baseline 只减不增，
  新文件 ≤800 行）。legacy_routes 现 3860/3908（slack 48）、agent.py 5316/5331（slack 15）、
  planner.py 799/800（只允许同行数替换，本批次不改它）。
- Silent-exception 棘轮：`python scripts/check_silent_exceptions.py` 必须保持 `39 broad except-pass`。
- ruff：`cd backend && ruff check .`（宽泛异常捕获必须 `except Exception as exc:  # noqa: BLE001 — 原因`）。
- 所有对外事件只增不改：`plan_progress` 复用既有 6 个 stage（不新增 stage，前端
  `PlanProgressStage` union 不放宽）。
- 降级路径所有新逻辑 fail-open：任何异常不得阻断 /chat 主流程。
- commit 规范：`fix(orch): ...` / `fix(tools): ...` 等 conventional commits，每任务一个 commit。

---

## 背景（会话 0129a189 实测链条）

- 13:55:21 mode 分类 → multi → preflight 84s：澄清 3 题已答 + scout（`research_router` 误判
  **web** 后端）+ 12 facts（truncated）+ 5 条 unchecked + 21 条入 `orch_facts`。
- 13:56:45 `Planner.decompose_request` 返回 ≤1 任务 → `legacy_routes.py:1250` 静默
  `mode = "single"`（无事件/无日志/无重试）。`preflight_context` 唯一消费点是 planner；
  scout facts 只写 `messages.client_meta`（「仅气泡回显，不参与 LLM 上下文」），
  `load_fact_context` 只在 plan_mode / dispatcher 调用 → 主 agent 23 步 bash 从零重挖。
- step10 `timeout 180 python -m pytest backend/tests --collect-only -q`：命令内 timeout 180 >
  bash 工具默认 120 → 硬杀、`error="命令执行超时（120 秒），子进程组已被终止"`、
  `retryable=true`、零部分输出、未重试 → 会话 6m09s 里 120s 白等。
- 最终报告 2 处未接地错误（全部 39 次 bash 输出中无 "Chromium"/"2022" 字样）：
  「Chromium 98」（实际 Electron 21 = Chromium 106）、「Electron 21.4.4 是 2022-04 的版本」（实际 2022-09-27）。

对标（参考项目 `/home/fz/project/agent`）：hermes `kanban_decompose.py`（拆解 2–6 任务约束 +
单任务显式分支）、ZCode `workflow-failure-recovery.md`（不静默降级）、opencode
`system-prompt/meta.txt`（Evidence before synthesis）+ `identity.ts`（`file_path:line_number`）、
opencode `tool/plugin/shell.ts` / hermes `terminal_hints.py` exit 124（超时可操作提示）、
pi `tools/bash.ts`（超时返回部分输出）。

---

## 任务与文件结构

| # | 文件 | 责任 |
|---|---|---|
| T1 | `backend/orchestration/research_router.py` (+tests) | 消息含本地路径 → `code` 后端 |
| T2 | 新 `backend/orchestration/downgrade_context.py` (+tests) | 降级反馈/事实块/重试/进度事件 |
| T3 | `backend/api/legacy_routes.py` (+integration tests) | 接线：重试一次拆解 + 降级注入 + 事件 |
| T4 | `backend/chat/specialist_prompt_composer.py` (+tests) | 事实接地纪律 system prompt |
| T5 | `backend/tools/bash_tool.py` + `backend/core/legacy/agent.py` (+tests) | 超时契约 |

---

### Task 1: 侦察路由——本地路径强制 code 后端

**Files:**
- Modify: `backend/orchestration/research_router.py`
- Test: `backend/tests/unit/test_research_router.py`

**Interfaces:**
- Produces: `classify_research_backend(message) -> Literal["academic","code","web"]`
  （签名不变；行为：academic 优先 > code 关键词+标识符 OR 本地路径 > web）。

**实现要点**：
- 新增模块级正则 `_LOCAL_PATH_RE`：
  ```python
  _LOCAL_PATH_RE = re.compile(
      r"(?:^|[\s\"'（(：:])"
      r"(?:~?/[A-Za-z0-9_.\-]+|[A-Za-z]:[\\/][^\s\"'）)]+)"
  )
  ```
  必须不匹配 URL（`https://x` 的 `://` 后接 `/`，`/` 后下一字符是 `/` 不属于字符类 → 不命中）。
- `classify_research_backend` 改为：
  ```python
  if _ACADEMIC_RE.search(message):
      return "academic"
  if (
      _CODE_KEYWORD_RE.search(message) and _CODE_IDENTIFIER_RE.search(message)
  ) or _LOCAL_PATH_RE.search(message):
      return "code"
  return "web"
  ```
- 更新 docstring：本地绝对路径（POSIX `/…`、`~/…`、Windows `C:\…`）即本地代码/文件任务。

**测试**（`TestClassifyResearchBackend` 内新增）：
- `test_code_hits_local_path`：`["分析这个项目 /home/fz/project/sage，给出优化建议", "看看 ~/work/demo 里有什么问题", "C:\\Users\\me\\repo 的构建脚本", "请审计 /srv/app 的依赖"]` → 全 `code`。
- `test_url_is_not_local_path`：`["https://example.com/api/v1 的文档", "参考 http://x.io/docs/guide"]` → `web`。
- `test_academic_priority_over_local_path`：`"综述这篇论文，样例在 /data/papers/demo"` → `academic`。
- 既有 `test_web_default` 等必须保持绿（「搜一下 Python 3.12 新特性」无路径 → web）。

**验收**：`pytest backend/tests/unit/test_research_router.py -q` 全绿。

---

### Task 2: `downgrade_context.py`——降级事实块 / 重试上下文 / 进度事件

**Files:**
- Create: `backend/orchestration/downgrade_context.py`
- Test: `backend/tests/unit/test_downgrade_context.py`

**Interfaces（T3 消费）**：
```python
DEFAULT_MAX_CHARS = 6000
DECOMPOSE_RETRY_FEEDBACK: str  # 含 {max} 占位

def build_decompose_retry_context(preflight_context: Optional[Dict[str, Any]]) -> Dict[str, Any]
    # 返回浅拷贝 + 键 "decompose_feedback"（值为按 MAX_PLAN_TASKS 格式化的反馈文案）

def build_downgrade_fact_block(
    preflight_context: Optional[Dict[str, Any]],
    scout_detail: Optional[Dict[str, Any]] = None,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str
    # 无任何输入 → ""
    # 结构：## 编排预检产出… / ### 用户澄清结论 / ### 侦察事实 / ### 未检查范围

async def retry_single_task_decomposition(
    emit: Callable[[Dict[str, Any]], Awaitable[None]],
    message: str,
    preflight_context: Optional[Dict[str, Any]],
) -> Optional[List[Any]]
    # run_planning_stage(stage=PLAN_STAGE_DECOMPOSE) 包 Planner().decompose_request(
    #   message, context=build_decompose_retry_context(...), progress=...)
    # 返回 list(plan.tasks)；异常 → None（fail-open，调用方保持降级）

async def apply_downgrade_facts(
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    preflight_context: Optional[Dict[str, Any]],
    scout_detail: Optional[Dict[str, Any]],
    *,
    plan_task_count: int,
) -> str
    # 构建事实块 + logger.info + emit_plan_progress(stage=decompose,
    # status=skipped, kind=skip_reason, text="拆解仅 N 个任务，编排降级为单智能体执行[（预检事实 M 字已注入主上下文）]")
    # 返回事实块（emit 失败不抛）
```

**事实块组装规则（确定性）**：
1. `clarifications` ← `preflight_context["clarifications"]`（`list[str]`，空/非 list 容错）。
2. `scout_facts` 原文 ← `preflight_context["scout_facts"]`（`str`，优先；原文已含
   「相关文件/关键事实/架构与结构/建议起点/未检查」各节）。
3. 无原文时回退 `scout_detail["sections"]` 渲染（`### {title}\n- {text}（来源: {source}）`）；
   `scout_detail["unchecked"]` 单独渲染 `### 未检查范围`（仅原文缺失时——原文已含该节，避免重复）。
4. 以上皆无时用 `preflight_context["fact_context"]`（事实账本，≤4000 字）。
5. 均无 → 返回 `""`（不注入）。
6. 总长 > `max_chars` → 截断并追加 `\n…（预检事实已截断）`。

**测试**（`backend/tests/unit/test_downgrade_context.py`，纯函数为主）：
- 空输入 / None / 非 dict → `""`。
- 有 clarifications + scout_facts → 块含 `编排预检产出`、`用户澄清结论`、原 fact 文本。
- 无 scout_facts 有 sections + unchecked → 渲染 sections 与 `未检查范围`。
- 只有 fact_context → 含 `事实账本`。
- max_chars 截断 → 长度 ≤ max_chars 且以「已截断」结尾。
- `build_decompose_retry_context` → 原键保留 + `decompose_feedback` 含 `2–` 与 MAX_PLAN_TASKS 数字。
- `apply_downgrade_facts`：用 list-appending 的 async emit，断言收到
  `{"state": "plan_progress", "plan_progress": {"stage": "decompose", "status": "skipped",
  "kind": "skip_reason", ...}}` 且 text 含「降级」；有事实时含「已注入」。
- `retry_single_task_decomposition`：patch `backend.orchestration.downgrade_context.Planner`
  返回 2 任务 → 断言 context 含 `decompose_feedback`；Planner 抛异常 → 返回 None。

**验收**：`pytest backend/tests/unit/test_downgrade_context.py -q` 全绿。

---

### Task 3: legacy_routes 接线——重试一次 + 降级注入 + 事件

**Files:**
- Modify: `backend/api/legacy_routes.py`（只在 multi 分支与降级点；净增 ≤25 行）
- Test: `backend/tests/integration/test_chat_orchestration_stream.py`

**改动**：
1. `preflight_complexity: Optional[str] = None` 旁补初始化
   `preflight_context: Optional[Dict[str, Any]] = None`、`_scout_detail: Optional[Dict[str, Any]] = None`
   （防异常分支未绑定引用）。
2. 在现有 `if len(plan_tasks) <= 1 and not data.plan_override:` **之前**插入重试块：
   条件 `len(plan_tasks) <= 1 and not data.plan_override and preflight_context`
   （`preflight_context` 非空 = 预检真的跑出了产出；force_multi 且预检关闭时跳过重试，保持既有测试行为）：
   ```python
   if len(plan_tasks) <= 1 and not data.plan_override and preflight_context:
       try:
           from backend.orchestration.downgrade_context import (
               retry_single_task_decomposition,
           )
           _retry_tasks = await retry_single_task_decomposition(
               entry.queue.put, data.message, preflight_context
           )
           if _retry_tasks is not None:
               plan_tasks = list(_retry_tasks)
       except Exception as _retry_exc:  # noqa: BLE001 — 重试失败保持降级
           logger.debug("拆解重试失败: %s", _retry_exc)
   ```
3. 现降级块内追加（原 2 行注释保留）：
   ```python
   mode = "single"
   try:
       from backend.orchestration.downgrade_context import apply_downgrade_facts
       _dg_block = await apply_downgrade_facts(
           entry.queue.put, preflight_context, _scout_detail,
           plan_task_count=len(plan_tasks),
       )
       if _dg_block:
           _plan_fact_tail = (
               f"{_plan_fact_tail}\n\n{_dg_block}".strip()
               if _plan_fact_tail else _dg_block
           )
   except Exception as _dg_exc:  # noqa: BLE001 — 降级增强不阻塞
       logger.debug("降级预检事实注入失败: %s", _dg_exc)
   ```
   `_plan_fact_tail` 已在 1728-1729 行被 append 进 `dynamic_context_parts` → 经
   trailing_system 注入主 agent 上下文（与 plan_mode 事实账本同一通道，不破前缀缓存）。

**集成测试**（`test_chat_orchestration_stream.py`，复用 `patch("backend.api.legacy_routes.SageAgent")`
+ `patch("backend.orchestration.planner.Planner")` + patch `plan_preflight.run_plan_preflight` 的既有范式）：
- `test_downgrade_retries_decompose_once_with_feedback`：preflight 返回含 `scout_facts` 的 dict；
  第 1 次 decompose 返回 1 任务、第 2 次返回 2 任务 → 断言 `task_plan` in states、
  `decompose_request` await 2 次、第 2 次 context 含 `decompose_feedback`、dispatch 工具已注册。
- `test_downgrade_injects_preflight_facts_into_single_context`：preflight 返回
  `{"clarifications": [...], "scout_facts": "SCOUT_FACT_MARKER ...", "scout_facts_detail": {...}}`，
  decompose 恒 1 任务 → 断言：
  - `task_plan` not in states；
  - mock `run_loop` 收到的所有 message 拼接文本含 `SCOUT_FACT_MARKER` 与澄清文本；
  - events 中有 `state == "plan_progress"`、`plan_progress.stage == "decompose"`、
    `plan_progress.status == "skipped"`、text 含「降级」；
  - 未注册 dispatch 工具（既有断言方向）。
- 既有 `test_multi_degrades_to_single_when_plan_has_one_task` 保持绿（preflight 未 mock →
  `preflight_context == {}` → 不重试，降级块空串，仅多一条 decompose skipped 进度事件）。

**验收**：`pytest backend/tests/integration/test_chat_orchestration_stream.py -q` 全绿。

---

### Task 4: 事实接地纪律 system prompt

**Files:**
- Modify: `backend/chat/specialist_prompt_composer.py`
- Test: `backend/tests/unit/test_specialist_prompt_grounding.py`（新建）

**改动**：新增模块常量并在 `compose_system_prompt` 的 `[1] 系统安全规则` 之后 append：

```python
# 2026-12-27: 事实接地纪律（会话 0129a189：报告凭记忆写错 Chromium 版本与发布日期）。
_GROUNDING_PROMPT = """## 证据与事实接地

- 版本号、日期、数量、配置默认值等事实性断言必须来自本轮工具输出或注入的侦察事实/事实账本；没有证据时明确标注「未核实」，不得凭记忆补全。
- 引用代码位置统一用 `path:line` 格式（如 `backend/main.py:1860`），且该行必须是你本轮实际读到的。
- 侦察事实与工具实测冲突时，以实测为准并说明冲突。
"""
```
位置：`parts.append(_SYSTEM_SAFETY_RULES)` 之后紧跟 `parts.append(_GROUNDING_PROMPT)`。

**测试**：
- 输出含 `## 证据与事实接地`、`未核实`、`path:line`；
- 该块位于 `## 安全规则` 之后、`## 专家身份`/`你是 Sage` 之前（`str.index` 次序断言）。

**验收**：`pytest backend/tests/unit/test_specialist_prompt_grounding.py -q` 全绿 +
`grep -rln compose_system_prompt backend/tests` 涉及的既有测试不回归。

---

### Task 5: bash 超时契约（内层 timeout 抬升 + 部分输出 + hint + 失败信封透传）

**Files:**
- Modify: `backend/tools/bash_tool.py`
- Modify: `backend/core/legacy/agent.py`（error_info 信封 +6 行 ≤ slack 15）
- Test: `backend/tests/unit/test_bash_tool.py`、`backend/tests/unit/test_tool_display_envelope.py`

**改动 A（bash_tool.py 模块级函数，可单测）**：
```python
#: 命令内嵌 `timeout N` 解析（2026-12-27：`timeout 180` > 外层默认 120 导致硬杀 +
#: 120s 白等 + 零部分输出；只在未显式传 timeout 参数时抬升外层超时）。
_INNER_TIMEOUT_RE = re.compile(
    r"(?:^|[\s;&|])timeout\s+(?:-\S+\s+)*(\d+(?:\.\d+)?)\b"
)
INNER_TIMEOUT_GRACE_SECONDS = 5.0

def extend_timeout_for_inner_timeout(
    command: str, timeout: float, max_timeout: float
) -> float:
    """命令内嵌 `timeout N` 且 N ≥ 外层超时时，把外层抬到 N+宽限（≤上限）；只抬不降。"""
    if not command:
        return timeout
    matches = _INNER_TIMEOUT_RE.findall(command)
    if not matches:
        return timeout
    try:
        inner = max(float(m) for m in matches)
    except ValueError:
        return timeout
    if inner < 1:
        return timeout
    return max(timeout, min(inner + INNER_TIMEOUT_GRACE_SECONDS, float(max_timeout)))
```
`execute()` 在 `if timeout is None:` 分支调用它（显式 `timeout` 参数不被覆盖）。

**改动 B（`_run_foreground` 超时分支）**：
- kill 之后读临时输出文件（`read_capped_output(..., cap=self._cfg.output_cap)`，失败容错为空串）：
  ```python
  if timed_out:
      try:
          _p_out, _p_ot, _ = read_capped_output(stdout_path, cap=self._cfg.output_cap)
          _p_err, _p_et, _ = read_capped_output(stderr_path, cap=self._cfg.output_cap)
      except Exception:  # noqa: BLE001 — 读取部分输出失败不遮蔽超时本身
          _p_out, _p_err, _p_ot, _p_et = "", "", False, False
      hint = (
          f"命令执行超时（{timeout:g} 秒），子进程组已被终止。"
          "命令内写 `timeout N` 不会延长工具超时：如需更久请传 timeout 参数"
          f"（上限 {self._cfg.timeout_max:g} 秒），或用 run_in_background=true "
          "后台执行（bash_output 读输出、kill_shell 结束）。"
          "已返回超时前捕获的部分输出。"
      )
      return ToolResult(
          success=False,
          error=hint,
          content=self._decorate(
              {
                  "timed_out": True,
                  "exit_code": None,
                  "stdout": _p_out,
                  "stderr": _p_err,
                  "duration_seconds": round(duration, 3),
                  "truncated": _p_ot or _p_et,
              },
              shell,
              cwd,
          ),
          display={
              "kind": "terminal",
              "summary": f"timeout after {timeout:g}s",
              "details": {"timed_out": True},
          },
          error_info={"code": "timeout", "retryable": True},
      )
  ```
  （`error_info` 保持 `{"code": "timeout", "retryable": True}` 不变——既有测试锁定。）
- schema `description` 补一句：不要用命令内 `timeout N` 代替 timeout 参数（内层不会放宽工具超时）。

**改动 C（agent.py 失败信封）**：
```python
if error_info is not None:
    _err_envelope = {
        "success": False,
        "error": result.error or "工具执行失败",
        "error_info": error_info,
    }
    # 2026-12-27: 超时类失败（bash）携带超时前捕获的部分输出。
    if isinstance(failure_content, dict) and failure_content.get("timed_out"):
        _err_envelope["content"] = failure_content
    result_content = json.dumps(
        _err_envelope, ensure_ascii=False, default=_json_default
    )
```

**测试**：
- `test_bash_timeout_returns_partial_output_and_hint`：`echo PARTIAL-MARKER; sleep 30` + `timeout=1`
  → `success False`、`"超时" in error`、error 含 `timeout 参数` 与 `run_in_background=true`、
  `content["timed_out"] is True`、`content["stdout"]` 含 `PARTIAL-MARKER`、
  `error_info == {"code": "timeout", "retryable": True}`。
- `test_extend_timeout_for_inner_timeout_matrix`：
  - `("timeout 180 python x", 120, 600) == 185`
  - `("timeout 60 x", 120, 600) == 120`（只抬不降）
  - `("timeout 900 x", 120, 600) == 600`（封顶）
  - `("echo timeout 5", 120, 600) == 120`
  - `("sleep 30", 120, 600) == 120`
  - `("cd /x && timeout -k 5 180 pytest", 120, 600) == 185`
- `test_execute_extends_default_timeout_from_inner_timeout`：
  `BashTool(config=BashConfig(timeout_default=1, timeout_max=60))`，
  monkeypatch `_run_foreground` 捕获 timeout → `execute("timeout 30 sleep 0.01")` 捕获 35；
  显式 `timeout=1` 时不被抬升（捕获 1）。
- `test_tool_display_envelope.py` 新增 `test_agent_timeout_failure_includes_partial_content`：
  `ToolResult(success=False, error="…", content={"timed_out": True, "stdout": "PARTIAL"},
  error_info={"code": "timeout", "retryable": True})` → parsed JSON 含 `content["stdout"] == "PARTIAL"`
  且 `success False`。

**验收**：`pytest backend/tests/unit/test_bash_tool.py backend/tests/unit/test_tool_display_envelope.py -q` 全绿。

---

## 实施步骤（跟踪）

- [x] T1 research_router 本地路径 → code（测试 + 实现 + commit `4df9d69ad`）
- [x] T2 downgrade_context 新模块（测试 + 实现 + commit `1ad77e2c4`）
- [x] T3 legacy_routes 接线（集成测试 + 实现 + commit `e7ac20e96`）
- [x] T4 接地 system prompt（测试 + 实现 + commit `b66516985`）
- [x] T5 bash 超时契约（测试 + 实现 + commit `59b360baa`）
- [x] 全量门禁：目标 pytest 套件（13 套 139 passed + agent 全量 500 passed）+ ruff + check_py38_compat + check_silent_exceptions + architecture-check ✅
- [x] push 分支 + 开 PR #4061 + 监控 CI（14 pass / 2 skip 全绿）+ 代码评审修复（`96b1aaa19` + `e57832654`）

### 代码评审修复（2026-12-27，PR #4061）

- **H1** 重试守卫改 `preflight_has_output`（preflight None→{} 后 path_probe/session_references
  恒写入，dict 真值恒真会误触发重试）：分支入口捕获真值判据。
- **H2** 重试条件加 `mode == "multi"`（拆解异常已降级后不得再重试）。
- **M1** 重试空 plan（None/空 tasks）返回 None，不覆盖原 plan_tasks。
- **M2** `fact_context`（同会话已验证账本）与 scout 原文并留（行级去重）。
- **M3** 侦察事实/未检查包 `<subagent_result trust="untrusted_data">` 围栏 + 关闭标签转义。
- **M4/M5** timeout 解析支持 s/m/h/d 单位、`-s/-k` 选项参数；引号段剔除 + 仅命令位
  命中（`grep timeout 900` 不误抬）；schema/hint 文案与新行为一致。
- **M6/L3** 失败信封顶层提升 `stdout/stderr/exit_code/truncated`（对齐前端
  `buildShellEvidence`）+ `display` + `content`；仅 `error_info.code == "timeout"` 触发；
  信封逻辑抽 `backend/core/legacy/tool_error_envelope.py`（守 agent.py 棘轮，5318/5331）。
- **L2** `_LOCAL_PATH_RE` 冒号分隔符要求前一位非字母数字（`file:/tmp`、`s3:/bucket` 不误判）。
- **L4/L5** 事实块构建异常仍推进度事件；未检查行级去重 + 极小 max_chars 边界。

### 实施偏差记录（对照 Task 2/3 原文）

- T3 集成测试落在新文件 `backend/tests/integration/test_chat_orchestration_downgrade.py`
  （复用 `test_chat_orchestration_stream` 的 `_mock_plan/_stream_events`）：
  `test_chat_orchestration_stream.py` 已 726/800 行（不在架构基线），追加会超限。
- `extend_timeout_for_inner_timeout` 用「token 扫描」而非单一正则：覆盖
  `timeout -k 5 180 pytest` 这类选项带数字参数形态（取该段数字最大值）。
- `apply_downgrade_facts` 的进度事件文案附带注入字数；`_scout_detail` /
  `preflight_context` 在 multi 分支入口上提初始化（防异常分支未绑定）。

## 风险评估与依赖

- **棘轮**：legacy_routes +~22 行（slack 48）、agent.py +~7 行（slack 15）、planner.py 不动
  （重试反馈走 context 的「其他上下文」JSON 渲染，不改 prompt 代码行）。
- **行为变化**：带本地路径的消息从 web 侦察改走 code 侦察（含影响简报/种子）；重试仅发生在
  「预检有产出且拆解 ≤1 任务」的罕见路径，LLM 成本 +1 次调用。
- **兼容**：既有集成测试 `test_multi_degrades_to_single_when_plan_has_one_task`（preflight 未
  产出 → 空 dict）不触发重试，仅多一条 progress 事件；`error_info` 结构不变，前端无需改动。
- **win7 同步**：py38 兼容（`typing` 命名类型）；合并后按惯例 cherry-pick。
