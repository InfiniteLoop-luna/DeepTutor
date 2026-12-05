"""Assessment values shared by producers, persistence, and the HTTP API."""

from collections.abc import Iterable
from typing import Any, Literal, get_args

AssessmentSource = Literal[
    "deep_question", "mastery_path", "immersive_reading", "book", "chat", "partner_chat", "import"
]
QuestionOriginType = Literal["conversation", "external_import", "document_analysis"]
AssessmentType = Literal["quiz", "focus_check", "qualitative", "review"]
AssessmentResult = Literal["correct", "incorrect", "partial", "ungraded", "voided"]
ErrorCause = Literal[
    "careless_reading",
    "concept_confusion",
    "strategy_stuck",
    "formula_misuse",
    "calculation_slip",
    "incomplete_cases",
]

ERROR_CAUSE_ORDER: tuple[ErrorCause, ...] = get_args(ErrorCause)
ASSESSMENT_SOURCES = frozenset(get_args(AssessmentSource))
QUESTION_ORIGIN_TYPES = frozenset(get_args(QuestionOriginType))
ASSESSMENT_TYPES = frozenset(get_args(AssessmentType))
ASSESSMENT_RESULTS = frozenset(get_args(AssessmentResult))
ERROR_CAUSES = frozenset(ERROR_CAUSE_ORDER)

_ERROR_CAUSE_ALIASES: dict[str, ErrorCause] = {
    "careless_reading": "careless_reading",
    "misread": "careless_reading",
    "审题遗漏": "careless_reading",
    "审题不清": "careless_reading",
    "审题偏差": "careless_reading",
    "concept_confusion": "concept_confusion",
    "concept": "concept_confusion",
    "概念混淆": "concept_confusion",
    "概念不清": "concept_confusion",
    "strategy_stuck": "strategy_stuck",
    "stuck": "strategy_stuck",
    "思路卡壳": "strategy_stuck",
    "没有思路": "strategy_stuck",
    "方法不当": "strategy_stuck",
    "formula_misuse": "formula_misuse",
    "formula": "formula_misuse",
    "公式误用": "formula_misuse",
    "公式记错": "formula_misuse",
    "定理误用": "formula_misuse",
    "calculation_slip": "calculation_slip",
    "calculation": "calculation_slip",
    "计算失误": "calculation_slip",
    "计算错误": "calculation_slip",
    "誊写失误": "calculation_slip",
    "incomplete_cases": "incomplete_cases",
    "incomplete": "incomplete_cases",
    "漏解": "incomplete_cases",
    "少讨论": "incomplete_cases",
    "漏解/少讨论": "incomplete_cases",
    "定义域漏讨论": "incomplete_cases",
}


def normalize_error_causes(values: Any) -> list[ErrorCause]:
    """Normalize and deduplicate error-cause identifiers in canonical order."""
    if not values:
        return []
    raw_items: Iterable[Any]
    if isinstance(values, str):
        raw_items = [part.strip() for part in values.replace("，", ",").replace("；", ",").split(",")]
    elif isinstance(values, Iterable):
        raw_items = values
    else:
        return []
    matched: set[ErrorCause] = set()
    for item in raw_items:
        key = str(item or "").strip().lower()
        if not key:
            continue
        resolved = _ERROR_CAUSE_ALIASES.get(key) or _ERROR_CAUSE_ALIASES.get(str(item).strip())
        if resolved is not None:
            matched.add(resolved)
    return [cause for cause in ERROR_CAUSE_ORDER if cause in matched]
