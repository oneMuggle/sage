# 文献调研流水线增强（M1 引用核验 + M3 完整性门禁 + M4 材料护照）

> 分支：`feat/literature-pipeline-enhancement`
> 创建于：2026-11-29
> 状态：M1 / M3 / M4 均已实现并测试通过

## 背景

现有 `backend/literature/verify.py` 已实现 2-of-3 共识核验（Crossref / OpenAlex / Semantic Scholar），但存在三个痛点：

1. **全外网依赖**：内网环境每篇 paper 触发 8s × 3 超时
2. **无缓存**：重复运行每次都发请求
3. **中文文献全 skipped**：CNKI 论文无 DOI/arXiv → 三家 lookup 都返回 None

## 架构决策

**不新建异步子系统**，而是扩展现有 `MetadataLookup` Protocol（同步、基于 `PaperRecord`）。

## M1 引用核验增强

### 已实现

- [x] M1.1 `CitationVerifier` Protocol + `VerificationResult` — `verifiers/base.py`
- [x] M1.2 `LocalCacheStore` + `CachingVerifier` — `verifiers/local_cache.py`
  - SQLite，线程安全（`threading.Lock`），默认 7 天 TTL
  - 缓存键优先级：DOI > arXiv id > 归一化标题+年份
  - 默认路径：`~/.sage/citation_cache.db`（`SAGE_CITATION_CACHE_PATH` 覆盖）
- [x] M1.5 `VerifierRegistry` + `CitationVerificationRouter` — `verifiers/registry.py`
  - YAML 配置可选（缺失回退内置默认）
  - 语言检测：`paper.language` > CJK 比例 > 默认 `"en"`
  - 按环境包装：EXTERNAL → `network_ok=True`，其他 → `network_ok=False`（只读缓存）
- [x] M1.6 `config/citation_verification.yaml` 配置文件
- [x] M1.7 `verify.py` 集成：`verify_run_metadata(lookups=None)` 改用 `_build_lookups()`
  - `default_lookups()` 保留，CLI monkeypatch 不受影响
- [x] M1.3 `AdapterCitationVerifier` — `verifiers/adapter.py`
  - 为 CNKI 等站点生成人工核验 URL（不参与 consensus）
  - `enrich_verdicts_with_adapter_urls` 作为后处理注入 verdict checks
  - `verify_run_metadata` 新增可选参数 `adapter_verifiers`
- [x] M1.8 测试 — `tests/unit/test_literature_verifiers.py`（47 测试全绿）

### 待实现（后续 PR）

- [ ] M1.4 Semantic Scholar 独立工厂（已内置，可跳过）

## M3 完整性门禁

**定位**：`run_gates` 属"导出前门禁"；M3 是门禁之后的**只读跨产物一致性审计**，不重跑流水线，不改动 `GATE_ARTIFACTS` 五件套契约。

### 已实现

- [x] M3.1 `backend/literature/integrity.py` — `IntegrityIssue` / `IntegrityReport`（error/warning 分级）
- [x] M3.2 审计维度
  - 门禁结论（`verification.json`）：未通过 → error；产物损坏 → error
  - claims（`claims.jsonl`）：`unresolved`/`unsupported` → error；`flagged`/`unverified`/`unclear` → warning
  - 元数据（`metadata_verification.json`）：`unverified` → error；`partial`/`skipped` → warning（中文 CNKI 无 DOI 属正常跳过）
  - 引用完整性：claim / evidence / metadata / ledger 引用文献池外 key → error
  - 陈旧账本：supported claim 未入账 → warning
- [x] M3.3 `run_integrity_gate` 写 `integrity_gate.json`（`ok` 仅取决于 error 级）
- [x] M3.4 接入 `_gates()` 末尾（只读审计，不加入 `GATE_ARTIFACTS`）+ CLI `integrity-gate --run`
- [x] M3.5 测试 — `tests/unit/test_literature_integrity.py`（16 测试）

## M4 材料护照（Material Passport）

**定位**：把运行目录打包为可移植、可校验的交付物；独立于流水线 `EXPORT_ARTIFACTS` 契约，由 CLI 按需生成。

### 已实现

- [x] M4.1 `backend/literature/passport.py`
  - `export_passport` → `<run>/export/passport/`（manifest.json + README.md + 已有产物副本）+ 可选 `passport.zip`
  - `manifest.json`：`schema_version` / `generated_at` / 计数 / `integrity` 摘要 / `files[]{path,sha256,bytes}`
  - `README.md`：人类可读摘要（主题、run id、站点、材料计数、门禁结论、文件清单）
- [x] M4.2 `verify_passport` — 按 manifest 校验 sha256，检出缺失/篡改/路径穿越
- [x] M4.3 CLI：`passport --run [--no-zip]` / `verify-passport --path`（退出码 0/1）
- [x] M4.4 测试 — `tests/unit/test_literature_passport.py`（11 测试，含 README 回填哈希回归）

## 关键文件

| 文件 | 职责 |
|------|------|
| `backend/literature/verifiers/base.py` | Protocol + VerificationResult |
| `backend/literature/verifiers/environment.py` | 网络环境检测 |
| `backend/literature/verifiers/local_cache.py` | SQLite 缓存 + CachingVerifier |
| `backend/literature/verifiers/registry.py` | 注册表 + 语言/环境路由 |
| `backend/literature/verify.py` | 集成点（line 348 → `_build_lookups()`） |
| `backend/literature/integrity.py` | M3 跨产物审计 + `integrity_gate.json` |
| `backend/literature/passport.py` | M4 材料护照打包 / 校验 |
| `backend/literature/cli.py` | 新增 `integrity-gate` / `passport` / `verify-passport` 子命令 |
| `backend/literature/pipeline/commands.py` | `_gates()` 末尾接入 `run_integrity_gate` |
| `config/citation_verification.yaml` | 验证器配置 |
| `backend/tests/unit/test_literature_verifiers.py` | M1 测试（47 passed） |
| `backend/tests/unit/test_literature_integrity.py` | M3 测试（16 passed） |
| `backend/tests/unit/test_literature_passport.py` | M4 测试（11 passed） |

## 环境变量

| 变量 | 用途 |
|------|------|
| `SAGE_LITERATURE_NETWORK` | 强制网络环境（`external`/`intranet`/`offline`） |
| `SAGE_CITATION_CACHE_PATH` | 覆盖缓存数据库路径 |
