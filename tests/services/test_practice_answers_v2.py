"""Tests for multi-choice partial credit and math/LaTeX fill-in-the-blank equivalence."""

from __future__ import annotations

import pytest

from deeptutor.services.practice.answers import check_answer, evaluate_answer


def test_multi_choice_distinguishes_partial_subset_from_wrong_pick() -> None:
    entry = {
        "question_type": "multi_choice",
        "options": {"A": "x > 0", "B": "x < 0", "C": "x != 0", "D": "x = 1"},
        "correct_answer": "A,C",
    }
    full = evaluate_answer(entry, "C, A")
    assert full.verdict == "correct"
    assert full.matched_blanks == 2 and full.total_blanks == 2
    assert check_answer(entry, "C, A") is True

    partial = evaluate_answer(entry, "A")
    assert partial.verdict == "partial"
    assert partial.matched_blanks == 1 and partial.total_blanks == 2
    # Legacy boolean check remains strict (True only when 100% correct)
    assert check_answer(entry, "A") is False

    wrong_pick = evaluate_answer(entry, "A,B")
    assert wrong_pick.verdict == "incorrect"

    empty = evaluate_answer(entry, "")
    assert empty.verdict == "incorrect"


@pytest.mark.parametrize(
    ("expected", "actual", "verdict"),
    [
        (r"\frac{1}{2}", "0.5", "correct"),
        (r"$\dfrac{1}{2}$", "50%", "correct"),
        (r"\frac{\sqrt{2}}{2}", r"1/\sqrt{2}", "correct"),
        ("2x + 1", "1 + 2x", "correct"),
        ("(x+1)^2", "x^2 + 2x + 1", "correct"),
        ("x = -3", "-3", "correct"),
        (r"\{1, -2\}", "{-2, 1}", "correct"),
        (r"(0, +\infty)", r"(0, \infty)", "correct"),
        (r"\frac{1}{2}", "0.25", "incorrect"),
        ("2x + 1", "2x - 1", "incorrect"),
        (r"\{1, 2\}", "{1, 3}", "incorrect"),
    ],
)
def test_fill_blank_math_and_latex_equivalence(expected: str, actual: str, verdict: str) -> None:
    entry = {
        "question_type": "fill_blank",
        "options": {},
        "correct_answer": expected,
    }
    res = evaluate_answer(entry, actual)
    assert res.verdict == verdict


def test_fill_blank_multi_slot_partial_and_prose_fallback() -> None:
    multi_entry = {
        "question_type": "fill_blank",
        "options": {},
        "correct_answer": r"\frac{1}{2}; 2\pi",
    }
    assert evaluate_answer(multi_entry, "0.5; 2*pi").verdict == "correct"
    partial = evaluate_answer(multi_entry, "0.5; 3*pi")
    assert partial.verdict == "partial"
    assert partial.matched_blanks == 1 and partial.total_blanks == 2
    assert evaluate_answer(multi_entry, "0.2; 3*pi").verdict == "incorrect"

    # Empty submission on fill_blank stays ungraded so scratch-paper recall can self-rate
    assert evaluate_answer(multi_entry, "   ").verdict is None

    # Open prose fill-in-the-blank where exact match fails defers to AI Judge (None)
    prose_entry = {
        "question_type": "fill_blank",
        "options": {},
        "correct_answer": "线粒体基质",
    }
    assert evaluate_answer(prose_entry, "线粒体基质").verdict == "correct"
    assert evaluate_answer(prose_entry, "线粒体内部基质").verdict is None
