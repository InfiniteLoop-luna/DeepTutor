"""Automatic detection and capture of generated knowledge-point HTML workbenches."""

from __future__ import annotations

import logging
import re
from typing import Any

from deeptutor.services.workbench.service import get_study_workbench_service

logger = logging.getLogger(__name__)

_FENCED_HTML_RE = re.compile(
    r"```(?:html|htm)\s*\n(.*?)```",
    re.IGNORECASE | re.DOTALL,
)

_STUDY_WORKBENCH_MARKERS: tuple[str, ...] = (
    "复习工作台",
    "复习台",
    "记忆卡片",
    "图像实验室",
    "打印复习清单",
    "打印清单",
    "知识点",
    "flip-card",
    "flashcard",
    "study workbench",
    "@media print",
)

_PROMPT_MARKERS: tuple[str, ...] = (
    "复习工作台",
    "复习台",
    "记忆卡片",
    "知识点html",
    "知识点卡片",
    "复习页",
    "study workbench",
    "flashcard",
)


def is_study_workbench_html(html_text: str, *, user_prompt: str = "") -> bool:
    """Return True when ``html_text`` is a standalone study workbench / knowledge HTML."""
    raw = (html_text or "").strip()
    if len(raw) < 180:
        return False
    lowered = raw.lower()
    if "<!doctype html" not in lowered and "<html" not in lowered:
        return False
    if "</html>" not in lowered:
        return False

    marker_hits = sum(1 for m in _STUDY_WORKBENCH_MARKERS if m.lower() in lowered)
    if marker_hits >= 2:
        return True

    prompt_low = (user_prompt or "").lower()
    if marker_hits >= 1 and any(pm in prompt_low for pm in _PROMPT_MARKERS):
        return True

    if any(pm in prompt_low for pm in ("复习工作台", "复习台", "study workbench")):
        return True

    return False


def extract_fenced_html_documents(markdown_text: str) -> list[str]:
    """Extract standalone ``<!DOCTYPE html>`` / ``<html>`` blocks from Markdown."""
    if not markdown_text or "```" not in markdown_text:
        return []
    docs: list[str] = []
    for match in _FENCED_HTML_RE.finditer(markdown_text):
        candidate = match.group(1).strip()
        lowered = candidate.lower()
        if ("<!doctype html" in lowered or "<html" in lowered) and "</html>" in lowered:
            docs.append(candidate)
    return docs


def auto_capture_workbench_html(
    *,
    html_text: str,
    user_prompt: str = "",
    title_hint: str = "",
    source_session_id: str = "",
    source_turn_id: str = "",
    workspace_id: str = "",
) -> dict[str, Any] | None:
    """Best-effort automatic archive of a generated study workbench HTML.

    Deduplicated by SHA-256 so an entry already saved via the ``study_workbench``
    tool in the same turn is preserved as-is without duplication.
    """
    if not is_study_workbench_html(html_text, user_prompt=user_prompt):
        return None
    try:
        return get_study_workbench_service().save_workbench(
            html=html_text,
            title=title_hint,
            source="auto_capture",
            source_session_id=source_session_id,
            source_turn_id=source_turn_id,
            workspace_id=workspace_id,
            user_prompt=user_prompt,
        )
    except Exception:
        logger.debug("Skipped auto-capture for HTML workbench", exc_info=True)
        return None


def auto_capture_from_markdown_response(
    *,
    response_text: str,
    user_prompt: str = "",
    source_session_id: str = "",
    source_turn_id: str = "",
    workspace_id: str = "",
) -> list[dict[str, Any]]:
    """Scan a final Markdown response for fenced study-workbench HTML documents."""
    captured: list[dict[str, Any]] = []
    for doc in extract_fenced_html_documents(response_text):
        entry = auto_capture_workbench_html(
            html_text=doc,
            user_prompt=user_prompt,
            source_session_id=source_session_id,
            source_turn_id=source_turn_id,
            workspace_id=workspace_id,
        )
        if entry is not None:
            captured.append(entry)
    return captured


__all__ = [
    "auto_capture_from_markdown_response",
    "auto_capture_workbench_html",
    "extract_fenced_html_documents",
    "is_study_workbench_html",
]
