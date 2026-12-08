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
from deeptutor.services.workbench.taxonomy import SUBJECT_OPTIONS, normalize_subject
from deeptutor.utils.document_validator import DocumentValidator
from deeptutor.utils.filenames import safe_filename

router = APIRouter()
_MAX_UPLOAD_BYTES = DocumentValidator.MAX_FILE_SIZE
_MAX_FILENAME_LENGTH = 255


class LibraryFile(BaseModel):
    id: str
    sha256: str
    subject: str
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
    _auth: TokenPayload = Depends(require_auth),
) -> dict:
    """Upload a file, reusing an active copy of the same content in the selected subject."""
    selected = _subject_id(subject)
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
    )


@router.get("/catalog", operation_id="library_catalog")
async def list_library_catalog(
    subject: str | None = Query(default=None, max_length=64),
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=40, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _auth: TokenPayload = Depends(require_auth),
) -> LibraryCatalog:
    """List active files with subject counts for the current workspace."""
    files, counts, matches, start = await _get_store().catalog(
        _subject_id(subject), q.strip(), limit, offset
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
    try:
        entry = await _get_store().update_file(
            file_id,
            filename=name,
            mime_type=_mime_type(name) if name is not None else None,
            subject=_subject_id(payload.subject),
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
