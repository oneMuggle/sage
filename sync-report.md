# win7 auto-sync 报告

- 时间：2026-12-26T22:56:50
- source：`origin/main` @ `d8c2cd897`
- target：`origin/release/win7` @ `69218760d`
- 分支：`sync/win7-main`
- 待并入 commits：**358**
- 状态：**CONFLICT（104 个文件需人工处理）**

## 自动取 ours 的 D 类冲突（发布/打包冻结件）
- `backend/requirements-bundled.txt`
- `backend/requirements-py38.txt`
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
| `backend/adapters/out/memory/adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/adapters/out/tool/inproc_adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/api/chat_session_lifecycle.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/legacy_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/orch_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/orchestration_plans_router.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/presentation_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/api/web_compat_routes.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/chat/grounded_citations.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/cli/console_server.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/cli/web.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/domain/off_peak.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/literature/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/literature/verifiers/adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/main.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/mcp/config.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/memory/episodic.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/memory/extractor.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/memory/manager.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/model_catalog/context.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/orchestration/lane_recovery.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/orchestration/plan_preflight.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `backend/research_ideation/agent.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_ideation/models.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_ideation/store.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_pipeline/integrity_modes.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/feasibility_report.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/models.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/patterns.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/state_machine.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/store.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/research_project/topic_selection.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/scheduler/evolution.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/scheduler/evolution_log.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/_evolution_register.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/permission_gate.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/ppt_master_adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/ppt_master_roundtrip.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/presentation_service.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/question_gate.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/services/usage_tracker.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/integration/test_evolution_trigger_wiring.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/presentation/test_ppt_master_adapter.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/presentation/test_ppt_master_real_smoke.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/test_web_compat_routes.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/cli/test_console_server.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_browser_login_parallel.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_chat_dispatcher.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_evolution_pruning_staleness.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_evolution_registry.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_memory_budget_wiring.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_memory_manager.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_permission_snapshot.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tests/unit/test_plan_preflight_clarify_batch.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tools/agent_tool.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/tools/registry.py` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-11-30_academic-research-optimization.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-02_memory-evolution-contract.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-07_research-falsification-gate.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-07_research-writing-quality.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-08_context-mgmt-p1-10-anchor-ghost.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-08_pipeline-passport-resume.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-08_research-pipeline-agent-bridge.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-09_agent-delivery-ledger.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-09_research-writing-grounding.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-10-fulltext-grounding.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-11-agentic-writing.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/plans/2026-12-12-agentic-review.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/131-attachment-pipeline.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/244-research-capability-matrix.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/254-ask-dock-inline-interactions.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/26-packaging-matrix.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/technical/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `docs/user-manual/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/mediaIpc.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/preload.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/update/featureFlag.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `electron/update/providers/github.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/README.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.1.0.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.1.1.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.1.2.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.2.0.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.3.0.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.4.3-alpha.2.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.4.4-alpha.1.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `release-notes/v0.5.0-beta.1.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `scripts/backend.spec` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `scripts/generate-release-notes.mjs` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/entities/question/__tests__/questionState.test.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/entities/question/questionState.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/shared/api/scheduledClient.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/shared/lib/i18n/locales/en/settingsAndModels.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/shared/lib/i18n/locales/zh/settingsAndModels.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/widgets/question/QuestionDialog.tsx` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/widgets/question/QuestionDock.tsx` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/widgets/question/__tests__/QuestionDialog.test.tsx` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/widgets/question/__tests__/QuestionDock.test.tsx` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `src/widgets/question/index.ts` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |

处理步骤：`git checkout sync/win7-main` → 解决冲突 → `python scripts/py38_compat_rewrite.py backend packages/sage-core` → `python scripts/check_py38_compat.py` → 提交。


> 由 `scripts/win7/auto_sync.py` 生成。合并后请跑完整 pytest / vitest，并与 `docs/win7-sync/parity.md` 中的宿主环境性失败清单对照。