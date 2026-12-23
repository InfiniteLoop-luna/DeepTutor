"""Deterministic objective & math fill-in-the-blank grading with partial-credit support.

Qualitative prose and open-ended derivations return ``verdict=None`` so the practice
workflow can escalate to the multimodal AI Judge or learner self-assessment.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from fractions import Fraction
import json
import math
import operator
import re
from typing import Literal

from deeptutor.learning.grading import numeric_equivalent

from .parts import decode_answers, rescale_parts

AnswerVerdict = Literal["correct", "partial", "incorrect"]


@dataclass(frozen=True, slots=True)
class AnswerEvaluation:
    verdict: AnswerVerdict | None
    matched_blanks: int = 0
    total_blanks: int = 0
    part_results: tuple[dict, ...] = ()

    @property
    def correct_bool(self) -> bool | None:
        if self.verdict is None:
            return None
        return self.verdict == "correct"


def _true_false(value: object) -> bool | None:
    text = str(value).strip().casefold()
    if text in {"true", "t", "对", "正确", "yes", "y", "1", "√", "✓"}:
        return True
    if text in {"false", "f", "错", "错误", "no", "n", "0", "×", "✗"}:
        return False
    return None


# ── Fill-in-the-blank math & LaTeX canonicalizer ──────────────────

_WRAPPER_MACROS = re.compile(
    r"\\(?:text|mathrm|mathbf|mathit|mathsf|operatorname|displaystyle|textstyle)\s*\{([^{}]*)\}"
)
_SIZING_TOKENS = re.compile(
    r"\\(?:left|right|bigl|bigr|Bigl|Bigr|biggl|biggr|Biggl|Biggr|,|;|!|quad|qquad)(?![a-zA-Z])"
)
_FRAC_MACRO = re.compile(r"\\(?:d|t|c)?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}")
_NTH_ROOT_MACRO = re.compile(r"\\sqrt\s*\[\s*([^\[\]]+)\s*\]\s*\{([^{}]+)\}")
_SQRT_MACRO = re.compile(r"\\sqrt\s*\{([^{}]+)\}")
_SQRT_BARE = re.compile(r"\\sqrt\s*([0-9a-zA-Z])")
_SUPERSCRIPT_BRACE = re.compile(r"\^\s*\{([^{}]+)\}")
_VAR_ASSIGN_PREFIX = re.compile(r"^([a-zA-Z])\s*=\s*(.+)$")
_MULTI_BLANK_SEP = re.compile(r"[;；\n]+")

_FULLWIDTH_TRANS = str.maketrans(
    {
        "＋": "+",
        "－": "-",
        "−": "-",
        "–": "-",
        "—": "-",
        "×": "*",
        "·": "*",
        "÷": "/",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "｛": "{",
        "｝": "}",
        "，": ",",
        "＝": "=",
        "％": "%",
        "π": "pi",
        "∞": "inf",
    }
)

_ALLOWED_VARS = frozenset({"x", "y", "z", "a", "b", "c", "m", "n", "t", "k"})


def _strip_math_delimiters(raw: str) -> str:
    text = raw.strip()
    for left, right in (("$$", "$$"), ("$", "$"), (r"\(", r"\)"), (r"\[", r"\]")):
        if text.startswith(left) and text.endswith(right) and len(text) >= len(left) + len(right):
            inner = text[len(left) : len(text) - len(right)].strip()
            if left == "$" and "$" in inner:
                break
            text = inner
    return text.rstrip("。. ")


def _normalize_latex_surface(raw: str) -> str:
    text = _strip_math_delimiters(raw).translate(_FULLWIDTH_TRANS)
    for _ in range(4):
        next_text = _WRAPPER_MACROS.sub(r"\1", text)
        if next_text == text:
            break
        text = next_text
    text = _SIZING_TOKENS.sub(" ", text)
    text = (
        text.replace(r"\leqslant", "<=")
        .replace(r"\geqslant", ">=")
        .replace(r"\leq", "<=")
        .replace(r"\geq", ">=")
        .replace("≤", "<=")
        .replace("≥", ">=")
        .replace(r"\neq", "!=")
        .replace("≠", "!=")
        .replace(r"\infty", "inf")
        .replace("+inf", "inf")
        .replace(r"\pi", "pi")
        .replace(r"\times", "*")
        .replace(r"\cdot", "*")
        .replace(r"\div", "/")
        .replace(r"\{", "{")
        .replace(r"\}", "}")
        .replace(r"\%", "%")
    )
    return "".join(text.split())


def _latex_to_python_expr(norm: str) -> str:
    # Expand scientific notation before inserting implicit multiplication around e.
    expr = re.sub(
        r"(\d+(?:\.\d*)?|\.\d+)[eE]([+-]?)(\d+)",
        lambda m: f"({m[1]}{'/' if m[2] == '-' else '*'}10^({m[3]}))",
        norm,
    )
    for _ in range(6):
        updated = _FRAC_MACRO.sub(r"((\1)/(\2))", expr)
        updated = _NTH_ROOT_MACRO.sub(r"((\2)**(1/(\1)))", updated)
        updated = _SQRT_MACRO.sub(r"((\1)**0.5)", updated)
        updated = _SQRT_BARE.sub(r"((\1)**0.5)", updated)
        updated = _SUPERSCRIPT_BRACE.sub(r"**(\1)", updated)
        if updated == expr:
            break
        expr = updated
    expr = expr.replace("^", "**")
    # Percentage suffix: 50% -> (50/100)
    expr = re.sub(r"(\d+(?:\.\d+)?)%", r"((\1)/100)", expr)
    # Protect 'pi' temporarily while inserting implicit multiplication: 2x -> 2*x, 2(x+1) -> 2*(x+1)
    expr = expr.replace("pi", "§")
    expr = re.sub(r"(\d)([a-zA-Z§(])", r"\1*\2", expr)
    expr = re.sub(r"([)a-zA-Z§])(\()", r"\1*\2", expr)
    expr = re.sub(r"(\))([0-9a-zA-Z§])", r"\1*\2", expr)
    expr = re.sub(r"([a-zA-Z§])([a-zA-Z§])", r"\1*\2", expr)
    expr = re.sub(r"([a-zA-Z§])([a-zA-Z§])", r"\1*\2", expr)
    return expr.replace("§", "pi")


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_numeric_ast(node: ast.AST) -> complex | float:
    if isinstance(node, ast.Expression):
        return _eval_numeric_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id == "pi":
            return math.pi
        if node.id == "e":
            return math.e
        raise ValueError(f"Unsupported symbol: {node.id}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_numeric_ast(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_numeric_ast(node.left)
        right = _eval_numeric_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 64:
            raise ValueError("Exponent too large")
        return _BIN_OPS[type(node.op)](left, right)
    raise ValueError("Unsupported syntax")


def _parse_math_ast(expr_text: str) -> tuple[ast.Expression, set[str]] | None:
    if not expr_text or len(expr_text) > 200:
        return None
    if not re.fullmatch(r"[0-9a-zA-Z_+*/().\s-]+", expr_text):
        return None
    try:
        tree = ast.parse(expr_text, mode="eval")
    except SyntaxError:
        return None
    names: set[str] = set()
    for sub in ast.walk(tree):
        if isinstance(sub, ast.Name):
            if sub.id in {"pi", "e"}:
                continue
            if sub.id not in _ALLOWED_VARS:
                return None
            names.add(sub.id)
        elif not isinstance(
            sub,
            (
                ast.Expression,
                ast.Constant,
                ast.BinOp,
                ast.UnaryOp,
                ast.Load,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.Pow,
                ast.UAdd,
                ast.USub,
            ),
        ):
            return None
    return tree, names


# A sorted string represents a product of single-letter variables ("xxy" = x²y).
# The empty string is the constant term, and the empty dictionary represents zero.
_Polynomial = dict[str, Fraction]


def _bounded_polynomial(terms: _Polynomial) -> _Polynomial:
    result = {term: coeff for term, coeff in terms.items() if coeff}
    if len(result) > 64 or any(
        len(term) > 16 or max(coeff.numerator.bit_length(), coeff.denominator.bit_length()) > 512
        for term, coeff in result.items()
    ):
        raise ValueError("Polynomial exceeds local grading limits")
    return result


def _polynomial_product(left: _Polynomial, right: _Polynomial) -> _Polynomial:
    if len(left) * len(right) > 512:
        raise ValueError("Polynomial product exceeds local grading limits")
    result: _Polynomial = {}
    for lhs, a in left.items():
        for rhs, b in right.items():
            term = "".join(sorted(lhs + rhs))
            result[term] = result.get(term, 0) + a * b
    return _bounded_polynomial(result)


def _polynomial(node: ast.AST, source: str) -> _Polynomial:
    """Expand small rational-coefficient polynomials; defer expressions with domain restrictions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        # Preserve the written decimal before Python rounds its AST value to a float.
        coefficient = Fraction(ast.get_source_segment(source, node) or "")
        return _bounded_polynomial({"": coefficient})
    if isinstance(node, ast.Name) and node.id in _ALLOWED_VARS:
        return {node.id: Fraction(1)}
    if isinstance(node, ast.UnaryOp):
        operand = _polynomial(node.operand, source)
        return operand if isinstance(node.op, ast.UAdd) else {m: -c for m, c in operand.items()}
    if not isinstance(node, ast.BinOp):
        raise ValueError("Unsupported polynomial syntax")

    left = _polynomial(node.left, source)
    right = _polynomial(node.right, source)
    if isinstance(node.op, (ast.Add, ast.Sub)):
        for term, coefficient in right.items():
            left[term] = left.get(term, 0) + (
                coefficient if isinstance(node.op, ast.Add) else -coefficient
            )
        return _bounded_polynomial(left)
    if isinstance(node.op, ast.Mult):
        return _polynomial_product(left, right)
    if right.keys() == {""}:
        scalar = right[""]
        if isinstance(node.op, ast.Div):
            return _bounded_polynomial({term: coeff / scalar for term, coeff in left.items()})
        if isinstance(node.op, ast.Pow) and scalar.denominator == 1 and 1 <= scalar <= 16:
            result = left
            for _ in range(scalar.numerator - 1):
                result = _polynomial_product(result, left)
            return result
    raise ValueError("Division or power outside the supported polynomial domain")


def _close_values(left: complex | float, right: complex | float) -> bool:
    if isinstance(left, complex) or isinstance(right, complex):
        lc, rc = complex(left), complex(right)
        return math.isclose(lc.real, rc.real, rel_tol=1e-9, abs_tol=1e-9) and math.isclose(
            lc.imag, rc.imag, rel_tol=1e-9, abs_tol=1e-9
        )
    if not (math.isfinite(left) and math.isfinite(right)):
        return False
    return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)


def _match_math_or_text_atom(expected_raw: str, actual_raw: str) -> bool | None:
    exp_norm = _normalize_latex_surface(expected_raw)
    act_norm = _normalize_latex_surface(actual_raw)
    if not exp_norm or not act_norm:
        return False if exp_norm else None

    # Allow omitting a leading single-variable assignment when the other side has it (e.g. "x=2" vs "2").
    exp_assign = _VAR_ASSIGN_PREFIX.match(exp_norm)
    act_assign = _VAR_ASSIGN_PREFIX.match(act_norm)
    if exp_assign and act_assign and exp_assign.group(1).casefold() != act_assign.group(1).casefold():
        return False
    if exp_assign:
        exp_norm = exp_assign.group(2)
    if act_assign:
        act_norm = act_assign.group(2)

    if exp_norm.casefold() == act_norm.casefold():
        return True

    # Unordered finite set literal: {1, 2} vs {2, 1}
    if (
        exp_norm.startswith("{")
        and exp_norm.endswith("}")
        and act_norm.startswith("{")
        and act_norm.endswith("}")
        and ":" not in exp_norm
        and "|" not in exp_norm
    ):
        exp_items = [p for p in exp_norm[1:-1].split(",") if p]
        act_items = [p for p in act_norm[1:-1].split(",") if p]
        if len(exp_items) != len(act_items):
            return False
        used: set[int] = set()
        for e_item in exp_items:
            matched_idx = None
            undecided = False
            for idx, a_item in enumerate(act_items):
                if idx in used:
                    continue
                match = _match_math_or_text_atom(e_item, a_item)
                if match is True:
                    matched_idx = idx
                    break
                if match is None:
                    undecided = True
            if matched_idx is None:
                return None if undecided else False
            used.add(matched_idx)
        return True

    exp_source = _latex_to_python_expr(exp_norm)
    act_source = _latex_to_python_expr(act_norm)
    exp_parsed = _parse_math_ast(exp_source)
    act_parsed = _parse_math_ast(act_source)
    if exp_parsed is not None and act_parsed is not None:
        exp_tree, exp_vars = exp_parsed
        act_tree, act_vars = act_parsed
        try:
            if not exp_vars and not act_vars:
                return _close_values(_eval_numeric_ast(exp_tree), _eval_numeric_ast(act_tree))
            return _polynomial(exp_tree.body, exp_source) == _polynomial(act_tree.body, act_source)
        except (ZeroDivisionError, OverflowError, ValueError):
            return None

    # Pure numeric reference vs unparseable non-numeric text (e.g. expected "4", typed "unknown")
    if exp_parsed is not None and not exp_parsed[1] and re.fullmatch(r"[-+]?\d+(?:\.\d+)?", act_norm):
        return False

    # Prose or complex symbolic expressions where equivalence cannot be proved locally -> defer to AI Judge.
    return None


def _match_blank_atom(expected_raw: str, actual_raw: str) -> bool | None:
    """Prefer the shared numeric conventions, then the math canonicalizer."""
    numeric = numeric_equivalent(actual_raw, expected_raw)
    if numeric.comparable:
        if numeric.ambiguous:
            return None
        return numeric.correct
    return _match_math_or_text_atom(expected_raw, actual_raw)


def _evaluate_fill_blank(expected: str, answer: str) -> AnswerEvaluation:
    if not expected.strip() or not answer.strip():
        return AnswerEvaluation(None)

    exp_parts = [part.strip() for part in _MULTI_BLANK_SEP.split(expected.strip()) if part.strip()]
    if len(exp_parts) > 1:
        act_parts = [part.strip() for part in _MULTI_BLANK_SEP.split(answer.strip()) if part.strip()]
        if len(act_parts) != len(exp_parts):
            # Also try comma split when expected used semicolons and learner used commas on simple scalars
            comma_parts = [part.strip() for part in re.split(r"[,，]+", answer.strip()) if part.strip()]
            if len(comma_parts) == len(exp_parts) and not any("(" in p or "[" in p or "{" in p for p in exp_parts):
                act_parts = comma_parts
        if len(act_parts) == len(exp_parts):
            outcomes = [_match_blank_atom(e, a) for e, a in zip(exp_parts, act_parts)]
            if any(item is None for item in outcomes):
                return AnswerEvaluation(None)
            matched = sum(1 for item in outcomes if item is True)
            if matched == len(exp_parts):
                return AnswerEvaluation("correct", matched_blanks=matched, total_blanks=len(exp_parts))
            if matched > 0:
                return AnswerEvaluation("partial", matched_blanks=matched, total_blanks=len(exp_parts))
            return AnswerEvaluation("incorrect", matched_blanks=0, total_blanks=len(exp_parts))
        return AnswerEvaluation(None)

    single = _match_blank_atom(expected, answer)
    if single is None:
        return AnswerEvaluation(None)
    return AnswerEvaluation(
        "correct" if single else "incorrect",
        matched_blanks=1 if single else 0,
        total_blanks=1,
    )


_MULTI_CHOICE_TYPES = {"multi_choice", "multiple_select"}
_OPEN_RESPONSE_TYPES = {"qualitative", "short_answer", "essay", "free_response", "coding"}


def _choice_keys(value: str, options: dict, kind: str) -> set[str]:
    def folded(text: str) -> str:
        return " ".join(text.strip().upper().split())

    target = folded(value)
    if not target:
        return set()
    # An option's text can contain commas. Match it before splitting key lists.
    for key, text in options.items():
        label = folded(str(key))
        body = folded(str(text))
        matches = {label}
        if body:
            matches.update({body, folded(f"{key}. {text}"), folded(f"{key}) {text}")})
        if target in matches:
            return {str(key)}
    parts = {part.strip().upper() for part in re.split(r"[,;，；\s]+", value) if part.strip()}
    if kind in _MULTI_CHOICE_TYPES and len(parts) == 1 and not parts <= options.keys():
        parts = set(value.strip().upper())
    return parts


def allows_multiple_selections(question_type: str, options: dict, correct_answer: str) -> bool:
    """Expose the input mode without exposing a paper's marking key."""
    kind = question_type.strip().lower()
    if not options or kind in _OPEN_RESPONSE_TYPES:
        return False
    if kind in _MULTI_CHOICE_TYPES:
        return True
    expected = _choice_keys(correct_answer, options, kind)
    return len(expected) > 1 and expected <= options.keys()


def _evaluate_parts(entry: dict, answer: str) -> AnswerEvaluation:
    parts = entry.get("parts") or json.loads(entry.get("parts_json") or "[]")
    if not parts:
        return AnswerEvaluation(None)
    if entry.get("points") is not None:
        parts = rescale_parts(parts, entry["points"])
    answers = decode_answers(answer, len(parts))
    results = []
    for part, value in zip(parts, answers, strict=True):
        evaluation = evaluate_answer(part, value) if value.strip() else AnswerEvaluation("incorrect")
        score = None
        if evaluation.verdict == "correct":
            score = part["points"]
        elif evaluation.verdict == "incorrect":
            score = 0.0
        elif evaluation.verdict == "partial":
            score = part["points"] * evaluation.matched_blanks / evaluation.total_blanks
        results.append({
            "points": part["points"], "earned_points": score, "verdict": evaluation.verdict,
            "correct_answer": part["correct_answer"], "explanation": part["explanation"],
        })
    verdicts = {item["verdict"] for item in results}
    verdict: AnswerVerdict | None = None
    if None not in verdicts:
        verdict = "correct" if verdicts == {"correct"} else (
            "incorrect" if verdicts == {"incorrect"} else "partial"
        )
    return AnswerEvaluation(
        verdict, sum(item["verdict"] == "correct" for item in results), len(parts), tuple(results)
    )


def evaluate_answer(entry: dict, answer: str) -> AnswerEvaluation:
    """Evaluate a learner's answer across objective and fill-in-the-blank questions."""
    kind = str(entry.get("question_type") or "").strip().lower()
    if kind == "multipart":
        return _evaluate_parts(entry, answer)
    raw_options = entry.get("options")
    if raw_options is None:
        try:
            raw_options = json.loads(entry.get("options_json") or "{}")
        except ValueError:
            raw_options = {}
    options = raw_options if isinstance(raw_options, dict) else {}

    if kind in {"concept", "true_false"} and not options:
        expected_bool = _true_false(entry.get("correct_answer"))
        if expected_bool is None:
            return AnswerEvaluation(None)
        is_right = _true_false(answer) is expected_bool
        return AnswerEvaluation("correct" if is_right else "incorrect", int(is_right), 1)

    expected = str(entry.get("correct_answer") or "").strip()
    if kind in {"fill_in_blank", "short_answer"} and not options:
        numeric = numeric_equivalent(str(answer or ""), expected)
        # Only an unambiguous numeric pair is objective; text stays self-assessed.
        if numeric.comparable:
            if numeric.ambiguous:
                return AnswerEvaluation(None)
            return AnswerEvaluation(
                "correct" if numeric.correct else "incorrect",
                matched_blanks=1 if numeric.correct else 0,
                total_blanks=1,
            )
        return AnswerEvaluation(None)
    if kind == "fill_blank" and not options:
        return _evaluate_fill_blank(expected, str(answer or ""))

    if not options or not expected or kind in _OPEN_RESPONSE_TYPES:
        return AnswerEvaluation(None)

    expected_keys = _choice_keys(expected, options, kind)
    actual_keys = _choice_keys(str(answer or ""), options, kind)
    if not expected_keys or not expected_keys <= options.keys():
        return AnswerEvaluation(None)  # A malformed legacy answer key must never invent a grade.
    if not actual_keys:
        return AnswerEvaluation("incorrect", 0, len(expected_keys))
    if actual_keys == expected_keys:
        return AnswerEvaluation("correct", len(expected_keys), len(expected_keys))
    if (
        (kind in _MULTI_CHOICE_TYPES or len(expected_keys) > 1)
        and actual_keys < expected_keys
    ):
        return AnswerEvaluation("partial", len(actual_keys), len(expected_keys))
    return AnswerEvaluation("incorrect", 0, len(expected_keys))


def check_answer(entry: dict, answer: str) -> bool | None:
    """Boolean compatibility wrapper: ``True`` only when 100% ``correct``."""
    return evaluate_answer(entry, answer).correct_bool


__all__ = ["AnswerEvaluation", "AnswerVerdict", "allows_multiple_selections", "check_answer", "evaluate_answer"]
