"""Scoped PDF and photo imports and original-source access for the question bank."""

from __future__ import annotations

from typing import Annotated, Literal

from anyio import CapacityLimiter, to_thread
from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from deeptutor.core.assessment import ErrorCause
from deeptutor.services.practice.importing import MAX_CELL, MAX_ROWS
from deeptutor.services.practice.pdf_import import (
    MAX_PDF_BYTES,
    MAX_PHOTO_BATCH_BYTES,
    MAX_PHOTO_BYTES,
    MAX_PHOTOS,
    AnalysisUnavailable,
    Crop,
    FilterMode,
    ImportSourceKind,
    ImportTarget,
    PdfImportConflict,
    PdfImportStore,
)
from deeptutor.services.practice.similarity import DedupAction
from deeptutor.services.session import get_sqlite_session_store

router = APIRouter()
_extraction_limiter = CapacityLimiter(1)
_excerpt_limiter = CapacityLimiter(2)
_photo_upload_limiter = CapacityLimiter(2)

ImportId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
Cell = Annotated[str, StringConstraints(max_length=MAX_CELL)]
Tag = Annotated[str, StringConstraints(max_length=100)]
QuestionType = Literal["single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"]


class DedupMatchItem(BaseModel):
    entry_id: int
    root_entry_id: int
    question_preview: str
    correct_answer: str = ""
    match_kind: Literal["exact", "similar"]
    similarity: float = Field(ge=0.0, le=1.0)
    parameters_differ: bool = False
    suggested_action: Literal["merge_existing", "merge_mistake", "save_as_variant", "save_new"]


class DraftQuestion(BaseModel):
    id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    page: int = Field(ge=1)
    end_page: int = Field(ge=1)
    number: str = Field(default="", max_length=80)
    question: Cell = ""
    correct_answer: Cell = ""
    question_type: QuestionType = "short_answer"
    options: dict[str, Cell] = Field(default_factory=dict, max_length=10)
    explanation: Cell = ""
    difficulty: str = Field(default="", max_length=100)
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    textbook_section_id: str = Field(default="", max_length=80)
    approved: bool = False
    mark_status: Literal["wrong", "partial", "correct", "unmarked"] = "unmarked"
    user_answer: Cell = ""
    figure_crop: Crop | None = None
    answer_crop: Crop | None = None
    answer_source: Literal["photo", "ai", ""] = ""
    explanation_source: Literal["photo", "ai", ""] = ""
    ai_judgment: Cell = ""
    error_causes: list[ErrorCause] = Field(default_factory=list, max_length=6)
    dedup_action: DedupAction = "auto"
    dedup_target_id: int | None = Field(default=None, ge=1)


class ReviewedQuestion(DraftQuestion):
    status: Literal["pending", "imported", "updated_mistake", "duplicate"]
    entry_id: int | None
    dedup_match: DedupMatchItem | None = None


class PdfReview(BaseModel):
    questions: list[DraftQuestion] = Field(max_length=MAX_ROWS)
    revision: int | None = Field(default=None, ge=0)


class PdfImportRetry(BaseModel):
    revision: int = Field(ge=0)
    use_ocr_fallback: bool = False
    filter_mode: FilterMode | None = None
    auto_solve: bool | None = None


class ImportResult(BaseModel):
    imported: int
    duplicates: int
    total: int


class MistakeImportResult(ImportResult):
    updated_mistakes: int


class PdfImportSummary(BaseModel):
    id: str
    filename: str
    source_kind: ImportSourceKind = "pdf"
    page_count: int
    created_at: float
    target: ImportTarget = "bank"
    filter_mode: FilterMode = "by_marks"
    auto_solve: bool = True
    analysis_pending: bool = False
    photo_filenames: list[str] = Field(default_factory=list, max_length=MAX_PHOTOS)
    status: Literal["processing", "needs_vision", "draft", "imported"]
    category: str | None
    revision: int
    pending_count: int = 0
    deleted_at: float | None = None
    warnings: list[str]
    result: MistakeImportResult | ImportResult | None


class PdfImportDetail(PdfImportSummary):
    questions: list[ReviewedQuestion]


class PdfImportCategory(BaseModel):
    category: Annotated[str, StringConstraints(max_length=100)] | None


def _store() -> PdfImportStore:
    return PdfImportStore(get_sqlite_session_store().db_path)


async def _extract_questions(
    store: PdfImportStore,
    source_id: str,
    revision: int,
    use_ocr_fallback: bool = False,
) -> None:
    # Queue scans without occupying the threads that serve review requests.
    await to_thread.run_sync(
        store.extract, source_id, revision, use_ocr_fallback, limiter=_extraction_limiter
    )


@router.get("", response_model=list[PdfImportSummary])
def list_pdf_imports(include_deleted: bool = False):
    return _store().list_imports(include_deleted=include_deleted)


@router.post("", response_model=PdfImportDetail, status_code=202)
async def upload_pdf(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    target: Annotated[ImportTarget, Form()] = "bank",
    filter_mode: Annotated[FilterMode, Form()] = "by_marks",
    auto_solve: Annotated[bool, Form()] = True,
):
    try:
        data = await file.read(MAX_PDF_BYTES + 1)
        if len(data) > MAX_PDF_BYTES:
            raise HTTPException(413, "Choose a PDF up to 50 MiB")
        store = _store()
        draft = await run_in_threadpool(
            store.create, file.filename or "", data, target, filter_mode, auto_solve
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
    background.add_task(_extract_questions, store, draft["id"], draft["revision"])
    return draft


@router.post("/photos", response_model=PdfImportDetail, status_code=202)
async def upload_photos(
    background: BackgroundTasks,
    files: Annotated[list[UploadFile], File()],
    target: Annotated[ImportTarget, Form()] = "bank",
    filter_mode: Annotated[FilterMode, Form()] = "by_marks",
    auto_solve: Annotated[bool, Form()] = True,
):
    try:
        if not 1 <= len(files) <= MAX_PHOTOS:
            raise HTTPException(422, "Choose up to 10 photos at a time.")
        store = _store()
        # Bound concurrent decoding as well as the bytes retained for an upload.
        async with _photo_upload_limiter:
            photos = []
            remaining = MAX_PHOTO_BATCH_BYTES
            for file in files:
                limit = min(MAX_PHOTO_BYTES, remaining)
                data = await file.read(limit + 1)
                if not data:
                    raise HTTPException(422, "Choose non-empty photo files.")
                if len(data) > limit:
                    raise HTTPException(413, "Choose photos up to 10 MB each and 40 MB in total.")
                photos.append((file.filename or "", data))
                remaining -= len(data)
            draft = await run_in_threadpool(
                store.create_photos, photos, target, filter_mode, auto_solve
            )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        for file in files:
            await file.close()
    background.add_task(_extract_questions, store, draft["id"], draft["revision"])
    return draft


@router.get("/{source_id}", response_model=PdfImportDetail)
def read_pdf_import(source_id: ImportId):
    try:
        return _store().get(source_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


def _set_deleted(source_id: str, revision: int, *, deleted: bool):
    try:
        return _store().set_deleted(source_id, revision, deleted=deleted)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PdfImportConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/{source_id}", response_model=PdfImportSummary)
def delete_pdf_import(source_id: ImportId, revision: Annotated[int, Query(ge=0)]):
    return _set_deleted(source_id, revision, deleted=True)


@router.post("/{source_id}/restore", response_model=PdfImportSummary)
def restore_pdf_import(source_id: ImportId, revision: Annotated[int, Query(ge=0)]):
    return _set_deleted(source_id, revision, deleted=False)


@router.post("/{source_id}/retry", response_model=PdfImportDetail, status_code=202)
def retry_pdf_import(source_id: ImportId, data: PdfImportRetry, background: BackgroundTasks):
    store = _store()
    try:
        draft = store.retry_extraction(source_id, data.revision, data.filter_mode, data.auto_solve)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PdfImportConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    background.add_task(
        _extract_questions, store, source_id, draft["revision"], data.use_ocr_fallback
    )
    return draft


@router.patch("/{source_id}", response_model=PdfImportCategory)
def set_pdf_import_category(source_id: ImportId, data: PdfImportCategory):
    try:
        return PdfImportCategory(category=_store().set_category(source_id, data.category))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{source_id}/source", response_class=FileResponse)
def read_pdf_source(source_id: ImportId):
    try:
        source, filename = _store().source_path(source_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(
        source,
        filename=filename,
        media_type="application/pdf",
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@router.get(
    "/{source_id}/photo/{page}",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
async def read_photo_source(source_id: ImportId, page: Annotated[int, Path(ge=1)]):
    try:
        image = await to_thread.run_sync(
            _store().read_photo, source_id, page, limiter=_excerpt_limiter
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(
        image,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get(
    "/{source_id}/excerpt/{page}/{top}/{bottom}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def read_pdf_excerpt(
    source_id: ImportId,
    page: Annotated[int, Path(ge=1)],
    top: Annotated[int, Path(ge=0)],
    bottom: Annotated[int, Path(ge=1)],
):
    try:
        image = await to_thread.run_sync(
            _store().render_excerpt, source_id, page, top, bottom, limiter=_excerpt_limiter
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(
        image,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get(
    "/{source_id}/crop/{page}/{x0}/{y0}/{x1}/{y1}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def read_pdf_crop(
    source_id: ImportId,
    page: Annotated[int, Path(ge=1)],
    x0: Annotated[int, Path(ge=0, le=1000)],
    y0: Annotated[int, Path(ge=0, le=1000)],
    x1: Annotated[int, Path(ge=0, le=1000)],
    y1: Annotated[int, Path(ge=0, le=1000)],
):
    try:
        png = await to_thread.run_sync(
            _store().render_crop,
            source_id,
            page,
            (x0, y0, x1, y1),
            limiter=_excerpt_limiter,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(
        png,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{source_id}/questions/{question_id}/solve", response_model=DraftQuestion)
def solve_review_question(source_id: ImportId, question_id: str, data: DraftQuestion):
    try:
        return _store().solve_question(source_id, question_id, data.model_dump())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PdfImportConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except AnalysisUnavailable as exc:
        raise HTTPException(502, str(exc)) from exc


def _save(source_id: str, data: PdfReview, *, commit: bool):
    try:
        return _store().save(
            source_id,
            [question.model_dump() for question in data.questions],
            data.revision,
            commit=commit,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PdfImportConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/{source_id}", response_model=PdfImportDetail)
def save_pdf_review(source_id: ImportId, data: PdfReview):
    return _save(source_id, data, commit=False)


@router.post("/{source_id}/commit", response_model=PdfImportDetail)
def commit_pdf_review(source_id: ImportId, data: PdfReview):
    return _save(source_id, data, commit=True)
