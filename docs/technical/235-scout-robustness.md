# 侦察稳健性：scout 模型路由 + 缓存隐私 scope + 零事实回退 + 未检查负证据下沉

> 2026-12-18 · 第五轮对标（round5）剩余 P2 建议（预研侦察缺口）。

## 1. 背景

lite scout（plan_preflight 的事实侦察子代理）有四处稳健性缺口：

1. `scout_client = build_utility_llm_client() or client` 不传 `task_type` →
   模型目录自动路由（`routing.mode == "auto"`）对 scout 完全不生效；
2. 侦察缓存键仅 `goal + 工作区指纹`，不含会话身份 → 同 goal 的不同会话互相
   命中缓存（侦察事实可能来自会话个性化记忆，存在串扰）；
3. code 后端专属 scout prompt 零事实时不重试（web + complex 已有 deep 升级）；
4. scout 结构化输出只有正向小节，无「未检查 / 无法核实」
   （UNKNOWN_NOT_CHECKED）负证据，前端也无展示位。

## 2. 实现

### 2.1 scout 模型路由（`llm_factory.py` / `routing_overlay.py` / `plan_preflight.py`）

- `apply_auto_routing_overlay` 拆至独立模块 `routing_overlay.py`（`llm_factory`
  顶层同名 re-export；依赖经 `llm_factory` 模块属性延迟读取，既有 monkeypatch
  注入点不变）—— 保持 `llm_factory.py` 在 800 行棘轮内（793 行）。

- `apply_auto_routing_overlay(cfg, task_type=None, session_id=None, profile_model=None,
required_capabilities=None)`：仅当 `required_capabilities` 非空时才把该键传入
  `resolve_routed_chat_model`（未声明路径的调用参数与旧契约逐字一致）。
- `build_utility_llm_client(task_type=None, required_capabilities=None)` 透传。
- `run_plan_preflight`：
  `scout_client = build_utility_llm_client(task_type="analysis",
required_capabilities=["tool_use"]) or client` —— auto 路由下按 `analysis`
  （powerful 档位）选模型，并要求候选模型声明 `tool_use` 能力（侦察需要工具
  调用）；无任何匹配时 RoutingEngine 抛 `ValueError` 被 `resolve_routed_chat_model`
  fail-safe 吞掉 → 保持默认模型（既有行为不变）。manual 模式无叠加。

### 2.2 缓存隐私 scope（`scout_cache.py` / `plan_preflight.py`）

- `compute_cache_key(goal, fingerprint="", scope="")`：`scope` 非空时拼入
  sha256 材料（`normalized\x00fingerprint\x00scope`）；`scope` 为空串与旧键
  逐字一致（向后兼容）。
- `ScoutCacheService.get(goal, fingerprint="", scope="")` 与
  `put(goal, scope, payload, fingerprint)` 对称使用传入 scope 进键（put 的
  scope 同时是 DB 记录列）。
- `_scout` 统一 `cache_scope = session_id or "global"` 传给 get/put ——
  有会话按会话隔离，无会话落全局桶；旧缓存行（旧键）自然失效（缓存是优化
  非正确性依赖）。

### 2.3 code 零事实回退 explore（`plan_preflight.py`）

- code 后端 `run_planning_stage` 返回空 facts 时，再用**通用 explore scout**
  （`_SCOUT_SYSTEM_PROMPT` + 结构化模板，不带 code 专属 prompt、不带仓库
  种子，`explore_kwargs` 仅含 `max_iterations/fallback_client/session_id`）
  以同一 stage 重试一次；拿到事实即作为最终 `facts` 并走既有 detail 构建；
  仍空则保留原空结果。web 后端零事实仍走既有 `should_escalate_to_deep`
  升级判断（medium 不升级；仅 web+complex 升级 deep）。

### 2.4 未检查负证据下沉（`research_router.py` / `scout_facts.py` / 前端）

- `SCOUT_STRUCTURED_OUTPUT_TEMPLATE` 末尾指令前新增可选小节：
  `## 未检查\n- 未能核实或未覆盖的范围（确认无法检查时才写，不要猜测）`。
- `parse_structured_scout`：`_UNCHECKED_TITLES = ("未检查", "未检查范围", "未覆盖")`
  独立收集进 `unchecked: [{text, source}]`（bullet + 来源拆解同 facts），
  **不进入 `sections` / `facts`**；仅有未检查小节时返回空结构
  `{"sections": [], "facts": [], "truncated": False, "unchecked": [...]}`
  （`parse_scout_facts` → []）；无任何已识别小节仍返回 `None`（旧行为不变）；
  `unchecked` 键仅在非空时出现（既有返回形状兼容）。影响简报边界跳过优先序不变。
- `to_detail`：结构化输出含未检查小节时附 `unchecked`；
  `build_client_meta_json` 允许仅 `unchecked`（或 impact_brief/impact_seed）
  的 detail 落库。
- 前端：
  - `chatAndEventTypes.ts` `ScoutFactsMeta.unchecked?: ScoutFact[]`；
  - `planProgress.ts` `PlanStageState.unchecked` + `parseUnchecked(detail)`
    （复用 sanitizeFact 白名单校验，上限 60）+ reducer 单调合并（后续缺省
    事件不抹掉已收到的 unchecked）；
  - `FactReconBlock.tsx`：头部 `fact-recon-unchecked-count`（「· N 项未检查」，
    warning 色）+ 展开体 `fact-recon-unchecked` 子块（标题「未检查
    （UNKNOWN_NOT_CHECKED）」+ 逐条正文 + 来源 chip）；实时优先回落落库
    `persistedFacts.unchecked`；early-return 条件纳入 unchecked（仅未检查
    的 detail 也能渲染区块）。

## 3. 测试与门禁

- 后端新增 `backend/tests/unit/test_scout_robustness.py`：缓存键 scope 区分与
  旧键兼容 / 服务层 scope 隔离 / `_scout` 传 scope（会话与 global）/ 路由
  能力透传与 fail-safe / preflight 客户端路由参数 / code 零事实回退 explore
  （首次 code prompt、回退默认人设）/ web 零事实不回退 / 模板含未检查小节 /
  未检查解析隔离与别名 / 仅未检查空事实结构 / `to_detail` 缺省省略 /
  `client_meta` 允许仅未检查。
- 既有测试同步：`test_scout_cache_fingerprint.py`（get 带 scope）、
  `test_plan_preflight.py` / `test_impact_brief_wiring.py` /
  `test_plan_preflight_progress.py`（工厂 stub 接受 `required_capabilities`）。
- 前端：`planProgress.test.ts` +3（parseUnchecked/reducer/非 scout 忽略）、
  `chatStreamStore.planProgress.test.ts` +1（unchecked 单调保留）、
  `FactReconBlock.test.tsx` +3（落库渲染/实时渲染/仅未检查仍渲染）。
- 本地门禁：定向 pytest 171 + 12 passed、ruff check backend/ 通过、
  import-linter 契约 KEPT、py38 兼容扫描 0 违规、定向 vitest 60 passed、
  tsc / prettier / architecture-check（baseline：plan_preflight 961 /
  chatAndEventTypes 1288）。
- 审查修复：空的 `## 未检查` 小节不再回退 bullet 解析泄漏标题为正事实；
  explore 回退不读写缓存（`use_cache=False`，避免与 code 路径共用缓存键）；
  回退触发改看解析后的正向事实（仅负证据输出也触发）且超时（`diagnostics.timed_out`）
  不重试防阻塞翻倍；影响简报内嵌套「未检查」子标题被跳过不污染负证据；
  unchecked 去重 + 上限 12；前端同阶段再次 `started` 重置 `elapsedMs`。

## 4. 边界与限制

- 路由 overlay 仅 `routing.mode == "auto"` 生效；能力过滤严格按目录声明
  `tool_use: true`，未声明能力（None）按宽松放行；全部被过滤时 fail-safe
  保持默认模型。
- 缓存隐私隔离以会话为粒度（同会话内同 goal+指纹仍可命中）；旧缓存行失效。
- code 零事实回退仅一次（同 stage 二次 emit，不改 web 的 deep 升级逻辑）。
- 负证据解析仅针对结构化 `## 未检查` 小节；纯 bullet（无 `#` 小节）输出
  不尝试识别未检查项。
