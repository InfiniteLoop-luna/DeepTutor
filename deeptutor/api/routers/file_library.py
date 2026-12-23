"""HTTP endpoints for the Persistent File Library (issue #1437).

URL shape::

    GET   /files/library/              — list files (newest first)
    POST  /files/library/              — upload a file (multipart)
    GET   /files/library/catalog       — browse subjects and search within them
    GET   /files/library/search        — search by filename (query param: q)
    GET   /files/library/{file_id}     — get one entry
    PATCH /files/library/{file_id}     — rename a file or move it to another subject
    GET   /files/library/{file_id}/download  — download the file
    DELETE /files/library/{file_id}     — soft-delete a file
    POST  /files/library/{file_id}/restore    — restore a soft-deleted file

The library is scoped to the authenticated user (via ``require_auth``) so
each user sees only their own files.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload
from deeptutor.services.storage import file_library as _fl
from deeptutor.services.workbench.taxonomy import (
    SUBJECT_BY_ID,
    SUBJECT_OPTIONS,
    normalize_subject,
)
from deeptutor.utils.document_validator import DocumentValidator
from deeptutor.utils.filenames import safe_filename

logger = logging.getLogger(__name__)

router = APIRouter()
_MAX_UPLOAD_BYTES = DocumentValidator.MAX_FILE_SIZE
_MAX_FILENAME_LENGTH = 255
_MAX_TEXTBOOK_SECTION_LENGTH = 80


class LibraryFile(BaseModel):
    id: str
    sha256: str
    subject: str
    textbook_section_id: str
    filename: str
    mime_type: str
    size_bytes: int
    library_path: str
    created_at: float
    updated_at: float
    is_deleted: bool
    deleted_at: float | None


class LibrarySubject(BaseModel):
    id: str
    zh: str
    en: str
    count: int


class LibraryCatalog(BaseModel):
    files: list[LibraryFile]
    subjects: list[LibrarySubject]
    total: int
    matches: int
    offset: int
    max_upload_bytes: int


class LibraryFileUpdate(BaseModel):
    filename: str | None = Field(default=None, max_length=_MAX_FILENAME_LENGTH)
    subject: str | None = Field(default=None, max_length=64)
    textbook_section_id: str | None = Field(default=None, max_length=_MAX_TEXTBOOK_SECTION_LENGTH)


def _get_store():
    """Resolve the store at call time so tests can monkey-patch ``_fl``."""
    return _fl.get_file_library_store()


def _mime_type(filename: str) -> str:
    mt, _ = mimetypes.guess_type(filename)
    return mt or "application/octet-stream"


def _subject_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    if raw.strip().lower() in {"", _fl.UNCLASSIFIED_SUBJECT}:
        return _fl.UNCLASSIFIED_SUBJECT
    if subject := normalize_subject(raw):
        return subject
    raise HTTPException(status_code=422, detail="Unknown subject")


def _library_filename(raw: str) -> str:
    name = safe_filename(raw.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not name or len(name) > _MAX_FILENAME_LENGTH:
        raise HTTPException(status_code=422, detail="Invalid filename")
    return name


def _volumes_contain_node(volumes, node_id: str) -> bool:
    for volume in volumes:
        if volume.id == node_id:
            return True
        for chapter in volume.chapters:
            if chapter.id == node_id or any(section.id == node_id for section in chapter.sections):
                return True
    return False


def _textbook_node_owner(node_id: str) -> str | None:
    """Return the curriculum subject that owns a textbook index node."""
    try:
        from deeptutor.services.practice.curriculum import get_curriculum

        if _volumes_contain_node(get_curriculum().volumes, node_id):
            return "math"
    except Exception:  # pragma: no cover - defensive fallback
        logger.warning("Could not read built-in curriculum", exc_info=True)
    try:
        from deeptutor.services.practice.curriculum import get_question_bank_catalog
        from deeptutor.services.session import get_sqlite_session_store

        try:
            db_path = get_sqlite_session_store().db_path
        except Exception:
            db_path = None
        subjects = get_question_bank_catalog(db_path=db_path).subjects
    except Exception:
        logger.warning(
            "Could not load curriculum catalog for textbook validation",
            exc_info=True,
        )
        return None
    for subject in subjects:
        if subject.id == "math":
            continue
        if _volumes_contain_node(subject.volumes, node_id):
            return subject.id
    return None


def _resolve_textbook_section(
    raw: str | None, subject: str | None
) -> tuple[str | None, str | None]:
    """Validate a textbook index node and keep it aligned with the subject."""
    if raw is None:
        return None, subject
    clean = raw.strip()
    if not clean:
        return "", subject
    owner = _textbook_node_owner(clean)
    if owner is None:
        raise HTTPException(status_code=422, detail="Unknown textbook section")
    if subject is None:
        if owner in SUBJECT_BY_ID:
            subject = owner
    elif owner != subject:
        raise HTTPException(
            status_code=422,
            detail="Textbook section does not belong to the selected subject",
        )
    return clean, subject


# ── endpoints ──────────────────────────────────────────────────────────────


@router.get("/", operation_id="library_list")
async def list_library_files(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _auth: TokenPayload = Depends(require_auth),
) -> list[dict]:
    """List active library entries, newest first."""
    return await _get_store().list_files(limit=limit, offset=offset)


# Next.js normalizes trailing slashes before forwarding multipart requests.
@router.post("", include_in_schema=False, response_model=LibraryFile)
@router.post("/", operation_id="library_add", response_model=LibraryFile)
async def add_library_file(
    file: UploadFile = File(..., description="File to store"),
    filename: str = Form("", description="Override the uploaded filename"),
    mime_type: str = Form("", max_length=255),
    subject: str | None = Form(default=None, max_length=64),
    textbook_section_id: str | None = Form(default=None, max_length=_MAX_TEXTBOOK_SECTION_LENGTH),
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Upload a file, reusing an active copy of the same content in the selected subject."""
    selected = _subject_id(subject)
    section, selected = await asyncio.to_thread(
        _resolve_textbook_section, textbook_section_id, selected
    )
    name = _library_filename(filename or file.filename or "")
    if file.size is not None and file.size > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large")
    data = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large")
    return await _get_store().add_file(
        data=data,
        filename=name,
        mime_type=mime_type,
        subject=selected,
        textbook_section_id=section,
    )


@router.get("/catalog", operation_id="library_catalog")
async def list_library_catalog(
    subject: str | None = Query(default=None, max_length=64),
    q: str = Query(default="", max_length=200),
    textbook_section_id: str | None = Query(default=None, max_length=_MAX_TEXTBOOK_SECTION_LENGTH),
    limit: int = Query(default=40, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _auth: TokenPayload = Depends(require_auth),
) -> LibraryCatalog:
    """List active files with subject counts for the current workspace."""
    selected = _subject_id(subject)
    section, _ = await asyncio.to_thread(_resolve_textbook_section, textbook_section_id, selected)
    files, counts, matches, start = await _get_store().catalog(
        selected, q.strip(), limit, offset, section
    )
    return LibraryCatalog(
        files=[LibraryFile.model_validate(row) for row in files],
        subjects=[
            LibrarySubject(
                id=_fl.UNCLASSIFIED_SUBJECT,
                zh="未分类",
                en="Unclassified",
                count=counts.get(_fl.UNCLASSIFIED_SUBJECT, 0),
            ),
            *(
                LibrarySubject(
                    id=option.id, zh=option.zh, en=option.en, count=counts.get(option.id, 0)
                )
                for option in SUBJECT_OPTIONS
            ),
        ],
        total=sum(counts.values()),
        matches=matches,
        offset=start,
        max_upload_bytes=_MAX_UPLOAD_BYTES,
    )


@router.get("/search", operation_id="library_search")
async def search_library_files(
    q: str = Query(..., min_length=1, max_length=200),
    _auth: TokenPayload = Depends(require_auth),
) -> list[dict]:
    """Search library entries by filename (case-insensitive substring)."""
    return await _get_store().search_files(query=q)


@router.get("/{file_id}", operation_id="library_get")
async def get_library_file(
    file_id: str,
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Get a single library entry by id (includes soft-deleted)."""
    entry = await _get_store().get_file(file_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="File not found")
    return entry


@router.patch("/{file_id}", operation_id="library_update", response_model=LibraryFile)
async def update_library_file(
    file_id: str,
    payload: LibraryFileUpdate,
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Rename or refile an active file."""
    name = _library_filename(payload.filename) if payload.filename is not None else None
    requested_subject = _subject_id(payload.subject)
    store = _get_store()
    existing = await store.get_file(file_id)
    if existing is None or existing.get("is_deleted"):
        raise HTTPException(status_code=404, detail="File not found")
    target_subject = requested_subject if requested_subject is not None else existing["subject"]
    section: str | None = None
    if payload.textbook_section_id is not None:
        section, _ = await asyncio.to_thread(
            _resolve_textbook_section, payload.textbook_section_id, target_subject
        )
    elif requested_subject is not None and existing.get("textbook_section_id"):
        # Moving a file to another subject drops an index from the old subject.
        try:
            section, _ = await asyncio.to_thread(
                _resolve_textbook_section,
                existing["textbook_section_id"],
                target_subject,
            )
        except HTTPException:
            section = ""
    try:
        entry = await store.update_file(
            file_id,
            filename=name,
            mime_type=_mime_type(name) if name is not None else None,
            subject=requested_subject,
            textbook_section_id=section,
        )
    except _fl.FileLibraryContentConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail="File not found")
    return entry


@router.get("/{file_id}/download", operation_id="library_download")
async def download_library_file(
    file_id: str,
    _auth: TokenPayload = Depends(require_auth),
) -> FileResponse:
    """Download a library file by id."""
    store = _get_store()
    entry = await store.get_file(file_id)
    if entry is None or entry.get("is_deleted"):
        raise HTTPException(status_code=404, detail="File not found")

    path = await asyncio.to_thread(store.resolve_path, file_id)
    if path is None:
        raise HTTPException(status_code=404, detail="File not found on disk")

    media_type = _mime_type(entry["filename"])
    return FileResponse(
        path,
        media_type=media_type,
        filename=entry["filename"],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.head("/{file_id}/download", operation_id="library_download_head")
async def download_library_file_head(
    file_id: str,
    _auth: TokenPayload = Depends(require_auth),
) -> None:
    """Check whether a library file exists (HEAD only)."""
    store = _get_store()
    entry = await store.get_file(file_id)
    if entry is None or entry.get("is_deleted"):
        raise HTTPException(status_code=404, detail="File not found")
    path = await asyncio.to_thread(store.resolve_path, file_id)
    if path is None:
        raise HTTPException(status_code=404, detail="File not found on disk")


@router.delete("/{file_id}", operation_id="library_delete")
async def delete_library_file(
    file_id: str,
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Soft-delete a library file (sets is_deleted=1)."""
    deleted = await _get_store().delete_file(file_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="File not found")
    return {"id": file_id, "deleted": True}


@router.post("/{file_id}/restore", operation_id="library_restore")
async def restore_library_file(
    file_id: str,
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Restore a soft-deleted library file."""
    try:
        restored = await _get_store().restore_file(file_id)
    except _fl.FileLibraryContentConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not restored:
        raise HTTPException(status_code=404, detail="File not found")
    return {"id": file_id, "restored": True}
