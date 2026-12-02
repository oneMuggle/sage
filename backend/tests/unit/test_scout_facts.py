from backend.orchestration.scout_facts import ScoutFact, parse_scout_facts


def test_parse_verified_prefix():
    raw = "1. [verified] sage 已实现 Kahn 拓扑分层（topology.py:52）"
    facts = parse_scout_facts(raw)
    assert len(facts) == 1
    assert facts[0].confidence == "verified"
    assert "Kahn" in facts[0].content
    assert isinstance(facts[0], ScoutFact)


def test_parse_likely_prefix():
    raw = "- [likely] 前端无 wave 相关 state 定义"
    facts = parse_scout_facts(raw)
    assert facts[0].confidence == "likely"


def test_parse_unknown_prefix():
    raw = "* [unknown] 需进一步确认 ZCode 的配色来源"
    facts = parse_scout_facts(raw)
    assert facts[0].confidence == "unknown"


def test_unprefixed_lines_default_to_unknown():
    raw = "1. sage 当前使用纯文本前缀\n2. 另一条事实"
    facts = parse_scout_facts(raw)
    assert len(facts) == 2
    assert all(f.confidence == "unknown" for f in facts)


def test_max_items_caps_output():
    raw = "\n".join(f"- item {i}" for i in range(30))
    facts = parse_scout_facts(raw, max_items=5)
    assert len(facts) == 5


def test_empty_input_returns_empty():
    assert parse_scout_facts("") == []
    assert parse_scout_facts("   ") == []


def test_source_extracted_from_parentheses():
    raw = "- [verified] 事实内容（来源：topology.py:52）"
    facts = parse_scout_facts(raw)
    assert facts[0].source == "topology.py:52"
    assert facts[0].content == "事实内容"


def test_source_extracted_from_half_width_parentheses():
    raw = "- [verified] 事实内容(来源: topology.py:52)"
    facts = parse_scout_facts(raw)
    assert facts[0].source == "topology.py:52"
    assert facts[0].content == "事实内容"


def test_confidence_marker_is_case_insensitive():
    raw = "- [VERIFIED] 大写标记"
    facts = parse_scout_facts(raw)
    assert facts[0].confidence == "verified"
    assert facts[0].content == "大写标记"


def test_list_marker_is_stripped_from_content():
    raw = "1. 无标记事实"
    facts = parse_scout_facts(raw)
    assert facts[0].content == "无标记事实"
    assert facts[0].source is None
