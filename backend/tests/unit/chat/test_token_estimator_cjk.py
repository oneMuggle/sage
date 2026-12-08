"""P0: CJK 分级估算——不再只认汉字基本区。

旧实现只把 U+4E00–U+9FFF 按 0.7 token/字计；扩展 A / 假名 / 谚文 /
全角形式 / 补充平面全部落到 1/3.5 字符/token，导致中文与日韩文本被
系统性低估。新实现把 CJK 家族统一按既有系数计价，基本区口径不变。
"""

from __future__ import annotations

from backend.chat.token_estimator import estimate_tokens


def test_basic_cjk_coefficient_unchanged():
    # 4 个基本区汉字：4 * 0.7 = 2.8 → int → 2（与旧口径一致）
    assert estimate_tokens("中文测试") == 2


def test_cjk_extension_a_counted_as_cjk():
    text = "㐀" * 10  # U+3400 扩展 A
    assert estimate_tokens(text) == 7  # 旧口径为 int(10 / 3.5) == 2


def test_kana_counted_as_cjk():
    text = "あいうえおかきくけこ"  # 10 个平假名
    assert estimate_tokens(text) == 7


def test_hangul_counted_as_cjk():
    text = "가나다라마바사아자차"  # 10 个谚文音节
    assert estimate_tokens(text) == 7


def test_fullwidth_forms_counted_as_cjk():
    text = "ＡＢＣＤＥＦＧＨＩＪ"  # 10 个全角字母
    assert estimate_tokens(text) == 7


def test_supplementary_plane_cjk_counted_as_cjk():
    text = chr(0x20000) * 10  # CJK 扩展 B
    assert estimate_tokens(text) == 7


def test_cjk_symbols_counted_as_cjk():
    text = "、。〃々"  # U+3001/3002/3003/3005，CJK 符号区
    assert estimate_tokens(text) == 2  # 4 * 0.7 = 2.8 → 2


def test_mixed_cjk_and_ascii():
    # 2 个汉字（1.4）+ 3 个 ASCII（3/3.5≈0.86）→ int(2.26) == 2
    assert estimate_tokens("abc中文") == 2


def test_ascii_unchanged():
    assert estimate_tokens("hello world") == 3  # 11 / 3.5 ≈ 3.14 → 3


def test_empty_returns_zero():
    assert estimate_tokens("") == 0
