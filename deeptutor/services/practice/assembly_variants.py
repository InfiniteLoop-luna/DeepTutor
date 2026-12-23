"""Fill a bounded number of blueprint gaps using linked, validated variants."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
import json
import logging
from typing import Any

from deeptutor.services.llm import LLMError

from . import variants
from .assembler import canonical_question_type

logger = logging.getLogger(__name__)
_GENERATION_TIMEOUT = 120


def _family(plan_store: variants.QuestionVariantStore, entry_id: int) -> list[str] | None:
    # The direct entry lookup also returns archived conversations.
    with plan_store.connect() as conn:
        visible = conn.execute(
            """SELECT 1 FROM notebook_entries n LEFT JOIN sessions s ON n.session_id=s.id
               WHERE n.id=? AND n.parent_entry_id IS NULL AND s.deleted_at IS NULL
                 AND COALESCE(n.result,'')!='voided'""",
            (entry_id,),
        ).fetchone()
        if not visible:
            return None
        return [
            row["question"]
            for row in conn.execute(
                """SELECT n.question FROM notebook_entries n
                   LEFT JOIN sessions s ON n.session_id=s.id
                   WHERE n.parent_entry_id=? AND s.deleted_at IS NULL ORDER BY n.id""",
                (entry_id,),
            )
        ]


async def _candidate(
    entry: dict,
    plan: dict,
    *,
    kind: str,
    difficulty: str,
    avoid: list[str],
    language: str,
    budget: list[int],
) -> dict | None:
    source = variants._mother_question_source(entry)
    source_norm = " ".join(source["question"].split())
    seen = {" ".join(text.split()) for text in avoid}

    def accept(row: dict) -> dict | None:
        raw_type = canonical_question_type(str(row.get("question_type") or ""))
        if not raw_type or (kind and kind != raw_type):
            return None
        level = str(row.get("difficulty") or "").strip().lower()
        if level not in {"easy", "medium", "hard"} or (difficulty and difficulty != level):
            return None
        candidate = variants._normalize_one_variant_row(
            {**row, "question_type": raw_type, "difficulty": level}, source_norm=source_norm
        )
        if not candidate or " ".join(candidate["question"].split()) in seen:
            return None
        if raw_type in {"fill_blank", "short_answer"} and candidate["options"]:
            return None
        if raw_type == "multi_choice" and (
            len(candidate["options"]) < 3 or "," not in candidate["correct_answer"]
        ):
            return None
        return candidate

    # Reuse saved analysis only when its source digest matches. Assembly should
    # never replace the learner's existing analysis or its list of proposals.
    for row in plan.get("variants", []):
        if candidate := accept(row):
            return candidate

    target = difficulty or str(entry.get("difficulty") or "").strip().lower()
    tier_index = {"easy": 0, "medium": 1, "hard": 2}.get(target, 1)
    tier = variants._TIERS[tier_index]
    prompt = {
        **source,
        "correct_answer": source["correct_answer"] or plan.get("reference_answer", ""),
        "core_method": plan.get("core_method", ""),
        "language": "English" if language == "en" else "Simplified Chinese",
        "target_question_type": kind,
        "target_difficulty": tier.difficulty,
        "avoid_questions": [text[:500] for text in avoid[-10:]],
    }
    instruction = tier.instruction
    if kind:
        instruction += f" 本题必须采用 {kind} 题型。"
    system = (
        variants._VARIANT_PROMPT.replace(
            "{{TIER_NAME}}", variants._tier_label(tier_index, language)
        )
        .replace("{{TIER_SEP}}", " | " if language == "en" else "｜")
        .replace("{{TIER_INSTRUCTION}}", instruction)
        .replace("{{TARGET_DIFFICULTY}}", tier.difficulty)
    )
    candidate, _ = await variants._request_with_ladder(
        json.dumps(prompt, ensure_ascii=False),
        system_prompt=system,
        accept=accept,
        budget_cap=budget,
        fast_start=True,
    )
    if candidate:
        variants._fill_tier_labels([candidate], language, [tier_index])
    return candidate


async def fill_variant_gaps(
    store: Any,
    *,
    seeds: list[dict],
    missing: int,
    missing_types: dict[str, int],
    missing_difficulties: dict[str, int],
    language: str,
) -> tuple[list[int], list[str]]:
    """Return only newly filed IDs. The caller reruns allocation using the live bank."""
    if missing <= 0:
        return [], []
    english = language == "en"
    if not seeds:
        return [], [
            "No eligible source question for variants." if english else "缺少符合条件的母题。"
        ]

    plan_store = variants.QuestionVariantStore(store.db_path)
    budget = [variants._PURE_REASONER_MAX_TOKENS]
    saved: list[int] = []
    stems: list[str] = []
    kinds = list(Counter(missing_types).elements())
    levels = list(Counter(missing_difficulties).elements())
    parents = deque(seed["entry_id"] for seed in seeds)
    deadline = asyncio.get_running_loop().time() + _GENERATION_TIMEOUT
    slots = min(missing, variants.MAX_VARIANTS)
    slot = 0
    while parents and slot < slots:
        entry_id = parents.popleft()
        entry = await store.get_notebook_entry(entry_id)
        if not entry or len(variants._readable_question(entry)) < 2:
            continue
        previous = await asyncio.to_thread(_family, plan_store, entry_id)
        if previous is None:
            continue
        parents.append(entry_id)
        plan = await asyncio.to_thread(plan_store.get, entry)
        try:
            # A slow provider has one shared time budget for the whole paper.
            # Cancellation must never interrupt an in-progress database save.
            async with asyncio.timeout_at(deadline):
                candidate = await _candidate(
                    entry,
                    plan or {},
                    kind=kinds[slot] if slot < len(kinds) else "",
                    difficulty=levels[slot] if slot < len(levels) else "",
                    avoid=previous + stems,
                    language=language,
                    budget=budget,
                )
        except (LLMError, TimeoutError) as exc:
            logger.warning("Assembly variant generation failed (%s)", type(exc).__name__)
            return saved, [
                "AI generation failed. Available questions were kept."
                if english
                else "AI 生成变式失败，已保留可用题目。"
            ]
        slot += 1
        if not candidate:
            continue
        current = await store.get_notebook_entry(entry_id)
        if (
            not current
            or variants.question_variant_digest(entry) != variants.question_variant_digest(current)
            or current["textbook_section_id"] != entry["textbook_section_id"]
            or current["error_causes"] != entry["error_causes"]
            or await asyncio.to_thread(_family, plan_store, entry_id) is None
        ):
            continue
        result = await variants.save_variants(store, current, [candidate])
        if result["created"]:
            saved.extend(result["ids"])
        if result["ids"]:
            stems.append(candidate["question"])

    warnings = []
    if missing > variants.MAX_VARIANTS:
        warnings.append(
            f"Up to {variants.MAX_VARIANTS} variants can be added per assembly."
            if english
            else f"每次组卷最多补充 {variants.MAX_VARIANTS} 道变式。"
        )
    if len(stems) < slots:
        warnings.append(
            "Some gaps had no valid matching variant."
            if english
            else "部分缺口没有通过校验的匹配变式。"
        )
    return saved, warnings
