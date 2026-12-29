"""Assessment values shared by producers, persistence, and the HTTP API."""

from collections.abc import Iterable
import re
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

AssessmentSource = Literal[
    "deep_question",
    "mastery_path",
    "immersive_reading",
    "book",
    "chat",
    "partner_chat",
    "import",
    "manual",
]
QuestionOriginType = Literal["conversation", "external_import", "document_analysis", "manual"]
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


VerdictResult = Literal["correct", "partial", "incorrect", "ungraded"]
# A provider verdict below this confidence is recorded as ``ungraded``.
FINAL_CONFIDENCE = 0.8


_EXPLANATION_NOTE = re.compile(
    r"^\s*(?:【变式定位】|题源[：:]|原件\s*SHA-256[：:]|参考答案根据题干独立推导)"
)


def explanation_notes(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if _EXPLANATION_NOTE.match(line))


def clean_explanation(value: object) -> str:
    """Treat legacy generation placeholders as missing, including in saved variants."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    body = "\n".join(
        line for line in text.splitlines() if not _EXPLANATION_NOTE.match(line)
    ).strip()
    if body.casefold() in {"", "n/a", "none", "null", "暂无解析", "无解析", "略", "解析略", "—"}:
        return ""
    return text


def generated_explanation(payload: dict[str, Any]) -> str:
    for key in ("explanation", "solution", "解析", "解答"):
        if (text := clean_explanation(payload.get(key))) and text != payload.get("correct_answer"):
            return text
    return ""


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: VerdictResult
    confidence: float = Field(ge=0, le=1)
    feedback: str = Field(min_length=1, max_length=2000)
    reference_answer: str = Field(default="", max_length=6000)
    # The single most important element still missing or wrong (#2364), so the
    # tutor can ask exactly for it instead of drifting into side questions.
    missing: str = ""

    @field_validator("missing", mode="before")
    @classmethod
    def _bounded_missing(cls, value):
        # Optional advisory text: never let its shape invalidate a verdict.
        return str(value or "").strip()[:1000]

    def receipt(self):
        final = self.result != "ungraded" and self.confidence >= FINAL_CONFIDENCE
        result = self.result if final else "ungraded"
        receipt = {
            "result": result,
            "final": final,
            "needs_clarification": not final,
            "is_correct": True if result == "correct" else False if result == "incorrect" else None,
            "feedback": self.feedback,
            "confidence": self.confidence,
            **({"reference_answer": self.reference_answer} if self.reference_answer else {}),
        }
        if self.missing.strip() and result != "correct":
            receipt["missing"] = self.missing.strip()
        return receipt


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
