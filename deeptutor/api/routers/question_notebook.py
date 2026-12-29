"""
Question Notebook API — persists quiz questions, bookmarks, and categories.
"""

from __future__ import annotations

import asyncio
import base64 as _b64
from hashlib import sha256 as _sha256
import json
import logging
from typing import Any, Literal, get_args
import uuid as _uuid

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from deeptutor.core.assessment import (
    AssessmentResult,
    AssessmentSource,
    ErrorCause,
    QuestionOriginType,
    VerdictResult,
)
from deeptutor.core.errors import AccessError
from deeptutor.modules.catalog import ModuleUnavailable
from deeptutor.services.practice.answer_images import image_storage_owner
from deeptutor.services.practice.curriculum import (
    CurriculumSubject,
    QuestionBankCatalog,
    get_question_bank_catalog,
    is_textbook_node_id,
    is_textbook_section_id,
)
from deeptutor.services.practice.custom_curriculum import (
    delete_custom_curriculum,
    derive_subject_id,
    generate_curriculum_from_kb,
    load_custom_curricula,
    parse_uploaded_curriculum_bytes,
    render_volumes_as_outline,
    save_custom_curriculum,
    stabilize_volumes,
)
from deeptutor.services.practice.parts import QuestionPart, shared_stem
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.storage import get_attachment_store

logger = logging.getLogger(__name__)

router = APIRouter()
ScoreTrend = Literal["new", "improved", "declined", "unchanged"]
# A judge verdict is at most ~20 KB (12 capped steps plus feedback).
_MAX_VERDICT_CHARS = 32_000

# ── Models ────────────────────────────────────────────────────────


class AnswerImageItem(BaseModel):
    """Persisted reference to one image attached to a learner's answer.

    The bytes live in the AttachmentStore at ``url``; we never round-trip
    base64 back to the client so notebook lookups stay cheap.
    """

    id: str = ""
    url: str = ""
    filename: str = ""
    mime_type: str = ""


class CategoryItem(BaseModel):
    id: int
    name: str
    created_at: float = 0
    entry_count: int = 0


class PdfSourceItem(BaseModel):
    document_id: str
    filename: str
    page: int
    end_page: int
    number: str
    source_kind: Literal["pdf", "photo"] = "pdf"


class VariantPlanSummary(BaseModel):
    summary: str = ""
    analysis: str = ""
    method_table: str = ""
    variant_count: int = 0
    updated_at: float = 0.0


class ParentEntrySummary(BaseModel):
    id: int
    question_preview: str = ""
    is_correct: bool = False
    resolved: bool = False
    result: str = ""


class VariantChildSummary(BaseModel):
    id: int
    parent_entry_id: int
    lineage_relation: str = "variant"
    variant_tier: str = ""
    question_preview: str = ""
    question_type: str = ""
    difficulty: str = ""
    result: str = ""
    is_correct: bool = False
    resolved: bool = False
    review_count: int = 0
    due_at: float | None = None
    mastered: bool = False


class NotebookEntryItem(BaseModel):
    id: int
    session_id: str = ""
    session_title: str = ""
    origin_type: QuestionOriginType = "conversation"
    origin_ref: str = ""
    turn_id: str = ""
    question_id: str = ""
    question: str
    question_type: str = ""
    parts: list[QuestionPart] = Field(default_factory=list)
    shared_stem: str = ""
    options: dict[str, str] = {}
    correct_answer: str = ""
    explanation: str = ""
    difficulty: str = ""
    user_answer: str = ""
    user_answer_images: list[AnswerImageItem] = []
    error_causes: list[ErrorCause] = Field(default_factory=list)
    source: AssessmentSource = "deep_question"
    material_id: str = ""
    material_title: str = ""
    section_id: str = ""
    section_title: str = ""
    textbook_section_id: str = ""
    pdf_sources: list[PdfSourceItem] = Field(default_factory=list)
    score_trend: ScoreTrend = "new"
    assessment_type: str = ""
    result: AssessmentResult | str = ""
    mastery_path_id: str = ""
    knowledge_point_id: str = ""
    attempt_count: int = 1
    hints_used: int = 0
    confidence: float | None = None
    response_time: float | None = None
    quality: float | None = None
    is_correct: bool = False
    resolved: bool = False
    bookmarked: bool = False
    followup_session_id: str = ""
    ai_judgment: str = ""
    ai_verdict: dict[str, Any] | None = None
    parent_entry_id: int | None = None
    lineage_relation: str = ""
    variant_tier: str = ""
    parent_summary: ParentEntrySummary | None = None
    variant_children: list[VariantChildSummary] = Field(default_factory=list)
    created_at: float
    updated_at: float
    categories: list[CategoryItem] | None = None
    practice: dict[str, Any] | None = None
    variant_plan: VariantPlanSummary | None = None


class NotebookEntryListResponse(BaseModel):
    items: list[NotebookEntryItem]
    total: int


class EntryUpdateRequest(BaseModel):
    bookmarked: bool | None = None
    followup_session_id: str | None = None
    ai_judgment: str | None = Field(default=None, max_length=20000)
    error_causes: list[ErrorCause] | None = None
    # Structured AI-judge verdict (see ``quiz_judge`` verdict frame) and the
    # grade it implies for answers exact matching cannot grade.
    ai_verdict: dict[str, Any] | None = None
    is_correct: bool | None = None
    result: VerdictResult | None = None
    resolved: bool | None = None
    textbook_section_id: str | None = Field(default=None, max_length=80)
    # Full-field editing keeps the learner's original row, attachments and
    # review history intact while fixing OCR slips in stem, options, answer
    # or explanation.
    question: str | None = Field(default=None, max_length=20000)
    question_type: str | None = Field(default=None, max_length=50)
    parts: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=20)
    options: dict[str, str] | None = None
    correct_answer: str | None = Field(default=None, max_length=20000)
    explanation: str | None = Field(default=None, max_length=20000)
    difficulty: str | None = Field(default=None, max_length=100)
    regrade_current: bool = False

    @field_validator("ai_verdict")
    @classmethod
    def _check_verdict_shape(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        result, final = value.get("result"), value.get("final")
        if result not in get_args(VerdictResult) or not isinstance(final, bool):
            raise ValueError("ai_verdict needs a known result and a boolean final")
        if final and result == "ungraded":
            raise ValueError("an ungraded verdict cannot be final")
        if len(json.dumps(value, ensure_ascii=False)) > _MAX_VERDICT_CHARS:
            raise ValueError("ai_verdict is too large")
        return value

    @model_validator(mode="after")
    def _grade_is_consistent(self) -> EntryUpdateRequest:
        if self.result is not None:
            if self.is_correct is None:
                self.is_correct = self.result == "correct"
            elif self.is_correct != (self.result == "correct"):
                raise ValueError("is_correct contradicts result")
        return self


class QuestionVariantItem(BaseModel):
    """One AI-generated practice variant, before or after saving."""

    question: str = Field(..., min_length=1, max_length=20000)
    question_type: str = ""
    options: dict[str, str] = Field(default_factory=dict)
    correct_answer: str = ""
    explanation: str = ""
    difficulty: str = ""
    focus: str = ""
    type_summary: str = ""
    variation: str = ""


class GenerateVariantsRequest(BaseModel):
    count: int = Field(default=3, ge=1, le=5)
    language: Literal["zh", "en"] = "zh"
    reuse_analysis: bool = True


class QuestionVariantList(BaseModel):
    """The generated set plus the persisted mother-question analysis & SOP."""

    summary: str = ""
    analysis: str = ""
    method_table: str = ""
    variants: list[QuestionVariantItem] = Field(default_factory=list)
    cached: bool = False
    updated_at: float | None = None


class SaveVariantsRequest(BaseModel):
    variants: list[QuestionVariantItem] = Field(..., min_length=1, max_length=5)


class SavedQuestionVariants(BaseModel):
    ids: list[int]
    created: int
    existing: int


class CategoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)


class CategoryRenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)


class CategoryAddRequest(BaseModel):
    category_id: int


class BulkCategoryRequest(BaseModel):
    """File (or unfile) many entries at once.

    One round-trip per bulk action keeps the list view consistent: the
    client re-reads once instead of racing N per-entry writes.
    """

    entry_ids: list[int] = Field(..., min_length=1, max_length=500)
    category_id: int
    link: bool = True


class QuestionBankStats(BaseModel):
    total: int = 0
    wrong: int = 0
    unresolved: int = 0
    bookmarked: int = 0
    uncategorized: int = 0


class QuestionBankMaterial(BaseModel):
    source: str
    material_id: str
    material_title: str
    entry_count: int
    unresolved_count: int


class AnswerImageUpload(BaseModel):
    """One image attached to the learner's answer.

    Either ``base64`` (new upload) or ``url`` (re-submit of an already
    persisted image) must be set. ``id`` is preserved when the client
    sends one so the same logical image keeps a stable AttachmentStore
    record across resubmissions.
    """

    id: str = ""
    base64: str = ""
    url: str = ""
    filename: str = "answer.png"
    mime_type: str = "image/png"


class UpsertEntryRequest(BaseModel):
    session_id: str = ""
    origin_type: QuestionOriginType = "conversation"
    origin_ref: str = ""
    turn_id: str = ""
    question_id: str
    question: str
    question_type: str = ""
    options: dict[str, str] | None = None
    correct_answer: str = ""
    explanation: str = ""
    difficulty: str = ""
    user_answer: str = ""
    # Optional: list of images attached as part of the learner's answer.
    # ``None`` means "don't touch any previously-stored images on update";
    # an empty list explicitly clears them.
    user_answer_images: list[AnswerImageUpload] | None = None
    error_causes: list[ErrorCause] | None = None
    source: AssessmentSource = "deep_question"
    material_id: str = ""
    material_title: str = ""
    section_id: str = ""
    section_title: str = ""
    is_correct: bool = False
    assessment_type: str = ""
    result: str = ""
    mastery_path_id: str = ""
    knowledge_point_id: str = ""
    attempt_count: int = 1
    hints_used: int = 0
    confidence: float | None = None
    response_time: float | None = None
    quality: float | None = None

    @model_validator(mode="after")
    def _validate_origin(self) -> "UpsertEntryRequest":
        self.session_id = self.session_id.strip()
        self.origin_ref = self.origin_ref.strip()
        if self.origin_type == "conversation":
            if not self.session_id:
                raise ValueError("conversation entries require session_id")
            if self.origin_ref and self.origin_ref != self.session_id:
                raise ValueError("conversation origin_ref must match session_id")
            self.origin_ref = self.session_id
        elif not self.origin_ref:
            raise ValueError(f"{self.origin_type} entries require origin_ref")
        return self


# ── Entry endpoints ──────────────────────────────────────────────


def _answer_image_owner(
    session_id: str,
    origin_type: str,
    origin_ref: str,
) -> str:
    """Stable AttachmentStore owner for conversation and independent entries."""
    if session_id:
        return session_id
    digest = _sha256(f"{origin_type}:{origin_ref}".encode()).hexdigest()[:24]
    return f"question-notebook-{digest}"


async def _persist_answer_images(
    owner_id: str, images: list[AnswerImageUpload] | None
) -> list[dict[str, str]] | None:
    """Materialise base64 image uploads into the AttachmentStore.

    Returns a list of ``{id, url, filename, mime_type}`` records suitable
    for ``notebook_entries.user_answer_images_json``. ``None`` is returned
    when ``images`` is ``None`` (no change to existing stored images).
    Records whose bytes fail to upload are dropped from the result with
    a warning — losing an image is better than failing the whole upsert.
    """
    if images is None:
        return None

    attachment_store = get_attachment_store()
    records: list[dict[str, str]] = []
    for image in images:
        record_id = (image.id or _uuid.uuid4().hex[:12]).strip()
        filename = (image.filename or "answer.png").strip() or "answer.png"
        mime_type = (image.mime_type or "image/png").strip() or "image/png"
        url = (image.url or "").strip()

        if not url and image.base64:
            try:
                raw_bytes = _b64.b64decode(image.base64, validate=False)
            except Exception as exc:
                logger.warning("answer image %s rejected: invalid base64 (%s)", filename, exc)
                continue
            try:
                url = await attachment_store.put(
                    session_id=owner_id,
                    attachment_id=record_id,
                    filename=filename,
                    data=raw_bytes,
                    mime_type=mime_type,
                )
            except Exception as exc:
                logger.warning("attachment store rejected answer image %s: %s", filename, exc)
                continue

        if not url:
            # No url and no base64 — nothing usable.
            continue
        records.append(
            {
                "id": record_id,
                "url": url,
                "filename": filename,
                "mime_type": mime_type,
            }
        )
    return records


@router.post("/entries/upsert")
async def upsert_single_entry(payload: UpsertEntryRequest):
    store = get_sqlite_session_store()
    existing = await store.find_notebook_entry_by_origin(
        payload.origin_type,
        payload.origin_ref,
        payload.question_id,
        turn_id=payload.turn_id,
    )
    owner_id = _answer_image_owner(
        payload.session_id,
        payload.origin_type,
        payload.origin_ref,
    )
    images_records = await _persist_answer_images(owner_id, payload.user_answer_images)
    item = payload.model_dump()
    # The store expects ``user_answer_images`` as a plain list of dicts
    # (or absent to mean "leave the stored images alone"). Strip the
    # upload payload version and replace with the persisted records.
    item.pop("user_answer_images", None)
    if images_records is not None:
        item["user_answer_images"] = images_records
    try:
        await store.upsert_notebook_entries(payload.session_id or None, [item])
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    entry = await store.find_notebook_entry_by_origin(
        payload.origin_type,
        payload.origin_ref,
        payload.question_id,
        turn_id=payload.turn_id,
    )
    if entry is None:
        raise HTTPException(status_code=500, detail="Upsert failed")
    if images_records is not None and existing is not None:
        retained = {str(image.get("id") or "") for image in images_records}
        old_owner = _answer_image_owner(
            str(existing.get("session_id") or ""),
            str(existing.get("origin_type") or "conversation"),
            str(existing.get("origin_ref") or ""),
        )
        attachment_store = get_attachment_store()
        for image in existing.get("user_answer_images") or []:
            image_id = str(image.get("id") or "")
            if image_id and image_id not in retained:
                await attachment_store.delete_attachment(
                    image_storage_owner(image, old_owner), image_id
                )
    return entry


class CustomCurriculumSaveRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    subject_id: str = Field(default="", max_length=48)
    edition: str = Field(default="", max_length=120)
    kb_ref: str = Field(default="", max_length=300)
    spec_text: str = Field(default="", max_length=200_000)
    volumes: list[dict[str, Any]] | None = None


class GenerateCurriculumFromKbRequest(BaseModel):
    kb_ref: str = Field(..., min_length=1, max_length=300)
    subject_id: str = Field(default="", max_length=48)
    title: str = Field(default="", max_length=120)
    edition: str = Field(default="", max_length=120)
    save: bool = True


class DeleteCurriculumResponse(BaseModel):
    deleted: bool


@router.get("/curriculum", response_model=QuestionBankCatalog)
def list_curriculum() -> QuestionBankCatalog:
    return get_question_bank_catalog(db_path=get_sqlite_session_store().db_path)


@router.post("/curriculum/custom", response_model=CurriculumSubject)
async def upsert_custom_curriculum(payload: CustomCurriculumSaveRequest) -> CurriculumSubject:
    store = get_sqlite_session_store()
    try:
        return await run_in_threadpool(
            save_custom_curriculum,
            title=payload.title,
            subject_id=payload.subject_id,
            edition=payload.edition,
            kb_ref=payload.kb_ref,
            source_kind="declarative",
            spec_text=payload.spec_text,
            raw_volumes=payload.volumes,
            db_path=store.db_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/curriculum/upload", response_model=CurriculumSubject)
async def upload_custom_curriculum(
    file: UploadFile = File(...),
    subject_id: str = Form(default=""),
    title: str = Form(default=""),
    edition: str = Form(default=""),
    kb_ref: str = Form(default=""),
    save: bool = Form(default=True),
) -> CurriculumSubject:
    store = get_sqlite_session_store()
    raw_bytes = await file.read(2 * 1024 * 1024 + 1)
    try:
        meta, raw_volumes, spec_text = await run_in_threadpool(
            parse_uploaded_curriculum_bytes,
            file.filename or "curriculum.txt",
            raw_bytes,
        )
        final_title = title.strip() or meta.get("title") or "Custom Course"
        final_subject_id = subject_id.strip() or meta.get("subject_id") or ""
        final_edition = edition.strip() or meta.get("edition") or final_title
        final_kb_ref = kb_ref.strip() or meta.get("kb_ref") or ""
        if not save:
            resolved_id = derive_subject_id(final_title, final_subject_id)
            existing = {
                item.id: item
                for item in await run_in_threadpool(load_custom_curricula, store.db_path)
            }
            prev = existing[resolved_id].volumes if resolved_id in existing else ()
            stabilized = stabilize_volumes(resolved_id, raw_volumes, previous_volumes=prev)
            return CurriculumSubject(
                final_edition,
                stabilized,
                resolved_id,
                final_title,
                final_kb_ref,
                custom=True,
                source_kind="upload",
                spec_text=render_volumes_as_outline(stabilized),
                version=1,
            )
        return await run_in_threadpool(
            save_custom_curriculum,
            title=final_title,
            subject_id=final_subject_id,
            edition=final_edition,
            kb_ref=final_kb_ref,
            source_kind="upload",
            spec_text=spec_text,
            raw_volumes=raw_volumes,
            db_path=store.db_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/curriculum/from-kb", response_model=CurriculumSubject)
async def create_curriculum_from_kb(
    payload: GenerateCurriculumFromKbRequest,
) -> CurriculumSubject:
    store = get_sqlite_session_store()
    try:
        return await run_in_threadpool(
            generate_curriculum_from_kb,
            kb_ref=payload.kb_ref,
            subject_id=payload.subject_id,
            title=payload.title,
            edition=payload.edition,
            save=payload.save,
            db_path=store.db_path,
        )
    except ModuleUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/curriculum/custom/{subject_id}", response_model=DeleteCurriculumResponse)
async def remove_custom_curriculum(subject_id: str) -> DeleteCurriculumResponse:
    store = get_sqlite_session_store()
    try:
        deleted = await run_in_threadpool(
            delete_custom_curriculum, subject_id, db_path=store.db_path
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Custom curriculum not found")
    return DeleteCurriculumResponse(deleted=True)


@router.get("/entries", response_model=NotebookEntryListResponse)
async def list_entries(
    category_id: int | None = Query(default=None),
    mistakes_only: bool = Query(default=False),
    error_cause: ErrorCause | Literal[""] = Query(default=""),
    family_root_id: int | None = Query(default=None, ge=1),
    similar_to: int | None = Query(default=None, ge=1),
    uncategorized: bool = Query(
        default=False,
        description="Only entries filed under no category — the triage inbox. "
        "Ignored when category_id is set.",
    ),
    bookmarked: bool | None = Query(default=None),
    is_correct: bool | None = Query(default=None),
    source: AssessmentSource | Literal[""] = Query(default=""),
    material_id: str = Query(default="", max_length=500),
    pdf_source_id: str = Query(default="", max_length=100),
    section_id: str = Query(default="", max_length=500),
    textbook_section_id: str = Query(default="", max_length=80),
    textbook_unassigned: bool = Query(default=False),
    question_type: str = Query(default="", max_length=50),
    difficulty: str = Query(default="", max_length=50),
    assessment_type: str = Query(default="", pattern="^(quiz|focus_check|qualitative|review)?$"),
    result: str = Query(default="", pattern="^(correct|incorrect|partial|ungraded)?$"),
    mastery_path_id: str = Query(default="", max_length=500),
    knowledge_point_id: str = Query(default="", max_length=500),
    resolved: bool | None = Query(default=None),
    score_trend: str = Query(default="", pattern="^(new|improved|declined|unchanged)?$"),
    search: str = Query(default="", max_length=200),
    sort: str = Query(default="recent", pattern="^(recent|oldest)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> NotebookEntryListResponse:
    store = get_sqlite_session_store()
    textbook_section_id = textbook_section_id.strip()
    if textbook_section_id and not await run_in_threadpool(
        lambda: is_textbook_node_id(textbook_section_id, db_path=store.db_path)
    ):
        raise HTTPException(
            status_code=422, detail="Unknown textbook subject, volume, chapter or section ID"
        )
    listing = await store.list_notebook_entries(
        category_id=category_id,
        mistakes_only=mistakes_only,
        error_cause=error_cause,
        family_root_id=family_root_id,
        similar_to=similar_to,
        uncategorized=uncategorized,
        bookmarked=bookmarked,
        is_correct=is_correct,
        source=source,
        material_id=material_id,
        pdf_source_id=pdf_source_id,
        section_id=section_id,
        textbook_section_id=textbook_section_id,
        textbook_unassigned=textbook_unassigned,
        question_type=question_type,
        difficulty=difficulty,
        assessment_type=assessment_type,
        result=result,
        mastery_path_id=mastery_path_id,
        knowledge_point_id=knowledge_point_id,
        resolved=resolved,
        score_trend=score_trend,
        search=search,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return NotebookEntryListResponse(
        items=[NotebookEntryItem(**item) for item in listing["items"]],
        total=listing["total"],
    )


@router.get("/entries/lookup/by-question")
async def lookup_entry(
    session_id: str = Query(default=""),
    origin_type: QuestionOriginType = Query(default="conversation"),
    origin_ref: str = Query(default=""),
    question_id: str = Query(...),
    turn_id: str | None = Query(default=None),
    missing_ok: bool = Query(
        default=False,
        description="Return 204 No Content instead of 404 when the entry is "
        "absent — used by the quiz viewer to probe not-yet-saved questions "
        "without logging noisy 404s.",
    ),
):
    store = get_sqlite_session_store()
    resolved_ref = origin_ref.strip() or session_id.strip()
    if not resolved_ref:
        raise HTTPException(status_code=400, detail="session_id or origin_ref is required")
    if origin_type == "conversation" and session_id.strip() and resolved_ref != session_id.strip():
        raise HTTPException(
            status_code=400,
            detail="conversation origin_ref must match session_id",
        )
    entry = await store.find_notebook_entry_by_origin(
        origin_type,
        resolved_ref,
        question_id,
        turn_id=turn_id,
    )
    if entry is None:
        if missing_ok:
            return Response(status_code=204)
        raise HTTPException(status_code=404, detail="Entry not found")
    return entry


@router.get("/entries/{entry_id}", response_model=NotebookEntryItem)
async def get_entry(entry_id: int) -> NotebookEntryItem:
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return NotebookEntryItem(**entry)


_EXPLANATION_WORKERS = asyncio.Semaphore(3)


@router.post("/entries/{entry_id}/explanation")
async def ensure_entry_explanation(entry_id: int) -> dict[str, str]:
    """Fill an incomplete answer sheet from the current workspace's saved question."""
    from deeptutor.services.llm import LLMError
    from deeptutor.services.practice.explanations import ExplanationUnavailable, fill_explanation

    store = get_sqlite_session_store()
    async with _EXPLANATION_WORKERS:
        entry = await store.get_notebook_entry(entry_id)
        if entry is None:
            raise HTTPException(404, "Entry not found")
        try:
            async with asyncio.timeout(120):
                text = await fill_explanation(entry, store.db_path)
        except ExplanationUnavailable as exc:
            raise HTTPException(409 if str(exc) == "question_changed" else 422, str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(504, "solution_timed_out") from exc
        except LLMError as exc:
            raise HTTPException(502, "solution_unavailable") from exc
    return {"explanation": text, "question": entry["question"]}


@router.patch("/entries/{entry_id}")
async def update_entry(entry_id: int, payload: EntryUpdateRequest):
    from deeptutor.services.practice.answers import evaluate_answer
    from deeptutor.services.practice.importing import TYPES, normalize_question
    from deeptutor.services.practice.transfer import TransferRequired

    if payload.ai_verdict is not None:
        try:
            json.dumps(payload.ai_verdict, allow_nan=False)
        except ValueError:
            # Stored, ``NaN``/``Infinity`` would break every later read. Not a
            # model validator: its 422 body echoes the value and cannot be
            # serialised either.
            raise HTTPException(
                status_code=422, detail="ai_verdict must not contain NaN or Infinity"
            ) from None
    store = get_sqlite_session_store()
    regrade_requested = bool(payload.regrade_current)
    updates = payload.model_dump(exclude_none=True)
    updates.pop("regrade_current", None)

    if payload.textbook_section_id is not None:
        section_id = payload.textbook_section_id.strip()
        if section_id and not await run_in_threadpool(
            lambda: is_textbook_section_id(section_id, db_path=store.db_path)
        ):
            raise HTTPException(status_code=422, detail="Unknown textbook section ID")
        updates["textbook_section_id"] = section_id
    if payload.question is not None:
        # A stem of only whitespace renders as an empty card, so reject it
        # here instead of storing a question nobody can read or search.
        question = payload.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="Question stem cannot be empty")
        updates["question"] = question
    if payload.explanation is not None:
        updates["explanation"] = payload.explanation.strip()
    if payload.difficulty is not None:
        diff = payload.difficulty.strip().lower()
        if diff and diff not in {"easy", "medium", "hard"}:
            raise HTTPException(status_code=422, detail="Difficulty must be easy, medium, or hard")
        updates["difficulty"] = diff
    if payload.ai_judgment is not None:
        updates["ai_judgment"] = payload.ai_judgment.strip()

    content_shape_touched = any(
        key in updates for key in ("question_type", "options", "correct_answer")
    )
    existing_entry: dict[str, Any] | None = None
    if content_shape_touched or regrade_requested or {"parts", "question", "explanation"} & updates.keys():
        existing_entry = await store.get_notebook_entry(entry_id)
        if existing_entry is None:
            raise HTTPException(status_code=404, detail="Entry not found")

    if existing_entry and (payload.parts is not None or existing_entry.get("parts")):
        if {"correct_answer", "explanation", "options"} & updates.keys() or payload.question_type not in (None, "multipart"):
            raise HTTPException(422, "Update the answer, explanation and options on each part")
        if "question" in updates or payload.parts is not None:
            stem = shared_stem(updates.get("question", existing_entry["question"]), existing_entry["parts"])
            try:
                normalized = await run_in_threadpool(
                    normalize_question,
                    {"question": stem, "parts": payload.parts or existing_entry["parts"]},
                    db_path=store.db_path,
                )
            except (ValueError, TypeError) as exc:
                raise HTTPException(422, str(exc)) from exc
            for key in ("question", "question_type", "options", "parts", "correct_answer", "explanation"):
                updates[key] = normalized[key]
    elif content_shape_touched and existing_entry is not None:
        raw_kind = (
            payload.question_type.strip().lower()
            if payload.question_type is not None
            else str(existing_entry.get("question_type") or "").strip().lower()
        )
        if raw_kind and raw_kind not in TYPES and raw_kind not in {
            "choice",
            "short",
            "open",
            "written",
            "concept",
            "fill_in_blank",
            "multiple_select",
            "qualitative",
            "coding",
        }:
            raise HTTPException(status_code=422, detail="Unknown question type")
        canonical_kind = TYPES.get(raw_kind, raw_kind)
        merged_options = (
            payload.options
            if payload.options is not None
            else (existing_entry.get("options") or {})
        )
        if not isinstance(merged_options, dict) or len(merged_options) > 10:
            raise HTTPException(
                status_code=422, detail="Options must contain at most 10 named choices"
            )
        clean_options = {
            str(k).strip().upper(): str(v).strip()
            for k, v in merged_options.items()
            if str(k).strip() and str(v).strip()
        }
        if any(len(v) > 20000 for v in clean_options.values()):
            raise HTTPException(status_code=422, detail="An option exceeds 20,000 characters")
        merged_answer = (
            payload.correct_answer.strip()
            if payload.correct_answer is not None
            else str(existing_entry.get("correct_answer") or "").strip()
        )
        merged_question = updates.get("question") or str(existing_entry.get("question") or "placeholder")

        if canonical_kind in {"single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"}:
            try:
                normalized = normalize_question(
                    {
                        "question": merged_question,
                        "question_type": canonical_kind,
                        "options": clean_options if canonical_kind in {"single_choice", "multi_choice"} else {},
                        "correct_answer": merged_answer,
                    },
                    allow_empty_answer=True,
                    allow_empty_options=not clean_options and canonical_kind not in {"single_choice", "multi_choice"},
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if payload.question_type is not None:
                updates["question_type"] = normalized["question_type"]
            if payload.options is not None or (
                payload.question_type is not None
                and normalized["question_type"] not in {"single_choice", "multi_choice"}
            ):
                if normalized["question_type"] in {"single_choice", "multi_choice"}:
                    updates["options"] = normalized["options"]
                elif payload.options is not None:
                    updates["options"] = clean_options
                else:
                    # Switching away from a choice type without new options must
                    # not leave stale A/B/C labels that would be graded as choices.
                    updates["options"] = {}
            if payload.correct_answer is not None:
                updates["correct_answer"] = normalized["correct_answer"] if merged_answer else ""
        else:
            if payload.question_type is not None:
                updates["question_type"] = raw_kind
            if payload.options is not None:
                updates["options"] = clean_options
            if payload.correct_answer is not None:
                updates["correct_answer"] = merged_answer

    if regrade_requested and existing_entry is not None:
        candidate = {
            **existing_entry,
            **updates,
        }
        user_ans = str(existing_entry.get("user_answer") or "").strip()
        if user_ans:
            try:
                eval_res = evaluate_answer(candidate, user_ans)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if eval_res.verdict is not None:
                new_correct = eval_res.verdict == "correct"
                prev_correct = bool(existing_entry.get("is_correct"))
                updates["result"] = eval_res.verdict
                updates["is_correct"] = new_correct
                if new_correct != prev_correct:
                    updates["score_trend"] = "improved" if new_correct else "declined"
                    if new_correct:
                        updates.setdefault("resolved", True)
                    else:
                        updates.setdefault("resolved", False)

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        updated = await store.update_notebook_entry(entry_id, updates)
    except TransferRequired as exc:
        if payload.resolved is True or not regrade_requested:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        # Regrading fixes the source answer but cannot bypass the transfer check.
        updates.pop("resolved", None)
        updated = await store.update_notebook_entry(entry_id, updates)
    if not updated:
        raise HTTPException(status_code=404, detail="Entry not found")
    return {"updated": True, "id": entry_id}


@router.delete("/entries/{entry_id}")
async def delete_entry(entry_id: int):
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    deleted = await store.delete_notebook_entry(entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Entry not found")
    owner_id = _answer_image_owner(
        str(entry.get("session_id") or ""),
        str(entry.get("origin_type") or "conversation"),
        str(entry.get("origin_ref") or ""),
    )
    attachment_store = get_attachment_store()
    for image in entry.get("user_answer_images") or []:
        image_id = str(image.get("id") or "")
        if image_id:
            await attachment_store.delete_attachment(image_storage_owner(image, owner_id), image_id)
    return {"deleted": True, "id": entry_id}


# ── AI practice variants («举一反三») ─────────────────────────────
#
# Generating variants is a single-shot model call that takes tens of seconds;
# saving them is a cheap write the learner confirms after reviewing. Two
# workers keep a burst of clicks from opening a crowd of expensive requests.

_VARIANT_WORKERS = asyncio.Semaphore(2)


@router.get("/entries/{entry_id}/variants", response_model=QuestionVariantList)
async def get_entry_variants(entry_id: int):
    """Return any previously generated mother-question analysis, SOP, and variants."""
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")

    from deeptutor.services.practice.variants import QuestionVariantStore

    saved = await asyncio.to_thread(QuestionVariantStore(store.db_path).get, entry)
    if saved is None:
        return QuestionVariantList(variants=[], cached=False)
    return QuestionVariantList(
        summary=saved["summary"],
        analysis=saved["analysis"],
        method_table=saved["method_table"],
        variants=[
            QuestionVariantItem(
                **{key: value for key, value in variant.items() if key in QuestionVariantItem.model_fields}
            )
            for variant in saved["variants"]
        ],
        cached=True,
        updated_at=saved["updated_at"],
    )


@router.post("/entries/{entry_id}/variants", response_model=QuestionVariantList)
async def generate_entry_variants(entry_id: int, payload: GenerateVariantsRequest):
    """Generate practice variants of one bank question and persist the mother analysis + plan."""
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")

    from deeptutor.services.llm import LLMConfigError, LLMError, LLMTimeoutError
    from deeptutor.services.practice.variants import (
        QuestionVariantStore,
        VariantsInvalid,
        VariantsNeedsText,
        VariantsReasoningExhausted,
        generate_variants,
    )

    plan_store = QuestionVariantStore(store.db_path)
    cached_plan = (
        await asyncio.to_thread(plan_store.get, entry) if payload.reuse_analysis else None
    )

    try:
        async with asyncio.timeout(180), _VARIANT_WORKERS:
            generated = await generate_variants(
                entry,
                payload.count,
                payload.language,
                cached_plan=cached_plan,
            )
    except VariantsNeedsText as exc:
        raise HTTPException(status_code=422, detail="variants_need_text") from exc
    except VariantsReasoningExhausted as exc:
        raise HTTPException(status_code=502, detail="variants_reasoning_exhausted") from exc
    except VariantsInvalid as exc:
        raise HTTPException(status_code=502, detail="variants_invalid") from exc
    except (TimeoutError, LLMTimeoutError) as exc:
        raise HTTPException(status_code=504, detail="variants_timed_out") from exc
    except LLMConfigError as exc:
        raise HTTPException(status_code=503, detail="variants_model_unconfigured") from exc
    except LLMError as exc:
        logger.warning("Question variant model request failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="variants_model_failed") from exc

    persisted = await asyncio.to_thread(plan_store.save, entry, generated)
    return QuestionVariantList(
        summary=persisted["summary"],
        analysis=persisted["analysis"],
        method_table=persisted["method_table"],
        variants=[
            QuestionVariantItem(
                **{key: value for key, value in variant.items() if key in QuestionVariantItem.model_fields}
            )
            for variant in persisted["variants"]
        ],
        cached=False,
        updated_at=persisted["updated_at"],
    )


@router.post("/entries/{entry_id}/variants/save", response_model=SavedQuestionVariants)
async def save_entry_variants(entry_id: int, payload: SaveVariantsRequest):
    """File the variants the learner kept under the source question."""
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")

    from deeptutor.services.practice.variants import VariantsInvalid, save_variants

    try:
        saved = await save_variants(
            store,
            entry,
            [variant.model_dump() for variant in payload.variants],
        )
    except VariantsInvalid as exc:
        raise HTTPException(status_code=422, detail="No valid variants to save") from exc
    return SavedQuestionVariants(**saved)


# ── Entry ↔ Category linking ────────────────────────────────────


@router.post("/entries/categories/bulk")
async def bulk_link_entries(payload: BulkCategoryRequest):
    store = get_sqlite_session_store()
    changed = await store.link_entries_to_category(
        payload.entry_ids, payload.category_id, link=payload.link
    )
    return {
        "changed": changed,
        "requested": len(payload.entry_ids),
        "category_id": payload.category_id,
        "link": payload.link,
    }


@router.post("/entries/{entry_id}/categories")
async def add_entry_to_category(entry_id: int, payload: CategoryAddRequest):
    store = get_sqlite_session_store()
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    ok = await store.add_entry_to_category(entry_id, payload.category_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Failed to add to category")
    return {"added": True, "entry_id": entry_id, "category_id": payload.category_id}


@router.delete("/entries/{entry_id}/categories/{category_id}")
async def remove_entry_from_category(entry_id: int, category_id: int):
    store = get_sqlite_session_store()
    removed = await store.remove_entry_from_category(entry_id, category_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Link not found")
    return {"removed": True, "entry_id": entry_id, "category_id": category_id}


# ── Overview ─────────────────────────────────────────────────────


@router.get("/stats", response_model=QuestionBankStats)
async def question_bank_stats() -> QuestionBankStats:
    """Counts behind the filter chips; also the agent's one-call overview."""
    store = get_sqlite_session_store()
    return QuestionBankStats(**await store.question_bank_stats())


@router.get("/materials", response_model=list[QuestionBankMaterial])
async def list_question_bank_materials() -> list[QuestionBankMaterial]:
    """Materials represented in the unified review history."""
    store = get_sqlite_session_store()
    return [QuestionBankMaterial(**item) for item in await store.list_question_bank_materials()]


# ── Category CRUD ────────────────────────────────────────────────


@router.get("/categories", response_model=list[CategoryItem])
async def list_categories():
    """Categories and their question counts."""
    store = get_sqlite_session_store()
    return await store.list_categories()


@router.post("/categories", response_model=CategoryItem, status_code=201)
async def create_category(payload: CategoryCreateRequest):
    store = get_sqlite_session_store()
    try:
        return await store.create_category(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.patch("/categories/{category_id}")
async def rename_category(category_id: int, payload: CategoryRenameRequest):
    store = get_sqlite_session_store()
    try:
        updated = await store.rename_category(category_id, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Category not found")
    return {"updated": True, "id": category_id, "name": payload.name}


@router.delete("/categories/{category_id}")
async def delete_category(category_id: int):
    store = get_sqlite_session_store()
    deleted = await store.delete_category(category_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Category not found")
    return {"deleted": True, "id": category_id}
