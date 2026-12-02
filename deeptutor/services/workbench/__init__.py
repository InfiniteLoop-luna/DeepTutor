"""Study Workbench service package."""

from deeptutor.services.workbench.auto_capture import (
    auto_capture_from_markdown_response,
    auto_capture_workbench_html,
    extract_fenced_html_documents,
    is_study_workbench_html,
)
from deeptutor.services.workbench.service import (
    StudyWorkbenchService,
    WorkbenchNotFoundError,
    WorkbenchValidationError,
    get_study_workbench_service,
    reset_study_workbench_service,
)
from deeptutor.services.workbench.taxonomy import (
    STAGE_OPTIONS,
    SUBJECT_BY_ID,
    SUBJECT_OPTIONS,
    infer_workbench_metadata,
    normalize_stage,
    normalize_subject,
)

__all__ = [
    "STAGE_OPTIONS",
    "SUBJECT_BY_ID",
    "SUBJECT_OPTIONS",
    "StudyWorkbenchService",
    "WorkbenchNotFoundError",
    "WorkbenchValidationError",
    "auto_capture_from_markdown_response",
    "auto_capture_workbench_html",
    "extract_fenced_html_documents",
    "get_study_workbench_service",
    "infer_workbench_metadata",
    "is_study_workbench_html",
    "normalize_stage",
    "normalize_subject",
    "reset_study_workbench_service",
]
