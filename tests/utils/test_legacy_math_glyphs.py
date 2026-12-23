from __future__ import annotations

from deeptutor.utils.legacy_math_glyphs import (
    MIN_LEGACY_GLYPHS,
    count_legacy_math_glyphs,
    has_legacy_math_glyphs,
    repair_legacy_math_glyphs,
)

LEGACY_BODY = (
    "函数狔＝犳（狓）的零点．这样，函数狔＝犳（狓）的零点就是方程犳（狓）＝０的实数解，"
    "也就是函数狔＝犳（狓）的图象与狓轴的公共点的横坐标．"
)


def test_repairs_italic_math_letters() -> None:
    fixed = repair_legacy_math_glyphs(LEGACY_BODY)
    assert "函数y＝f（x）的零点" in fixed
    assert "f（x）＝0的实数解" in fixed
    # The glyphs are gone; the Chinese text around them is untouched.
    assert "狓" not in fixed and "犳" not in fixed
    assert "图象与x轴的公共点" in fixed


def test_folds_fullwidth_digits_and_letters() -> None:
    assert repair_legacy_math_glyphs("犪狓２＋犫狓＋犮") == "ax2＋bx＋c"
    # Punctuation stays fullwidth: Chinese typography is not rewritten.
    assert repair_legacy_math_glyphs("ｌｎ狓＋２狓－６，狓＞０") == "lnx＋2x－6，x＞0"


def test_uppercase_sets_and_conditional_bar() -> None:
    assert repair_legacy_math_glyphs("犘（犅狘犃）＝犘（犃犅）／犘（犃）") == "P（B|A）＝P（AB）／P（A）"


def test_ordinary_chinese_is_untouched() -> None:
    text = "这个形状很特别：牛顿与爱因斯坦都讨论过植物的生长状态，牢固而独立。"
    assert repair_legacy_math_glyphs(text) == text
    assert not has_legacy_math_glyphs(text)


def test_guard_needs_several_glyphs() -> None:
    one = "集合犪是空集"  # exactly one legacy glyph
    assert count_legacy_math_glyphs(one) == 1
    assert MIN_LEGACY_GLYPHS > 1
    # A single archaic character is not evidence of the legacy font encoding.
    assert repair_legacy_math_glyphs(one) == one
    # Two already are: no ordinary Chinese sentence spells two of these.
    assert repair_legacy_math_glyphs("犪狓") == "ax"


def test_repair_is_idempotent() -> None:
    once = repair_legacy_math_glyphs(LEGACY_BODY)
    assert repair_legacy_math_glyphs(once) == once


def test_empty_input() -> None:
    assert repair_legacy_math_glyphs("") == ""
    assert count_legacy_math_glyphs("") == 0
