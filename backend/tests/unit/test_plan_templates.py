"""M10 —— Plan 模板库单元测试。

覆盖三层：
- 模板库本身（≥4 个模板、字段形状完整）；
- 关键词选择（命中 / 歧义不命中 / 未命中不命中）；
- 骨架 + LLM 合并（顺序与依赖由模板决定，描述由 LLM 填充），
  以及 planner 集成（命中走模板，未命中 / 填充失败回退原 LLM 分解路径）。
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

from backend.orchestration.plan_templates import (
    PlanTemplate,
    PlanTemplateTask,
    build_template_raw_tasks,
    fill_template_plan,
    load_plan_templates,
    match_plan_template,
    render_template_skeleton,
)
from backend.orchestration.planner import Planner
from backend.orchestration.task_registry import TaskRegistry
from backend.orchestration.team_registry import TeamRegistry

EXPECTED_TEMPLATE_IDS = {"bug-fix", "feature-implementation", "refactor", "research"}


def _make_planner(llm_client=None) -> Planner:
    return Planner(
        task_registry=TaskRegistry(),
        team_registry=TeamRegistry(),
        llm_client=llm_client,
        auto_configure=False,
    )


def _mock_llm(payload: str) -> object:
    client = AsyncMock()
    client.complete = AsyncMock(return_value=payload)
    return client


def _plan_payload(task_count: int = 3) -> str:
    tasks = []
    for index in range(task_count):
        tasks.append(
            {
                "id": f"t{index + 1}",
                "title": f"LLM 步骤 {index + 1}",
                "description": f"LLM 填充的具体说明 {index + 1}",
                "depends_on": [],
            }
        )
    return json.dumps({"tasks": tasks, "reasoning": "llm reasoning"})


class TestTemplateLibrary:
    def test_loads_at_least_four_templates(self):
        templates = load_plan_templates(refresh=True)
        assert len(templates) >= 4
        ids = {template.id for template in templates}
        assert EXPECTED_TEMPLATE_IDS.issubset(ids)

    def test_every_template_has_required_shape(self):
        for template in load_plan_templates(refresh=True):
            assert template.id
            assert template.name
            assert template.match_keywords
            assert template.tasks
            for task in template.tasks:
                assert task.id
                assert task.goal
                assert task.acceptance
                for dep in task.depends_on:
                    assert dep in {item.id for item in template.tasks}

    def test_template_task_ids_are_unique(self):
        for template in load_plan_templates(refresh=True):
            ids = [task.id for task in template.tasks]
            assert len(ids) == len(set(ids))


class TestTemplateMatching:
    def test_matches_bug_fix_template(self):
        template = match_plan_template("登录接口报错，帮我修复")
        assert template is not None
        assert template.id == "bug-fix"

    def test_matches_refactor_template(self):
        template = match_plan_template("把用户模块重构一下，拆分模块并解耦")
        assert template is not None
        assert template.id == "refactor"

    def test_matches_research_template(self):
        template = match_plan_template("做一次文献调研，收集竞品资料")
        assert template is not None
        assert template.id == "research"

    def test_matches_feature_implementation_template(self):
        template = match_plan_template("给系统新增功能：导出 PDF")
        assert template is not None
        assert template.id == "feature-implementation"

    def test_ambiguous_request_does_not_match(self):
        """前两名命中数相同 → 判定歧义 → 不套模板（走原 LLM 分解路径）。"""
        assert match_plan_template("重构并实现") is None

    def test_unmatched_request_does_not_match(self):
        assert match_plan_template("goal") is None

    def test_empty_request_does_not_match(self):
        assert match_plan_template("") is None
        assert match_plan_template("   ") is None


class TestSkeletonMerge:
    def _template(self) -> PlanTemplate:
        return PlanTemplate(
            id="demo",
            name="示例",
            description="演示",
            match_keywords=("demo",),
            tasks=(
                PlanTemplateTask(
                    id="t1",
                    goal="第一步：{request}",
                    acceptance="验收一",
                    depends_on=(),
                ),
                PlanTemplateTask(
                    id="t2",
                    goal="第二步：{request}",
                    acceptance="验收二",
                    depends_on=("t1",),
                ),
            ),
        )

    def test_raw_tasks_keep_skeleton_order_and_dependencies(self):
        raw = build_template_raw_tasks(
            self._template(),
            [{"description": "细节一"}, {"description": "细节二"}],
            "目标",
        )
        assert [item["id"] for item in raw] == ["t1", "t2"]
        assert raw[0]["depends_on"] == []
        assert raw[1]["depends_on"] == ["t1"]

    def test_raw_tasks_merge_goal_acceptance_and_specifics(self):
        raw = build_template_raw_tasks(
            self._template(),
            [{"description": "细节一"}, {"description": "细节二"}],
            "目标",
        )
        assert "第一步：目标" in raw[0]["description"]
        assert "验收一" in raw[0]["description"]
        assert "细节一" in raw[0]["description"]
        assert raw[0]["title"] == "第一步"

    def test_raw_tasks_use_request_placeholder(self):
        raw = build_template_raw_tasks(
            self._template(),
            [{"description": "细节一"}, {"description": "细节二"}],
            "登录接口报错",
        )
        assert "第一步：登录接口报错" in raw[0]["description"]

    def test_raw_tasks_empty_when_llm_returns_nothing(self):
        assert build_template_raw_tasks(self._template(), [], "目标") == []
        assert build_template_raw_tasks(self._template(), None, "目标") == []

    def test_skeleton_rendering_lists_steps(self):
        rendered = render_template_skeleton(self._template(), "目标")
        assert "t1" in rendered
        assert "t2" in rendered
        assert "验收二" in rendered


class TestFillTemplatePlan:
    def _template(self) -> PlanTemplate:
        return PlanTemplate(
            id="demo",
            name="示例",
            description="演示",
            match_keywords=("demo",),
            tasks=(
                PlanTemplateTask(id="t1", goal="第一步：{request}", acceptance="验收一"),
                PlanTemplateTask(
                    id="t2", goal="第二步：{request}", acceptance="验收二", depends_on=("t1",)
                ),
            ),
        )

    async def test_returns_merged_tasks(self):
        planner = _make_planner(_mock_llm(_plan_payload(2)))
        filled = await fill_template_plan(
            template=self._template(),
            request="目标",
            base_prompt="base prompt",
            llm_client=planner.llm_client,
            parse_response=planner._parse_llm_response,
            sanitize=planner._sanitize_tasks,
        )
        assert filled is not None
        tasks, reasoning = filled
        assert len(tasks) == 2
        assert reasoning.startswith("template:demo")
        assert tasks[1]["blocked_by"] == ["idx:0"]

    async def test_returns_none_when_llm_raises(self):
        client = AsyncMock()
        client.complete = AsyncMock(side_effect=RuntimeError("boom"))
        planner = _make_planner(client)
        filled = await fill_template_plan(
            template=self._template(),
            request="目标",
            base_prompt="base prompt",
            llm_client=planner.llm_client,
            parse_response=planner._parse_llm_response,
            sanitize=planner._sanitize_tasks,
        )
        assert filled is None

    async def test_returns_none_on_malformed_response(self):
        planner = _make_planner(_mock_llm("not json at all"))
        filled = await fill_template_plan(
            template=self._template(),
            request="目标",
            base_prompt="base prompt",
            llm_client=planner.llm_client,
            parse_response=planner._parse_llm_response,
            sanitize=planner._sanitize_tasks,
        )
        assert filled is None


class TestPlannerIntegration:
    async def test_matching_request_uses_template_skeleton(self):
        planner = _make_planner(_mock_llm(_plan_payload(3)))
        plan = await planner.decompose_request("登录接口报错，帮我修复")

        assert len(plan.tasks) == 3
        assert plan.reasoning.startswith("template:bug-fix")
        assert plan.tasks[0].name == "复现并定位问题根因"
        assert plan.tasks[1].blocked_by == [plan.tasks[0].task_id]
        assert plan.tasks[2].blocked_by == [plan.tasks[1].task_id]
        assert "完成定义（验收标准）" in plan.tasks[0].description
        assert "登录接口报错，帮我修复" in plan.tasks[0].description

    async def test_unmatched_request_keeps_original_llm_path(self):
        planner = _make_planner(_mock_llm(_plan_payload(2)))
        plan = await planner.decompose_request("ship the feature")

        assert len(plan.tasks) == 2
        assert plan.tasks[0].name == "LLM 步骤 1"
        assert not plan.reasoning.startswith("template:")

    async def test_template_failure_falls_back_to_original_path(self):
        """模板命中但 LLM 失败 → 回退原 LLM 分解路径（此处同样失败 → 单任务）。"""
        client = AsyncMock()
        client.complete = AsyncMock(side_effect=RuntimeError("boom"))
        planner = _make_planner(client)
        plan = await planner.decompose_request("登录接口报错，帮我修复")

        assert len(plan.tasks) == 1
        assert plan.tasks[0].description == "登录接口报错，帮我修复"
        assert not plan.reasoning.startswith("template:")
