"""Practice workflow. Every operation resolves the current user's scoped store."""

from __future__ import annotations

import asyncio
import csv
import io
import time
from typing import Annotated, Literal
import zipfile

from defusedxml.ElementTree import ParseError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field, StringConstraints

from deeptutor.core.assessment import ErrorCause
from deeptutor.services.auth import TokenPayload
from deeptutor.services.practice.answers import AnswerVerdict, check_answer, evaluate_answer
from deeptutor.services.practice.curriculum import is_textbook_node_id
from deeptutor.services.practice.hints import HintsUnavailable, generate_question_hints
from deeptutor.services.practice.importing import MAX_BYTES, preview
from deeptutor.services.practice.scheduler import Rating, day_bounds
from deeptutor.services.practice.sets import PracticeSetStore
from deeptutor.services.practice.storage import PracticeStore, ReviewConflict
from deeptutor.services.session import get_sqlite_session_store

from .auth import require_auth
from .question_notebook import (
    AnswerImageUpload,
    NotebookEntryItem,
    _answer_image_owner,
    _persist_answer_images,
)

router = APIRouter()
_HINT_WORKERS = asyncio.Semaphore(3)


class LocalExercise(BaseModel):
    id: str
    subject: Literal["math", "physics"]
    stem: str
    source_label: str
    page: int = Field(ge=1)
    number: str
    types: list[str]
    source_answer: str | None
    checked_solution: str | None


class LocalExercisePage(BaseModel):
    configured: bool
    grade: str
    total: int = Field(ge=0)
    items: list[LocalExercise]


@router.get("/local-exercises", response_model=LocalExercisePage)
async def local_exercises(
    response: Response,
    user: Annotated[TokenPayload | None, Depends(require_auth)],
    subject: Literal["math", "physics", ""] = "",
    q: str = Query(default="", max_length=100),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
):
    """Browse a host-mounted exercise source without importing into any account."""
    from deeptutor.services.practice.local_exercise_config import (
        LocalExerciseError,
        can_read_local_exercises,
    )
    from deeptutor.services.practice.local_exercises import list_local_exercises

    # The mounted directory belongs to one household, not to every user of
    # this installation. Never treat the auth-disabled synthetic admin as its owner.
    if user is None:
        raise HTTPException(403, "Local exercises require an authenticated owner")
    response.headers["Cache-Control"] = "private, no-store"
    try:
        if not can_read_local_exercises(user_id=user.user_id, role=user.role):
            raise HTTPException(403, "This account does not have access to the local exercise bank")
        return await asyncio.to_thread(
            list_local_exercises, subject=subject, q=q.strip(), offset=offset, limit=limit
        )
    except LocalExerciseError:
        # A path or file title in an OS/parser exception can identify the student.
        raise HTTPException(503, "Local exercise source could not be verified") from None


class PracticeSummary(BaseModel):
    total: int
    mistakes: int
    due: int
    overdue: int
    stubborn_due: int = 0
    reviewed_today: int
    next_due_at: float | None
    day_end: float
    timezone: str


class PracticeQuestion(BaseModel):
    entry: NotebookEntryItem
    state: dict
    content_workspace_id: str = ""
    content_workspace_name: str = ""


class PracticeCounts(BaseModel):
    questions: int
    mistakes: int
    reviews: int


class PracticeDailyCounts(PracticeCounts):
    date: str


class PracticeSourceCounts(PracticeCounts):
    source: str


class PracticeAnalytics(BaseModel):
    timezone: str
    days: int
    start_date: str
    end_date: str
    updated_at: float
    daily: list[PracticeDailyCounts]
    sources: list[PracticeSourceCounts]
    totals: PracticeCounts


class AnswerRequest(BaseModel):
    answer: str = Field(default="", max_length=20000)
    include_verdict: bool = False


class ReviewRequest(AnswerRequest):
    self_report: bool = False
    request_id: str = Field(min_length=16, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    version: int = Field(ge=0)
    rating: Rating
    hints_used: int = Field(default=0, ge=0, le=10)
    verdict: AnswerVerdict | None = None
    ai_judgment: str = Field(default="", max_length=20000)
    error_causes: list[ErrorCause] | None = None
    answer_images: list[AnswerImageUpload] | None = None


class HintRequest(BaseModel):
    language: Literal["zh", "en"] = "zh"


class HintResponse(BaseModel):
    hint_1: str
    hint_2: str
    language: Literal["zh", "en"] = "zh"
    cached: bool = False
    updated_at: float = 0.0


class CommitRequest(BaseModel):
    token: str = Field(min_length=32, max_length=32, pattern=r"^[a-f0-9]+$")


class PracticeSetName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class CreatePracticeSet(PracticeSetName):
    entry_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=200)


class SavedPracticeSet(PracticeSetName):
    id: str
    entry_ids: list[int]


def _practice_sets() -> PracticeSetStore:
    return PracticeSetStore(get_sqlite_session_store().db_path)


@router.get("/sets", response_model=list[SavedPracticeSet])
async def list_sets():
    return await asyncio.to_thread(_practice_sets().list_sets)


@router.post("/sets", response_model=SavedPracticeSet, status_code=201)
async def create_set(payload: CreatePracticeSet):
    try:
        return await asyncio.to_thread(_practice_sets().create_set, payload.name, payload.entry_ids)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.patch("/sets/{set_id}")
async def rename_set(set_id: str, payload: PracticeSetName):
    if not await asyncio.to_thread(_practice_sets().rename_set, set_id, payload.name):
        raise HTTPException(404, "Practice set not found")
    return {"updated": True}


@router.delete("/sets/{set_id}")
async def delete_set(set_id: str):
    if not await asyncio.to_thread(_practice_sets().delete_set, set_id):
        raise HTTPException(404, "Practice set not found")
    return {"deleted": True}


def _validate_timezone(timezone: str) -> tuple[float, float]:
    try:
        return day_bounds(timezone, time.time())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _entry(entry_id: int) -> dict:
    store = get_sqlite_session_store()
    if not await asyncio.to_thread(PracticeStore(store.db_path).is_visible, entry_id):
        raise HTTPException(404, "Question not found")
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(404, "Question not found")
    return entry


@router.get("/summary", response_model=PracticeSummary)
async def summary(timezone: str = "UTC"):
    store = get_sqlite_session_store()
    try:
        return await asyncio.to_thread(PracticeStore(store.db_path).overview, timezone)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/queue", response_model=list[PracticeQuestion])
async def queue(
    timezone: str = "UTC",
    category_id: int | None = None,
    textbook_section_id: str = Query(default="", max_length=80),
    error_cause: ErrorCause | Literal[""] = Query(default=""),
    difficulty: str = Query(default="", max_length=50),
    priority: Literal["overdue", "stubborn"] = Query(default="overdue"),
    limit: int = Query(default=20, ge=1, le=100),
):
    clean_section = textbook_section_id.strip()
    if clean_section and not await asyncio.to_thread(is_textbook_node_id, clean_section):
        raise HTTPException(422, "Unknown textbook subject, volume, chapter or section ID")
    store = get_sqlite_session_store()
    practice = PracticeStore(store.db_path)
    try:
        ids = await asyncio.to_thread(
            practice.queue,
            timezone,
            category_id,
            limit,
            textbook_section_id=clean_section,
            error_cause=error_cause,
            difficulty=difficulty,
            priority=priority,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from deeptutor.services.workspace.context import current_workspace_id

    questions = []
    for entry_id in ids:
        entry = await store.get_notebook_entry(entry_id)
        if entry:
            questions.append(
                {
                    "entry": entry,
                    "state": await asyncio.to_thread(practice.state, entry_id),
                    "content_workspace_id": current_workspace_id(),
                }
            )
    return questions


@router.get("/analytics", response_model=PracticeAnalytics)
async def practice_analytics(timezone: str = "UTC", days: int = 30):
    _validate_timezone(timezone)
    if days not in {7, 30, 90}:
        raise HTTPException(422, "Days must be 7, 30, or 90")
    store = get_sqlite_session_store()
    try:
        return await asyncio.to_thread(PracticeStore(store.db_path).analytics, timezone, days)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/questions/{entry_id}", response_model=PracticeQuestion)
async def practice_question(entry_id: int):
    entry = await _entry(entry_id)
    state = await asyncio.to_thread(
        PracticeStore(get_sqlite_session_store().db_path).state, entry_id
    )
    return {"entry": entry, "state": state}


@router.post("/questions/{entry_id}/check")
async def check(entry_id: int, payload: AnswerRequest):
    entry = await _entry(entry_id)
    if not payload.include_verdict:
        return {"correct": check_answer(entry, payload.answer)}
    evaluation = evaluate_answer(entry, payload.answer)
    return {
        "correct": evaluation.correct_bool,
        "verdict": evaluation.verdict,
        "matched_blanks": evaluation.matched_blanks,
        "total_blanks": evaluation.total_blanks,
    }


@router.post("/questions/{entry_id}/hints", response_model=HintResponse)
async def hints(entry_id: int, payload: HintRequest):
    from deeptutor.services.llm import LLMConfigError, LLMError, LLMTimeoutError

    entry = await _entry(entry_id)
    store = get_sqlite_session_store()
    try:
        async with asyncio.timeout(45), _HINT_WORKERS:
            generated = await generate_question_hints(
                entry,
                language=payload.language,
                db_path=store.db_path,
            )
    except HintsUnavailable as exc:
        code = str(exc) or "hints_unavailable"
        status = 422 if code == "hints_need_text" else 502
        raise HTTPException(status, code) from exc
    except (TimeoutError, LLMTimeoutError) as exc:
        raise HTTPException(504, "hints_timed_out") from exc
    except LLMConfigError as exc:
        raise HTTPException(503, "hints_model_unconfigured") from exc
    except LLMError as exc:
        raise HTTPException(502, "hints_model_failed") from exc
    return HintResponse(**generated)


@router.post("/questions/{entry_id}/review")
async def review(entry_id: int, payload: ReviewRequest):
    store = get_sqlite_session_store()
    persisted_images: list[dict[str, str]] | None = None
    if payload.answer_images:
        entry = await _entry(entry_id)
        owner_id = _answer_image_owner(
            str(entry.get("session_id") or ""),
            str(entry.get("origin_type") or "conversation"),
            str(entry.get("origin_ref") or f"practice:{entry_id}"),
        )
        persisted_images = await _persist_answer_images(owner_id, payload.answer_images)
    try:
        return await asyncio.to_thread(
            PracticeStore(store.db_path).review,
            entry_id,
            payload.request_id,
            payload.version,
            payload.rating,
            payload.answer,
            self_report=payload.self_report,
            hints_used=payload.hints_used,
            judge_verdict=payload.verdict,
            ai_judgment=payload.ai_judgment,
            error_causes=list(payload.error_causes) if payload.error_causes else None,
            answer_images=persisted_images,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/import/template")
async def import_template(format: Literal["csv", "xlsx"] = "csv"):
    rows = [
        [
            "question",
            "question_type",
            "A",
            "B",
            "C",
            "D",
            "correct_answer",
            "explanation",
            "tags",
            "user_answer",
        ],
        ["2 + 2 = ?", "single_choice", "3", "4", "5", "6", "B", "2 + 2 = 4", "Math,Addition", ""],
        [
            "Select the prime numbers",
            "multi_choice",
            "2",
            "3",
            "4",
            "6",
            "A,B",
            "2 and 3 are prime",
            "Math",
            "",
        ],
        ["The Earth orbits the Sun", "true_false", "", "", "", "", "true", "", "Science", ""],
        [
            "Explain photosynthesis",
            "short_answer",
            "",
            "",
            "",
            "",
            "Plants convert light into chemical energy.",
            "",
            "Biology",
            "",
        ],
    ]
    if format == "xlsx":
        from openpyxl import Workbook

        book = Workbook()
        for row in rows:
            book.active.append(row)
        output = io.BytesIO()
        book.save(output)
        book.close()
        data = output.getvalue()
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        output = io.StringIO(newline="")
        csv.writer(output).writerows(rows)
        data, media = output.getvalue().encode("utf-8-sig"), "text/csv"
    return Response(
        data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="practice-template.{format}"'},
    )


@router.post("/import/preview")
async def import_preview(
    file: UploadFile = File(...),
    target: Literal["bank", "mistakes"] = Form("bank"),
):
    try:
        data = await file.read(MAX_BYTES + 1)
        parsed = await asyncio.to_thread(preview, data, file.filename or "")
    except (ValueError, UnicodeError, OSError, zipfile.BadZipFile, KeyError, ParseError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
    token = None
    if not parsed["errors"]:
        token = await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).stage_import,
            file.filename or "",
            target,
            parsed["questions"],
        )
    return {
        "token": token,
        "total": len(parsed["questions"]) + len(parsed["errors"]),
        "valid": len(parsed["questions"]),
        "errors": parsed["errors"],
        "samples": parsed["questions"][:5],
    }


@router.post("/import/commit")
async def import_commit(payload: CommitRequest):
    try:
        return await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).commit_import, payload.token
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
