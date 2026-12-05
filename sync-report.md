# win7 auto-sync 报告

- 时间：2026-12-05T15:35:14
- source：`origin/main` @ `dbc64b895`
- target：`origin/release/win7` @ `a04b64198`
- 分支：`sync/win7-main`
- 待并入 commits：**95**
- 状态：**CONFLICT（51 个文件需人工处理）**

## 自动取 ours 的 D 类冲突（发布/打包冻结件）
- `backend/requirements.txt`
- `package-lock.json`
- `package.json`

## 需人工处理的冲突

| 文件 | 类别 | 建议 |
|------|------|------|
| `.github/dependency-audit-policy.json` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `.github/workflows/generate-release-notes.yml` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `CHANGELOG.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `architecture-baseline.json` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/api/chat_session_lifecycle.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/orch_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/orchestration_plans_router.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/presentation_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/scheduled_router.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/domain/off_peak.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/literature/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/literature/verifiers/adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/main.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/memory/episodic.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/memory/manager.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/model_catalog/context.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/orchestration/lane_recovery.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/orchestration/subagent_runner.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/research_ideation/agent.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_ideation/models.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_ideation/store.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/feasibility_report.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/models.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/patterns.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/state_machine.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/store.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/topic_selection.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/scheduler/evolution.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/scheduler/evolution_log.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/ppt_master_adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/ppt_master_roundtrip.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/presentation_service.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/api/test_goal_notifications_route.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/presentation/test_ppt_master_adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/presentation/test_ppt_master_real_smoke.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_browser_login_parallel.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_chat_dispatcher.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_memory_manager.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tools/registry.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-11-30_academic-research-optimization.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-02_memory-evolution-contract.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/user-manual/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/commandRoutes/index.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/ipc-manifest.json` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/schedulerNotifications.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/update/featureFlag.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/update/providers/github.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `scripts/backend.spec` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/features/research-workspace/stages/WritingStage.tsx` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |

处理步骤：`git checkout sync/win7-main` → 解决冲突 → `python scripts/py38_compat_rewrite.py backend packages/sage-core` → `python scripts/check_py38_compat.py` → 提交。


> 由 `scripts/win7/auto_sync.py` 生成。合并后请跑完整 pytest / vitest，并与 `docs/win7-sync/parity.md` 中的宿主环境性失败清单对照。