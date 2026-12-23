"""REST API Router for Subject-Classified HTML Study Workbenches.

Mounted at ``/api/workbenches`` via ``deeptutor/modules/manifests/server.json``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from deeptutor.services.workbench import (
    WorkbenchNotFoundError,
    WorkbenchValidationError,
    get_study_workbench_service,
)
from deeptutor.services.workbench.textbooks import TextbookCatalog, list_textbook_catalogs

router = APIRouter()


class CreateWorkbenchPayload(BaseModel):
    html: str = Field(..., min_length=1)
    title: str = Field(default="", max_length=160)
    subject: str = Field(default="", max_length=32)
    category: str = Field(default="", max_length=80)
    stage: str = Field(default="", max_length=32)
    tags: list[str] = Field(default_factory=list)
    summary: str = Field(default="", max_length=1000)


class UpdateWorkbenchPayload(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    subject: str | None = Field(default=None, max_length=32)
    category: str | None = Field(default=None, max_length=80)
    stage: str | None = Field(default=None, max_length=32)
    textbook_section_id: str | None = Field(default=None, max_length=80)
    tags: list[str] | None = None
    summary: str | None = Field(default=None, max_length=1000)
    starred: bool | None = None
    html: str | None = None


class CreateCategoryPayload(BaseModel):
    subject: str = Field(..., min_length=1, max_length=32)
    name: str = Field(..., min_length=1, max_length=80)


class RenameCategoryPayload(BaseModel):
    subject: str = Field(..., min_length=1, max_length=32)
    old_name: str = Field(..., min_length=1, max_length=80)
    new_name: str = Field(..., min_length=1, max_length=80)


@router.get("/taxonomy")
async def get_workbench_taxonomy() -> dict[str, Any]:
    service = get_study_workbench_service()
    return await asyncio.to_thread(service.get_taxonomy_summary)


@router.get("/textbooks")
async def get_workbench_textbooks() -> list[TextbookCatalog]:
    return await asyncio.to_thread(list_textbook_catalogs)


@router.post("/categories")
async def create_workbench_category(payload: CreateCategoryPayload) -> dict[str, str]:
    service = get_study_workbench_service()
    try:
        return await asyncio.to_thread(
            service.create_category, payload.subject, payload.name
        )
    except WorkbenchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/categories")
async def rename_workbench_category(payload: RenameCategoryPayload) -> dict[str, str]:
    service = get_study_workbench_service()
    try:
        return await asyncio.to_thread(
            service.rename_category,
            payload.subject,
            payload.old_name,
            payload.new_name,
        )
    except WorkbenchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/categories")
async def delete_workbench_category(
    subject: str = Query(..., min_length=1, max_length=32),
    name: str = Query(..., min_length=1, max_length=80),
) -> dict[str, bool]:
    service = get_study_workbench_service()
    try:
        deleted = await asyncio.to_thread(service.delete_category, subject, name)
    except WorkbenchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"deleted": deleted}


@router.get("")
async def list_workbenches(
    subject: str = Query(default="", max_length=32),
    category: str = Query(default="", max_length=80),
    textbook_section_id: str = Query(default="", max_length=80),
    stage: str = Query(default="", max_length=32),
    tag: str = Query(default="", max_length=40),
    q: str = Query(default="", max_length=200),
    starred_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    service = get_study_workbench_service()
    return await asyncio.to_thread(
        service.list_workbenches,
        subject=subject,
        category=category,
        textbook_section_id=textbook_section_id,
        stage=stage,
        tag=tag,
        query=q,
        starred_only=starred_only,
        limit=limit,
        offset=offset,
    )


@router.post("")
async def create_workbench(payload: CreateWorkbenchPayload) -> dict[str, Any]:
    service = get_study_workbench_service()
    try:
        return await asyncio.to_thread(
            service.save_workbench,
            html=payload.html,
            title=payload.title,
            subject=payload.subject,
            category=payload.category,
            stage=payload.stage,
            tags=payload.tags,
            summary=payload.summary,
            source="upload",
        )
    except WorkbenchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{workbench_id}")
async def get_workbench(workbench_id: str) -> dict[str, Any]:
    service = get_study_workbench_service()
    try:
        return await asyncio.to_thread(
            service.get_workbench, workbench_id, include_html=True
        )
    except (WorkbenchNotFoundError, WorkbenchValidationError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{workbench_id}")
async def update_workbench(
    workbench_id: str, payload: UpdateWorkbenchPayload
) -> dict[str, Any]:
    service = get_study_workbench_service()
    try:
        return await asyncio.to_thread(
            service.update_workbench,
            workbench_id,
            title=payload.title,
            subject=payload.subject,
            category=payload.category,
            stage=payload.stage,
            tags=payload.tags,
            summary=payload.summary,
            starred=payload.starred,
            html=payload.html,
            textbook_section_id=payload.textbook_section_id,
        )
    except WorkbenchNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WorkbenchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{workbench_id}")
async def delete_workbench(workbench_id: str) -> dict[str, Any]:
    service = get_study_workbench_service()
    deleted = await asyncio.to_thread(service.delete_workbench, workbench_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Workbench not found: {workbench_id}")
    return {"id": workbench_id, "deleted": True}


@router.get("/{workbench_id}/preview")
async def preview_workbench_html(workbench_id: str) -> FileResponse:
    service = get_study_workbench_service()
    try:
        path, item = await asyncio.to_thread(service.resolve_html_file, workbench_id)
    except (WorkbenchNotFoundError, WorkbenchValidationError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="text/html; charset=utf-8",
        filename=item["filename"],
        content_disposition_type="inline",
        headers={
            "ETag": f'"{item["sha256"]}"',
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
            # Omitting allow-same-origin forces an opaque null origin so inline
            # Canvas/3D-flip scripts and window.print() work without origin access.
            "Content-Security-Policy": (
                "sandbox allow-scripts allow-modals; default-src 'none'; "
                "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "img-src data: blob:; font-src data:;"
            ),
        },
    )


@router.get("/{workbench_id}/download")
async def download_workbench_html(workbench_id: str) -> FileResponse:
    service = get_study_workbench_service()
    try:
        path, item = await asyncio.to_thread(service.resolve_html_file, workbench_id)
    except (WorkbenchNotFoundError, WorkbenchValidationError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="text/html; charset=utf-8",
        filename=item["filename"],
        content_disposition_type="attachment",
        headers={
            "ETag": f'"{item["sha256"]}"',
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )
