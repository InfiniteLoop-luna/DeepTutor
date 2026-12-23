"""Shared-stem questions. Each attempt is still one scheduled notebook entry."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

MAX_PARTS = 20


class PartPrompt(BaseModel):
    question: str
    question_type: Literal[
        "single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"
    ]
    options: dict[str, str]
    points: float = Field(gt=0, allow_inf_nan=False)
    knowledge_points: list[str]
    textbook_section_id: str


class QuestionPart(PartPrompt):
    correct_answer: str
    explanation: str


class PartResult(BaseModel):
    verdict: Literal["correct", "partial", "incorrect"] | None
    earned_points: float | None
    points: float
    correct_answer: str
    explanation: str


def normalize_parts(
    raw: object, allowed_sections: set[str] | None, db_path: Path | None = None
) -> list[dict]:
    from .importing import normalize_question

    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PARTS:
        raise ValueError(f"Provide 1 to {MAX_PARTS} question parts")
    parts = []
    for index, part in enumerate(raw, 1):
        if not isinstance(part, dict):
            raise ValueError(f"Part {index} must be a question object")
        row = {str(k).strip().lower(): v for k, v in part.items()}
        if any(k in row for k in ("parts", "小问")):
            raise ValueError("Question parts cannot be nested")
        try:
            question = normalize_question(row, allowed_sections=allowed_sections, db_path=db_path)
            question["textbook_section_id"] = question.get("textbook_section_id") or ""
            raw_points = row.get("points", row.get("分值", 1))
            points = float(raw_points)
            if isinstance(raw_points, bool) or not math.isfinite(points) or not 0 < points <= 10000:
                raise ValueError("Points must be between 0 (exclusive) and 10000")
            topics = row.get("knowledge_points", row.get("知识点", []))
            if isinstance(topics, str):
                topics = [topics] if topics.strip() else []
            if (
                not isinstance(topics, list)
                or len(topics) > 20
                or any(not isinstance(t, str) or not t.strip() or len(t) > 100 for t in topics)
            ):
                raise ValueError("Use at most 20 knowledge points of up to 100 characters")
            parts.append(
                QuestionPart(
                    **question,
                    points=points,
                    knowledge_points=list(dict.fromkeys(t.strip() for t in topics)),
                ).model_dump()
            )
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"Part {index}: {exc}") from exc
    return parts


def part_suffix(parts: list[dict]) -> str:
    """Keep legacy search, printing, hints and dedup aware of all prompts."""
    text = []
    for number, part in enumerate(parts, 1):
        text.append(f"\n\n({number}) {part['question']}")
        for key, value in part["options"].items():
            text.append(f"\n\n{key}. {value}")
    return "".join(text)


def shared_stem(question: str, parts: list[dict]) -> str:
    return question.removesuffix(part_suffix(parts)) if parts else question


def part_text(parts: list[dict], field: str) -> str:
    return "\n\n".join(f"({i}) {p[field]}" for i, p in enumerate(parts, 1) if p[field])


def decode_answers(answer: str, count: int) -> list[str]:
    if not answer.strip():
        return [""] * count
    try:
        values = json.loads(answer)
    except (ValueError, RecursionError):
        values = None
    if (
        not isinstance(values, list)
        or len(values) != count
        or any(not isinstance(v, str) for v in values)
    ):
        raise ValueError("Provide one answer string per part, in order")
    return values


def default_points(parts_json: str) -> float:
    return (
        math.fsum(part["points"] for part in json.loads(parts_json))
        if parts_json and parts_json != "[]"
        else 1.0
    )


def rescale_parts(parts: list[dict], total: float) -> list[dict]:
    if not parts:
        return []
    weight = math.fsum(p["points"] for p in parts)
    return [{**p, "points": total * (p["points"] / weight)} for p in parts]


def public_parts(parts: list[dict], total: float) -> list[dict]:
    return [PartPrompt.model_validate(part).model_dump() for part in rescale_parts(parts, total)]
