"""Persistent Study Workbench Library — subject-classified HTML study resources."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any, Iterator
import uuid

from deeptutor.multi_user.paths import get_account_path_service
from deeptutor.services.workbench.taxonomy import (
    STAGE_OPTIONS,
    SUBJECT_BY_ID,
    SUBJECT_OPTIONS,
    infer_workbench_metadata,
    normalize_stage,
    normalize_subject,
)
from deeptutor.services.workbench.textbooks import get_textbook_location

MAX_HTML_BYTES = 5_000_000
_SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


class WorkbenchNotFoundError(LookupError):
    """Raised when a study workbench id does not exist."""


class WorkbenchValidationError(ValueError):
    """Raised when a workbench payload or category is invalid."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_download_filename(title: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", (title or "").strip()).strip(" ._")
    if not cleaned:
        cleaned = "study_workbench"
    cleaned = cleaned[:100]
    if not cleaned.lower().endswith(".html"):
        cleaned = f"{cleaned}.html"
    return cleaned


def _clean_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        val = str(raw or "").strip()[:40]
        if not val:
            continue
        key = val.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(val)
        if len(out) >= 20:
            break
    return out


class StudyWorkbenchService:
    """SQLite + content-addressed HTML store for reusable study workbenches."""

    def __init__(self, root: Path | None = None) -> None:
        if root is None:
            root = (
                get_account_path_service()
                .get_user_root()
                .joinpath("workspace", "workbenches")
                .resolve()
            )
        self._root = root.resolve()
        self._blobs_dir = self._root / "blobs"
        self._db_path = self._root / "workbenches.db"
        self._write_lock = threading.Lock()
        self._init_db()

    @property
    def root(self) -> Path:
        return self._root

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._root.mkdir(parents=True, exist_ok=True)
        self._blobs_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workbenches (
                    id TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    title TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT 'general',
                    category TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL DEFAULT 'general',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    starred INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'agent',
                    source_session_id TEXT NOT NULL DEFAULT '',
                    source_turn_id TEXT NOT NULL DEFAULT '',
                    workspace_id TEXT NOT NULL DEFAULT '',
                    textbook_section_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workbenches_subject
                    ON workbenches(subject, category);
                CREATE INDEX IF NOT EXISTS idx_workbenches_sha256
                    ON workbenches(sha256);
                CREATE INDEX IF NOT EXISTS idx_workbenches_updated
                    ON workbenches(updated_at DESC);

                CREATE TABLE IF NOT EXISTS workbench_categories (
                    subject TEXT NOT NULL,
                    name TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (subject, name)
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE")
            if "textbook_section_id" not in {
                row["name"] for row in conn.execute("PRAGMA table_info(workbenches)")
            }:
                conn.execute(
                    "ALTER TABLE workbenches ADD COLUMN textbook_section_id TEXT NOT NULL DEFAULT ''"
                )

    def _write_blob(self, html_bytes: bytes) -> str:
        digest = _sha256_bytes(html_bytes)
        self._blobs_dir.mkdir(parents=True, exist_ok=True)
        target = self._blobs_dir / f"{digest}.html"
        if target.is_file():
            return digest
        fd, temp_name = tempfile.mkstemp(prefix=".wb-", suffix=".tmp", dir=self._blobs_dir)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            temp_path.write_bytes(html_bytes)
            os.replace(temp_path, target)
        finally:
            temp_path.unlink(missing_ok=True)
        return digest

    def _blob_path(self, sha256: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            raise WorkbenchValidationError("Invalid content hash.")
        candidate = (self._blobs_dir / f"{sha256}.html").resolve()
        if not candidate.is_relative_to(self._blobs_dir.resolve()):
            raise WorkbenchValidationError("Invalid blob path.")
        return candidate

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        try:
            tags = json.loads(data.get("tags_json") or "[]")
            if not isinstance(tags, list):
                tags = []
        except ValueError:
            tags = []
        subject_id = data.get("subject") or "general"
        subject_opt = SUBJECT_BY_ID.get(subject_id, SUBJECT_BY_ID["general"])
        wb_id = data["id"]
        return {
            "id": wb_id,
            "sha256": data["sha256"],
            "title": data["title"],
            "subject": subject_opt.id,
            "subject_label": {"zh": subject_opt.zh, "en": subject_opt.en},
            "subject_accent": subject_opt.accent,
            "category": data.get("category") or "",
            "stage": data.get("stage") or "general",
            "tags": [str(t) for t in tags],
            "summary": data.get("summary") or "",
            "filename": data["filename"],
            "size_bytes": int(data["size_bytes"]),
            "starred": bool(data.get("starred")),
            "source": data.get("source") or "agent",
            "source_session_id": data.get("source_session_id") or "",
            "source_turn_id": data.get("source_turn_id") or "",
            "workspace_id": data.get("workspace_id") or "",
            "textbook_section_id": data.get("textbook_section_id") or "",
            "preview_url": f"/api/workbenches/{wb_id}/preview",
            "download_url": f"/api/workbenches/{wb_id}/download",
            "created_at": float(data["created_at"]),
            "updated_at": float(data["updated_at"]),
        }

    def save_workbench(
        self,
        *,
        html: str,
        title: str = "",
        subject: str = "",
        category: str = "",
        stage: str = "",
        tags: list[str] | None = None,
        summary: str = "",
        source: str = "agent",
        source_session_id: str = "",
        source_turn_id: str = "",
        workspace_id: str = "",
        user_prompt: str = "",
        workbench_id: str = "",
        textbook_section_id: str = "",
    ) -> dict[str, Any]:
        """Create, deduplicate, or update a study workbench entry."""
        raw_html = (html or "").strip()
        if not raw_html:
            raise WorkbenchValidationError("HTML content must not be empty.")
        html_bytes = raw_html.encode("utf-8")
        if len(html_bytes) > MAX_HTML_BYTES:
            raise WorkbenchValidationError(
                f"HTML exceeds maximum size ({MAX_HTML_BYTES // 1_000_000} MB)."
            )
        if "<html" not in raw_html.lower() and "<!doctype html" not in raw_html.lower():
            raise WorkbenchValidationError("Content must be a complete HTML document.")

        section_id = textbook_section_id.strip()
        if section_id:
            location = get_textbook_location(section_id)
            if location is None:
                raise WorkbenchValidationError("Textbook section is unavailable in this workspace.")
            subject = location.catalog.subject
            category = location.chapter.title
            stage = "senior-high"

        inferred = infer_workbench_metadata(
            html_text=raw_html,
            title=title,
            user_prompt=user_prompt,
            subject=subject,
            category=category,
            stage=stage,
        )
        final_title = inferred["title"]
        final_subject = inferred["subject"]
        final_category = inferred["category"]
        final_stage = inferred["stage"]
        clean_tags = _clean_tags(tags)
        clean_summary = (summary or "").strip()[:1000]
        now = time.time()

        with self._write_lock:
            sha256 = self._write_blob(html_bytes)
            filename = _safe_download_filename(final_title)

            with self._connect() as conn:
                # 1. Explicit in-place update when workbench_id is supplied
                if workbench_id:
                    existing = conn.execute(
                        "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
                    ).fetchone()
                    if existing is None:
                        raise WorkbenchNotFoundError(f"Workbench not found: {workbench_id}")
                    if not section_id and existing["textbook_section_id"]:
                        final_subject = existing["subject"]
                        final_category = existing["category"]
                        final_stage = existing["stage"]
                    conn.execute(
                        """
                        UPDATE workbenches
                        SET sha256 = ?, title = ?, subject = ?, category = ?, stage = ?,
                            tags_json = ?, summary = ?, filename = ?, size_bytes = ?,
                            textbook_section_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            sha256,
                            final_title,
                            final_subject,
                            final_category,
                            final_stage,
                            json.dumps(clean_tags, ensure_ascii=False),
                            clean_summary or existing["summary"],
                            filename,
                            len(html_bytes),
                            section_id or existing["textbook_section_id"],
                            now,
                            workbench_id,
                        ),
                    )
                    if final_category and not (section_id or existing["textbook_section_id"]):
                        self._ensure_category_row(conn, final_subject, final_category, now)
                    updated = conn.execute(
                        "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
                    ).fetchone()
                    return self._row_to_dict(updated)

                # 2. Content-hash deduplication
                dup = conn.execute(
                    "SELECT * FROM workbenches WHERE sha256 = ? ORDER BY updated_at DESC LIMIT 1",
                    (sha256,),
                ).fetchone()
                if dup is not None:
                    # Auto-capture never clobbers an already-saved entry
                    if source == "auto_capture":
                        return self._row_to_dict(dup)
                    # Explicit save enriches an earlier auto-captured entry
                    merged_tags = clean_tags or json.loads(dup["tags_json"] or "[]")
                    merged_title = (title or "").strip()[:160] or dup["title"]
                    merged_subject = normalize_subject(subject) or dup["subject"]
                    merged_category = (category or "").strip()[:80] or dup["category"]
                    merged_stage = normalize_stage(stage, fallback="") or dup["stage"]
                    if not section_id and dup["textbook_section_id"]:
                        merged_subject = dup["subject"]
                        merged_category = dup["category"]
                        merged_stage = dup["stage"]
                    merged_summary = clean_summary or dup["summary"]
                    conn.execute(
                        """
                        UPDATE workbenches
                        SET title = ?, subject = ?, category = ?, stage = ?,
                            tags_json = ?, summary = ?, filename = ?, source = ?,
                            source_session_id = COALESCE(NULLIF(?, ''), source_session_id),
                            source_turn_id = COALESCE(NULLIF(?, ''), source_turn_id),
                            textbook_section_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            merged_title,
                            merged_subject,
                            merged_category,
                            merged_stage,
                            json.dumps(_clean_tags(merged_tags), ensure_ascii=False),
                            merged_summary,
                            _safe_download_filename(merged_title),
                            source,
                            source_session_id,
                            source_turn_id,
                            section_id or dup["textbook_section_id"],
                            now,
                            dup["id"],
                        ),
                    )
                    if merged_category and not (section_id or dup["textbook_section_id"]):
                        self._ensure_category_row(conn, merged_subject, merged_category, now)
                    refreshed = conn.execute(
                        "SELECT * FROM workbenches WHERE id = ?", (dup["id"],)
                    ).fetchone()
                    return self._row_to_dict(refreshed)

                wb_id = f"wb_{uuid.uuid4().hex[:16]}"
                conn.execute(
                    """
                    INSERT INTO workbenches (
                        id, sha256, title, subject, category, stage, tags_json,
                        summary, filename, size_bytes, starred, source,
                        source_session_id, source_turn_id, workspace_id, textbook_section_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wb_id,
                        sha256,
                        final_title,
                        final_subject,
                        final_category,
                        final_stage,
                        json.dumps(clean_tags, ensure_ascii=False),
                        clean_summary,
                        filename,
                        len(html_bytes),
                        source,
                        source_session_id or "",
                        source_turn_id or "",
                        workspace_id or "",
                        section_id,
                        now,
                        now,
                    ),
                )
                # Textbook-bound workbenches are filed under their textbook
                # section, not as a free-standing subject folder. Creating a
                # category row here is what made them show up twice (and look
                # unbound) in the sidebar.
                if final_category and not section_id:
                    self._ensure_category_row(conn, final_subject, final_category, now)
                inserted = conn.execute(
                    "SELECT * FROM workbenches WHERE id = ?", (wb_id,)
                ).fetchone()
                return self._row_to_dict(inserted)

    @staticmethod
    def _ensure_category_row(
        conn: sqlite3.Connection, subject: str, name: str, now: float
    ) -> None:
        opt = SUBJECT_BY_ID.get(subject)
        if opt and name in opt.preset_categories:
            return
        conn.execute(
            "INSERT OR IGNORE INTO workbench_categories (subject, name, created_at) VALUES (?, ?, ?)",
            (subject, name, now),
        )

    def list_workbenches(
        self,
        *,
        subject: str = "",
        category: str = "",
        textbook_section_id: str = "",
        stage: str = "",
        tag: str = "",
        query: str = "",
        starred_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []

        if subject:
            norm_subject = normalize_subject(subject)
            if not norm_subject:
                return {"items": [], "total": 0}
            clauses.append("subject = ?")
            params.append(norm_subject)

        if category == "__uncategorized__":
            clauses.append("category = ''")
        elif category:
            clauses.append("category = ?")
            params.append(category.strip())

        if textbook_section_id:
            clauses.append("textbook_section_id = ?")
            params.append(textbook_section_id)

        if stage:
            clauses.append("stage = ?")
            params.append(normalize_stage(stage))

        if starred_only:
            clauses.append("starred = 1")

        if tag:
            clauses.append("LOWER(tags_json) LIKE ?")
            params.append(f'%"{tag.strip().lower()}"%')

        if query:
            q_like = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(category) LIKE ? OR LOWER(tags_json) LIKE ?)"
            )
            params.extend([q_like, q_like, q_like, q_like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        with self._connect() as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM workbenches {where_sql}", params
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT * FROM workbenches
                {where_sql}
                ORDER BY starred DESC, updated_at DESC
                LIMIT ? OFFSET ?
                """,
                [*params, safe_limit, safe_offset],
            ).fetchall()

        return {
            "items": [self._row_to_dict(r) for r in rows],
            "total": total,
        }

    def get_workbench(self, workbench_id: str, *, include_html: bool = True) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
            ).fetchone()
        if row is None:
            raise WorkbenchNotFoundError(f"Workbench not found: {workbench_id}")
        item = self._row_to_dict(row)
        if include_html:
            blob = self._blob_path(row["sha256"])
            if not blob.is_file():
                raise WorkbenchNotFoundError(f"Workbench HTML file missing: {workbench_id}")
            item["html"] = blob.read_text(encoding="utf-8", errors="replace")
        return item

    def resolve_html_file(self, workbench_id: str) -> tuple[Path, dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
            ).fetchone()
        if row is None:
            raise WorkbenchNotFoundError(f"Workbench not found: {workbench_id}")
        blob = self._blob_path(row["sha256"])
        if not blob.is_file():
            raise WorkbenchNotFoundError(f"Workbench HTML file missing: {workbench_id}")
        return blob, self._row_to_dict(row)

    def update_workbench(
        self,
        workbench_id: str,
        *,
        title: str | None = None,
        subject: str | None = None,
        category: str | None = None,
        stage: str | None = None,
        tags: list[str] | None = None,
        summary: str | None = None,
        starred: bool | None = None,
        html: str | None = None,
        textbook_section_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._write_lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
            ).fetchone()
            if existing is None:
                raise WorkbenchNotFoundError(f"Workbench not found: {workbench_id}")

            next_title = existing["title"]
            if title is not None:
                cleaned = title.strip()[:160]
                if not cleaned:
                    raise WorkbenchValidationError("Title must not be empty.")
                next_title = cleaned

            next_subject = existing["subject"]
            if subject is not None:
                norm = normalize_subject(subject)
                if not norm:
                    raise WorkbenchValidationError(f"Unknown subject: {subject}")
                next_subject = norm

            next_category = (
                category.strip()[:80] if category is not None else existing["category"]
            )
            next_stage = (
                normalize_stage(stage) if stage is not None else existing["stage"]
            )
            next_section_id = existing["textbook_section_id"]
            requested_section = (
                textbook_section_id.strip() if textbook_section_id is not None else None
            )
            if requested_section:
                location = get_textbook_location(requested_section)
                if location is None:
                    raise WorkbenchValidationError(
                        "Textbook section is unavailable in this workspace."
                    )
                next_subject = location.catalog.subject
                next_category = location.chapter.title
                next_stage = "senior-high"
                next_section_id = requested_section
            elif requested_section == "":
                next_section_id = ""
            elif next_subject != existing["subject"] or next_stage != "senior-high":
                # Changing subject or stage detaches the workbench unless the
                # caller supplied a new textbook section in the same request.
                next_section_id = ""
            next_tags_json = (
                json.dumps(_clean_tags(tags), ensure_ascii=False)
                if tags is not None
                else existing["tags_json"]
            )
            next_summary = (
                summary.strip()[:1000] if summary is not None else existing["summary"]
            )
            next_starred = (
                (1 if starred else 0) if starred is not None else int(existing["starred"])
            )
            next_sha = existing["sha256"]
            next_size = int(existing["size_bytes"])

            if html is not None:
                raw_html = html.strip()
                if not raw_html:
                    raise WorkbenchValidationError("HTML content must not be empty.")
                html_bytes = raw_html.encode("utf-8")
                if len(html_bytes) > MAX_HTML_BYTES:
                    raise WorkbenchValidationError("HTML exceeds maximum size.")
                next_sha = self._write_blob(html_bytes)
                next_size = len(html_bytes)

            conn.execute(
                """
                UPDATE workbenches
                SET sha256 = ?, title = ?, subject = ?, category = ?, stage = ?,
                    tags_json = ?, summary = ?, filename = ?, size_bytes = ?,
                    starred = ?, textbook_section_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    next_sha,
                    next_title,
                    next_subject,
                    next_category,
                    next_stage,
                    next_tags_json,
                    next_summary,
                    _safe_download_filename(next_title),
                    next_size,
                    next_starred,
                    next_section_id,
                    now,
                    workbench_id,
                ),
            )
            if next_category and not next_section_id:
                self._ensure_category_row(conn, next_subject, next_category, now)

            updated = conn.execute(
                "SELECT * FROM workbenches WHERE id = ?", (workbench_id,)
            ).fetchone()
            return self._row_to_dict(updated)

    def delete_workbench(self, workbench_id: str) -> bool:
        with self._write_lock, self._connect() as conn:
            row = conn.execute(
                "SELECT sha256 FROM workbenches WHERE id = ?", (workbench_id,)
            ).fetchone()
            if row is None:
                return False
            sha256 = row["sha256"]
            conn.execute("DELETE FROM workbenches WHERE id = ?", (workbench_id,))
            still_used = conn.execute(
                "SELECT 1 FROM workbenches WHERE sha256 = ? LIMIT 1", (sha256,)
            ).fetchone()
            if still_used is None:
                try:
                    self._blob_path(sha256).unlink(missing_ok=True)
                except OSError:
                    pass
            return True

    # ── Custom subject sub-categories ──────────────────────────────────────

    def create_category(self, subject: str, name: str) -> dict[str, str]:
        norm_subject = normalize_subject(subject)
        if not norm_subject:
            raise WorkbenchValidationError(f"Unknown subject: {subject}")
        clean_name = (name or "").strip()[:80]
        if not clean_name:
            raise WorkbenchValidationError("Category name must not be empty.")
        with self._write_lock, self._connect() as conn:
            self._ensure_category_row(conn, norm_subject, clean_name, time.time())
        return {"subject": norm_subject, "name": clean_name}

    def rename_category(self, subject: str, old_name: str, new_name: str) -> dict[str, str]:
        norm_subject = normalize_subject(subject)
        if not norm_subject:
            raise WorkbenchValidationError(f"Unknown subject: {subject}")
        clean_old = (old_name or "").strip()
        clean_new = (new_name or "").strip()[:80]
        if not clean_old or not clean_new:
            raise WorkbenchValidationError("Category name must not be empty.")
        now = time.time()
        with self._write_lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM workbench_categories WHERE subject = ? AND name = ?",
                (norm_subject, clean_old),
            )
            self._ensure_category_row(conn, norm_subject, clean_new, now)
            conn.execute(
                "UPDATE workbenches SET category = ?, updated_at = ? WHERE subject = ? AND category = ?",
                (clean_new, now, norm_subject, clean_old),
            )
        return {"subject": norm_subject, "name": clean_new}

    def delete_category(self, subject: str, name: str) -> bool:
        norm_subject = normalize_subject(subject)
        if not norm_subject:
            raise WorkbenchValidationError(f"Unknown subject: {subject}")
        clean_name = (name or "").strip()
        if not clean_name:
            return False
        with self._write_lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM workbench_categories WHERE subject = ? AND name = ?",
                (norm_subject, clean_name),
            )
            conn.execute(
                "UPDATE workbenches SET category = '' WHERE subject = ? AND category = ?",
                (norm_subject, clean_name),
            )
        return True

    def get_taxonomy_summary(self) -> dict[str, Any]:
        """Return subject tree, stages, custom sub-categories, and live counts."""
        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM workbenches").fetchone()[0])
            starred = int(
                conn.execute("SELECT COUNT(*) FROM workbenches WHERE starred = 1").fetchone()[0]
            )
            subj_rows = conn.execute(
                "SELECT subject, COUNT(*) AS cnt FROM workbenches GROUP BY subject"
            ).fetchall()
            cat_rows = conn.execute(
                """
                SELECT subject, category,
                       SUM(CASE WHEN textbook_section_id = '' THEN 1 ELSE 0 END) AS unbound_cnt,
                       SUM(CASE WHEN textbook_section_id != '' THEN 1 ELSE 0 END) AS bound_cnt
                FROM workbenches
                WHERE category != ''
                GROUP BY subject, category
                """
            ).fetchall()
            textbook_rows = conn.execute(
                """
                SELECT id, title, subject, textbook_section_id, starred
                FROM workbenches
                WHERE textbook_section_id != ''
                ORDER BY updated_at DESC
                """
            ).fetchall()
            stage_rows = conn.execute(
                "SELECT stage, COUNT(*) AS cnt FROM workbenches GROUP BY stage"
            ).fetchall()
            custom_rows = conn.execute(
                "SELECT subject, name FROM workbench_categories ORDER BY created_at ASC"
            ).fetchall()

        subj_counts = {r["subject"]: int(r["cnt"]) for r in subj_rows}
        stage_counts = {r["stage"]: int(r["cnt"]) for r in stage_rows}
        cat_counts: dict[str, dict[str, int]] = {}
        bound_category_keys: set[tuple[str, str]] = set()
        for r in cat_rows:
            unbound_count = int(r["unbound_cnt"])
            if unbound_count > 0:
                cat_counts.setdefault(r["subject"], {})[r["category"]] = unbound_count
            if int(r["bound_cnt"]) > 0:
                bound_category_keys.add((r["subject"], r["category"]))
        custom_by_subj: dict[str, list[str]] = {}
        for r in custom_rows:
            if (
                (r["subject"], r["name"]) in bound_category_keys
                and r["name"] not in cat_counts.get(r["subject"], {})
            ):
                # Auto-created chapter folder for textbook-bound items. Those
                # workbenches are listed under their textbook section instead.
                continue
            custom_by_subj.setdefault(r["subject"], []).append(r["name"])

        subjects_payload: list[dict[str, Any]] = []
        for opt in SUBJECT_OPTIONS:
            counts_for_subj = cat_counts.get(opt.id, {})
            custom_list = custom_by_subj.get(opt.id, [])
            # Merge preset + custom + any ad-hoc categories present on items
            ordered_names: list[str] = []
            seen: set[str] = set()
            for name in (*opt.preset_categories, *custom_list, *counts_for_subj.keys()):
                if name and name not in seen:
                    seen.add(name)
                    ordered_names.append(name)

            preset_set = set(opt.preset_categories)
            categories_payload = [
                {
                    "name": name,
                    "count": counts_for_subj.get(name, 0),
                    "custom": name not in preset_set,
                }
                for name in ordered_names
            ]
            subjects_payload.append(
                {
                    **opt.to_dict(),
                    "count": subj_counts.get(opt.id, 0),
                    "categories": categories_payload,
                }
            )

        stages_payload = [
            {
                **st.to_dict(),
                "count": stage_counts.get(st.id, 0),
            }
            for st in STAGE_OPTIONS
        ]
        textbook_workbenches = [
            {
                "id": r["id"],
                "title": r["title"],
                "subject": r["subject"],
                "section_id": r["textbook_section_id"],
                "starred": bool(r["starred"]),
            }
            for r in textbook_rows
        ]

        return {
            "total": total,
            "starred": starred,
            "subjects": subjects_payload,
            "stages": stages_payload,
            "textbook_workbenches": textbook_workbenches,
        }


_instances: dict[str, StudyWorkbenchService] = {}
_instances_lock = threading.Lock()


def get_study_workbench_service() -> StudyWorkbenchService:
    user_root = get_account_path_service().get_user_root().resolve()
    key = str(user_root)
    with _instances_lock:
        if key not in _instances:
            _instances[key] = StudyWorkbenchService(
                root=user_root / "workspace" / "workbenches"
            )
        return _instances[key]


def reset_study_workbench_service() -> None:
    with _instances_lock:
        _instances.clear()


__all__ = [
    "MAX_HTML_BYTES",
    "StudyWorkbenchService",
    "WorkbenchNotFoundError",
    "WorkbenchValidationError",
    "get_study_workbench_service",
    "reset_study_workbench_service",
]
