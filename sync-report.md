# win7 auto-sync 报告

- 时间：2027-01-02T00:53:14
- source：`origin/main` @ `2ba45a9f5`
- target：`origin/release/win7` @ `290385ef1`
- 分支：`sync/win7-main`
- 待并入 commits：**34**
- 状态：**CONFLICT（5 个文件需人工处理）**

## 自动取 ours 的 D 类冲突（发布/打包冻结件）
- `package-lock.json`

## 需人工处理的冲突

| 文件 | 类别 | 建议 |
|------|------|------|
| `.github/workflows/release.yml` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `CHANGELOG.md` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `architecture-baseline.json` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |
| `backend/api/autonomous_goals_router.py` | B | 垫片：优先改 backend/compat/win7，不要改业务文件 |
| `scripts/generate-release-notes.mjs` | A | 直通：通常是双方都改了同一行，按 main 语义为底、win7 增量嫁接 |

处理步骤：`git checkout sync/win7-main` → 解决冲突 → `python scripts/py38_compat_rewrite.py backend packages/sage-core` → `python scripts/check_py38_compat.py` → 提交。


> 由 `scripts/win7/auto_sync.py` 生成。合并后请跑完整 pytest / vitest，并与 `docs/win7-sync/parity.md` 中的宿主环境性失败清单对照。