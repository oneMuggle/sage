# 深调研任务持久化 + 断点续跑（P2-5）

> 2026-12-12 · 第三轮四维对标 P2 体验批（第 5 批，收官）
> 对标：opencode durable execution claim（session 级 claim + lease +
> `resume_attempts` 预算，"每次启动最多续跑一次"）+ job outbox 持久化。

## 背景与目标

sage 的**深调研**（plan preflight 的 scout_deep 与 wiki `/deep-research`
端点）调用 `backend/wiki/deep_research.py`，四个阶段（检索词生成 → 网络
搜索 → LLM 综合 → 可选 ingest）**全部状态只在内存 `ResearchTask` 上**：
120s 超时（scout_deep）或进程重启后前功尽弃，下次重跑重新付检索与 LLM
综合的 token/时间成本。

目标（对标 opencode）：

1. **持久任务 + 检查点**：每次深调研落 `wiki_research_jobs`，
   每完成一个阶段写检查点（检索词 / 搜索结果 / 综合报告）；
2. **独占认领 + lease**：`claim_running` + `lease_expires_at` 原子认领，
   进程崩溃遗留的 running 任务 lease 过期后可被接管（重启接管时标记
   interrupted，保留检查点）；
3. **resume 预算**：`resume_attempts` 每次认领 +1，超过上限
   （默认 2）不再续跑，改起新任务 —— 防"毒任务"无限重试烧钱；
4. **断点续跑**：`deep_research` 检测 task 上已有阶段产物时**跳过**
   对应阶段（已有检索结果 → 不再重新搜索/综合）；超时/取消 →
   `interrupted`（检查点保留），下一次同主题调用自动续跑。

## 技术方案

### 后端

- 迁移 **v46** `wiki_research_jobs`：
  `job_id PK, topic, project_root, status(queued/running/done/error/
  interrupted), checkpoint_json, resume_attempts int 默认 0,
  claim_running int 默认 0, claimed_at, lease_expires_at, error_json,
  created_at/updated_at(int ms)`；索引 (topic, project_root, status)。
- 新模块 `backend/wiki/research_jobs.py`：
  - `ResearchJob` dataclass + `ResearchJobRepository`（`_SQLITE_LOCK` +
    `get_database` 风格，与 agent_delivery_repo 一致）：
    `create` / `get` / `find_resumable(topic, root, max_attempts)` /
    `claim(job_id, lease_s)`（UPDATE 原子认领，increments
    resume_attempts）/ `save_checkpoint` / `mark_done` /
    `mark_error` / `mark_interrupted` / `sweep_stale_running(now)`
    （lease 过期 running → interrupted）。`topic`+`project_root` 以
    `realpath` 归一化，两处入口（scout_deep / wiki 端点）可跨入口续跑。
  - `ResearchJobBusyError`：**同主题已有任务且认领失败（lease 未过期，
    并发执行中）**时抛出 —— 调用方跳过本次执行（不重复烧 token），
    与「仓储异常 → fail-open 无 job 直跑」区分开。
  - `prepare_research_run(topic, root, max_attempts)`：找可续跑任务并
    认领；无可续跑 → 建新任务并认领；仓储异常返回 None（fail-open）；
    并发持有抛 `ResearchJobBusyError`。
  - `restore_task_state(task, checkpoint)` / `task_to_checkpoint(task)`
    （queries / web_results / synthesis / saved_path 序列化；综合报告
    超 64KiB 时打 `synthesis_truncated` 标记，续跑端**不恢复**截断稿，
    重新综合以保证返回全文）。
  - `finish_research_run(job_id, task)`：done → mark_done（含终态
    检查点）；error → mark_error（终态失败不续跑）；其他未知状态 →
    mark_interrupted（检查点保留）。
- `backend/wiki/deep_research.py`：四阶段"已有产物则跳过"（ingest 在
  `saved_path` 已存在时跳过，防重复 wiki 页）；新增
  `on_checkpoint: Optional[Callable[..., Any]]`，检索词 / 搜索结果 /
  综合 / ingest 每阶段完成后回调（回调异常只记 debug）。
- `backend/orchestration/scout_deep.py`：LLM 配置校验后
  `prepare_research_run` → 恢复检查点 → `deep_research(on_checkpoint=...)`；
  `ResearchJobBusyError` → 空报告跳过；`asyncio.CancelledError`
  （120s 超时/取消）→ `mark_interrupted` 后 re-raise；error 任务 →
  `finish_research_run` 记终态。
- `backend/api/wiki_routes.py`：deep-research 端点同一生命周期
  （响应形状不变；auto_ingest 续跑时仅综合后阶段执行）；并发持有 →
  HTTP 409「同一主题的深调研正在进行中」；配置解析也纳入 try（认领后
  任何异常都会收口，不遗留 running 租约）。

## 实施步骤

- [x] 步骤 1：v46 迁移 + `research_jobs.py`（repo/prepare/serialize）+ 单测
- [x] 步骤 2：`deep_research` 阶段跳过 + on_checkpoint + 单测
- [x] 步骤 3：scout_deep / wiki_routes 接线（claim/预算/interrupted）
- [x] 步骤 4：定向测试 + ruff/py38（py3.8 解释器）/架构门禁
- [x] 步骤 5：评审代理 + 修复（1 HIGH + 4 MEDIUM + 6 LOW 全修：
      并发 Busy 信号、截断综合不恢复、ingest 检查点、接线测试补齐、
      配置步骤纳入 try、root 归一化、score=0 保留、死代码清理）
- [ ] 步骤 6：main PR → CI → 合并；release/win7 cherry-pick 同步

## 风险评估与依赖

- 全部 fail-open：调度/repo 异常 → 退回无 job 的原有直跑路径，
  绝不阻塞深调研本身。
- 并发：同一 topic+root 已有任务且被持有（lease 未过期）时，
  scout_deep 返回空报告跳过（不重复烧 token）、wiki 端点返回
  409。**已知局限**：两个全新 topic 的请求同时到达时仍会各自建任务
  并都执行（无部分唯一索引）；桌面端单用户量级可接受。
- 检查点 JSON 上限（搜索 ≤50 条 × 摘要 160 字符；综合报告 ≤64KiB，
  超出打 `synthesis_truncated` 标记、续跑不恢复该截断稿 → 重新综合，
  保证返回全文）；ingest 成功即落 `saved_path` 检查点，续跑不重复
  ingest。
- 终止态（done/error/预算耗尽）行永久留存、无 TTL 清理 —— 桌面端
  量级可接受，后续如需可加裁剪任务。
- 迁移编号随并发批次可能漂移（P1-1 教训）：提交前以 origin/main 最新
  迁移号为准。
- 依赖：R9 迁移框架、`_SQLITE_LOCK` 仓储范式、scout_deep 现有超时/降级。
