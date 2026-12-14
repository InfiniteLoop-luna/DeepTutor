"""Generate and cache two-level Socratic practice hints per question digest."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from typing import Any, Literal

from deeptutor.agents._shared.json_output import extract_json_object
from deeptutor.services.llm import LLMError, complete
from deeptutor.services.llm.reasoning_params import RETRY_REASONING_EFFORT

from .storage import PracticeStore
from .variants import QuestionVariantStore, _is_reasoning_starved, question_variant_digest

logger = logging.getLogger(__name__)

_HINT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS practice_question_hints (
    entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
    question_digest TEXT NOT NULL,
    hint_level_1 TEXT NOT NULL,
    hint_level_2 TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'zh',
    updated_at REAL NOT NULL
);
"""

_MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")

_HINT_PROMPT_ZH = """
你是一位善于苏格拉底式启发教学的学科导师。学习者正在独立重做一道练习题并请求提示。
输入 JSON 包含题干、选项、参考答案与解析（仅供参考，严禁泄露给学习者）。

请为本题设计递进的两级阶梯提示（每级 1–2 句话，简洁清晰，公式使用 KaTeX `$...$`）：
1. `hint_1`（第 1 级 · 破题切入点）：只点明本题的核心考查概念、审题题眼或应该往哪个方向思考（可以用一个启发式反问结尾）。严禁给出具体公式代入结果、选项字母或最终答案！
2. `hint_2`（第 2 级 · 核心公式/首步支架）：给出解题所需的核心公式、定理或第一步关键变形/辅助线作法，把最后的计算与判断留给学习者自己完成。严禁直接写出最终答案或排除出唯一选项！

只返回一个合法 JSON 对象（LaTeX 反斜杠需正确转义）：
{"hint_1": "...", "hint_2": "..."}
""".strip()

_HINT_PROMPT_EN = """
You are a Socratic tutor helping a learner who is stuck while practicing a question.
The input JSON includes the question, options, reference answer, and explanation (for your reference only — NEVER leak the final answer).

Write two progressive hints (1–2 concise sentences each; use KaTeX `$...$` for math):
1. `hint_1` (Level 1 · Entry Point): Point out the key concept tested, the crucial clue in the stem, or a guiding question that unlocks the approach. NEVER reveal plugged-in values, option letters, or the final answer.
2. `hint_2` (Level 2 · Key Formula / First Step): Provide the core formula, theorem, or first algebraic/structural transformation needed, leaving the remaining calculation and conclusion to the learner. NEVER state the final answer.

Return ONLY a valid JSON object:
{"hint_1": "...", "hint_2": "..."}
""".strip()


class HintsUnavailable(ValueError):
    """Hints could not be generated for this question."""


def _ensure_hint_table(conn: sqlite3.Connection) -> None:
    conn.executescript(_HINT_TABLE_SQL)


def _hint_digest(entry: dict[str, Any], mother_context: dict[str, str] | None) -> str:
    payload = json.dumps([question_variant_digest(entry), mother_context or {}], sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PracticeHintStore(PracticeStore):
    """Match hints to the entry, language and mother analysis used to write them."""

    def get(
        self,
        entry: dict[str, Any],
        language: str = "zh",
        *,
        mother_context: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        entry_id = int(entry["id"])
        digest = _hint_digest(entry, mother_context)
        lang = "en" if language == "en" else "zh"
        with self.connect() as conn:
            _ensure_hint_table(conn)
            row = conn.execute(
                """
                SELECT question_digest, hint_level_1, hint_level_2, language, updated_at
                FROM practice_question_hints
                WHERE entry_id = ?
                """,
                (entry_id,),
            ).fetchone()
        if row is None or row["question_digest"] != digest or row["language"] != lang:
            return None
        h1 = str(row["hint_level_1"] or "").strip()
        h2 = str(row["hint_level_2"] or "").strip()
        if not (h1 and h2):
            return None
        return {
            "hint_1": h1,
            "hint_2": h2,
            "language": lang,
            "cached": True,
            "updated_at": float(row["updated_at"] or 0.0),
        }

    def save(
        self,
        entry: dict[str, Any],
        *,
        hint_1: str,
        hint_2: str,
        language: str = "zh",
        mother_context: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        entry_id = int(entry["id"])
        digest = _hint_digest(entry, mother_context)
        lang = "en" if language == "en" else "zh"
        clean_1 = hint_1.strip()[:1200]
        clean_2 = hint_2.strip()[:1500]
        now = time.time()
        with self.connect() as conn:
            _ensure_hint_table(conn)
            conn.execute(
                """
                INSERT INTO practice_question_hints (
                    entry_id, question_digest, hint_level_1, hint_level_2, language, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    question_digest = excluded.question_digest,
                    hint_level_1 = excluded.hint_level_1,
                    hint_level_2 = excluded.hint_level_2,
                    language = excluded.language,
                    updated_at = excluded.updated_at
                """,
                (entry_id, digest, clean_1, clean_2, lang, now),
            )
        return {
            "hint_1": clean_1,
            "hint_2": clean_2,
            "language": lang,
            "cached": False,
            "updated_at": now,
        }


def _extract_hints(raw: str) -> tuple[str, str] | None:
    if not raw or not raw.strip() or _is_reasoning_starved(raw):
        return None
    try:
        parsed = extract_json_object(raw, repair=True)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    h1 = str(parsed.get("hint_1") or parsed.get("level_1") or "").strip()
    h2 = str(parsed.get("hint_2") or parsed.get("level_2") or "").strip()
    if not h1 or not h2:
        return None
    return h1, h2


async def generate_question_hints(
    entry: dict[str, Any],
    *,
    language: Literal["zh", "en"] = "zh",
    db_path=None,
) -> dict[str, Any]:
    """Return cached hints or generate and persist a fresh two-step hint pair."""
    lang: Literal["zh", "en"] = "en" if language == "en" else "zh"
    hint_store = PracticeHintStore(db_path) if db_path is not None else None
    mother_context: dict[str, str] = {}
    if hint_store is not None:
        saved_plan = QuestionVariantStore(db_path).get(entry)
        if saved_plan:
            if saved_plan.get("core_method"):
                mother_context["core_method"] = saved_plan["core_method"][:800]
            if saved_plan.get("analysis"):
                mother_context["mother_analysis"] = saved_plan["analysis"][:1200]
        cached = hint_store.get(entry, lang, mother_context=mother_context)
        if cached is not None:
            return cached

    stem = _MARKDOWN_IMAGE.sub("", str(entry.get("question") or "")).strip()
    if not stem:
        raise HintsUnavailable("hints_need_text")

    payload: dict[str, Any] = {
        "question": stem[:6000],
        "question_type": str(entry.get("question_type") or ""),
        "options": entry.get("options") or {},
        "correct_answer": str(entry.get("correct_answer") or "")[:1000],
        "explanation": str(entry.get("explanation") or "")[:2500],
        "language": lang,
        **mother_context,
    }

    system_prompt = _HINT_PROMPT_EN if lang == "en" else _HINT_PROMPT_ZH
    prompt_text = json.dumps(payload, ensure_ascii=False)

    attempts: tuple[tuple[str | None, int], ...] = (
        ("none", 2048),
        (RETRY_REASONING_EFFORT, 4096),
        (None, 8192),
    )
    pair: tuple[str, str] | None = None
    for effort, tokens in attempts:
        try:
            raw = await complete(
                prompt_text,
                system_prompt=system_prompt,
                response_format={"type": "json_object"},
                allow_image_fallback=False,
                max_retries=0,
                max_tokens=tokens,
                reasoning_effort=effort,
            )
        except LLMError:
            if effort == "none":
                continue
            raise
        pair = _extract_hints(raw)
        if pair is not None:
            break

    if pair is None:
        raise HintsUnavailable("hints_generation_failed")

    hint_1, hint_2 = pair
    if hint_store is not None:
        return hint_store.save(
            entry, hint_1=hint_1, hint_2=hint_2, language=lang, mother_context=mother_context
        )
    return {
        "hint_1": hint_1[:1200],
        "hint_2": hint_2[:1500],
        "language": lang,
        "cached": False,
        "updated_at": time.time(),
    }


__all__ = ["HintsUnavailable", "PracticeHintStore", "generate_question_hints"]
