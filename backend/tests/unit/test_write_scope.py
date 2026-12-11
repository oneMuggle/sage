"""写范围归一化 + 波内重叠检测单测（P1-5，2026-12-11）。"""
from backend.orchestration.write_scope import (
    MAX_WRITE_SCOPES,
    annotate_plan_write_overlaps,
    detect_plan_write_overlaps,
    detect_wave_overlaps,
    normalize_write_scope,
    normalize_write_scopes,
    scopes_overlap,
)

# ---------------------------------------------------------------------------
# normalize
# ---------------------------------------------------------------------------


def test_normalize_write_scope_basic():
    assert normalize_write_scope("src/foo/") == "src/foo"
    assert normalize_write_scope("./src/foo.ts") == "src/foo.ts"
    assert normalize_write_scope("src\\widgets\\chat") == "src/widgets/chat"
    assert normalize_write_scope("  backend/orchestration/  ") == "backend/orchestration"


def test_normalize_write_scope_rejects_unsafe():
    assert normalize_write_scope("") is None
    assert normalize_write_scope("   ") is None
    assert normalize_write_scope("/etc/passwd") is None
    assert normalize_write_scope("C:/Windows") is None
    assert normalize_write_scope("c:\\temp") is None
    assert normalize_write_scope("../escape") is None
    assert normalize_write_scope("src/../etc") is None
    assert normalize_write_scope("src//double") is None
    assert normalize_write_scope("src/.") is None
    assert normalize_write_scope(None) is None
    assert normalize_write_scope(123) is None


def test_normalize_write_scopes_dedup_cap_and_malformed():
    assert normalize_write_scopes(["a/b/", "a/b", "./a/b", "c"]) == ["a/b", "c"]
    assert normalize_write_scopes("not-a-list") == []
    assert normalize_write_scopes(None) == []
    # 非法项逐项丢弃，合法项保留
    assert normalize_write_scopes(["/abs", "ok/dir", "..", 42]) == ["ok/dir"]
    many = [f"dir{i}" for i in range(MAX_WRITE_SCOPES + 5)]
    assert len(normalize_write_scopes(many)) == MAX_WRITE_SCOPES


# ---------------------------------------------------------------------------
# overlap
# ---------------------------------------------------------------------------


def test_scopes_overlap():
    assert scopes_overlap("a/b", "a/b")
    assert scopes_overlap("a", "a/b")
    assert scopes_overlap("a/b/c", "a/b")
    # 组件级前缀 —— "a/foo" 与 "a/foobar" 不重叠
    assert not scopes_overlap("a/foo", "a/foobar")
    assert not scopes_overlap("a/b", "c/d")


def test_detect_wave_overlaps_same_wave_only():
    waves = [["t1", "t2"], ["t3"]]
    scopes = {
        "t1": ["src/foo"],
        "t2": ["src/foo/bar.ts"],
        # t3 与 t1 重叠但在下一波（串行）→ 不告警
        "t3": ["src/foo"],
    }
    overlaps = detect_wave_overlaps(waves, scopes)
    assert overlaps == {"t1": ["t2"], "t2": ["t1"]}


def test_detect_wave_overlaps_skips_undeclared():
    waves = [["t1", "t2", "t3"]]
    scopes = {"t1": ["src/a"], "t2": [], "t3": ["src/a"]}
    overlaps = detect_wave_overlaps(waves, scopes)
    assert overlaps == {"t1": ["t3"], "t3": ["t1"]}


def test_detect_wave_overlaps_pair_reported_once():
    waves = [["t1", "t2"]]
    scopes = {"t1": ["a", "a/b"], "t2": ["a/b", "a/c"]}
    overlaps = detect_wave_overlaps(waves, scopes)
    assert overlaps == {"t1": ["t2"], "t2": ["t1"]}


# ---------------------------------------------------------------------------
# plan-level detection + annotation
# ---------------------------------------------------------------------------


def _plan():
    return [
        {"task_id": "t1", "depends_on": [], "writes": ["src/foo"]},
        {"task_id": "t2", "depends_on": [], "writes": ["./src/foo/bar.ts"]},
        {"task_id": "t3", "depends_on": ["t1"], "writes": ["src/foo"]},
        {"task_id": "t4", "depends_on": ["t2"], "writes": ["docs/"]},
    ]


def test_detect_plan_overlaps_respects_waves():
    overlaps = detect_plan_write_overlaps(_plan())
    # t1/t2 同波重叠；t3 在第二波、t4 在第二波 —— 均不与 t1/t2 并发。
    assert overlaps == {"t1": ["t2"], "t2": ["t1"]}


def test_annotate_plan_write_overlaps_writes_and_clears():
    plan = _plan()
    plan[1]["write_overlap_with"] = ["t9"]  # 陈旧注解 → 重算覆盖
    overlaps = annotate_plan_write_overlaps(plan)
    assert overlaps == {"t1": ["t2"], "t2": ["t1"]}
    assert plan[0]["write_overlap_with"] == ["t2"]
    assert plan[1]["write_overlap_with"] == ["t1"]
    assert "write_overlap_with" not in plan[2]
    assert "write_overlap_with" not in plan[3]

    # 去掉重叠声明 → 旧注解必须被清除
    plan[1]["writes"] = []
    annotate_plan_write_overlaps(plan)
    assert "write_overlap_with" not in plan[0]


def test_detect_plan_overlaps_no_declarations_or_bad_shape():
    assert detect_plan_write_overlaps(None) == {}
    assert detect_plan_write_overlaps("x") == {}
    assert detect_plan_write_overlaps([{"task_id": "t1"}]) == {}
    assert (
        detect_plan_write_overlaps(
            [
                {"task_id": "t1", "writes": ["a"]},
                {"task_id": "t2", "writes": ["a"]},
                {"no_task_id": True},
            ]
        )
        == {"t1": ["t2"], "t2": ["t1"]}
    )


def test_detect_plan_overlaps_cycle_fail_open():
    plan = [
        {"task_id": "t1", "depends_on": ["t2"], "writes": ["a"]},
        {"task_id": "t2", "depends_on": ["t1"], "writes": ["a"]},
    ]
    assert detect_plan_write_overlaps(plan) == {}
