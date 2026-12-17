"""
Sage 后端测试 - 共享 fixtures
"""

import asyncio
import contextlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio

# feat/sqlite-fast-pragma: 测试期 SQLite fast mode（synchronous=OFF）。
# setup_test_db fixture 的 fsync 开销从 ~280ms 降到 <1ms，让每个测试 setup
# 从 ~311ms 降到 ~33ms（5.1x），全量 4658 个测试从 ~26min 降到 ~5min。
# 仅影响测试，生产 data/sage.db 仍保持 synchronous=FULL（默认值）。
# 必须在第一个 import backend.data.database 之前调用，conftest 加载早于
# fixtures / 测试模块的 import 行为——pytest 保证 conftest 在 collection 前就位。
os.environ.setdefault("SAGE_TEST_FAST_SQLITE", "1")

# feat/ci-orchestration-confirm-hang: 编排确认门控（legacy_routes producer）
# 的用户确认等待默认 600s。multi-mode 集成测试（test_chat_orchestration_
# stream.py 等 5+ 用例）不 confirm，曾各挂满 600s 才走超时取消路径，把 CI
# Backend job 的 Pytest hex 步骤从 ~6min 顶到 ~77min。这里默认 1s：测试
# 秒过超时取消路径；个别用例要验证"等待确认"本身时，用 monkeypatch.
# setenv("SAGE_ORCH_CONFIRM_TIMEOUT", ...) 在用例内覆盖。
os.environ.setdefault("SAGE_ORCH_CONFIRM_TIMEOUT", "1")

# 计划前置 (2026-09-19, plan_preflight): multi 拆解前的澄清+侦察默认关闭，
# 保证存量 multi-mode 集成测试零感知（无 ask_user_question 事件、拆解
# context 不变、无额外 LLM 调用）。preflight 自身的用例在
# tests/unit/test_plan_preflight.py 内用 monkeypatch.setenv 显式开启。
os.environ.setdefault("SAGE_ORCH_PLAN_PREFLIGHT", "0")

# P2-V: 编辑感知验证证据账本收尾闸门默认在测试期关闭（存量 agent run_loop
# 测试零感知）；新用例显式 monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")。
os.environ.setdefault("SAGE_VERIFY_ON_STOP", "0")

# Phase 2: 排除 bench/ 目录（性能基准测试，手动跑，不进 CI）
collect_ignore_glob = ["**/bench/*"]

# 确保项目根目录在 sys.path 中
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


# R91: xdist 同 worker 事件循环兜底。任一测试在 finally 里
# asyncio.set_event_loop(None) 后，同 worker 后续同步测试里 asyncio.Queue()/
# Event() 的构造期 get_event_loop() 直接 RuntimeError（py3.8-3.11 同语义），
# 且炸点随新增测试文件位移（R89 win7 cherry 实证：新增 sources_extractor
# 测试文件改变 loadfile 分桶，test_replan_tool 27 例连爆）。这里保证每个
# 测试开始时主线程有可用 loop；已有 loop（含 pytest-asyncio 管理的）时零
# 操作。自建 loop 留在 policy 里复用，不在 teardown 关闭。
@pytest.fixture(autouse=True)
def _ensure_usable_event_loop():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())


@pytest.fixture(autouse=True)
def _reset_compaction_singletons():
    """H3/H1: 重置 compaction 熔断器与 token 估算校准器。

    模块级单例跨测试用例会积累状态（连续失败计数 / EMA ratio），
    导致无关测试看到意外的 "circuit_breaker_open" 或偏移的 token 估算。

    P1-7: 技能目录冻结窗口与前缀漂移追踪器同样是进程级单例
    （逐会话 LRU），跨用例残留会让"窗口内冻结"类断言读到别的会话的
    窗口 / 漂移基线 —— 同样逐用例重置。

    P2-D: 项目指令冻结窗口同属进程级单例，一并在用后重置。

    P2-R: 全局子代理容量 governor（in_use / run_totals 跨用例累积）逐用例
    重置，防止上一个用例的 per-run 计数影响下一个用例。
    """
    from backend.chat.compaction import circuit_breaker
    from backend.chat.instruction_window import reset_instruction_windows
    from backend.chat.prefix_stability import reset_prefix_stability
    from backend.chat.skill_catalog_window import reset_skill_catalog_windows
    from backend.chat.token_meter import reset_estimators
    from backend.orchestration.subagent_capacity import reset_subagent_governor

    circuit_breaker.reset()
    reset_estimators()
    reset_skill_catalog_windows()
    reset_instruction_windows()
    reset_prefix_stability()
    reset_subagent_governor()
    yield
    circuit_breaker.reset()
    reset_estimators()
    reset_skill_catalog_windows()
    reset_instruction_windows()
    reset_prefix_stability()
    reset_subagent_governor()


@pytest.fixture(autouse=True)
def _allow_http_site_gate_in_tests(monkeypatch):
    """HTTP 出网站点策略闸测试期默认放行。

    未授权域名在生产返回 ``confirm``（交用户在面板裁决），既有
    web_fetch / http_download 单测不预置站点授权 —— 测试期把闸门换成放行
    stub。闸门自身语义与工具接线的拒绝路径由
    ``backend/tests/unit/test_http_site_gate.py`` 直接测真实函数。
    """
    import backend.tools.http_site_gate as gate_mod

    monkeypatch.setattr(
        gate_mod,
        "gate_http_url",
        lambda url, session_id="": gate_mod.SiteGateVerdict(True, "allow", domain=""),
    )


_SSL_BOOTSTRAP_TEST = os.path.join("backend", "tests", "unit", "test_ssl_bootstrap.py")


def _is_ssl_bootstrap_test(request):
    """Keep the AST-only SSL tests free of shared application fixtures."""
    return str(request.node.fspath).endswith(_SSL_BOOTSTRAP_TEST)


@pytest.fixture(autouse=True)
def _configure_test_http_client_auth(request, monkeypatch):
    """为直接创建的测试 HTTP 客户端注入合成本地 capability。"""
    # These tests intentionally verify that an empty Authorization header is
    # omitted when forwarding credentials to the configured LLM upstream.
    if str(request.node.fspath).endswith("backend/tests/integration/test_llm_proxy_routes.py"):
        return

    import httpx
    from starlette.testclient import TestClient

    headers = {"X-Sage-Local-Authorization": "Bearer test-local-auth-token"}
    original_test_client_init = TestClient.__init__
    original_async_client_init = httpx.AsyncClient.__init__

    def test_client_init(self, *args, **kwargs):
        kwargs.setdefault("headers", headers.copy())
        return original_test_client_init(self, *args, **kwargs)

    def async_client_init(self, *args, **kwargs):
        kwargs.setdefault("headers", headers.copy())
        return original_async_client_init(self, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", test_client_init)
    monkeypatch.setattr(httpx.AsyncClient, "__init__", async_client_init)


@pytest.fixture()
def tmp_db_path():
    """创建临时数据库文件，测试后自动清理"""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        yield f.name
    if os.path.exists(f.name):
        # 先直接删：POSIX 上即使还有未关闭的 sqlite 连接也能 unlink。全量
        # gc.collect() 在 CI 上每次约 0.3 s，而本 fixture 经 setup_test_db 对
        # 每个用例生效，1 万余个用例下占了后端 pytest 约 3/4 的时长（改成按需
        # 后 20 min → 5 min，backend-legacy 也不再撞 20 min 超时），所以只在
        # 删不掉时才做。
        # Windows fix (2026-09-06): 测试中 Repo 层未显式 close 的 sqlite 连接
        # 可能仍被循环引用持有，直接 unlink 报 WinError 32（文件被占用）。
        # 此时 gc.collect() 触发连接对象终结器释放文件句柄后再删一次。
        try:
            os.unlink(f.name)
        except PermissionError:
            import contextlib
            import gc

            gc.collect()
            with contextlib.suppress(PermissionError):
                os.unlink(f.name)


@pytest.fixture(scope="session")
def template_db_path():
    """表结构模板库：每个进程（xdist worker 各自一个 session）只真正建一次表。

    从空文件跑 init_db() 建 115 条表/索引约 30 ms（Linux，fast sqlite），复制
    模板后再跑一遍幂等的 init_db() 约 3 ms。全量后端用例单进程实测 652 s → 424 s。
    init_db() 只有确定性的建表/迁移语句（不读时间、随机数、环境变量），复制
    出的库与从空文件建出的库内容一致（iterdump 逐行相同）。
    """
    import backend.data.database as db_mod

    with tempfile.NamedTemporaryFile(suffix=".template.db", delete=False) as f:
        path = f.name
    template = db_mod.Database(db_path=path)
    template.init_db()
    # 最后一个连接关闭时 checkpoint，WAL 内容全部落回主文件，之后整文件复制即可
    template.close()
    yield path
    with contextlib.suppress(OSError):
        os.unlink(path)


@pytest.fixture(autouse=True)
def setup_test_db(request):
    """每个测试自动使用独立临时数据库。

    AST-only tests must not import the application during collection/setup.
    """
    if _is_ssl_bootstrap_test(request):
        yield None
        return

    tmp_db_path = request.getfixturevalue("tmp_db_path")
    import backend.data.database as db_mod

    # Local desktop capability: deterministic test-only token, never a production secret.
    from backend.api.local_auth import initialize_local_auth_token

    # A4: WakeStore 单例绑定全局 Database，必须随临时库一起重置，
    # 否则下一个用例拿到持有已关闭连接的旧 store。
    from backend.application.services.wake_store import reset_wake_store

    # MessageSearchIndex 单例绑定全局 Database（Round 2 session_search）
    from backend.data.message_search import reset_message_search_index
    from backend.main import app

    # ProjectProfileStore（P2 项目画像）单例同理
    from backend.memory.project_profile import reset_project_profile
    from backend.memory.registry import reset_memory_manager

    # UserProfileStore 单例同样绑定全局 Database, 必须随临时库重置
    from backend.memory.user_profile import reset_user_profile

    # MemoryWriteLedger 进程内台账（对标 S2）：跨用例清空，避免撤销/列表串味
    from backend.memory.write_ledger import reset_write_ledger

    # 会话自动放行台账（对标 S3）：进程内，跨用例清空
    from backend.services.auto_approval_ledger import reset_auto_approval_ledger

    # SkillAuditLog 单例同理（Round 3 技能审计台账）
    from backend.skills.audit import reset_skill_audit_log

    # SkillDraftStore 单例绑定全局 DB 路径（无 reset 会缓存旧 tmp 库）
    from backend.skills.draft_store import reset_skill_draft_store

    # SkillLifecycleStore 单例同理（技能归档策展状态）
    from backend.skills.lifecycle import reset_lifecycle_store

    # SkillUsageStore 单例同理
    from backend.skills.usage import reset_usage_store

    monkeypatch = request.getfixturevalue("monkeypatch")
    monkeypatch.setenv("SAGE_LOCAL_AUTH_TOKEN", "test-local-auth-token")
    # Round 5 修复: recent_projects 等 user-data 文件是跨 worker 共享的
    # 读-改-写资源，xdist 并行时互相覆盖 → wiki 授权 403 偶发。
    # 给每个 xdist worker 独立的 user-data 目录，消除跨进程竞态。
    xdist_worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    if xdist_worker:
        monkeypatch.setenv(
            "SAGE_USER_DATA_DIR",
            str(Path(os.environ.get("SAGE_USER_DATA_DIR", tempfile.gettempdir())) / f"xdist-{xdist_worker}"),
        )
    from backend.api import local_auth
    local_auth._local_auth_token = None
    initialize_local_auth_token()

    # 先复制模板库（见 template_db_path），init_db() 照常调用：库已建好时
    # 只剩幂等检查，结果与从空文件建表相同。
    shutil.copyfile(request.getfixturevalue("template_db_path"), tmp_db_path)
    db_mod._db = db_mod.Database(db_path=tmp_db_path)
    db_mod._db.init_db()
    from backend.services.foreground_activity import (
        reset_foreground_activity_probe,
    )

    reset_foreground_activity_probe()
    reset_wake_store()
    reset_user_profile()
    reset_project_profile()
    reset_write_ledger()
    reset_auto_approval_ledger()
    reset_usage_store()
    reset_lifecycle_store()
    reset_skill_audit_log()
    reset_skill_draft_store()
    reset_message_search_index()
    # MemoryExtractionQueue 单例绑定全局事件循环，必须随测试重置
    # （取消残留 worker，避免跨测试泄漏 + "task was destroyed" 警告）
    from backend.memory.async_extractor import reset_memory_extraction_queue

    reset_memory_extraction_queue()
    # PR-3: 与生产 lifespan 保持一致, 启动时种子化 4 个默认 agent.
    # 测试不走 FastAPI lifespan, 显式调一次以模拟.
    from backend.data.agent_repo import AgentRepository

    AgentRepository().seed_defaults_if_empty()

    # 重置 MemoryManager 单例，确保每个测试使用新的数据库
    reset_memory_manager()

    # M1-M2: 修复 pre-existing 测试隔离问题 — test_chat_stream.py
    # 不使用 client fixture 也未清理 app.state.streams._entries,
    # 会在跨测试文件时泄漏. 在 autouse setup 中强制清空.

    # M1-M2 修复同上;同时确保 app.state.streams 已初始化: 测试不走 FastAPI
    # lifespan(ASGITransport 默认不触发), 直接自建 AsyncClient 的测试
    # (如 test_chat_orchestration_stream) 依赖注册表已存在。与 client fixture
    # 的兜底逻辑保持一致(conftest.py client fixture 内也做了同样 init)。
    if not hasattr(app.state, "streams") or app.state.streams is None:
        from backend.api.chat_stream_registry import StreamRegistry

        app.state.streams = StreamRegistry()

    if hasattr(app.state, "streams") and app.state.streams is not None:
        for entry in list(app.state.streams._entries.values()):
            if entry.task is not None and not entry.task.done():
                # pytest-asyncio 0.23.3 默认 function-scope event loop:
                # 上一个测试文件结束时 close loop,残留 task 的 cancel
                # 会在已关闭 loop 上触发 _check_closed → RuntimeError。
                # entry 持有的 Queue 随 Python GC 释放,跳过 cancel 不影响隔离。
                # 现象: 跨文件异步测试 ERROR 100% 触发,
                # 典型 fixture 名 setup_test_db 的 ERROR at setup。
                with contextlib.suppress(RuntimeError):
                    entry.task.cancel()
        app.state.streams._entries.clear()

    yield db_mod._db
    # test_db_path 用 importlib.reload 重建模块后 _db 会被重置为 None；
    # 守 None 防 AttributeError
    if db_mod._db is not None:
        db_mod._db.close()
    db_mod._db = None
    # 测试结束后也重置 MemoryManager
    reset_memory_manager()
    reset_wake_store()


@pytest_asyncio.fixture
async def client():
    """提供异步 HTTP 测试客户端"""
    import httpx

    from backend.main import app

    # I2: tests 不走 FastAPI lifespan(ASGITransport 默认不触发),
    # 但 app.state.streams 必须存在否则 /chat/stream/{id} 端点 500。
    # 这里兜底初始化并在测试间清空,保证隔离。
    if not hasattr(app.state, "streams") or app.state.streams is None:
        from backend.api.chat_stream_registry import StreamRegistry

        app.state.streams = StreamRegistry()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"X-Sage-Local-Authorization": "Bearer test-local-auth-token"},
    ) as c:
        yield c
    # 清理:取消任何残留 task,清空注册表
    if hasattr(app.state, "streams") and app.state.streams is not None:
        for entry in list(app.state.streams._entries.values()):
            if entry.task is not None and not entry.task.done():
                # pytest-asyncio 0.23.3 默认 function-scope event loop:
                # 上一个测试文件结束时 close loop,残留 task 的 cancel
                # 会在已关闭 loop 上触发 _check_closed → RuntimeError。
                # entry 持有的 Queue 随 Python GC 释放,跳过 cancel 不影响隔离。
                # 现象: 跨文件异步测试 ERROR 100% 触发,
                # 典型 fixture 名 setup_test_db 的 ERROR at setup。
                with contextlib.suppress(RuntimeError):
                    entry.task.cancel()
        app.state.streams._entries.clear()


# ========== LLM Mock Fixtures (P0-T7) ==========


@pytest.fixture()
def mock_llm_ok():
    """Mock LLM 返回正常 chat completion.

    用法：
        def test_something(mock_llm_ok):
            # 在测试中，调用 LLM 的请求会被 mock
            response = await llm_client.chat(...)
            assert response == expected
    """
    import respx
    from httpx import Response

    with respx.mock(base_url="https://api.example.com", assert_all_called=False) as mock:
        mock.post("/v1/chat/completions").mock(
            return_value=Response(
                200,
                json={
                    "id": "test-completion",
                    "object": "chat.completion",
                    "created": 1700000000,
                    "model": "test-model",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Hello from mock!"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )
        )
        yield mock


@pytest.fixture()
def mock_llm_rate_limit():
    """Mock LLM 返回 429 限流响应"""
    import respx
    from httpx import Response

    with respx.mock(base_url="https://api.example.com", assert_all_called=False) as mock:
        mock.post("/v1/chat/completions").mock(
            return_value=Response(
                429,
                json={"error": {"message": "Rate limit exceeded", "type": "rate_limit_error"}},
            )
        )
        yield mock


@pytest.fixture()
def mock_llm_timeout():
    """Mock LLM 模拟超时（抛 httpx.TimeoutException）。

    使用 ``httpx.TimeoutException``（而非 builtin ``TimeoutError``）以匹配
    ``LLMClient.chat`` 中 ``except httpx.TimeoutException`` 分支，
    确保被映射为 ``LLMErrorType.TIMEOUT`` 而不是 fallback 到 UNKNOWN。
    """
    import httpx
    import respx

    with respx.mock(base_url="https://api.example.com", assert_all_called=False) as mock:
        mock.post("/v1/chat/completions").mock(
            side_effect=httpx.TimeoutException("LLM request timed out")
        )
        yield mock


@pytest.fixture()
def mock_llm_server_error():
    """Mock LLM 返回 500 服务端错误"""
    import respx
    from httpx import Response

    with respx.mock(base_url="https://api.example.com", assert_all_called=False) as mock:
        mock.post("/v1/chat/completions").mock(
            return_value=Response(
                500,
                json={"error": {"message": "Internal server error"}},
            )
        )
        yield mock


@pytest.fixture()
def sample_messages():
    """测试用消息列表（标准 system + user 开头）"""
    return [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hi"},
    ]


@pytest.fixture()
def sample_user_query():
    """测试用用户查询"""
    return "What is the capital of France?"


def ensure_session(db, session_id: str, title: str = "Test Session") -> str:
    """Idempotently create a session row in the test DB.

    Tests that insert child rows referencing ``session_id`` (messages,
    memories_episodic) used to silently succeed because ``PRAGMA
    foreign_keys=ON`` was off in the test DB. Once that pragma is enabled
    (§1.3a item c), the inserts correctly fail unless the parent session
    row exists. Call this helper from tests to satisfy the FK.

    Usage:
        def test_something(setup_test_db):
            ensure_session(setup_test_db, "sess-1")
            # ... insert child rows referencing "sess-1"
    """
    import time

    ts = int(time.time())
    conn = db.get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO sessions (id, title, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (session_id, title, ts, ts),
    )
    conn.commit()
    return session_id


@pytest.fixture()
def sample_session(setup_test_db):
    """Pre-create a default ``sess-1`` session row for tests that need a
    FK-referenced session but don't care about the specific session_id.

    See :func:`ensure_session` for the underlying helper that lets tests
    create other session_ids explicitly.
    """
    return ensure_session(setup_test_db, "sess-1")


@pytest.fixture()
def tmp_data_dir(tmp_path):
    """临时数据目录（避免污染真实 data/）—— 直接返回 tmp_path 便于测试中使用"""
    return tmp_path


@pytest.fixture(autouse=False)
def reset_skill_adapter():  # noqa: PT004 - 空 yield 是合法的 teardown-only fixture
    """M2b: 重置 skills 单例缓存 (enabled / usage_count)。

    单例缓存已在 ``backend.adapters.out.skill.inproc`` 模块下; 路由层只
    是 thin wrapper 委托. 测试 fixture 必须清 inproc 的模块级缓存,
    否则 ``SAGE_SKILLS_DIR`` 改动后第二次测试仍读到旧 adapter.
    """
    import backend.adapters.out.skill.inproc as inproc_mod

    inproc_mod._skill_adapter_singleton = None
    yield
    inproc_mod._skill_adapter_singleton = None


@pytest.fixture()
def _online_network_settings(setup_test_db):
    """Explicit opt-in for mocked transport tests; production/missing settings stay offline."""
    from backend.data.settings_repo import SettingsRepository

    SettingsRepository().set("network_policy", '{"mode":"online"}')
