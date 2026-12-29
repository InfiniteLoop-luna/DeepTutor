"""Read, organise, and record the learner's question bank from the chat agent.

The question bank is the ``notebook_entries`` table behind
``/space/questions``: every quiz question the learner has answered, in
chat, in a quiz, or on a mastery path. It is a *different* store from
the notebooks that :mod:`deeptutor.tools.write_note` writes to — notes
are prose the learner keeps, bank entries are graded questions with a
correct answer. Before this tool existed the agent had no way to touch
the bank, so "file my wrong answers into my new question set" landed in
a notebook instead: the only writable surface it could see.

Question-bank actions:

* ``overview``  — counts + the existing category names (one call, no ids
  needed; the natural first step).
* ``list``      — entries under a filter, each prefixed with the id the
  other actions consume.
* ``organize``  — file entries into a category **by name**, creating it
  when it does not exist yet. Name-addressed on purpose: the learner
  says "my mistakes set", not "category 7", and a two-step
  create-then-file is one more place for the model to drop the ball.
* ``unfile``    — take entries back out of a category.
* ``bookmark``  — star / unstar entries for later review.
* ``diagnose``  — review progress and weak sections.
* ``assemble_set`` — preview or save a blueprint-based practice set.
* ``generate_variants`` — make linked exercises for a chosen question.
* ``record``    — write one wrong question the learner just owned up to
  in conversation (source ``partner_chat``). Partner turns are the main
  caller (#1244): the tutor coaches a photographed homework mistake and
  the question lands in the bank the family reviews, instead of dying
  in the chat transcript.

Every action is dependency-injected with ``store`` so tests never touch
a real database, and every failure returns ``ok=False`` with a sentence
the model can act on rather than raising.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from deeptutor.core.context import Attachment

logger = logging.getLogger(__name__)

ACTIONS = (
    "overview",
    "list",
    "organize",
    "unfile",
    "bookmark",
    "record",
    "diagnose",
    "assemble_set",
    "generate_variants",
)

FILTERS = ("all", "wrong", "bookmarked", "uncategorized")

# Ceilings. The bank can hold thousands of rows; a listing is a working
# set for one decision, not a dump. Both are echoed in the rendered text
# when they bite so the model knows it is seeing a slice.
DEFAULT_LIST_LIMIT = 20
MAX_LIST_LIMIT = 100
MAX_ENTRY_IDS = 200
MAX_ENTRY_ID = 2**63 - 1  # SQLite INTEGER PRIMARY KEY
MAX_QUESTION_PREVIEW = 160
MAX_ANSWER_PREVIEW = 60
MAX_CATEGORY_NAME = 100


@dataclass(frozen=True)
class QuestionBankOutcome:
    """Result of one ``question_bank`` invocation."""

    ok: bool
    action: str = ""
    text: str = ""
    error: str = ""
    # Structured echo for the frontend; deliberately small.
    summary: dict[str, Any] = field(default_factory=dict)


def _truncate(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _coerce_ids(raw: Any) -> tuple[list[int], list[str]]:
    """Parse distinct entry IDs in request order and report invalid IDs.

    Models hand back ``[3, "4", "id-5"]`` often enough that silently
    dropping the bad ones would make a partial file look complete.
    """
    if raw is None:
        return [], []
    if isinstance(raw, (int, str)):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return [], [str(raw)]
    ids: dict[int, None] = {}
    rejected: dict[str, None] = {}
    for item in raw:
        try:
            value = int(str(item).strip())
        except (TypeError, ValueError):
            rejected[str(item)] = None
            continue
        if not 1 <= value <= MAX_ENTRY_ID:
            rejected[str(item)] = None
            continue
        ids[value] = None
    return list(ids), list(rejected)


def _bulk_feedback(
    failed: list[int], missing: list[int], overflow: list[int], rejected: list[str]
) -> tuple[list[str], dict[str, Any]]:
    parts = []
    summary: dict[str, Any] = {}
    if failed:
        parts.append(f"{len(failed)} attempted question(s) could not be updated: {failed}.")
        summary.update(failed=len(failed), failed_entry_ids=failed)
    if missing:
        parts.append(f"{len(missing)} attempted question(s) are unavailable: {missing}.")
        summary.update(unavailable=len(missing), unavailable_entry_ids=missing)
    if overflow:
        parts.append(
            f"{len(overflow)} question(s) were left unattempted by the {MAX_ENTRY_IDS}-ID limit: {overflow}."
        )
        summary["skipped_due_to_limit"] = len(overflow)
        summary["unattempted_entry_ids"] = overflow
    if rejected:
        parts.append(f"Ignored {len(rejected)} invalid entry ID(s): {rejected}.")
        summary.update(invalid=len(rejected), invalid_entry_ids=rejected)
    retry_ids = failed + overflow
    if retry_ids:
        parts.append(f"Retry only these IDs, in batches of up to {MAX_ENTRY_IDS}: {retry_ids}.")
        summary["retry_entry_ids"] = retry_ids
    return parts, summary


def _render_entry(entry: dict[str, Any]) -> str:
    mark = "✓" if entry.get("is_correct") else "✗"
    star = " ★" if entry.get("bookmarked") else ""
    line = f"- [{entry.get('id')}] {mark}{star} {_truncate(entry.get('question', ''), MAX_QUESTION_PREVIEW)}"
    given = _truncate(entry.get("user_answer", ""), MAX_ANSWER_PREVIEW)
    expected = _truncate(entry.get("correct_answer", ""), MAX_ANSWER_PREVIEW)
    if given or expected:
        line += f"\n    answered: {given or '—'} | correct: {expected or '—'}"
    cats = [str(c.get("name", "")) for c in (entry.get("categories") or []) if c.get("name")]
    line += f"\n    filed in: {', '.join(cats)}" if cats else "\n    filed in: (nothing yet)"
    return line


def _invalid_bulk_request(action: str, rejected: list[str]) -> QuestionBankOutcome:
    feedback, summary = _bulk_feedback([], [], [], rejected)
    error = "`entry_ids` must contain at least one valid entry ID from a `list` call."
    return QuestionBankOutcome(
        ok=False,
        action=action,
        error=" ".join([error, *feedback]),
        summary={"requested": 0, **summary} if rejected else {},
    )


def _render_categories(categories: list[dict[str, Any]]) -> str:
    if not categories:
        return "(no categories yet — `organize` creates one by name)"
    return ", ".join(f"{c.get('name')} ({c.get('entry_count', 0)})" for c in categories)


async def _resolve_store(store: Any) -> Any:
    if store is not None:
        return store
    partner = _partner_turn()
    if partner is not None:
        from deeptutor.services.session import get_sqlite_session_store_for

        return get_sqlite_session_store_for(partner.shared_memory)
    from deeptutor.services.session import get_sqlite_session_store

    return get_sqlite_session_store()


def _partner_turn() -> Any | None:
    """The active Partner determines the learner-facing store and photo scope.

    Partner turns execute inside the partner's synthetic user scope, where the
    default store would be the partner's own — a bank nobody can see in the
    web UI. The partner turn context exposes the scope the family actually
    browses (the admin's for IM/admin turns, the assigned learner's own for
    assigned ones); ``None`` outside partner turns, so product chat keeps
    resolving the current user's store.
    """
    try:
        from deeptutor.services.partners.interaction import get_partner_turn_context

        return get_partner_turn_context()
    except Exception:
        return None


async def _overview(store: Any) -> QuestionBankOutcome:
    stats = await store.question_bank_stats()
    categories = await store.list_categories()
    if not stats.get("total"):
        return QuestionBankOutcome(
            ok=True,
            action="overview",
            text="The question bank is empty — the learner has not answered any quiz questions yet.",
            summary={"stats": stats, "categories": []},
        )
    text = (
        f"Question bank: {stats['total']} questions "
        f"({stats['wrong']} answered wrong, {stats['bookmarked']} bookmarked, "
        f"{stats['uncategorized']} not filed in any category).\n"
        f"Categories: {_render_categories(categories)}\n\n"
        "Next: `list` the entries you want (filter='wrong' or 'uncategorized'), "
        "then `organize` them into a category by name."
    )
    return QuestionBankOutcome(
        ok=True,
        action="overview",
        text=text,
        summary={"stats": stats, "categories": categories},
    )


async def _list(
    store: Any,
    *,
    filter_mode: str,
    category: str,
    search: str,
    limit: int,
) -> QuestionBankOutcome:
    mode = (filter_mode or "all").strip().lower()
    if mode not in FILTERS:
        return QuestionBankOutcome(
            ok=False,
            action="list",
            error=f"Unknown filter {filter_mode!r}. Use one of: {', '.join(FILTERS)}.",
        )

    category_id: int | None = None
    wanted = (category or "").strip()
    if wanted:
        match = await store.find_category_by_name(wanted)
        if match is None:
            categories = await store.list_categories()
            return QuestionBankOutcome(
                ok=False,
                action="list",
                error=(
                    f"No category named {wanted!r}. Existing: {_render_categories(categories)}."
                ),
            )
        category_id = int(match["id"])

    capped = max(1, min(int(limit or DEFAULT_LIST_LIMIT), MAX_LIST_LIMIT))
    result = await store.list_notebook_entries(
        category_id=category_id,
        uncategorized=mode == "uncategorized",
        bookmarked=True if mode == "bookmarked" else None,
        mistakes_only=mode == "wrong",
        search=search or "",
        limit=capped,
    )
    items = list(result.get("items") or [])
    total = int(result.get("total") or 0)
    if not items:
        return QuestionBankOutcome(
            ok=True,
            action="list",
            text="No question-bank entries match that filter.",
            summary={"count": 0, "total": 0, "filter": mode},
        )

    header = f"Question bank — {mode}"
    if wanted:
        header += f" in category '{wanted}'"
    if search:
        header += f" matching '{search}'"
    header += f" ({len(items)} of {total}):"
    lines = [header, ""]
    lines.extend(_render_entry(entry) for entry in items)
    if total > len(items):
        lines.append(f"\n... {total - len(items)} more; raise `limit` or narrow with `search`.")
    lines.append(
        "\nThe number in [brackets] is the entry id — pass those ids to "
        "`organize` to file them into a category."
    )
    return QuestionBankOutcome(
        ok=True,
        action="list",
        text="\n".join(lines),
        summary={
            "count": len(items),
            "total": total,
            "filter": mode,
            "entry_ids": [int(i["id"]) for i in items],
        },
    )


async def _resolve_or_create_category(store: Any, name: str) -> tuple[dict[str, Any], bool]:
    """Return ``(category, created)`` for a display name.

    Reuses an existing name case-insensitively so "Wrong Answers" and
    "wrong answers" cannot become two piles of the same thing.
    """
    existing = await store.find_category_by_name(name)
    if existing is not None:
        return existing, False
    created = await store.create_category(name)
    return created, True


async def _organize(
    store: Any, *, entry_ids: Any, category: str, link: bool
) -> QuestionBankOutcome:
    action = "organize" if link else "unfile"
    name = (category or "").strip()[:MAX_CATEGORY_NAME]
    if not name:
        return QuestionBankOutcome(
            ok=False,
            action=action,
            error="`category` is required — the name of the set to file these questions under.",
        )
    requested_ids, rejected = _coerce_ids(entry_ids)
    if not requested_ids:
        return _invalid_bulk_request(action, rejected)

    if link:
        category_row, created = await _resolve_or_create_category(store, name)
    else:
        match = await store.find_category_by_name(name)
        if match is None:
            return QuestionBankOutcome(
                ok=False,
                action=action,
                error=f"No category named {name!r} to remove entries from.",
            )
        category_row, created = match, False

    ids = requested_ids[:MAX_ENTRY_IDS]
    overflow = requested_ids[MAX_ENTRY_IDS:]
    category_id = int(category_row["id"])
    failed: list[int] = []
    missing: list[int] = []
    already_satisfied: list[int] = []
    write_error = ""
    try:
        changed, missing = await store.link_entries_to_category_with_outcomes(
            ids, category_id, link=link
        )
        if changed is None:
            raise LookupError(f"Category {category_row['name']!r} no longer exists.")
        already_satisfied = [
            entry_id for entry_id in ids if entry_id not in changed and entry_id not in missing
        ]
    except Exception:
        logger.warning(
            "question_bank: %s failed for category %s", action, category_id, exc_info=True
        )
        write_error = "The category update did not complete."
        # The write is atomic. Check the current state to avoid resubmitting
        # questions that already satisfy the request, even after a rollback.
        changed = []
        for entry_id in ids:
            try:
                entry = await store.get_notebook_entry(entry_id)
            except Exception:
                failed.append(entry_id)
                continue
            if entry is None:
                missing.append(entry_id)
            elif any(c["id"] == category_id for c in entry["categories"]) == link:
                already_satisfied.append(entry_id)
            else:
                failed.append(entry_id)
    verb = "filed into" if link else "removed from"
    parts = [f"{len(changed)} of {len(requested_ids)} question(s) {verb} '{category_row['name']}'."]
    if already_satisfied:
        state = "already filed there" if link else "already outside this category"
        parts.append(f"{len(already_satisfied)} question(s) were {state}: {already_satisfied}.")
    feedback, bulk_summary = _bulk_feedback(failed, missing, overflow, rejected)
    parts.extend(feedback)
    if created:
        parts.append("The category did not exist and was created.")
    if not write_error and len(missing) == len(ids):
        write_error = "No matching entries were updated."
    if write_error:
        parts.insert(0, write_error)
    else:
        parts.append("The learner sees this immediately under Learning Space → Question Bank.")
    text = " ".join(parts)
    return QuestionBankOutcome(
        ok=not write_error,
        action=action,
        text=text,
        error=text if write_error else "",
        summary={
            "changed": len(changed),
            "updated_entry_ids": changed,
            "requested": len(requested_ids),
            "already_satisfied": len(already_satisfied),
            "already_satisfied_entry_ids": already_satisfied,
            **bulk_summary,
            "category": category_row["name"],
            "category_id": category_id,
            "created_category": created,
            "link": link,
        },
    )


async def _bookmark(store: Any, *, entry_ids: Any, bookmarked: bool) -> QuestionBankOutcome:
    requested_ids, rejected = _coerce_ids(entry_ids)
    if not requested_ids:
        return _invalid_bulk_request("bookmark", rejected)
    updated = []
    already_satisfied = []
    failed = []
    missing = []
    for entry_id in requested_ids[:MAX_ENTRY_IDS]:
        try:
            status = await store.set_notebook_bookmark(entry_id, bookmarked)
            if status == "updated":
                updated.append(entry_id)
            elif status == "already_satisfied":
                already_satisfied.append(entry_id)
            else:
                missing.append(entry_id)
        except Exception:
            logger.warning("question_bank: bookmark failed for entry %s", entry_id, exc_info=True)
            failed.append(entry_id)
    verb = "bookmarked" if bookmarked else "un-bookmarked"
    feedback, bulk_summary = _bulk_feedback(
        failed, missing, requested_ids[MAX_ENTRY_IDS:], rejected
    )
    parts = [f"{len(updated)} of {len(requested_ids)} question(s) {verb}."]
    if already_satisfied:
        parts.append(
            f"{len(already_satisfied)} question(s) were already {verb}: {already_satisfied}."
        )
    parts.extend(feedback)
    text = " ".join(parts)
    ok = bool(updated or already_satisfied)
    return QuestionBankOutcome(
        ok=ok,
        action="bookmark",
        text=text,
        error="" if ok else f"No matching entries were updated. {text}",
        summary={
            "updated": len(updated),
            "updated_entry_ids": updated,
            "already_satisfied": len(already_satisfied),
            "already_satisfied_entry_ids": already_satisfied,
            "requested": len(requested_ids),
            "bookmarked": bookmarked,
            **bulk_summary,
        },
    )


MAX_RECORD_QUESTION = 4000
MAX_RECORD_FIELD = 2000


def _record_question_id(question: str, options: dict[str, str]) -> str:
    """Stable content hash so re-recording the same mistake updates the row
    (the store dedups on origin + turn + question id) instead of
    piling up duplicates each time the learner revisits it."""
    normalized = " ".join(question.split()).casefold()
    if options:
        from deeptutor.services.practice.storage import mistake_content_hash

        return "pq_" + mistake_content_hash(question, options)[:16]
    return "pq_" + hashlib.sha1(normalized.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def _partner_record_origin(context: Any | None) -> tuple[str, str]:
    """Stable ``(origin_ref, title)`` naming one partner pairing's mistakes.

    Deterministic per partner + partner-of pairing so every recorded mistake
    lands in the same external origin the family can review as one list.
    """
    partner_id = ""
    actor_id = ""
    name = ""
    if context is not None:
        partner_id = str(getattr(context, "partner_id", "") or "")
        actor_id = str(getattr(context, "actor_id", "") or "")
        name = str(getattr(context, "partner_name", "") or "").strip()
    origin_ref = f"partner:{partner_id or 'unknown'}:{actor_id or 'admin'}"
    if name:
        title = f"{name} (Partner)"
    elif partner_id:
        title = f"Partner {partner_id} notebook"
    else:
        title = "Partner notebook"
    return origin_ref, title


async def _record(
    store: Any,
    *,
    question: str,
    user_answer: str,
    correct_answer: str,
    explanation: str,
    question_type: str,
    is_correct: bool,
    category: str,
    session_id: str,
    turn_id: str,
    mistake_request_id: str,
    options: dict[str, str],
    ai_judgment: str,
    error_causes: list[str] | None,
    difficulty: str,
    images: list[Attachment],
) -> QuestionBankOutcome:
    text = str(question or "").strip()[:MAX_RECORD_QUESTION]
    if not text:
        return QuestionBankOutcome(
            ok=False,
            action="record",
            error="`question` is required — the problem as the learner wrote or photographed it.",
        )
    from deeptutor.core.assessment import normalize_error_causes

    partner = _partner_turn()
    if partner is not None or not session_id:
        session_id = ""
        origin_type, source = "external_import", "partner_chat"
        origin_ref, origin_title = _partner_record_origin(partner)
    else:
        origin_type, source = "conversation", "chat"
        origin_ref, origin_title = session_id, "Chat"
    question_id = _record_question_id(text, options)
    item = {
        "origin_type": origin_type,
        "origin_ref": origin_ref,
        "turn_id": turn_id,
        "mistake_request_id": mistake_request_id,
        "question_id": question_id,
        "question": text,
        "question_type": str(question_type or "").strip()[:100],
        "options": options,
        "correct_answer": correct_answer.strip()[:MAX_RECORD_FIELD],
        "explanation": explanation.strip()[:MAX_RECORD_FIELD],
        "user_answer": user_answer.strip()[:MAX_RECORD_FIELD],
        "ai_judgment": ai_judgment.strip()[:MAX_RECORD_FIELD],
        "error_causes": normalize_error_causes(error_causes),
        "difficulty": difficulty,
        "source": source,
        "material_title": origin_title,
        "is_correct": bool(is_correct),
    }
    if images:
        item["user_answer_images"] = await _save_turn_images(
            images, (origin_type, origin_ref, mistake_request_id or turn_id, question_id), partner
        )
    if is_correct:
        await store.upsert_notebook_entries(session_id or None, [item])
        entry = await store.find_notebook_entry_by_origin(
            origin_type, origin_ref, question_id, turn_id=turn_id
        )
        entry_id = int(entry["id"])
    else:
        entry_id, _ = await store.record_mistake(session_id or None, item)
    parts = [f"Recorded 1 question into the bank ({origin_title})."]
    summary: dict[str, Any] = {
        "action": "record",
        "is_correct": is_correct,
        "entry_id": entry_id,
        "session_id": session_id,
        "origin_type": origin_type,
        "origin_ref": origin_ref,
        "question_id": question_id,
        "source": source,
    }
    name = (category or "").strip()[:MAX_CATEGORY_NAME]
    if name:
        category_row, created = await _resolve_or_create_category(store, name)
        await store.link_entries_to_category([entry_id], int(category_row["id"]), link=True)
        parts.append(f"Filed under '{category_row['name']}'.")
        if created:
            parts.append("The category did not exist and was created.")
        summary["category"] = category_row["name"]
    parts.append("The learner sees it immediately under Learning Space → Question Bank.")
    return QuestionBankOutcome(ok=True, action="record", text=" ".join(parts), summary=summary)


async def _save_turn_images(
    images: list[Attachment], attempt: tuple[str, str, str, str], partner: Any | None
) -> list[dict[str, str]]:
    from deeptutor.multi_user.paths import local_admin_user, user_context
    from deeptutor.services.practice.answer_images import store_answer_image
    from deeptutor.services.subagent.images import attachment_image_bytes
    from deeptutor.services.workspace.context import workspace_context

    records = []
    for index, image in enumerate(images):
        # Read the original in the turn's scope, then put an independent copy
        # in the learner's scope (a Partner runs under a synthetic identity).
        data = await asyncio.to_thread(attachment_image_bytes, image)
        if not data:
            raise ValueError(
                "The original image is unavailable. Reattach it or disable attach_turn_images."
            )
        mime = (image.mime_type or "image/png").lower()
        extension = {"image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}.get(
            mime, ".png"
        )
        filename = (Path(image.filename).stem or "answer") + extension
        # Retrying the same tool call reuses the owned file. Include the
        # question identity because one sheet may contain several mistakes.
        digest = hashlib.sha256("\0".join((*attempt, str(index))).encode())
        digest.update(data)
        with (
            user_context(partner.actor or local_admin_user()) if partner else nullcontext(),
            workspace_context("") if partner else nullcontext(),
        ):
            records.append(await store_answer_image(
                data, filename=filename, mime_type=mime, attachment_id=digest.hexdigest()[:32]
            ))
    return records


def _section_titles_map() -> dict[str, str]:
    try:
        from deeptutor.services.practice.curriculum import (
            get_question_bank_catalog,
            iter_textbook_sections,
        )

        mapping: dict[str, str] = {}
        for subject in get_question_bank_catalog().subjects:
            for section in iter_textbook_sections(subject.volumes):
                mapping[section.id] = f"{subject.title} · {section.number} {section.title}"
        return mapping
    except Exception:
        return {}


def _diagnose_sync(db_path: Path, timezone: str) -> dict[str, Any]:
    import time

    from deeptutor.services.practice.review_plan import DUE_AT_SQL, REVIEW_JOINS
    from deeptutor.services.practice.storage import PracticeStore

    practice = PracticeStore(db_path)
    overview = practice.overview(timezone)
    with practice.connect() as conn:
        section_rows = conn.execute(
            """
            SELECT n.textbook_section_id AS section_id,
                   COUNT(*) AS total,
                   SUM(CASE WHEN r.is_mistake = 1 THEN 1 ELSE 0 END) AS mistakes,
                   SUM(CASE WHEN r.is_mistake = 1 AND n.resolved = 0 THEN 1 ELSE 0 END) AS unresolved
            FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            LEFT JOIN practice_review_state r ON r.entry_id = n.id
            WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
              AND COALESCE(n.textbook_section_id, '') != '' AND COALESCE(n.result, '') != 'voided'
            GROUP BY n.textbook_section_id
            HAVING mistakes > 0
            ORDER BY unresolved DESC, mistakes DESC, total DESC
            LIMIT 5
            """
        ).fetchall()

        cause_rows = conn.execute(
            """
            SELECT j.value AS cause, COUNT(*) AS cnt
            FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            JOIN json_each(n.error_causes_json) j
            WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
              AND COALESCE(n.result, '') != 'voided'
            GROUP BY j.value
            ORDER BY cnt DESC
            """
        ).fetchall()

        stubborn_rows = conn.execute(
            f"""
            SELECT n.id, substr(n.question, 1, 160) AS question,
                   COALESCE(n.textbook_section_id, '') AS section_id,
                   COALESCE(r.lapses, 0) AS lapses,
                   n.attempt_count
            FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            {REVIEW_JOINS}
            WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
              AND COALESCE(n.result, '') != 'voided'
              AND r.lapses >= 2
            ORDER BY r.lapses DESC, {DUE_AT_SQL} ASC, n.id ASC
            LIMIT 5
            """,  # nosec B608
            (time.time(),),
        ).fetchall()

    section_titles = _section_titles_map() if section_rows else {}
    weak_sections = [
        {
            "section_id": str(row["section_id"]),
            "title": section_titles.get(str(row["section_id"]), str(row["section_id"])),
            "total": int(row["total"] or 0),
            "mistakes": int(row["mistakes"] or 0),
            "unresolved": int(row["unresolved"] or 0),
        }
        for row in section_rows
    ]
    error_causes = [
        {"cause": str(row["cause"]), "count": int(row["cnt"] or 0)} for row in cause_rows
    ]
    stubborn = [
        {
            "id": int(row["id"]),
            "question_preview": _truncate(str(row["question"] or ""), MAX_QUESTION_PREVIEW),
            "section_id": str(row["section_id"] or ""),
            "lapses": int(row["lapses"] or 0),
            "attempt_count": int(row["attempt_count"] or 1),
        }
        for row in stubborn_rows
    ]
    return {
        "practice": overview,
        "weak_sections": weak_sections,
        "error_causes": error_causes,
        "stubborn_mistakes": stubborn,
    }


async def _diagnose(store: Any, timezone: str) -> QuestionBankOutcome:
    stats = await store.question_bank_stats()
    report = await asyncio.to_thread(_diagnose_sync, store.db_path, timezone)
    if not stats.get("total"):
        return QuestionBankOutcome(
            ok=True,
            action="diagnose",
            text="The question bank is empty — no diagnostic weaknesses or due reviews yet.",
            summary={"stats": stats, **report},
        )
    prac = report["practice"]
    lines = [
        f"Question bank diagnosis: {stats['total']} total questions, "
        f"{stats['wrong']} wrong ({stats['unresolved']} unresolved), "
        f"{prac['due']} due today ({prac['overdue']} overdue, {prac.get('stubborn_due', 0)} stubborn due)."
    ]
    if report["weak_sections"]:
        lines.append("\nTop weak textbook sections:")
        for sec in report["weak_sections"]:
            lines.append(
                f"- {sec['title']} [{sec['section_id']}]: "
                f"{sec['unresolved']} unresolved / {sec['mistakes']} mistakes (of {sec['total']})"
            )
    else:
        lines.append("\nTop weak textbook sections: (no textbook sections assigned to mistakes yet)")

    if report["error_causes"]:
        causes_str = ", ".join(f"{c['cause']} ({c['count']})" for c in report["error_causes"])
        lines.append(f"\nError-cause breakdown: {causes_str}")
    else:
        lines.append("\nError-cause breakdown: (no structured error causes recorded yet)")

    if report["stubborn_mistakes"]:
        lines.append("\nStubborn mistakes (at least two review lapses):")
        for item in report["stubborn_mistakes"]:
            sec_tag = f" [{item['section_id']}]" if item["section_id"] else ""
            lines.append(
                f"- [{item['id']}]{sec_tag} (lapses={item['lapses']}, attempts={item['attempt_count']}) "
                f"{item['question_preview']}"
            )
    summary = {
        "stats": stats,
        **report,
    }
    return QuestionBankOutcome(
        ok=True,
        action="diagnose",
        text="\n".join(lines),
        summary=summary,
    )


def _assembly_sections(locators: list[str]) -> list[str]:
    """Resolve textbook names used in conversation to the web editor's stable IDs."""
    from deeptutor.services.practice.curriculum import (
        get_question_bank_catalog,
        iter_textbook_sections,
    )

    nodes = {}
    for subject in get_question_bank_catalog().subjects:
        nodes[subject.id] = subject.title
        for volume in subject.volumes:
            nodes[volume.id] = volume.title
        for section in iter_textbook_sections(subject.volumes):
            nodes[section.id] = section.title

    result = []
    for raw in locators:
        locator = raw.strip()
        if locator in nodes:
            result.append(locator)
            continue
        matches = [key for key, title in nodes.items() if title == locator]
        if not matches and locator:
            matches = [key for key, title in nodes.items() if locator in title]
            # "导数" matches its chapter as well as sections within that chapter.
            matches = [
                key for key in matches
                if not any(key.startswith(parent + ".") for parent in matches)
            ]
        if len(matches) != 1:
            choices = ", ".join(f"{nodes[key]} [{key}]" for key in matches[:8])
            raise ValueError(
                f"Specify a unique textbook section for {locator!r}. "
                + (f"Choices: {choices}" if choices else "No matching textbook section.")
            )
        result.append(matches[0])
    return list(dict.fromkeys(result))


async def _assemble_set(
    store: Any,
    *,
    blueprint: dict[str, Any] | None,
    save_to_bank: bool,
    language: str,
    timezone: str,
    session_id: str,
    turn_id: str,
) -> QuestionBankOutcome:
    from deeptutor.services.practice.assembler import assemble_set
    from deeptutor.services.workspace.context import current_workspace_id

    if not isinstance(blueprint, dict) or not blueprint:
        return QuestionBankOutcome(
            ok=False,
            action="assemble_set",
            error="Provide a `blueprint` object with a name and preset for the practice set.",
        )
    sections = blueprint.get("section_ids")
    if isinstance(sections, list) and sections and all(isinstance(s, str) for s in sections):
        blueprint = {**blueprint, "section_ids": await asyncio.to_thread(_assembly_sections, sections)}

    # Replayed tool calls in the same turn must not create another copy. Two
    # distinct blueprints in one message are separate requests.
    request_id = None
    if turn_id and save_to_bank:
        identity = json.dumps([session_id, turn_id, blueprint], sort_keys=True)
        request_id = hashlib.sha256(identity.encode()).hexdigest()
    result = await assemble_set(
        store, blueprint, timezone=timezone, save=save_to_bank, request_id=request_id,
        language="en" if language == "en" else "zh",
    )
    selected = len(result["items"])
    set_id = result["id"]
    href = None
    workspace_id = "" if _partner_turn() else current_workspace_id()
    if set_id:
        query = urlencode({"view": "sets", "set": set_id, "dt_workspace": workspace_id})
        href = f"/space/questions?{query}"
        status = "Saved"
    else:
        status = "No practice set saved" if save_to_bank else "Preview only"
    lines = [
        f"{status} — {result['name']} ({selected}/{result['requested']} questions).",
        f"Missing: {result['missing']}. Generated: {result['generated_count']}.",
    ]
    for label, key in (("type", "missing_types"), ("difficulty", "missing_difficulties")):
        deficits = result[key]
        if deficits:
            lines.append(f"Missing by {label}: " + ", ".join(f"{k}={n}" for k, n in deficits.items()))
    lines.extend(result["warnings"])
    if href:
        label = "Open practice set" if language == "en" else "打开练习单"
        lines.append(f"[{label}]({href})")
    return QuestionBankOutcome(
        ok=True,
        action="assemble_set",
        text="\n".join(lines),
        summary={
            "action": "assemble_set",
            "set_id": set_id,
            "workspace_id": workspace_id,
            "href": href,
            "name": result["name"],
            "requested": result["requested"],
            "selected": selected,
            "missing": result["missing"],
            "missing_types": result["missing_types"],
            "missing_difficulties": result["missing_difficulties"],
            "generated_count": result["generated_count"],
            "warnings": result["warnings"],
        },
    )


async def _generate_variants(
    store: Any,
    *,
    entry_id: Any,
    entry_ids: Any,
    count: int,
    language: str,
    save_to_bank: bool,
    category: str,
) -> QuestionBankOutcome:
    from deeptutor.services.practice.variants import (
        MAX_VARIANTS,
        QuestionVariantStore,
        VariantsInvalid,
        VariantsNeedsText,
        generate_variants,
        save_variants,
    )

    candidate_raw = entry_id
    if candidate_raw is None and entry_ids is not None:
        coerced, _ = _coerce_ids(entry_ids)
        candidate_raw = coerced[0] if coerced else None
    coerced_single, _ = _coerce_ids(candidate_raw)
    if not coerced_single:
        return QuestionBankOutcome(
            ok=False,
            action="generate_variants",
            error="`entry_id` is required — pass a numeric question id from `list` or `diagnose`.",
        )
    target_id = coerced_single[0]
    entry = await store.get_notebook_entry(target_id)
    if entry is None:
        return QuestionBankOutcome(
            ok=False,
            action="generate_variants",
            error=f"Question [{target_id}] was not found in the question bank.",
        )

    clamped_count = max(1, min(int(count or 3), MAX_VARIANTS))
    lang = "en" if str(language or "").strip().lower() == "en" else "zh"
    plan_store = QuestionVariantStore(store.db_path)
    cached_plan = await asyncio.to_thread(plan_store.get, entry)
    try:
        generated = await generate_variants(
            entry,
            clamped_count,
            lang,
            cached_plan=cached_plan,
        )
    except VariantsNeedsText:
        return QuestionBankOutcome(
            ok=False,
            action="generate_variants",
            error=f"Question [{target_id}] has no readable stem text to generate variants from.",
        )
    except VariantsInvalid as exc:
        return QuestionBankOutcome(
            ok=False,
            action="generate_variants",
            error=f"Could not generate valid variants for [{target_id}]: {exc}",
        )

    persisted = await asyncio.to_thread(plan_store.save, entry, generated)
    variants = persisted["variants"]
    saved_ids: list[int] = []
    if save_to_bank and variants:
        saved_res = await save_variants(store, entry, variants)
        saved_ids = list(saved_res.get("ids") or [])
        cat_name = (category or "").strip()[:MAX_CATEGORY_NAME]
        if cat_name and saved_ids:
            cat_row, _ = await _resolve_or_create_category(store, cat_name)
            await store.link_entries_to_category(saved_ids, int(cat_row["id"]), link=True)

    lines = [f"Generated {len(variants)} variant(s) for mother question [{target_id}]:"]
    if persisted.get("summary"):
        lines.append(f"Mother summary: {_truncate(persisted['summary'], 260)}")
    for idx, var in enumerate(variants):
        prefix_id = f" -> saved as [{saved_ids[idx]}]" if idx < len(saved_ids) else ""
        tier_label = var.get("variation") or f"Variant {idx + 1}"
        lines.append(
            f"\n{idx + 1}. ({tier_label} | {var.get('difficulty') or 'medium'}){prefix_id}\n"
            f"   Q: {_truncate(var.get('question', ''), 240)}\n"
            f"   Answer: {_truncate(var.get('correct_answer', ''), 80)}"
        )
    if saved_ids:
        lines.append(
            f"\nSaved {len(saved_ids)} variant(s) into the Question Bank linked under mother [{target_id}]."
        )
    return QuestionBankOutcome(
        ok=True,
        action="generate_variants",
        text="\n".join(lines),
        summary={
            "mother_entry_id": target_id,
            "count": len(variants),
            "saved_to_bank": bool(saved_ids),
            "saved_ids": saved_ids,
        },
    )


async def run_question_bank(
    *,
    action: str = "overview",
    filter_mode: str = "all",
    category: str = "",
    search: str = "",
    entry_id: Any = None,
    entry_ids: Any = None,
    bookmarked: bool = True,
    limit: int = DEFAULT_LIST_LIMIT,
    count: int = 3,
    blueprint: dict[str, Any] | None = None,
    save_to_bank: bool = False,
    language: str = "zh",
    timezone: str = "UTC",
    question: str = "",
    user_answer: str = "",
    correct_answer: str = "",
    explanation: str = "",
    question_type: str = "",
    is_correct: bool = False,
    options: dict[str, str] | None = None,
    ai_judgment: str = "",
    error_causes: list[str] | None = None,
    difficulty: str = "",
    attach_turn_images: bool = True,
    turn_images: list[Attachment] | None = None,
    session_id: str = "",
    turn_id: str = "",
    mistake_request_id: str = "",
    store: Any = None,
) -> QuestionBankOutcome:
    """Run one question-bank action. Never raises — errors come back typed."""
    verb = (action or "overview").strip().lower()
    if verb not in ACTIONS:
        return QuestionBankOutcome(
            ok=False,
            action=verb,
            error=f"Unknown action {action!r}. Use one of: {', '.join(ACTIONS)}.",
        )
    try:
        resolved = await _resolve_store(store)
        if verb == "overview":
            return await _overview(resolved)
        if verb == "diagnose":
            return await _diagnose(resolved, timezone)
        if verb == "assemble_set":
            return await _assemble_set(
                resolved,
                blueprint=blueprint,
                save_to_bank=save_to_bank,
                language=language,
                timezone=timezone,
                session_id=session_id,
                turn_id=turn_id,
            )
        if verb == "generate_variants":
            return await _generate_variants(
                resolved,
                entry_id=entry_id,
                entry_ids=entry_ids,
                count=count,
                language=language,
                save_to_bank=save_to_bank,
                category=category,
            )
        if verb == "list":
            return await _list(
                resolved,
                filter_mode=filter_mode,
                category=category,
                search=search,
                limit=limit,
            )
        if verb in {"organize", "unfile"}:
            return await _organize(
                resolved,
                entry_ids=entry_ids,
                category=category,
                link=verb == "organize",
            )
        if verb == "record":
            return await _record(
                resolved,
                question=question,
                user_answer=user_answer,
                correct_answer=correct_answer,
                explanation=explanation,
                question_type=question_type,
                is_correct=is_correct,
                category=category,
                session_id=session_id,
                turn_id=turn_id,
                mistake_request_id=mistake_request_id,
                options=options or {},
                ai_judgment=ai_judgment,
                error_causes=error_causes,
                difficulty=difficulty,
                images=(turn_images or []) if attach_turn_images else [],
            )
        return await _bookmark(resolved, entry_ids=entry_ids, bookmarked=bookmarked)
    except Exception as exc:
        logger.warning("question_bank action %s failed", verb, exc_info=True)
        if verb in {"organize", "unfile", "bookmark"}:
            return QuestionBankOutcome(
                ok=False, action=verb, error="The question bank update did not complete."
            )
        return QuestionBankOutcome(ok=False, action=verb, error=f"Question bank error: {exc}")


__all__ = [
    "ACTIONS",
    "FILTERS",
    "QuestionBankOutcome",
    "run_question_bank",
]
