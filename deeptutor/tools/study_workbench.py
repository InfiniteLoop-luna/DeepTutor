"""Agent tool for saving, browsing, and reusing subject-classified HTML study workbenches."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from typing import Any

from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolResult
from deeptutor.services.workbench import (
    STAGE_OPTIONS,
    SUBJECT_OPTIONS,
    WorkbenchNotFoundError,
    WorkbenchValidationError,
    get_study_workbench_service,
)
from deeptutor.services.workbench.textbooks import (
    find_textbook_locations,
    get_textbook_location,
    read_textbook_location,
)
from deeptutor.services.workspace import WorkspaceError, get_content_workspace_service
from deeptutor.tools.prompting import load_prompt_hints

_SUBJECT_ENUM = [opt.id for opt in SUBJECT_OPTIONS]
_STAGE_ENUM = [opt.id for opt in STAGE_OPTIONS]

_TURN_SECTION_LIMIT = 256
_turn_sections: dict[str, set[str]] = {}
_turn_sections_lock = threading.Lock()


def _remember_turn_section(turn_id: str, section_id: str) -> None:
    """Remember which textbook section a turn actually read."""
    if not turn_id or not section_id:
        return
    with _turn_sections_lock:
        sections = _turn_sections.setdefault(turn_id, set())
        sections.add(section_id)
        while len(_turn_sections) > _TURN_SECTION_LIMIT:
            _turn_sections.pop(next(iter(_turn_sections)))


def _single_turn_section(turn_id: str) -> str:
    """The one section read this turn, when it is unambiguous."""
    if not turn_id:
        return ""
    with _turn_sections_lock:
        sections = _turn_sections.get(turn_id)
        return next(iter(sections)) if sections and len(sections) == 1 else ""


def _read_html_from_workspace_or_exec(path_arg: str, kwargs: dict[str, Any]) -> str:
    raw_path = (path_arg or "").strip()
    if not raw_path:
        raise WorkbenchValidationError("Either `html` or `path` is required for save.")

    # 1. Try active content workspace relative path (e.g. "outputs/.../workbench.html")
    workspace_id = str(kwargs.get("_workspace_id") or "")
    ws_service = get_content_workspace_service()
    try:
        binding = (
            ws_service.binding_by_id(workspace_id)
            if workspace_id
            else ws_service.current_binding()
        )
        resolved = ws_service.resolve(binding, raw_path)
        if resolved.is_file():
            return resolved.read_text(encoding="utf-8", errors="replace")
    except WorkspaceError:
        pass

    # 2. Fallback: bare filename inside this turn's exec working directory
    exec_workdir = str(kwargs.get("_exec_workdir") or "").strip()
    if exec_workdir:
        base = Path(exec_workdir).resolve()
        rel = Path(raw_path)
        if not rel.is_absolute() and ".." not in rel.parts:
            candidate = (base / rel).resolve()
            if candidate.is_relative_to(base) and candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace")

    raise WorkbenchValidationError(
        f"HTML file not found in workspace: {raw_path!r}. Pass the exact workspace-relative path or inline `html`."
    )


class StudyWorkbenchTool(BaseTool):
    """Save, search, inspect, and update HTML study workbenches across subjects."""

    def get_prompt_hints(self, language: str = "en"):
        return load_prompt_hints(self.name, language=language)

    def get_definition(self) -> ToolDefinition:
        subject_desc = ", ".join(f"{opt.id} ({opt.zh})" for opt in SUBJECT_OPTIONS)
        stage_desc = ", ".join(f"{opt.id} ({opt.zh})" for opt in STAGE_OPTIONS)
        return ToolDefinition(
            name="study_workbench",
            description=(
                "Manage the subject-classified HTML Study Workbench library (/space/workbenches). "
                "Use `save` whenever you generate or revise a knowledge-point HTML study workbench "
                "so it is cataloged by subject, chapter/category, and stage for reuse; use `list` "
                "and `get` to find or read existing workbenches when iterating or building sibling topics. "
                "Use `textbook` to find or read a verified textbook section before generating a textbook-based workbench."
            ),
            raw_parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["save", "list", "get", "update", "textbook"],
                        "description": "Operation: save, list, get, update, or textbook (look up a section by title or read it by ID).",
                    },
                    "workbench_id": {
                        "type": "string",
                        "description": "Target workbench ID (e.g. `wb_...`) for `get`, `update`, or revising an existing workbench in `save`.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Workspace-relative `.html` file path produced by `exec` (preferred for `save` when `exec` wrote a file).",
                    },
                    "html": {
                        "type": "string",
                        "description": "Complete standalone HTML source string (use for `save` when not reading from `path`).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Clear display title, e.g. '高中数学：指数、对数与幂函数复习工作台'.",
                    },
                    "subject": {
                        "type": "string",
                        "enum": _SUBJECT_ENUM,
                        "description": f"Subject ID: {subject_desc}.",
                    },
                    "category": {
                        "type": "string",
                        "description": "Sub-topic / chapter folder under the subject, e.g. '函数与基本初等函数', '圆锥曲线', '牛顿运动定律'.",
                    },
                    "stage": {
                        "type": "string",
                        "enum": _STAGE_ENUM,
                        "description": f"Education stage: {stage_desc}.",
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specific knowledge-point tags, e.g. ['指数函数', '对数函数', '换底公式'].",
                    },
                    "summary": {
                        "type": "string",
                        "description": "1-2 sentence summary of covered concepts, interactive modules, and card count.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Keyword filter for `list`, or a textbook chapter/section title or keyword for `textbook`.",
                    },
                    "textbook_section_id": {
                        "type": "string",
                        "description": "Verified section ID returned by `textbook` or selected in the Workbench UI. Pass it to `textbook` to read its pages, and to `save` or `update` to bind (or clear) the textbook knowledge point and classify by the textbook chapter.",
                    },
                    "page": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "For `textbook` section reading, continue from this one-based PDF page (use the previous result's next_page).",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "").strip().lower()
        service = get_study_workbench_service()

        try:
            if action == "textbook":
                section_id = str(kwargs.get("textbook_section_id") or "").strip()
                if section_id:
                    location = await asyncio.to_thread(get_textbook_location, section_id)
                    if location is None:
                        raise WorkbenchValidationError(
                            "Textbook section is unavailable in this workspace."
                        )
                    try:
                        result = await asyncio.to_thread(
                            read_textbook_location, location, kwargs.get("page")
                        )
                    except ValueError as exc:
                        raise WorkbenchValidationError(str(exc)) from exc
                    except OSError as exc:
                        raise WorkbenchValidationError(
                            "The textbook PDF could not be read."
                        ) from exc
                    _remember_turn_section(
                        str(kwargs.get("_source_turn_id") or ""), section_id
                    )
                else:
                    query = str(kwargs.get("query") or "")[:200]
                    matches = await asyncio.to_thread(
                        find_textbook_locations, query, str(kwargs.get("subject") or "")
                    )
                    result = {"sections": [location.reference() for location in matches]}
                return ToolResult(content=json.dumps(result, ensure_ascii=False, indent=2))

            if action == "save":
                html_text = str(kwargs.get("html") or "").strip()
                if not html_text:
                    html_text = await asyncio.to_thread(
                        _read_html_from_workspace_or_exec,
                        str(kwargs.get("path") or ""),
                        kwargs,
                    )
                textbook_section_id = str(kwargs.get("textbook_section_id") or "").strip()
                if not textbook_section_id:
                    # The agent read one section in this turn but omitted the
                    # ID on save. Keep the source binding rather than filing
                    # the workbench as a free-standing subject folder.
                    textbook_section_id = _single_turn_section(
                        str(kwargs.get("_source_turn_id") or "")
                    )
                entry = await asyncio.to_thread(
                    service.save_workbench,
                    html=html_text,
                    title=str(kwargs.get("title") or ""),
                    subject=str(kwargs.get("subject") or ""),
                    category=str(kwargs.get("category") or ""),
                    stage=str(kwargs.get("stage") or ""),
                    tags=kwargs.get("tags") if isinstance(kwargs.get("tags"), list) else None,
                    summary=str(kwargs.get("summary") or ""),
                    source="agent",
                    source_session_id=str(kwargs.get("_source_session_id") or ""),
                    source_turn_id=str(kwargs.get("_source_turn_id") or ""),
                    workspace_id=str(kwargs.get("_workspace_id") or ""),
                    user_prompt=str(kwargs.get("_user_message") or ""),
                    workbench_id=str(kwargs.get("workbench_id") or "").strip(),
                    textbook_section_id=textbook_section_id,
                )
                return ToolResult(
                    content=(
                        f"Saved study workbench `{entry['id']}` — **{entry['title']}** "
                        f"[{entry['subject_label']['zh']} / {entry['category'] or '未分专题'} / {entry['stage']}]. "
                        "Available in Learning Space → Study Workbenches (`/space/workbenches`)."
                    ),
                    metadata={"workbench": entry},
                )

            if action == "list":
                result = await asyncio.to_thread(
                    service.list_workbenches,
                    subject=str(kwargs.get("subject") or ""),
                    category=str(kwargs.get("category") or ""),
                    stage=str(kwargs.get("stage") or ""),
                    query=str(kwargs.get("query") or ""),
                    limit=50,
                )
                return ToolResult(
                    content=json.dumps(result, ensure_ascii=False, indent=2),
                    metadata=result,
                )

            if action == "get":
                wb_id = str(kwargs.get("workbench_id") or "").strip()
                if not wb_id:
                    return ToolResult(
                        content="`workbench_id` is required when action='get'.",
                        success=False,
                    )
                detail = await asyncio.to_thread(service.get_workbench, wb_id, include_html=True)
                return ToolResult(
                    content=json.dumps(detail, ensure_ascii=False, indent=2),
                    metadata={"workbench_id": wb_id, "title": detail["title"]},
                )

            if action == "update":
                wb_id = str(kwargs.get("workbench_id") or "").strip()
                if not wb_id:
                    return ToolResult(
                        content="`workbench_id` is required when action='update'.",
                        success=False,
                    )
                updated = await asyncio.to_thread(
                    service.update_workbench,
                    wb_id,
                    title=kwargs.get("title"),
                    subject=kwargs.get("subject"),
                    category=kwargs.get("category"),
                    stage=kwargs.get("stage"),
                    tags=kwargs.get("tags") if isinstance(kwargs.get("tags"), list) else None,
                    summary=kwargs.get("summary"),
                    html=kwargs.get("html"),
                    textbook_section_id=kwargs.get("textbook_section_id"),
                )
                return ToolResult(
                    content=json.dumps(updated, ensure_ascii=False, indent=2),
                    metadata={"workbench": updated},
                )

            return ToolResult(
                content=f"Unknown action {action!r}. Expected save, list, get, update, or textbook.",
                success=False,
            )
        except (WorkbenchNotFoundError, WorkbenchValidationError) as exc:
            return ToolResult(content=str(exc), success=False)


__all__ = ["StudyWorkbenchTool"]
