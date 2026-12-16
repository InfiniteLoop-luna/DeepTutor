"""Verified textbook sections available to the Study Workbench library."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import logging
import re
from unicodedata import normalize

from pydantic import BaseModel, Field, ValidationError, model_validator

from deeptutor.core.errors import AccessError
from deeptutor.multi_user.knowledge_access import (
    resolve_kb,
    resolve_kb_document_path,
)
from deeptutor.services.workbench.taxonomy import SUBJECT_BY_ID
from deeptutor.services.workspace.knowledge import knowledge_catalog, library_request

CATALOG_FILENAME = "workbench-textbook-catalog.json"
_READ_PAGE_COUNT = 6
_LOG = logging.getLogger(__name__)


class TextbookSection(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9.-]{1,80}$")
    title: str = Field(min_length=1, max_length=160)
    number: str = Field(min_length=1, max_length=24)
    page: int = Field(ge=1)
    end_page: int = Field(ge=1)
    printed_page: int = Field(ge=1)
    printed_end_page: int = Field(ge=1)


class TextbookChapter(BaseModel):
    number: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=80)
    sections: list[TextbookSection] = Field(min_length=1)


class TextbookVolume(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    title: str = Field(min_length=1, max_length=80)
    filename: str = Field(pattern=r"^[^/\\:]+\.pdf$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$", exclude=True)
    page_count: int = Field(ge=1)
    chapters: list[TextbookChapter] = Field(min_length=1)

    @model_validator(mode="after")
    def check_page_ranges(self) -> TextbookVolume:
        for chapter in self.chapters:
            for section in chapter.sections:
                if not (
                    section.page <= section.end_page <= self.page_count
                    and section.end_page - section.page
                    == section.printed_end_page - section.printed_page
                ):
                    raise ValueError("Invalid textbook section page range")
        return self


class TextbookCatalog(BaseModel):
    subject: str
    edition: str = Field(min_length=1, max_length=80)
    volumes: list[TextbookVolume] = Field(min_length=1)
    kb_ref: str = ""

    @model_validator(mode="after")
    def check_identifiers(self) -> TextbookCatalog:
        if self.subject not in SUBJECT_BY_ID:
            raise ValueError("Unknown textbook subject")
        section_ids = [
            section.id
            for volume in self.volumes
            for chapter in volume.chapters
            for section in chapter.sections
        ]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError("Duplicate textbook section IDs")
        return self


@dataclass(frozen=True, slots=True)
class TextbookLocation:
    catalog: TextbookCatalog
    volume: TextbookVolume
    chapter: TextbookChapter
    section: TextbookSection

    def reference(self) -> dict:
        return {
            **self.section.model_dump(),
            "subject": self.catalog.subject,
            "edition": self.catalog.edition,
            "volume": self.volume.title,
            "chapter_number": self.chapter.number,
            "chapter": self.chapter.title,
            "kb_ref": self.catalog.kb_ref,
            "filename": self.volume.filename,
        }


@contextmanager
def _library_access():
    # Workbenches live in the account library. The same resource resolution as
    # the Knowledge Center checks ownership of every qualified source.
    token = library_request.set(True)
    try:
        yield
    finally:
        library_request.reset(token)


def _catalog_fingerprint(catalog: TextbookCatalog) -> tuple:
    """Identity of the textbook itself, independent of the KB that stores it.

    The same textbook can be imported into several knowledge bases (for
    example a plain LlamaIndex copy and a GraphRAG copy). The workbench tree is
    a textbook library, not a knowledge-base list, so one book must appear once.
    """
    return (
        catalog.subject,
        catalog.edition,
        tuple(
            (
                volume.id,
                tuple(
                    (chapter.number, tuple(section.id for section in chapter.sections))
                    for chapter in volume.chapters
                ),
            )
            for volume in catalog.volumes
        ),
    )


def list_textbook_catalogs() -> list[TextbookCatalog]:
    """Load catalogs beside knowledge bases accessible to the current account."""
    catalogs = []
    seen: set[tuple] = set()
    with _library_access():
        for row in knowledge_catalog():
            try:
                resource = resolve_kb(row["id"])
            except AccessError:
                continue
            manifest = resource.base_dir / resource.name / CATALOG_FILENAME
            if not manifest.is_file() or manifest.is_symlink():
                continue
            try:
                catalog = TextbookCatalog.model_validate_json(manifest.read_bytes())
            except (OSError, ValidationError):
                _LOG.warning("Could not load the workbench textbook catalog for %s", resource.name)
                continue
            volumes = [
                volume
                for volume in catalog.volumes
                if resolve_kb_document_path(row["id"], volume.filename) is not None
            ]
            if volumes:
                deduped = catalog.model_copy(
                    update={"volumes": volumes, "kb_ref": row["id"]}
                )
                fingerprint = _catalog_fingerprint(deduped)
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                catalogs.append(deduped)
    return catalogs


def _locations(subject: str = ""):
    seen_sections: set[str] = set()
    for catalog in list_textbook_catalogs():
        if not subject or catalog.subject == subject:
            for volume in catalog.volumes:
                for chapter in volume.chapters:
                    for section in chapter.sections:
                        if section.id in seen_sections:
                            continue
                        seen_sections.add(section.id)
                        yield TextbookLocation(catalog, volume, chapter, section)


def get_textbook_location(section_id: str) -> TextbookLocation | None:
    return next((entry for entry in _locations() if entry.section.id == section_id), None)


def _search_text(text: str) -> str:
    return re.sub(r"[\W_]+", "", normalize("NFKC", text).casefold())


def find_textbook_locations(query: str, subject: str = "") -> list[TextbookLocation]:
    needle = _search_text(query)
    if not needle:
        return []
    matches = []
    for entry in _locations(subject):
        title = _search_text(entry.section.title)
        if needle in title:
            matches.append((0 if title == needle else 1, entry))
        elif needle in _search_text(entry.chapter.title):
            matches.append((2, entry))
    matches.sort(key=lambda match: match[0])
    return [entry for _, entry in matches[:12]]


def read_textbook_location(location: TextbookLocation, page: int | None = None) -> dict:
    """Return a bounded, page-numbered excerpt from the verified edition."""
    import pymupdf

    section, volume = location.section, location.volume
    start = section.page if page is None else page
    if not section.page <= start <= section.end_page:
        raise ValueError("Requested PDF page is outside this textbook section")
    with _library_access():
        path = resolve_kb_document_path(location.catalog.kb_ref, volume.filename)
    if path is None:
        raise ValueError("The textbook PDF is unavailable in this workspace")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != volume.sha256:
            raise ValueError("The textbook PDF has changed since its catalog was verified")
    end = min(section.end_page, start + _READ_PAGE_COUNT - 1)
    offset = section.page - section.printed_page
    with pymupdf.open(path) as document:
        return {
            "section": location.reference(),
            "pages": [
                {
                    "pdf_page": number,
                    "printed_page": number - offset,
                    "text": document[number - 1].get_text().strip()[:4000],
                }
                for number in range(start, end + 1)
            ],
            "next_page": end + 1 if end < section.end_page else None,
        }
