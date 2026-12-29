"""Practice workflow. Every operation resolves the current user's scoped store."""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import csv
from functools import partial
import io
import json
import time
from typing import Annotated, Any, Literal
import zipfile

from defusedxml.ElementTree import ParseError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator
from starlette.background import BackgroundTask

from deeptutor.core.assessment import AssessmentSource, ErrorCause
from deeptutor.services.auth import TokenPayload
from deeptutor.services.practice.answers import AnswerVerdict, check_answer, evaluate_answer
from deeptutor.services.practice.assembler import PracticeBlueprint, assemble_set
from deeptutor.services.practice.curriculum import is_textbook_node_id
from deeptutor.services.practice.douyin import Clip, DouyinStore, SyncRequest
from deeptutor.services.practice.douyin_extract import DraftRequest, extract, read_frames
from deeptutor.services.practice.exam_grading import (
    ExamGradingUnavailable,
    grade_exam_question,
    grade_pending_exam,
)
from deeptutor.services.practice.exam_mistakes import add_exam_mistakes
from deeptutor.services.practice.exams import PracticeExamStore
from deeptutor.services.practice.exporting import (
    EXPORT_TYPES,
    ExportFormat,
    ExportUnavailable,
    export_bank_stream,
    export_selected_package,
)
from deeptutor.services.practice.hints import HintsUnavailable, generate_question_hints
from deeptutor.services.practice.importing import MAX_BYTES, MAX_CELL, preview
from deeptutor.services.practice.papers import PaperConflict, PracticePaperStore
from deeptutor.services.practice.parts import PartPrompt, PartResult, QuestionPart
from deeptutor.services.practice.review_plan import ReviewPlan
from deeptutor.services.practice.scheduler import Rating, day_bounds
from deeptutor.services.practice.sets import PracticeSetConflict, PracticeSetStore
from deeptutor.services.practice.similarity import DedupAction, resolve_dedup_action
from deeptutor.services.practice.storage import PracticeStore, ReviewConflict
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.session.sqlite_store import QuestionBankQuery

from .auth import require_auth
from .question_notebook import (
    AnswerImageUpload,
    NotebookEntryItem,
    ScoreTrend,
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
    plan: ReviewPlan
    remaining_new: int | None
    sprint_remaining: int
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


class PracticeQueueCount(BaseModel):
    total: int
    round_count: int


class PracticeCounts(BaseModel):
    questions: int
    mistakes: int
    reviews: int


class PracticeDailyCounts(PracticeCounts):
    date: str


class PracticeSourceCounts(PracticeCounts):
    source: str


class PracticeFirstAttemptCoverage(BaseModel):
    total_questions: int
    covered_questions: int
    first_attempt_correct: int
    first_attempt_accuracy: float | None = None
    unattempted_questions: int = 0
    legacy_overwritten_questions: int = 0


class PracticeRetention(BaseModel):
    average_retention: float | None = None
    retention_count: int = 0


class PracticeCurriculumMasteryLink(BaseModel):
    path_id: str
    name: str
    mastered: int = 0
    total: int = 0
    complete: bool = False


class PracticeCurriculumSectionNode(PracticeRetention):
    id: str
    number: str
    title: str
    total: int
    covered: int
    first_correct: int
    first_attempt_accuracy: float | None = None
    mistakes: int
    unresolved: int
    due: int
    mastery_topic: PracticeCurriculumMasteryLink | None = None


class PracticeCurriculumChapterNode(PracticeCurriculumSectionNode):
    volume_title: str = ""
    sections: list[PracticeCurriculumSectionNode] = Field(default_factory=list)


class PracticeCurriculumSubjectNode(PracticeRetention):
    id: str
    title: str
    total: int
    covered: int
    first_correct: int
    first_attempt_accuracy: float | None = None
    mistakes: int
    unresolved: int
    due: int
    chapters: list[PracticeCurriculumChapterNode] = Field(default_factory=list)


class PracticeErrorCauseSummary(BaseModel):
    cause: ErrorCause
    count_30d: int
    previous_30d: int = 0
    all_time_questions: int = 0
    share_30d: float = 0.0


class PracticeErrorCauseDay(BaseModel):
    date: str
    total: int
    counts: dict[ErrorCause, int]


class PracticeErrorCauseTrend(BaseModel):
    window_days: int = 30
    start_date: str
    end_date: str
    total_events: int
    unannotated_events: int = 0
    causes: list[PracticeErrorCauseSummary]
    daily: list[PracticeErrorCauseDay]


class PracticeStubbornQuestion(BaseModel):
    entry_id: int
    question_preview: str
    question_type: str = ""
    difficulty: str = ""
    textbook_section_id: str = ""
    textbook_section_title: str = ""
    lapses: int = Field(ge=3)
    review_count: int = 0
    resolved: bool = False
    due_at: float | None = None
    error_causes: list[ErrorCause] = Field(default_factory=list)
    has_variant_plan: bool = False


class PracticeAnalytics(PracticeRetention):
    timezone: str
    days: int
    start_date: str
    end_date: str
    updated_at: float
    daily: list[PracticeDailyCounts]
    sources: list[PracticeSourceCounts]
    totals: PracticeCounts
    first_attempt_coverage: PracticeFirstAttemptCoverage | None = None
    unassigned_section_questions: int = 0
    curriculum_mastery: list[PracticeCurriculumSubjectNode] = Field(default_factory=list)
    error_cause_trend: PracticeErrorCauseTrend | None = None
    stubborn_questions: list[PracticeStubbornQuestion] = Field(default_factory=list)


class AnswerRequest(BaseModel):
    answer: str = Field(default="", max_length=20000)
    include_verdict: bool = False


class ReviewRequest(AnswerRequest):
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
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
    resolutions: dict[str, DedupAction] = Field(default_factory=dict)


class PracticeSetName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class CreatePracticeSet(PracticeSetName):
    entry_ids: list[Annotated[int, Field(gt=0, le=2**63 - 1)]] = Field(min_length=1, max_length=200)


class SavedPracticeSet(PracticeSetName):
    id: str
    entry_ids: list[int]


class PracticeSetItemInput(BaseModel):
    entry_id: int = Field(gt=0, le=2**63 - 1)
    points: float = Field(default=1, gt=0, allow_inf_nan=False)


class PracticeSetItem(BaseModel):
    entry_id: int
    points: float
    question: str


class UpdatePracticeSet(PracticeSetName):
    version: int = Field(ge=0, le=2**63 - 1)
    duration_minutes: int | None = Field(default=None, gt=0, le=2**63 - 1)
    blueprint: dict[str, Any] = Field(default_factory=dict)
    items: list[PracticeSetItemInput] = Field(min_length=1, max_length=200)


class PracticeSetDetail(SavedPracticeSet):
    version: int
    duration_minutes: int | None
    blueprint: dict[str, Any]
    items: list[PracticeSetItem]


class AssemblyRequest(BaseModel):
    blueprint: PracticeBlueprint
    save: bool = Field(default=False, strict=True)
    timezone: str = "UTC"
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    language: str = Field(default="zh", max_length=32)


class WorksheetQuestion(BaseModel):
    id: int
    parts: list[QuestionPart] = Field(default_factory=list)
    points: float
    question: str
    options: dict[str, str]
    correct_answer: str
    explanation: str


class PracticeWorksheet(BaseModel):
    name: str
    duration_minutes: int | None
    items: list[WorksheetQuestion]


class AssemblyItem(PracticeSetItem):
    question_type: str
    difficulty: str
    is_variant: bool


class PracticeAssembly(BaseModel):
    id: str | None
    name: str
    requested: int
    items: list[AssemblyItem]
    missing: int
    missing_types: dict[str, int]
    missing_difficulties: dict[str, int]
    generated_count: int
    warnings: list[str]


@router.post("/sets/assemble", response_model=PracticeAssembly)
async def assemble_practice_set(payload: AssemblyRequest):
    try:
        return await assemble_set(
            get_sqlite_session_store(),
            payload.blueprint.model_dump(),
            timezone=payload.timezone,
            save=payload.save,
            request_id=payload.request_id,
            language="zh" if payload.language.lower().startswith("zh") else "en",
        )
    except PracticeSetConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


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


@router.get("/sets/{set_id}", response_model=PracticeSetDetail)
async def get_set(set_id: str):
    try:
        return await asyncio.to_thread(_practice_sets().get_set, set_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/sets/{set_id}/print", response_model=PracticeWorksheet, response_model_exclude_unset=True)
async def print_practice_set(set_id: str):
    try:
        return await asyncio.to_thread(_practice_sets().printable_set, set_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.put("/sets/{set_id}", response_model=PracticeSetDetail)
async def update_set(set_id: str, payload: UpdatePracticeSet):
    try:
        return await asyncio.to_thread(
            _practice_sets().update_set,
            set_id,
            name=payload.name,
            version=payload.version,
            duration_minutes=payload.duration_minutes,
            blueprint=payload.blueprint,
            items=[(item.entry_id, item.points) for item in payload.items],
        )
    except PracticeSetConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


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


class BankExportRequest(BaseModel):
    """The visible bank filters, without page/offset. A selection only narrows the result."""

    model_config = ConfigDict(extra="forbid")
    format: ExportFormat
    entry_ids: list[PositiveInt] | None = Field(default=None, min_length=1, max_length=500)
    category_id: PositiveInt | None = None
    uncategorized: bool = False
    mistakes_only: bool = False
    bookmarked: bool | None = None
    is_correct: bool | None = None
    resolved: bool | None = None
    source: AssessmentSource | Literal[""] = ""
    material_id: str = Field(default="", max_length=500)
    pdf_source_id: str = Field(default="", max_length=120)
    section_id: str = Field(default="", max_length=200)
    textbook_section_id: str = Field(default="", max_length=120)
    textbook_unassigned: bool = False
    question_type: str = Field(default="", max_length=100)
    difficulty: str = Field(default="", max_length=100)
    error_cause: ErrorCause | Literal[""] = ""
    family_root_id: PositiveInt | None = None
    similar_to: PositiveInt | None = None
    score_trend: ScoreTrend | Literal[""] = ""
    search: str = Field(default="", max_length=200)
    sort: Literal["recent", "oldest"] = "recent"


class BankQuestionInput(BaseModel):
    """Editable content only. Attempt data and origin belong to the source."""

    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=MAX_CELL)
    question_type: str = Field(default="short_answer", max_length=100)
    options: dict[str, str] = Field(default_factory=dict, max_length=10)
    parts: list[Any] | None = None
    correct_answer: str = Field(default="", max_length=MAX_CELL)
    explanation: str = Field(default="", max_length=MAX_CELL)
    difficulty: str = Field(default="", max_length=MAX_CELL)
    tags: list[str] = Field(default_factory=list, max_length=20)
    textbook_section_id: str | None = Field(default=None, max_length=120)
    updated_at: float | None = Field(default=None, ge=0, allow_inf_nan=False)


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


class PracticeMasteryKnowledgePointSummary(BaseModel):
    id: str
    name: str
    curriculum_section_id: str = ""
    status: str = ""


class PracticeMasteryHandoffRequest(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=80)
    entry_ids: list[Annotated[int, Field(gt=0, le=2**63 - 1)]] = Field(
        default_factory=list, max_length=100
    )
    include_kb: bool = True


class PracticeMasteryHandoffResponse(BaseModel):
    path_id: str
    name: str
    created: bool
    curriculum_subject_id: str
    curriculum_node_id: str
    curriculum_title: str
    carried_mistake_ids: list[int] = Field(default_factory=list)
    linked_entry_ids: list[int] = Field(default_factory=list)
    knowledge_points: list[PracticeMasteryKnowledgePointSummary] = Field(default_factory=list)
    complete: bool = False
    opening_message: str = ""


@router.post("/mastery-handoff", response_model=PracticeMasteryHandoffResponse)
async def create_mastery_handoff(payload: PracticeMasteryHandoffRequest):
    from deeptutor.modules.catalog import ModuleUnavailable
    from deeptutor.services.practice.mastery_bridge import launch_mastery_for_curriculum_node

    store = get_sqlite_session_store()
    try:
        return await asyncio.to_thread(
            launch_mastery_for_curriculum_node,
            payload.node_id.strip(),
            entry_ids=payload.entry_ids,
            include_kb=payload.include_kb,
            db_path=store.db_path,
        )
    except ModuleUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/plan", response_model=ReviewPlan)
async def update_review_plan(payload: ReviewPlan):
    store = PracticeStore(get_sqlite_session_store().db_path)
    try:
        return await asyncio.to_thread(store.update_plan, payload)
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _queue_filters(
    timezone: str = "UTC",
    category_id: int | None = None,
    textbook_section_id: str = Query(default="", max_length=80),
    error_cause: ErrorCause | Literal[""] = Query(default=""),
    difficulty: str = Query(default="", max_length=50),
) -> dict:
    clean_section = textbook_section_id.strip()
    store = get_sqlite_session_store()
    if clean_section and not await asyncio.to_thread(
        is_textbook_node_id, clean_section, db_path=store.db_path
    ):
        raise HTTPException(422, "Unknown textbook subject, volume, chapter or section ID")
    return {
        "timezone": timezone,
        "category_id": category_id,
        "textbook_section_id": clean_section,
        "error_cause": error_cause,
        "difficulty": difficulty,
    }


QueueFilters = Annotated[dict, Depends(_queue_filters)]
RoundLimit = Annotated[int, Query(ge=1, le=100)]
DEFAULT_ROUND_LIMIT = 20


@router.get("/queue/count", response_model=PracticeQueueCount)
async def queue_count(filters: QueueFilters, limit: RoundLimit = DEFAULT_ROUND_LIMIT):
    practice = PracticeStore(get_sqlite_session_store().db_path)
    try:
        total = await asyncio.to_thread(practice.queue_count, **filters)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return PracticeQueueCount(total=total, round_count=min(total, limit))


@router.get("/queue", response_model=list[PracticeQuestion])
async def queue(
    filters: QueueFilters,
    priority: Literal["overdue", "stubborn"] = Query(default="overdue"),
    limit: RoundLimit = DEFAULT_ROUND_LIMIT,
):
    store = get_sqlite_session_store()
    practice = PracticeStore(store.db_path)
    try:
        ids = await asyncio.to_thread(practice.queue, **filters, priority=priority, limit=limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from deeptutor.services.workspace.context import current_workspace_id

    questions = []
    for entry_id in ids:
        state = await asyncio.to_thread(practice.state, entry_id)
        entry = await store.get_notebook_entry(entry_id)
        if entry:
            questions.append(
                {
                    "entry": entry,
                    "state": state,
                    "content_workspace_id": current_workspace_id(),
                }
            )
    return questions


class OpenPracticePaper(BaseModel):
    request_id: str = Field(min_length=16, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    version: int = Field(ge=0)


class PaperQuestion(BaseModel):
    entry_id: int
    shared_stem: str | None = None
    parts: list[PartPrompt] = Field(default_factory=list)
    points: float
    question: str
    question_type: str
    options: dict[str, str]
    multiple_select: bool


class PracticePaper(BaseModel):
    id: str
    set_id: str
    name: str
    duration_minutes: int | None
    blueprint: dict
    items: list[PaperQuestion]


class PaperHistoryItem(BaseModel):
    id: str
    set_id: str
    name: str
    created_at: float
    question_count: int


class PaperHistory(BaseModel):
    total: int
    items: list[PaperHistoryItem]


class PaperAnswerRequest(BaseModel):
    answer: str = Field(max_length=20000)


class PaperAnswerResult(BaseModel):
    verdict: AnswerVerdict | None
    part_results: list[PartResult] = Field(default_factory=list)
    matched_blanks: int
    total_blanks: int
    points: float
    earned_points: float | None
    correct_answer: str
    explanation: str


def _practice_papers() -> PracticePaperStore:
    return PracticePaperStore(get_sqlite_session_store().db_path)


@router.post("/sets/{set_id}/papers", response_model=PracticePaper, response_model_exclude_unset=True, status_code=201)
async def open_paper(set_id: str, payload: OpenPracticePaper):
    try:
        return await asyncio.to_thread(
            _practice_papers().open_paper, set_id, payload.request_id, payload.version
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PaperConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/papers", response_model=PaperHistory)
async def list_papers(
    limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0)
):
    return await asyncio.to_thread(_practice_papers().list_papers, limit, offset)


@router.get("/papers/{paper_id}", response_model=PracticePaper, response_model_exclude_unset=True)
async def get_paper(paper_id: str):
    try:
        return await asyncio.to_thread(_practice_papers().get_paper, paper_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/papers/{paper_id}/questions/{entry_id}/check", response_model=PaperAnswerResult, response_model_exclude_unset=True)
async def check_paper_answer(paper_id: str, entry_id: int, payload: PaperAnswerRequest):
    try:
        return await asyncio.to_thread(_practice_papers().check, paper_id, entry_id, payload.answer)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class StartExam(OpenPracticePaper):
    duration_minutes: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)


class ExamImage(BaseModel):
    id: str = Field(default="", max_length=128)
    filename: str = Field(max_length=512)
    mime_type: Literal["image/jpeg", "image/png", "image/webp"]
    base64: str = Field(min_length=1, max_length=5592408)

    @model_validator(mode="after")
    def validate_image(self):
        try:
            data = base64.b64decode(self.base64, validate=True)
        except ValueError as exc:
            raise ValueError("Invalid base64 image") from exc
        signatures = {
            "image/jpeg": data.startswith(b"\xff\xd8\xff"),
            "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
        }
        if len(data) > 4 * 1024 * 1024 or not signatures[self.mime_type]:
            raise ValueError("Image exceeds 4 MiB or does not match its type")
        return self


class ExamAnswer(BaseModel):
    entry_id: int = Field(strict=True, gt=0, le=2**63 - 1)
    answer: str = Field(default="", max_length=20000)
    flagged: bool = False
    answer_images: list[ExamImage] = Field(default_factory=list, max_length=4)


class ExamChanges(BaseModel):
    version: int = Field(strict=True, ge=0)
    answers: list[ExamAnswer] = Field(default_factory=list, max_length=200)


class ExamResult(PaperAnswerResult):
    error_causes: list[ErrorCause]
    feedback: str = ""


class ExamQuestion(PaperQuestion):
    answer: str
    flagged: bool
    answer_images: list[dict[str, str]]
    result: ExamResult | None


class PracticeExam(BaseModel):
    id: str
    set_id: str
    name: str
    duration_minutes: int
    started_at: float
    deadline_at: float
    server_now: float
    submitted_at: float | None
    version: int
    items: list[ExamQuestion]


class ExamHistoryItem(BaseModel):
    id: str
    name: str
    started_at: float
    deadline_at: float
    submitted_at: float | None
    question_count: int


class ExamHistory(BaseModel):
    total: int
    items: list[ExamHistoryItem]


class ExamBatchGrade(BaseModel):
    language: str = Field(default="zh", max_length=32)


GradePoints = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


class ExamGrade(ExamBatchGrade):
    # Explicit null requests model inference. Arrays score only pending parts, in order.
    earned_points: GradePoints | Annotated[list[GradePoints], Field(min_length=1, max_length=20)] | None


class ExamMistakes(BaseModel):
    entry_ids: list[Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]] = Field(
        min_length=1, max_length=200
    )


class ExamMistakeCounts(BaseModel):
    added: int
    skipped: int


def _practice_exams() -> PracticeExamStore:
    return PracticeExamStore(get_sqlite_session_store().db_path)


@contextmanager
def _exam_errors():
    try:
        yield
    except ExamGradingUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PaperConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/sets/{set_id}/exams", response_model=PracticeExam, response_model_exclude_unset=True, status_code=201)
async def start_exam(set_id: str, payload: StartExam):
    with _exam_errors():
        return await asyncio.to_thread(
            _practice_exams().start,
            set_id,
            payload.version,
            payload.request_id,
            payload.duration_minutes,
        )


@router.get("/exams", response_model=ExamHistory)
async def list_exams(
    limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0)
):
    return await asyncio.to_thread(_practice_exams().history, limit, offset)


@router.get("/exams/{exam_id}", response_model=PracticeExam, response_model_exclude_unset=True)
async def get_exam(exam_id: str):
    with _exam_errors():
        return await asyncio.to_thread(_practice_exams().get, exam_id)


class ExamSaved(BaseModel):
    version: int
    submitted_at: None


@router.post("/exams/{exam_id}/save", response_model=PracticeExam | ExamSaved, response_model_exclude_unset=True)
async def save_exam(exam_id: str, payload: ExamChanges, compact: bool = False):
    with _exam_errors():
        result = await asyncio.to_thread(
            _practice_exams().save,
            exam_id,
            payload.version,
            [a.model_dump(exclude_unset=True) for a in payload.answers],
        )
        # Autosave should not send the learner's handwritten pages back on each
        # keystroke. A timeout still needs the complete, locked report.
        if compact and result["submitted_at"] is None:
            return {"version": result["version"], "submitted_at": None}
        return result


@router.post("/exams/{exam_id}/submit", response_model=PracticeExam, response_model_exclude_unset=True)
async def submit_exam(exam_id: str, payload: ExamChanges):
    with _exam_errors():
        return await asyncio.to_thread(
            _practice_exams().submit,
            exam_id,
            payload.version,
            [a.model_dump(exclude_unset=True) for a in payload.answers],
        )


@router.post("/exams/{exam_id}/questions/{entry_id}/grade", response_model=PracticeExam, response_model_exclude_unset=True)
async def grade_exam(exam_id: str, entry_id: int, payload: ExamGrade):
    with _exam_errors():
        return await grade_exam_question(
            _practice_exams(),
            exam_id,
            entry_id,
            earned_points=payload.earned_points,
            language=payload.language,
        )


@router.post("/exams/{exam_id}/grade", response_model=PracticeExam, response_model_exclude_unset=True)
async def grade_pending_questions(exam_id: str, payload: ExamBatchGrade):
    with _exam_errors():
        return await grade_pending_exam(_practice_exams(), exam_id, language=payload.language)


@router.post("/exams/{exam_id}/mistakes", response_model=ExamMistakeCounts)
async def import_exam_mistakes(exam_id: str, payload: ExamMistakes):
    with _exam_errors():
        return await asyncio.to_thread(
            add_exam_mistakes, _practice_exams(), exam_id, payload.entry_ids
        )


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


async def _save_question(payload: BankQuestionInput, entry_id: int | None = None) -> dict:
    practice = PracticeStore(get_sqlite_session_store().db_path)
    try:
        saved_id = await asyncio.to_thread(practice.save_question, payload.model_dump(), entry_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await _entry(saved_id)


@router.post("/questions", response_model=NotebookEntryItem, status_code=201)
async def create_question(payload: BankQuestionInput):
    return await _save_question(payload)


@router.put("/questions/{entry_id}", response_model=NotebookEntryItem)
async def edit_question(entry_id: int, payload: BankQuestionInput):
    return await _save_question(payload, entry_id)


@router.get("/questions/{entry_id}", response_model=PracticeQuestion)
async def practice_question(entry_id: int):
    # If an edit races these reads, the older version must win. Otherwise
    # the tab could submit its old answer against a newer marking scheme.
    state = await asyncio.to_thread(
        PracticeStore(get_sqlite_session_store().db_path).state, entry_id
    )
    entry = await _entry(entry_id)
    return {"entry": entry, "state": state}


@router.post("/questions/{entry_id}/check")
async def check(entry_id: int, payload: AnswerRequest):
    entry = await _entry(entry_id)
    try:
        evaluation = evaluate_answer(entry, payload.answer)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not payload.include_verdict:
        return {"correct": evaluation.correct_bool}
    return {
        **({"part_results": evaluation.part_results} if evaluation.part_results else {}),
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
    _validate_timezone(payload.timezone)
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
            timezone=payload.timezone,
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


class ExportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: int = Field(gt=0, le=2**63 - 1)
    points: float | None = Field(default=None, gt=0, le=1_000_000, allow_inf_nan=False)


class QuestionExport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ExportItem] = Field(min_length=1, max_length=200)
    format: Literal["anki", "word", "latex"]
    name: str = Field(default="", max_length=200)
    language: Literal["zh", "en"] = "en"


@router.post("/export")
async def export_bank_or_package(payload: QuestionExport | BankExportRequest):
    if isinstance(payload, QuestionExport):
        try:
            content = await asyncio.to_thread(
                export_selected_package,
                get_sqlite_session_store().db_path,
                [(item.entry_id, item.points) for item in payload.items],
                payload.format,
                payload.name.strip(),
                payload.language,
            )
        except ExportUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        anki = payload.format == "anki"
        filename = "deeptutor.apkg" if anki else f"deeptutor-{payload.format}.zip"
        return Response(
            content,
            media_type="application/octet-stream" if anki else "application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
    store = get_sqlite_session_store()
    query = QuestionBankQuery(**payload.model_dump(exclude={"format", "entry_ids"}))
    rows = store.iter_question_bank_export(query, payload.entry_ids)
    try:
        stream = await asyncio.to_thread(export_bank_stream, rows, payload.format)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    media, extension = EXPORT_TYPES[payload.format]
    return StreamingResponse(
        iter(partial(stream.read, 64 * 1024), b""),
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="question-bank.{extension}"',
            "Cache-Control": "no-store",
        },
        background=BackgroundTask(stream.close),
    )


@router.get("/douyin")
async def douyin_history(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    return await asyncio.to_thread(DouyinStore(get_sqlite_session_store().db_path).history)


@router.post("/douyin/preview")
async def douyin_preview(payload: SyncRequest):
    return await asyncio.to_thread(DouyinStore(get_sqlite_session_store().db_path).sync, payload)


@router.post("/douyin/sync")
async def douyin_sync(payload: SyncRequest):
    return await asyncio.to_thread(
        DouyinStore(get_sqlite_session_store().db_path).sync, payload, commit=True
    )


@router.post("/douyin/frames")
async def douyin_frames(frames: list[UploadFile] = File(...)):
    """Read selected question images locally before any model request."""
    try:
        if not 1 <= len(frames) <= 4:
            raise HTTPException(422, "每次可选 1 至 4 张题面截图")
        images = []
        remaining = 2 * MAX_BYTES
        for frame in frames:
            data = await frame.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                raise HTTPException(413, "截图合计不能超过 10 MB")
            images.append(data)
        async with _HINT_WORKERS:
            return {"text": await asyncio.to_thread(read_frames, images)}
    except (ImportError, ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(422, "未能识别题面，请检查图片或手动补充文字") from exc
    finally:
        for frame in frames:
            await frame.close()


@router.post("/douyin/extract", response_model=list[Clip])
async def douyin_extract(payload: DraftRequest):
    from deeptutor.services.llm import LLMConfigError, LLMError, LLMTimeoutError

    try:
        async with _HINT_WORKERS:
            return await extract(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (LLMConfigError, LLMError, LLMTimeoutError, TimeoutError) as exc:
        raise HTTPException(503, "提炼暂时不可用，请检查模型设置或手动录入") from exc
@router.get("/import/template")
async def import_template(format: Literal["csv", "xlsx", "json"] = "csv"):
    if format == "json":
        example = {
            "question": "Let $f(x) = x^2$.",
            "parts": [
                {
                    "question": "Find $f(2)$.",
                    "question_type": "single_choice",
                    "options": {"A": "4", "B": "8"},
                    "correct_answer": "A",
                    "points": 2,
                    "explanation": "$2^2 = 4$.",
                    "knowledge_points": ["Function evaluation"],
                },
                {
                    "question": "Find $f(-3)$.",
                    "question_type": "fill_blank",
                    "correct_answer": "9",
                    "points": 3,
                    "explanation": "$(-3)^2 = 9$.",
                    "knowledge_points": ["Negative numbers"],
                },
            ],
        }
        return Response(
            json.dumps([example], indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="practice-template.json"'},
        )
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
    skip_invalid: bool = Form(False),
):
    try:
        data = await file.read(MAX_BYTES + 1)
        practice = PracticeStore(get_sqlite_session_store().db_path)
        parsed = await asyncio.to_thread(
            preview,
            data,
            file.filename or "",
            db_path=practice.db_path,
            skip_invalid=skip_invalid,
        )
    except (ValueError, UnicodeError, OSError, zipfile.BadZipFile, KeyError, ParseError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
    matches = await asyncio.to_thread(
        practice.preview_import_matches, parsed["questions"], target
    )
    dedup_matches = []
    staged_questions = []
    for index, (question, match) in enumerate(
        zip(parsed["questions"], matches, strict=True)
    ):
        item = dict(question)
        if match is not None:
            default_action = resolve_dedup_action("auto", match, target=target)
            item["dedup_action"] = default_action
            item["dedup_target_id"] = match["entry_id"]
            dedup_matches.append(
                {
                    "index": index,
                    "question": question["question"],
                    "question_type": question["question_type"],
                    "correct_answer": question["correct_answer"],
                    "tags": question["tags"],
                    "match": match,
                    "dedup_action": default_action,
                }
            )
        staged_questions.append(item)
    token = None
    if parsed["questions"] and (skip_invalid or not parsed["errors"]):
        token = await asyncio.to_thread(
            practice.stage_import,
            file.filename or "",
            target,
            staged_questions,
            skipped_invalid=len(parsed["errors"]),
        )
    sample_source = parsed["questions"] if parsed["exam"] else parsed["questions"][:5]
    samples = []
    for index, question in enumerate(sample_source):
        sample = dict(question)
        sample["dedup_match"] = matches[index] if index < len(matches) else None
        samples.append(sample)
    return {
        "token": token,
        "total": len(parsed["questions"]) + len(parsed["errors"]),
        "valid": len(parsed["questions"]),
        "exam": parsed["exam"],
        "missing_answers": sum(not question["correct_answer"] for question in parsed["questions"]),
        "errors": parsed["errors"],
        "samples": samples,
        "dedup_matches": dedup_matches,
    }


@router.post("/import/commit")
async def import_commit(payload: CommitRequest):
    try:
        return await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).commit_import,
            payload.token,
            payload.resolutions or None,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
