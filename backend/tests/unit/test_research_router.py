"""M9 研究技能路由 —— 分类器 + 路由载荷测试。

覆盖 ``backend/orchestration/research_router.py``：

- ``classify_research_backend`` —— 三种后端（academic / code / web）的路由；
- ``research_backend_label`` —— 人类可读标签；
- ``research_backend_system_prompt`` —— 后端专属 system prompt；
- ``research_routing_report`` —— ``scout_facts_detail["research_report"]`` 载荷形状。

分类器走纯函数，无 IO / 无 async —— 直接 ``assert``，不需要 mock。
"""
from __future__ import annotations

import pytest

from backend.orchestration.research_router import (
    classify_research_backend,
    research_backend_label,
    research_backend_system_prompt,
    research_routing_report,
    should_escalate_to_deep,
)

# ---------------------------------------------------------------------------
# classify_research_backend
# ---------------------------------------------------------------------------


class TestClassifyResearchBackend:
    @pytest.mark.parametrize(
        "message",
        [
            "请调研这篇论文引用的相关文献",
            "帮我找 10 篇关于 transformer 的 citation",
            "arxiv:2005.14165 这篇 paper 的研究综述",
            "bibliography section of this report",
            "引用这篇 scholar 论文的 doi",
        ],
    )
    def test_academic_hits(self, message: str) -> None:
        assert classify_research_backend(message) == "academic"

    @pytest.mark.parametrize(
        "message",
        [
            "帮我实现 `parse_config` 这个函数",
            "重构 backend/api/auth.py 里的 login_handler()",
            "backend.auth.login 这个 module 报错了",
            "debug `ChatDispatcher.dispatch()` 这个 traceback",
            "fix the `OrchRunRepository.get` API 调用",
        ],
    )
    def test_code_hits(self, message: str) -> None:
        assert classify_research_backend(message) == "code"

    @pytest.mark.parametrize(
        "message",
        [
            "实现一下这个功能",
            "重构一下代码",
            "帮我看看这个 bug",
            "fix this",
        ],
    )
    def test_code_requires_identifier_not_just_keyword(self, message: str) -> None:
        """日常说法（无代码标识符）不该误判为 code。"""
        assert classify_research_backend(message) == "web"

    @pytest.mark.parametrize(
        "message",
        [
            # 会话 0129a189 实测：纯路径 + 「分析这个项目」旧逻辑落到 web。
            "分析这个项目 /home/fz/project/sage，给出优化建议",
            "看看 ~/work/demo 里有什么问题",
            "C:\\Users\\me\\repo 的构建脚本",
            "请审计 /srv/app 的依赖",
        ],
    )
    def test_code_hits_local_path(self, message: str) -> None:
        """消息点名本地路径（无代码关键词）→ 本地代码/文件任务 → code。"""
        assert classify_research_backend(message) == "code"

    @pytest.mark.parametrize(
        "message",
        [
            "https://example.com/docs/guide 的说明文档",
            "参考 http://x.io/docs/guide",
            "file:/tmp/x 的说明",
            "s3:/bucket/data 列表",
        ],
    )
    def test_url_is_not_local_path(self, message: str) -> None:
        """URL/URI scheme 不得被误判为本地路径（review L2）。"""
        assert classify_research_backend(message) == "web"

    def test_academic_priority_over_local_path(self) -> None:
        """同时含学术关键词与本地路径 → 仍优先 academic。"""
        assert (
            classify_research_backend("综述这篇论文，样例在 /data/papers/demo")
            == "academic"
        )

    @pytest.mark.parametrize(
        "message",
        [
            "最近有什么 AI 新闻",
            "搜一下 Python 3.12 新特性",
            "帮我查查这个问题怎么解决",
        ],
    )
    def test_web_default(self, message: str) -> None:
        assert classify_research_backend(message) == "web"

    def test_empty_message_falls_back_to_web(self) -> None:
        assert classify_research_backend("") == "web"
        assert classify_research_backend("   ") == "web"

    def test_classifier_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """分类器异常必须降级为 web，不阻断侦察流程。"""
        from backend.orchestration import research_router

        class _BoomRegex:
            def search(self, *_args, **_kwargs):
                raise RuntimeError("synthetic")

        monkeypatch.setattr(research_router, "_ACADEMIC_RE", _BoomRegex())
        assert classify_research_backend("论文 citation") == "web"

    def test_academic_priority_over_code(self) -> None:
        """同时含学术关键词与代码标识符 → 优先 academic。"""
        assert (
            classify_research_backend("论文里提到的 `Transformer` 模块引用")
            == "academic"
        )


# ---------------------------------------------------------------------------
# research_backend_label / research_backend_system_prompt
# ---------------------------------------------------------------------------


class TestBackendHelpers:
    def test_label_all_backends(self) -> None:
        assert research_backend_label("academic") == "文献调研管线"
        assert research_backend_label("code") == "代码侦察"
        assert research_backend_label("web") == "通用 web 检索"

    def test_label_unknown_falls_back_to_web(self) -> None:
        """未知后端（防御性）回落 web 标签。"""
        assert research_backend_label("quantum") == "通用 web 检索"  # type: ignore[arg-type]

    def test_system_prompt_academic_returns_none(self) -> None:
        """academic 走 scout_deep，不用 scout system prompt。"""
        assert research_backend_system_prompt("academic") is None

    def test_system_prompt_code_and_web_nonempty(self) -> None:
        for backend in ("code", "web"):
            prompt = research_backend_system_prompt(backend)
            assert isinstance(prompt, str)
            assert len(prompt) > 20


# ---------------------------------------------------------------------------
# research_routing_report
# ---------------------------------------------------------------------------


class TestResearchRoutingReport:
    def test_report_shape_success(self) -> None:
        report = research_routing_report(
            "academic", success=True, reason="contains arxiv"
        )
        assert report == {
            "backend": "academic",
            "label": "文献调研管线",
            "success": True,
            "reason": "contains arxiv",
        }

    def test_report_shape_failure_drops_reason_when_absent(self) -> None:
        report = research_routing_report("web", success=False)
        assert "reason" not in report
        assert report == {
            "backend": "web",
            "label": "通用 web 检索",
            "success": False,
        }

    def test_report_can_be_nested_under_scout_facts_detail(self) -> None:
        """模拟 scout_facts_detail 的真实组装路径。"""
        detail = {"facts": [], "fact_count": 0, "truncated": False}
        detail["research_report"] = research_routing_report(
            "code", success=True, reason="contains `parse_config`"
        )
        assert detail["research_report"]["backend"] == "code"
        assert detail["research_report"]["label"] == "代码侦察"


# ---- P1-4（2026-12-10）：lite 零事实升级 deep 的判定矩阵 ----


def test_should_escalate_to_deep_matrix():
    assert should_escalate_to_deep("web", "complex", []) is True
    assert should_escalate_to_deep("web", "complex", "") is True
    assert should_escalate_to_deep("web", "complex", [{"text": "x"}]) is False
    assert should_escalate_to_deep("web", "complex", "有事实") is False
    assert should_escalate_to_deep("web", "medium", []) is False
    assert should_escalate_to_deep("web", "simple", []) is False
    assert should_escalate_to_deep("code", "complex", []) is False
    assert should_escalate_to_deep("academic", "complex", []) is False
