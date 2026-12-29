"""Transactional review history and import staging in the user's notebook DB."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Literal
import uuid

from deeptutor.core.assessment import ERROR_CAUSES, normalize_error_causes

from .curriculum import (
    db_path_from_conn,
    textbook_descendant_prefixes,
    textbook_section_from_legacy_tags,
)
from .review_plan import (
    DUE_AT_SQL,
    IS_NEW_SQL,
    REVIEW_JOINS,
    ReviewPlan,
    balance_interval,
    initialize_plan,
    load_plan,
    remaining_new,
    save_plan,
)
from .scheduler import DAY, Rating, day_bounds, schedule
from .similarity import (
    DedupAction,
    canonical_question_hash,
    find_import_dedup_matches,
    resolve_dedup_action,
)
from .transfer import record_transfer


class ReviewConflict(ValueError):
    """A different tab or source changed this question since it was opened."""


def initialize_practice(conn: sqlite3.Connection) -> None:
    from .custom_curriculum import initialize_custom_curricula
    from .pdf_import import initialize_pdf_imports

    initialize_pdf_imports(conn)
    initialize_custom_curricula(conn)
    entry_columns = {row[1] for row in conn.execute("PRAGMA table_info(notebook_entries)")}
    if "parts_json" not in entry_columns:
        conn.execute("ALTER TABLE notebook_entries ADD COLUMN parts_json TEXT NOT NULL DEFAULT '[]'")
    if "mistake_content_hash" not in entry_columns:
        conn.execute("ALTER TABLE notebook_entries ADD COLUMN mistake_content_hash TEXT")
    # An edit also invalidates an open practice tab before the first review.
    # Keep that version on the entry until it has a real review schedule.
    if "unreviewed_version" not in entry_columns:
        conn.execute(
            "ALTER TABLE notebook_entries ADD COLUMN unreviewed_version INTEGER NOT NULL DEFAULT 0"
        )
    existing = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='practice_review_state'"
    ).fetchone()
    conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_notebook_mistake_hash
            ON notebook_entries(mistake_content_hash);
        CREATE TRIGGER IF NOT EXISTS practice_invalidate_content_hash
        AFTER UPDATE OF question, options_json, question_id ON notebook_entries
        WHEN OLD.question IS NOT NEW.question OR OLD.options_json IS NOT NEW.options_json
            OR OLD.question_id IS NOT NEW.question_id
        BEGIN
            UPDATE notebook_entries SET mistake_content_hash=NULL WHERE id=NEW.id;
        END;
        CREATE TABLE IF NOT EXISTS practice_review_state (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            is_mistake INTEGER NOT NULL DEFAULT 1,
            first_wrong_at REAL NOT NULL,
            due_at REAL NOT NULL,
            interval_days REAL NOT NULL DEFAULT 1,
            ease REAL NOT NULL DEFAULT 2.5,
            streak INTEGER NOT NULL DEFAULT 0,
            lapses INTEGER NOT NULL DEFAULT 0,
            review_count INTEGER NOT NULL DEFAULT 0,
            last_review_at REAL,
            version INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_practice_due ON practice_review_state(due_at, entry_id);
        CREATE TABLE IF NOT EXISTS practice_review_events (
            request_id TEXT PRIMARY KEY,
            entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
            rating TEXT NOT NULL,
            answer TEXT NOT NULL,
            reviewed_at REAL NOT NULL,
            outcome_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_practice_history ON practice_review_events(entry_id, reviewed_at);
        CREATE TABLE IF NOT EXISTS practice_imports (
            token TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            target TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            result_json TEXT
        );
        CREATE TABLE IF NOT EXISTS practice_mistake_recordings (
            origin_type TEXT NOT NULL,
            origin_ref TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            question_id TEXT NOT NULL,
            entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
            created INTEGER NOT NULL,
            PRIMARY KEY (origin_type, origin_ref, turn_id, question_id)
        );
        CREATE TABLE IF NOT EXISTS question_variant_plans (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            question_digest TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            analysis TEXT NOT NULL DEFAULT '',
            method_table TEXT NOT NULL DEFAULT '',
            reference_answer TEXT NOT NULL DEFAULT '',
            core_method TEXT NOT NULL DEFAULT '',
            variants_json TEXT NOT NULL DEFAULT '[]',
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS practice_question_hints (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            question_digest TEXT NOT NULL,
            hint_level_1 TEXT NOT NULL,
            hint_level_2 TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'zh',
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS practice_mistake_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
            occurred_at REAL NOT NULL,
            source_kind TEXT NOT NULL DEFAULT 'import',
            error_causes_json TEXT NOT NULL DEFAULT '[]'
        );
        CREATE INDEX IF NOT EXISTS idx_practice_mistake_events_time
            ON practice_mistake_events(occurred_at, entry_id);
        BEGIN IMMEDIATE;
        DROP TRIGGER IF EXISTS practice_capture_insert;
        CREATE TRIGGER practice_capture_insert
        AFTER INSERT ON notebook_entries
        WHEN NEW.is_correct = 0 AND COALESCE(NEW.result, '') NOT IN ('ungraded', 'voided')
        BEGIN
            INSERT INTO practice_review_state(entry_id, first_wrong_at, due_at)
            SELECT NEW.id, NEW.created_at, NEW.created_at + 86400
            WHERE NOT EXISTS(SELECT 1 FROM practice_review_state WHERE entry_id=NEW.id);
        END;
        DROP TRIGGER IF EXISTS practice_invalidate_question;
        CREATE TRIGGER practice_invalidate_question
        AFTER UPDATE OF question, question_type, options_json, parts_json, correct_answer, explanation,
                        difficulty, textbook_section_id, ai_judgment, error_causes_json ON notebook_entries
        WHEN (OLD.question IS NOT NEW.question OR OLD.question_type IS NOT NEW.question_type
              OR OLD.options_json IS NOT NEW.options_json OR OLD.parts_json IS NOT NEW.parts_json
              OR OLD.correct_answer IS NOT NEW.correct_answer
              OR OLD.explanation IS NOT NEW.explanation OR OLD.difficulty IS NOT NEW.difficulty
              OR OLD.textbook_section_id IS NOT NEW.textbook_section_id
              OR OLD.ai_judgment IS NOT NEW.ai_judgment OR OLD.error_causes_json IS NOT NEW.error_causes_json)
             -- Capturing or withdrawing a grade already advances the version.
             AND NOT (NEW.is_correct = 0 AND COALESCE(NEW.result, '') NOT IN ('ungraded', 'voided')
                      AND (OLD.is_correct = 1 OR COALESCE(OLD.result, '') IN ('ungraded', 'voided')))
             AND NOT (COALESCE(NEW.result, '') = 'voided' AND COALESCE(OLD.result, '') != 'voided')
        BEGIN
            -- An ungraded question can already be open for practice before its
            -- first review. Invalidate that version without recording a mistake.
            UPDATE practice_review_state SET version=version+1 WHERE entry_id=NEW.id;
            UPDATE notebook_entries SET unreviewed_version=unreviewed_version+1
            WHERE id=NEW.id AND NOT EXISTS(SELECT 1 FROM practice_review_state WHERE entry_id=NEW.id);
        END;
        -- An AI-judge verdict re-grades the same answer that exact matching
        -- missed (e.g. a photo). Once the judged answer is correct, a mistake
        -- captured from the provisional result is released unless the learner
        -- has already practised it. An unsure (ungraded) re-judge keeps it.
        DROP TRIGGER IF EXISTS practice_release_judged;
        CREATE TRIGGER practice_release_judged
        AFTER UPDATE OF is_correct, result, ai_verdict_json ON notebook_entries
        WHEN NEW.ai_verdict_json != '' AND NEW.is_correct = 1
        BEGIN
            UPDATE practice_review_state SET is_mistake = 0, version = version + 1
            WHERE entry_id = NEW.id AND is_mistake = 1 AND review_count = 0;
        END;
        -- Remove the original grade's mistake, retaining any later practice
        -- failure and its own schedule. Invalidate already-open review cards.
        DROP TRIGGER IF EXISTS practice_release_voided;
        CREATE TRIGGER practice_release_voided
        AFTER UPDATE OF result ON notebook_entries
        WHEN NEW.result = 'voided' AND COALESCE(OLD.result, '') != 'voided'
        BEGIN
            -- A first correct answer can have edits but no practice row yet.
            INSERT INTO practice_review_state(entry_id, is_mistake, first_wrong_at, due_at, version)
            VALUES(NEW.id, 0, NEW.updated_at, NEW.updated_at, NEW.unreviewed_version + 1)
            ON CONFLICT(entry_id) DO UPDATE SET
                is_mistake = EXISTS(
                    SELECT 1 FROM practice_review_events WHERE entry_id=NEW.id AND rating='again'
                ),
                first_wrong_at = COALESCE((
                    SELECT MIN(reviewed_at) FROM practice_review_events
                    WHERE entry_id=NEW.id AND rating='again'
                ), first_wrong_at),
                version = version + 1;
        END;
        DROP TRIGGER IF EXISTS practice_capture_update;
        CREATE TRIGGER practice_capture_update
        AFTER UPDATE OF is_correct, result ON notebook_entries
        WHEN NEW.is_correct = 0 AND COALESCE(NEW.result, '') NOT IN ('ungraded', 'voided')
        BEGIN
            INSERT INTO practice_review_state(entry_id, first_wrong_at, due_at, version)
            SELECT NEW.id, NEW.updated_at, NEW.updated_at + 86400, NEW.unreviewed_version
            WHERE NOT EXISTS(SELECT 1 FROM practice_review_state WHERE entry_id=NEW.id);
            UPDATE practice_review_state SET
                first_wrong_at = CASE WHEN is_mistake=0 THEN NEW.updated_at ELSE first_wrong_at END,
                is_mistake = 1,
                due_at = NEW.updated_at + 86400, interval_days = 1, streak = 0,
                version = version + 1
            WHERE entry_id = NEW.id AND (OLD.is_correct = 1 OR OLD.result IN ('ungraded', 'voided'));
        END;
    """)
    if not existing:
        # Additive migration: original IDs, answers, timestamps and categories stay intact.
        conn.execute("""
            INSERT OR IGNORE INTO practice_review_state(entry_id, first_wrong_at, due_at)
            SELECT id, created_at, created_at + 86400 FROM notebook_entries
            WHERE is_correct = 0 AND COALESCE(result, '') NOT IN ('ungraded', 'voided')
        """)
    event_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(practice_review_events)").fetchall()
    }
    for col_name, col_def in (
        ("hints_used", "INTEGER NOT NULL DEFAULT 0"),
        ("verdict", "TEXT NOT NULL DEFAULT ''"),
        ("ai_judgment", "TEXT NOT NULL DEFAULT ''"),
        ("answer_images_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("error_causes_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if col_name not in event_cols:
            conn.execute(
                f"ALTER TABLE practice_review_events ADD COLUMN {col_name} {col_def}"  # nosec B608
            )
    state_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(practice_review_state)").fetchall()
    }
    if "first_error_causes_json" not in state_cols:
        conn.execute(
            "ALTER TABLE practice_review_state ADD COLUMN first_error_causes_json TEXT NOT NULL DEFAULT ''"
        )
        conn.execute(
            """
            UPDATE practice_review_state
            SET first_error_causes_json = COALESCE(
                (SELECT error_causes_json FROM notebook_entries WHERE id = practice_review_state.entry_id),
                '[]'
            )
            WHERE first_error_causes_json = ''
            """
        )
        # Re-index legacy hashes once so math-canonical deduplication applies to pre-existing rows.
        conn.execute("UPDATE notebook_entries SET mistake_content_hash = NULL")
    # Finish trigger installation and backfill before the plan starts its own transaction.
    conn.commit()
    initialize_plan(conn)


_PDF_IMPORT_PATH = r"/api/question-notebook/practice/pdf-imports/[\w-]+"
_PDF_EXCERPT_IMAGE = re.compile(r"!\[[^\]\n]*\]\(" + _PDF_IMPORT_PATH + r"/excerpt/[\d/]+(?:\?[^)]*)?\)")
_FIGURE_IMAGE = re.compile(r"!\[Question figure\]\(" + _PDF_IMPORT_PATH + r"/crop/[\d/]+(?:\?[^)]*)?\)")


def mistake_content_hash(question: str, options: dict, question_id: str = "") -> str:
    """Identify a problem across equivalent LaTeX notations independently of grading and import URL."""
    return canonical_question_hash(question, options, question_id)


def _stored_content_hash(question: str, options_json: str | None, question_id: str) -> str:
    try:
        options = json.loads(options_json or "{}")
    except ValueError:
        options = {}
    return mistake_content_hash(question, options if isinstance(options, dict) else {}, question_id)


def record_mistake_in_conn(conn: sqlite3.Connection, item: dict, now: float) -> tuple[int, bool]:
    """Record one new mistaken attempt inside the caller's write transaction."""
    # A legacy question can include an entire printed exercise, annotations
    # and all. Only the transcription and reviewed 2D figures belong in redo.
    question = _PDF_EXCERPT_IMAGE.sub("", item["question"]).strip()
    if not question:
        raise ValueError("Add a transcribed question or a clean figure before saving a mistake.")
    options = item.get("options") or {}
    digest = mistake_content_hash(question, options, item["question_id"])
    # Legacy rows and edits by other producers are indexed lazily, once per edit.
    conn.create_function("practice_stem_hash", 3, _stored_content_hash, deterministic=True)
    conn.execute("""
        UPDATE notebook_entries
        SET mistake_content_hash=practice_stem_hash(question, options_json, question_id)
        WHERE mistake_content_hash IS NULL
    """)
    existing = None
    force_merge_id = item.get("force_merge_entry_id")
    exclude_ids = {int(x) for x in (item.get("exclude_merge_ids") or ()) if x is not None}
    force_standalone = bool(item.get("force_standalone"))
    if force_merge_id is not None:
        existing = conn.execute(
            """SELECT n.id, n.question, n.error_causes_json, r.is_mistake,
                      COALESCE(r.version, n.unreviewed_version) AS version,
                      0 AS same_origin
               FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
               LEFT JOIN practice_review_state r ON r.entry_id=n.id
               WHERE n.id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
               LIMIT 1""",
            (int(force_merge_id),),
        ).fetchone()
    if existing is None:
        where_clause = (
            "(n.origin_type=:origin AND n.origin_ref=:ref AND n.turn_id=:turn AND n.question_id=:qid)"
            if force_standalone
            else "(n.mistake_content_hash=:digest OR (n.origin_type=:origin AND n.origin_ref=:ref"
            " AND n.turn_id=:turn AND n.question_id=:qid))"
        )
        rows = conn.execute(
            f"""SELECT n.id, n.question, n.error_causes_json, r.is_mistake,
                      COALESCE(r.version, n.unreviewed_version) AS version,
                      (n.origin_type=:origin AND n.origin_ref=:ref
                       AND n.turn_id=:turn AND n.question_id=:qid) AS same_origin
               FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
               LEFT JOIN practice_review_state r ON r.entry_id=n.id
               WHERE {where_clause} AND (n.session_id IS NULL OR s.deleted_at IS NULL)
               ORDER BY same_origin DESC, n.updated_at DESC, n.id DESC""",  # nosec B608
            {
                "digest": digest,
                "origin": item["origin_type"],
                "ref": item["origin_ref"],
                "turn": item.get("turn_id") or "",
                "qid": item["question_id"],
            },
        ).fetchall()
        existing = next((r for r in rows if int(r["id"]) not in exclude_ids), None)
    result = "partial" if item.get("mark_status") == "partial" else "incorrect"
    causes = normalize_error_causes(item.get("error_causes"))
    images = item.get("user_answer_images") or []
    fields = {
        "user_answer": item.get("user_answer") or "",
        "images": json.dumps(images, ensure_ascii=False),
        "judgment": item.get("ai_judgment") or "",
        "causes": json.dumps(causes),
        "answer": item.get("correct_answer") or "",
        "explanation": item.get("explanation") or "",
        "section": item.get("textbook_section_id") or None,
        "result": result,
        "now": now,
    }
    if existing is None:
        entry_cols = {row[1] for row in conn.execute("PRAGMA table_info(notebook_entries)")}
        has_lineage = "parent_entry_id" in entry_cols
        lineage_cols = (
            ", parent_entry_id, lineage_relation, variant_tier" if has_lineage else ""
        )
        lineage_vals = (
            ", :parent_entry_id, :lineage_relation, :variant_tier" if has_lineage else ""
        )
        cursor = conn.execute(
            f"""
            INSERT INTO notebook_entries(
                session_id, origin_type, origin_ref, turn_id, question_id, question,
                question_type, options_json, parts_json, correct_answer, explanation, difficulty,
                user_answer, user_answer_images_json, ai_judgment, error_causes_json,
                source, material_id, material_title, textbook_section_id, result,
                assessment_type, mistake_content_hash, created_at, updated_at{lineage_cols})
            VALUES(:session, :origin_type, :origin_ref, :turn, :qid, :question,
                :kind, :options, :parts, :answer, :explanation, :difficulty,
                :user_answer, :images, :judgment, :causes,
                :source, :material, :title, :section, :result, 'quiz', :digest, :now, :now{lineage_vals})
            """,  # nosec B608
            {
                **fields,
                "session": item.get("session_id"),
                "origin_type": item["origin_type"],
                "origin_ref": item["origin_ref"],
                "turn": item.get("turn_id") or "",
                "qid": item["question_id"],
                "question": question,
                "kind": item.get("question_type") or "",
                "options": json.dumps(options, ensure_ascii=False),
                "parts": json.dumps(item.get("parts") or [], ensure_ascii=False),
                "difficulty": item.get("difficulty") or "",
                "source": item["source"],
                "material": item.get("material_id") or "",
                "title": item.get("material_title") or "",
                "digest": digest,
                "parent_entry_id": item.get("parent_entry_id"),
                "lineage_relation": item.get("lineage_relation") or "",
                "variant_tier": item.get("variant_tier") or "",
            },
        )
        # practice_capture_insert enrolls the first mistake for tomorrow.
        return cursor.lastrowid, True

    entry_id = existing["id"]
    previous_causes = normalize_error_causes(json.loads(existing["error_causes_json"] or "[]"))
    merged_causes = normalize_error_causes([*previous_causes, *causes])
    fields["causes"] = json.dumps(merged_causes)
    figures = _FIGURE_IMAGE.findall(question)
    fields["question"] = _PDF_EXCERPT_IMAGE.sub("", existing["question"]).strip() or question
    if figures:
        # Keep the learner's original wording and attach the newly reviewed
        # diagram, including when the existing bank entry came from text alone.
        stem = _FIGURE_IMAGE.sub("", fields["question"]).rstrip()
        fields["question"] = "\n\n".join(filter(None, (stem, *figures)))
    conn.execute(
        """
        UPDATE notebook_entries SET
            score_trend=CASE WHEN is_correct=1 THEN 'declined' ELSE score_trend END,
            attempt_count=CASE WHEN result='ungraded' THEN 1 ELSE attempt_count+1 END,
            is_correct=0, result=:result, resolved=0, updated_at=:now, question=:question,
            user_answer=COALESCE(NULLIF(:user_answer, ''), user_answer),
            user_answer_images_json=CASE WHEN :images='[]' THEN user_answer_images_json ELSE :images END,
            ai_judgment=COALESCE(NULLIF(:judgment, ''), ai_judgment),
            error_causes_json=:causes,
            correct_answer=COALESCE(NULLIF(correct_answer, ''), :answer),
            explanation=COALESCE(NULLIF(explanation, ''), :explanation),
            textbook_section_id=COALESCE(NULLIF(textbook_section_id, ''), :section)
        WHERE id=:entry
        """,
        {**fields, "entry": entry_id},
    )
    # Capture triggers can initialize or invalidate this row. Use the state
    # from before this attempt so it counts as exactly one new review version.
    was_mistake = int(existing["is_mistake"] or 0)
    conn.execute(
        """UPDATE practice_review_state SET is_mistake=1,
               first_wrong_at=CASE WHEN ? THEN first_wrong_at ELSE ? END,
               first_error_causes_json=CASE WHEN ? AND first_error_causes_json != ''
                   THEN first_error_causes_json ELSE ? END,
               due_at=?, interval_days=1, streak=0, due_reason='mistake', version=?
           WHERE entry_id=?""",
        (
            was_mistake,
            now,
            was_mistake,
            json.dumps(causes or merged_causes),
            now + DAY,
            (existing["version"] or 0) + 1,
            entry_id,
        ),
    )
    if was_mistake:
        event_causes = causes or previous_causes
        conn.execute(
            """INSERT INTO practice_mistake_events(entry_id, occurred_at, source_kind, error_causes_json)
               VALUES (?, ?, 'import', ?)""",
            (entry_id, now, json.dumps(event_causes)),
        )
    return entry_id, False


def _link_tags(conn: sqlite3.Connection, entry_id: int, tags: list[str], now: float) -> None:
    for tag in tags:
        category = conn.execute(
            "SELECT id FROM notebook_categories WHERE name=? COLLATE NOCASE", (tag,)
        ).fetchone()
        if category is None:
            category_id = conn.execute(
                "INSERT INTO notebook_categories(name, created_at) VALUES(?, ?)", (tag, now)
            ).lastrowid
        else:
            category_id = category["id"]
        conn.execute(
            "INSERT OR IGNORE INTO notebook_entry_categories(entry_id, category_id) VALUES(?, ?)",
            (entry_id, category_id),
        )


class PracticeStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def update_plan(self, plan: ReviewPlan, now: float | None = None) -> ReviewPlan:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = load_plan(conn)
            if plan.version != previous.version:
                raise ReviewConflict("Review plan changed. Reload before saving.")
            return save_plan(conn, plan, previous, time.time() if now is None else now)

    @staticmethod
    def _schedule_query(
        conn: sqlite3.Connection, plan: ReviewPlan, now: float, filters: str = ""
    ) -> tuple[str, int | None]:
        # Rank new questions *after* applying focus filters. Existing reviews
        # and exam mistakes never consume or get blocked by the new-card budget.
        budget = remaining_new(conn, plan, now)
        rank = (
            "ROW_NUMBER() OVER (PARTITION BY is_new ORDER BY due_at, id)"
            if budget is not None else "0"
        )
        query = f"""WITH candidates AS (
            SELECT n.id, COALESCE(r.is_mistake,0) AS mistake, COALESCE(r.lapses,0) AS lapses,
                   {IS_NEW_SQL} AS is_new, {DUE_AT_SQL} AS due_at, p.entry_id IS NOT NULL AS sprint
            FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id {REVIEW_JOINS}
            WHERE s.deleted_at IS NULL {filters}
        ), scheduled AS (
            SELECT *, {rank} AS position FROM candidates WHERE due_at IS NOT NULL
        )"""
        return query, budget

    def overview(self, timezone: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        start, end = day_bounds(timezone, now)
        with self.connect() as conn:
            conn.execute("BEGIN")
            plan = load_plan(conn)
            query, budget = self._schedule_query(conn, plan, now)
            # Deferred new questions can next enter the queue at local midnight.
            # A zero limit pauses new questions indefinitely. There is no
            # next deadline for them until the learner changes the limit.
            reset = day_bounds(plan.timezone, now)[1] if plan.daily_new_limit else None
            row = conn.execute(
                f"""{query}, ready AS (
                    SELECT *, CASE WHEN is_new AND position>? THEN MAX(due_at, ?)
                                   ELSE due_at END AS available_at FROM scheduled
                )
                SELECT COUNT(*) AS total, COALESCE(SUM(mistake),0) AS mistakes,
                    COALESCE(SUM(available_at <= ?),0) AS due,
                    COALESCE(SUM(available_at < ?),0) AS overdue,
                    COALESCE(SUM(available_at <= ? AND lapses>=2),0) AS stubborn_due,
                    COALESCE(SUM(sprint),0) AS sprint_remaining,
                    MIN(available_at) AS next_due_at FROM ready""",  # nosec B608
                (now, budget or 0, reset, now, start, now),
            ).fetchone()
            completed = conn.execute(
                """
                SELECT COUNT(DISTINCT e.entry_id) FROM practice_review_events e
                JOIN notebook_entries n ON n.id = e.entry_id LEFT JOIN sessions s ON s.id = n.session_id
                WHERE e.reviewed_at >= ? AND e.reviewed_at < ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,  # nosec B608 - fixed scope SQL; values bound
                [start, end],
            ).fetchone()[0]  # nosec B608
        return {
            **dict(row), "reviewed_today": completed, "day_end": end, "timezone": timezone,
            "plan": plan.model_dump(mode="json"), "remaining_new": budget,
        }

    def analytics(
        self,
        timezone: str,
        days: int = 30,
        now: float | None = None,
    ) -> dict:
        from .analytics import analytics

        with self.connect() as conn:
            return analytics(conn, timezone, days, time.time() if now is None else now)

    @staticmethod
    def _due_queue_scope(
        conn: sqlite3.Connection,
        timezone: str,
        now: float | None,
        category_id: int | None,
        textbook_section_id: str,
        error_cause: str,
        difficulty: str,
    ) -> tuple[str, list[float | str]]:
        now = time.time() if now is None else now
        day_bounds(timezone, now)
        scope = ""
        params: list[float | str] = [now]
        if category_id is not None:
            scope += " AND EXISTS(SELECT 1 FROM notebook_entry_categories c WHERE c.entry_id=n.id AND c.category_id=?)"
            params.append(category_id)
        clean_section = (textbook_section_id or "").strip()
        if clean_section:
            prefixes = textbook_descendant_prefixes(clean_section, db_path=db_path_from_conn(conn))
            escaped = [
                prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                for prefix in prefixes
            ]
            clauses = ["n.textbook_section_id = ?"] + [
                "n.textbook_section_id LIKE ? ESCAPE '\\'" for _ in escaped
            ]
            scope += f" AND ({' OR '.join(clauses)})"
            params.extend([clean_section, *escaped])
        clean_cause = (error_cause or "").strip()
        if clean_cause in ERROR_CAUSES:
            scope += " AND EXISTS(SELECT 1 FROM json_each(n.error_causes_json) WHERE value=?)"
            params.append(clean_cause)
        clean_difficulty = (difficulty or "").strip().lower()
        if clean_difficulty:
            scope += " AND LOWER(TRIM(n.difficulty)) = ?"
            params.append(clean_difficulty)
        query, budget = PracticeStore._schedule_query(conn, load_plan(conn), now, scope)
        params.extend([now, budget or 0])
        return query, params

    def queue_count(
        self,
        timezone: str,
        category_id: int | None = None,
        now: float | None = None,
        *,
        textbook_section_id: str = "",
        error_cause: str = "",
        difficulty: str = "",
    ) -> int:
        with self.connect() as conn:
            conn.execute("BEGIN")
            query, params = self._due_queue_scope(
                conn, timezone, now, category_id, textbook_section_id, error_cause, difficulty
            )
            return conn.execute(
                f"""{query} SELECT COUNT(*) FROM scheduled
                    WHERE due_at<=? AND (NOT is_new OR position<=?)""", params  # nosec B608
            ).fetchone()[0]

    def queue(
        self,
        timezone: str,
        category_id: int | None = None,
        limit: int = 20,
        now: float | None = None,
        *,
        textbook_section_id: str = "",
        error_cause: str = "",
        difficulty: str = "",
        priority: Literal["overdue", "stubborn"] = "overdue",
    ) -> list[int]:
        order_sql = "lapses DESC, due_at, id" if priority == "stubborn" else "due_at, id"
        with self.connect() as conn:
            conn.execute("BEGIN")
            query, params = self._due_queue_scope(
                conn, timezone, now, category_id, textbook_section_id, error_cause, difficulty
            )
            rows = conn.execute(
                f"""{query} SELECT id FROM scheduled
                    WHERE due_at<=? AND (NOT is_new OR position<=?)
                    ORDER BY {order_sql} LIMIT ?""",  # nosec B608
                [*params, limit],
            ).fetchall()
        return [row["id"] for row in rows]

    def state(self, entry_id: int, now: float | None = None) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                f"""SELECT r.*, n.unreviewed_version, p.due_at AS sprint_due,
                    {DUE_AT_SQL} AS effective_due FROM notebook_entries n
                    {REVIEW_JOINS} WHERE n.id=?""",  # nosec B608
                (time.time() if now is None else now, entry_id),
            ).fetchone()
        if row is not None and row["entry_id"] is not None:
            state = dict(row)
            del state["unreviewed_version"]
            effective = state.pop("effective_due")
            if state.pop("sprint_due") == effective and effective is not None:
                state.update(due_at=effective, due_reason="sprint")
            return state
        sprint = row["sprint_due"] if row else None
        return {
            "entry_id": entry_id,
            "is_mistake": 0,
            "version": row["unreviewed_version"] if row is not None else 0,
            "review_count": 0,
            "interval_days": 1,
            "due_at": sprint,
            "due_reason": "sprint" if sprint is not None else "initial",
        }

    def is_visible(self, entry_id: int) -> bool:
        with self.connect() as conn:
            return (
                conn.execute(
                    """SELECT 1 FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
                WHERE n.id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)""",
                    (entry_id,),
                ).fetchone()
                is not None
            )

    def review(
        self,
        entry_id: int,
        request_id: str,
        version: int,
        rating: Rating,
        answer: str,
        now: float | None = None,
        *,
        self_report: bool = False,
        timezone: str = "UTC",
        hints_used: int = 0,
        judge_verdict: str | None = None,
        ai_judgment: str = "",
        error_causes: list[str] | None = None,
        answer_images: list[dict[str, str]] | None = None,
    ) -> dict:
        now = time.time() if now is None else now
        clean_hints = max(0, int(hints_used or 0))
        normalized_causes = normalize_error_causes(error_causes)
        clean_judgment = str(ai_judgment or "").strip()[:20000]
        clean_images = [img for img in (answer_images or []) if isinstance(img, dict)]
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                "SELECT * FROM practice_review_events WHERE request_id=?", (request_id,)
            ).fetchone()
            if previous:
                prev_outcome = json.loads(previous["outcome_json"])
                if (
                    previous["entry_id"] != entry_id
                    or previous["rating"] != rating
                    or previous["answer"] != answer
                    or bool(prev_outcome.get("self_report")) != self_report
                    or int(prev_outcome.get("hints_used", 0)) != clean_hints
                ):
                    raise ReviewConflict(
                        "This submission ID was already used for a different answer"
                    )
                return prev_outcome
            entry = conn.execute(
                """SELECT n.* FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
                WHERE n.id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)""",
                (entry_id,),
            ).fetchone()
            if not entry:
                raise LookupError("Question not found")
            row = conn.execute(
                "SELECT * FROM practice_review_state WHERE entry_id=?", (entry_id,)
            ).fetchone()
            state = dict(row) if row else {"version": entry["unreviewed_version"]}
            if state["version"] != version:
                raise ReviewConflict(
                    "This question changed in another tab. Reload it before reviewing again."
                )
            # Objective and math fill-blank answers are checked again at the transaction boundary.
            from .answers import evaluate_answer

            evaluation = None if self_report else evaluate_answer(dict(entry), answer)
            verdict = evaluation.verdict if evaluation is not None else None
            if verdict is None and not self_report and judge_verdict in {"correct", "partial", "incorrect"}:
                verdict = judge_verdict
            correct = None if verdict is None else (verdict == "correct")

            if verdict == "incorrect" and rating != "again":
                raise ValueError("An incorrect answer must be reviewed again")
            if verdict == "partial" and rating not in {"again", "hard"}:
                raise ValueError("A partially correct answer can at most be rated hard")
            if clean_hints > 0 and rating not in {"again", "hard"}:
                raise ValueError("A review that used hints can at most be rated hard")

            plan = load_plan(conn)
            next_state = schedule(state, rating, now, plan.desired_retention)
            if plan.balance:
                balance_interval(conn, next_state, entry_id, plan.timezone if plan.version else timezone)
            introduced = (
                entry["result"] == "ungraded" and not state.get("review_count")
                and not state.get("is_mistake")
            )
            # A saved answer completes this sprint slot, even when reviewed early.
            # The new FSRS deadline stands on its own if the sprint is later cancelled.
            conn.execute("DELETE FROM practice_sprint WHERE entry_id=?", (entry_id,))
            mistake = bool(state.get("is_mistake")) or rating == "again" or verdict == "partial"
            # Diagnosis and scheduling are one review. Apply the diagnosis first
            # so its edit trigger and the review publish exactly one new version.
            if (verdict in {"incorrect", "partial"} or rating == "again") and (
                normalized_causes or clean_judgment
            ):
                try:
                    existing_causes = json.loads(entry["error_causes_json"] or "[]")
                except ValueError:
                    existing_causes = []
                merged_causes = normalize_error_causes([*existing_causes, *normalized_causes])
                conn.execute(
                    """
                    UPDATE notebook_entries
                    SET error_causes_json = ?,
                        ai_judgment = CASE WHEN ? != '' THEN ? ELSE ai_judgment END
                    WHERE id = ?
                    """,
                    (json.dumps(merged_causes), clean_judgment, clean_judgment, entry_id),
                )
            initial_causes_json = json.dumps(normalized_causes) if mistake else ""
            conn.execute(
                """
                INSERT INTO practice_review_state(entry_id, is_mistake, first_wrong_at, due_at,
                    interval_days, ease, streak, lapses, review_count, last_review_at, version,
                    first_error_causes_json, stability, memory_difficulty, due_reason)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET is_mistake=excluded.is_mistake, due_at=excluded.due_at,
                    first_wrong_at=CASE WHEN practice_review_state.is_mistake=0 AND excluded.is_mistake=1
                        THEN excluded.first_wrong_at ELSE practice_review_state.first_wrong_at END,
                    first_error_causes_json=CASE
                        WHEN practice_review_state.is_mistake=0 AND excluded.is_mistake=1
                        THEN excluded.first_error_causes_json
                        ELSE practice_review_state.first_error_causes_json
                    END,
                    interval_days=excluded.interval_days, ease=excluded.ease, streak=excluded.streak,
                    lapses=excluded.lapses, review_count=excluded.review_count,
                    stability=excluded.stability, memory_difficulty=excluded.memory_difficulty,
                    due_reason=excluded.due_reason,
                    last_review_at=excluded.last_review_at, version=excluded.version
            """,
                (
                    entry_id,
                    int(mistake),
                    now,
                    *(
                        next_state[key]
                        for key in (
                            "due_at",
                            "interval_days",
                            "ease",
                            "streak",
                            "lapses",
                            "review_count",
                            "last_review_at",
                            "version",
                        )
                    ),
                    initial_causes_json,
                    next_state["stability"],
                    next_state["memory_difficulty"],
                    next_state["due_reason"],
                ),
            )
            if rating == "again" or verdict == "partial":
                conn.execute("UPDATE notebook_entries SET resolved=0 WHERE id=?", (entry_id,))

            transfer = record_transfer(
                conn, plan, entry, next_state,
                answered_correctly=correct is True and bool(answer.strip() or clean_images),
                rating=rating, hints=clean_hints,
            )
            unmastered_variants: list[dict] = []
            previous_variant = None
            has_parent_col = "parent_entry_id" in entry.keys()
            if has_parent_col and (
                rating in {"good", "easy"} or (rating == "hard" and verdict == "correct")
            ):
                variant_rows = conn.execute(
                    """
                    SELECT n.id, n.variant_tier, n.difficulty,
                           substr(n.question, 1, 140) AS question_preview,
                           n.is_correct, n.result,
                           (SELECT e.rating FROM practice_review_events e
                            WHERE e.entry_id = n.id
                            ORDER BY e.reviewed_at DESC, e.rowid DESC LIMIT 1) AS last_rating
                    FROM notebook_entries n
                    LEFT JOIN sessions s ON s.id = n.session_id
                    WHERE n.parent_entry_id = ?
                      AND (n.session_id IS NULL OR s.deleted_at IS NULL)
                      AND COALESCE(n.result,'')!='voided'
                      AND COALESCE(n.lineage_relation,'') IN ('variant','')
                    ORDER BY n.created_at ASC, n.id ASC
                    """,
                    (entry_id,),
                ).fetchall()
                for vrow in variant_rows:
                    v_last = str(vrow["last_rating"] or "")
                    v_mastered = v_last in {"good", "easy"} or (
                        bool(vrow["is_correct"]) and str(vrow["result"] or "") == "correct"
                    )
                    candidate = {
                        "id": int(vrow["id"]),
                        "variant_tier": str(vrow["variant_tier"] or ""),
                        "difficulty": str(vrow["difficulty"] or ""),
                        "question_preview": " ".join(str(vrow["question_preview"] or "").split()),
                    }
                    if not v_mastered:
                        unmastered_variants.append(candidate)
                    elif previous_variant is None:
                        previous_variant = candidate

            # A previous success is not proof of transfer after a new lapse.
            verification_variant = None
            if transfer == "pending":
                verification_variant = next(iter(unmastered_variants), previous_variant)
                if not verification_variant:
                    transfer = "no_variant"

            outcome = {
                **next_state,
                "entry_id": entry_id,
                "is_mistake": mistake,
                "correct": correct,
                "verdict": verdict or ("self_report" if self_report else ""),
                "rating": rating,
                "self_report": self_report,
                "hints_used": clean_hints,
                "mastered": rating in {"good", "easy"} and transfer not in {
                    "pending", "no_variant", "retry_parent", "failed"
                },
                "transfer": transfer,
                "verification_variant": verification_variant,
                "unmastered_variants": unmastered_variants,
            }
            conn.execute(
                """
                INSERT INTO practice_review_events(
                    request_id, entry_id, rating, answer, reviewed_at, outcome_json,
                    hints_used, verdict, ai_judgment, answer_images_json, error_causes_json, introduced
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    entry_id,
                    rating,
                    answer,
                    now,
                    json.dumps(outcome),
                    clean_hints,
                    verdict or ("self_report" if self_report else ""),
                    clean_judgment,
                    json.dumps(clean_images, ensure_ascii=False),
                    json.dumps(normalized_causes),
                    int(introduced),
                ),
            )
        from .mastery_bridge import sync_practice_review_to_mastery

        mastery_sync = sync_practice_review_to_mastery(
            entry_id=entry_id,
            request_id=request_id,
            rating=rating,
            verdict=verdict,
            answer=answer,
            hints_used=clean_hints,
            now=now,
            db_path=self.db_path,
        )
        if mastery_sync is not None:
            outcome["mastery_sync"] = mastery_sync
            # Replay the same receipt without applying the cross-store evidence twice.
            with self.connect() as conn:
                conn.execute(
                    "UPDATE practice_review_events SET outcome_json=? WHERE request_id=? AND entry_id=?",
                    (json.dumps(outcome), request_id, entry_id),
                )
        return outcome

    def preview_import_matches(
        self, questions: list[dict], target: Literal["bank", "mistakes"] = "bank"
    ) -> list[dict | None]:
        with self.connect() as conn:
            return find_import_dedup_matches(conn, questions, target=target)

    def save_question(self, raw: dict, entry_id: int | None = None) -> int:
        """Save the content and tags together without manufacturing an attempt."""
        from .importing import normalize_question

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            previous = None
            if entry_id is not None:
                previous = conn.execute(
                    """SELECT n.* FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
                       WHERE n.id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)""",
                    (entry_id,),
                ).fetchone()
                if previous is None:
                    raise LookupError("Question not found")
                if (
                    raw.get("updated_at") is not None
                    and raw["updated_at"] != previous["updated_at"]
                ):
                    raise ReviewConflict("This question has changed. Reload it before editing.")

            item = normalize_question(
                raw,
                allow_missing_answer=previous is not None and not previous["correct_answer"],
                db_path=self.db_path,
            )
            if previous is not None and raw["question_type"] == previous["question_type"]:
                if raw["question_type"] == "concept" and not raw["options"]:
                    item["options"] = {}
                    item["correct_answer"] = {"T": "true", "F": "false", "": ""}[
                        item["correct_answer"]
                    ]
                item["question_type"] = raw["question_type"]
            parts_json = (
                json.dumps(item["parts"], ensure_ascii=False)
                if "parts" in item
                else (previous["parts_json"] if previous is not None and "parts_json" in previous.keys() else "[]")
            )
            section_id = (
                item.get("textbook_section_id")
                if "textbook_section_id" in raw and raw.get("textbook_section_id") is not None
                else (
                    item.get("textbook_section_id")
                    or (previous["textbook_section_id"] if previous is not None and "textbook_section_id" in previous.keys() else "")
                )
            )
            content = (
                item["question"],
                item["question_type"],
                json.dumps(item["options"], ensure_ascii=False),
                parts_json,
                item["correct_answer"],
                item["explanation"],
                item["difficulty"],
                section_id or "",
            )
            if previous is None:
                ref = uuid.uuid4().hex
                cursor = conn.execute(
                    """INSERT INTO notebook_entries(
                           origin_type, origin_ref, question_id, source, result, assessment_type,
                           question, question_type, options_json, parts_json, correct_answer,
                           explanation, difficulty, textbook_section_id, created_at, updated_at)
                       VALUES('manual', ?, ?, 'manual', 'ungraded', 'quiz', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (ref, "manual:" + ref, *content, now, now),
                )
                entry_id = int(cursor.lastrowid)
            else:
                question_id = previous["question_id"]
                if (
                    previous["origin_type"] == "external_import"
                    and previous["origin_ref"] == "practice-import"
                ):
                    question_id = item["question_id"]
                    if conn.execute(
                        """SELECT 1 FROM notebook_entries WHERE origin_type='external_import'
                           AND origin_ref='practice-import' AND turn_id='' AND question_id=? AND id<>?""",
                        (question_id, entry_id),
                    ).fetchone():
                        raise ReviewConflict("These changes would duplicate an imported question.")
                conn.execute(
                    """UPDATE notebook_entries SET question=?, question_type=?, options_json=?,
                       parts_json=?, correct_answer=?, explanation=?, difficulty=?,
                       textbook_section_id=?, question_id=?, updated_at=?
                       WHERE id=?""",
                    (*content, question_id, now, entry_id),
                )
                conn.execute("DELETE FROM notebook_entry_categories WHERE entry_id=?", (entry_id,))
            _link_tags(conn, entry_id, item["tags"], now)
            return entry_id

    def stage_import(
        self, filename: str, target: str, questions: list[dict], *, skipped_invalid: int = 0
    ) -> str:
        token, now = uuid.uuid4().hex, time.time()
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM practice_imports WHERE created_at < ? AND result_json IS NULL",
                (now - DAY,),
            )
            conn.execute(
                "INSERT INTO practice_imports VALUES(?, ?, ?, ?, ?, NULL)",
                (
                    token,
                    filename[:200],
                    target,
                    json.dumps(
                        {"questions": questions, "skipped_invalid": skipped_invalid},
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
        return token

    def commit_import(
        self, token: str, resolutions: dict[str, DedupAction] | None = None
    ) -> dict:
        now = time.time()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            staged = conn.execute(
                "SELECT * FROM practice_imports WHERE token=?", (token,)
            ).fetchone()
            if not staged:
                raise LookupError("Import preview not found. Select the file again.")
            if staged["result_json"]:
                return json.loads(staged["result_json"])
            if now - staged["created_at"] > DAY:
                raise ValueError("Import preview expired. Select the file again.")
            payload = json.loads(staged["payload_json"])
            questions = [
                dict(q) for q in (payload if isinstance(payload, list) else payload["questions"])
            ]
            if resolutions:
                for idx, item in enumerate(questions):
                    chosen = resolutions.get(str(idx))
                    if chosen:
                        item["dedup_action"] = chosen
            detailed = self._apply_import_detailed(
                conn,
                questions,
                staged["filename"],
                staged["target"],
                "import:" + token,
                now,
            )
            created = sum(1 for _, was_created, _ in detailed if was_created)
            variants_saved = sum(1 for _, _, kind in detailed if kind == "imported_variant")
            updated_mistakes = sum(1 for _, _, kind in detailed if kind == "updated_mistake")
            duplicates = sum(1 for _, _, kind in detailed if kind == "duplicate")
            result: dict[str, int] = {
                "created": created,
                "duplicates": duplicates,
                "total": len(detailed),
            }
            if variants_saved > 0:
                result["variants"] = variants_saved
            if staged["target"] == "mistakes" or updated_mistakes > 0:
                result.update(
                    imported=created,
                    updated_mistakes=updated_mistakes,
                )
            if isinstance(payload, dict) and payload.get("skipped_invalid"):
                result["skipped_invalid"] = payload["skipped_invalid"]
                result["total"] += payload["skipped_invalid"]
            conn.execute(
                "UPDATE practice_imports SET result_json=?, payload_json='[]' WHERE token=?",
                (json.dumps(result), token),
            )
        return result

    @staticmethod
    def _resolve_explicit_match(
        conn: sqlite3.Connection, target_id: int | None
    ) -> dict | None:
        if not target_id:
            return None
        row = conn.execute(
            """
            SELECT n.id, n.parent_entry_id, substr(n.question, 1, 120) AS question_preview,
                   n.correct_answer
            FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            WHERE n.id = ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,
            (int(target_id),),
        ).fetchone()
        if row is None:
            return None
        eid = int(row["id"])
        return {
            "entry_id": eid,
            "root_entry_id": int(row["parent_entry_id"])
            if row["parent_entry_id"] is not None
            else eid,
            "question_preview": str(row["question_preview"] or ""),
            "correct_answer": str(row["correct_answer"] or ""),
            "match_kind": "similar",
            "similarity": 1.0,
            "parameters_differ": False,
            "suggested_action": "save_as_variant",
        }

    @staticmethod
    def _apply_import(
        conn: sqlite3.Connection,
        questions: list[dict],
        filename: str,
        target: str,
        material_id: str,
        now: float,
    ) -> list[tuple[int, bool]]:
        return [
            (entry_id, created)
            for entry_id, created, _ in PracticeStore._apply_import_detailed(
                conn, questions, filename, target, material_id, now
            )
        ]

    @staticmethod
    def _apply_import_detailed(
        conn: sqlite3.Connection,
        questions: list[dict],
        filename: str,
        target: str,
        material_id: str,
        now: float,
    ) -> list[tuple[int, bool, str]]:
        # All practice-file imports share one durable origin namespace.
        # ``question_id`` is a content hash, so re-importing the same
        # question remains idempotent without tying ownership to an
        # ephemeral preview receipt or a synthetic chat session.
        target_mode: Literal["bank", "mistakes"] = (
            "mistakes" if target == "mistakes" else "bank"
        )
        outcomes: list[tuple[int, bool, str]] = []
        for idx, question in enumerate(questions):
            section_id = question.get("textbook_section_id") or textbook_section_from_legacy_tags(
                question["tags"]
            )
            requested_action = str(question.get("dedup_action") or "auto")
            explicit_id = question.get("dedup_target_id")
            live_matches = find_import_dedup_matches(conn, [question], target=target_mode)
            match = live_matches[0] if live_matches else None
            if explicit_id and (match is None or int(match["entry_id"]) != int(explicit_id)):
                explicit_match = PracticeStore._resolve_explicit_match(conn, int(explicit_id))
                if explicit_match is not None:
                    match = (
                        {**explicit_match, "suggested_action": match["suggested_action"]}
                        if match is not None
                        else explicit_match
                    )
            action = resolve_dedup_action(requested_action, match, target=target_mode)

            if action == "merge_mistake" and match is not None:
                entry_id, created = record_mistake_in_conn(
                    conn,
                    {
                        **question,
                        "origin_type": "external_import",
                        "origin_ref": "practice-import",
                        "source": "import",
                        "material_id": material_id,
                        "material_title": filename,
                        "textbook_section_id": section_id,
                        "force_merge_entry_id": int(match["entry_id"]),
                    },
                    now,
                )
                status = "imported" if created else "updated_mistake"
            elif action == "merge_existing" and match is not None:
                entry_id = int(match["entry_id"])
                created = False
                if section_id:
                    conn.execute(
                        "UPDATE notebook_entries SET textbook_section_id=? "
                        "WHERE id=? AND textbook_section_id IS NULL",
                        (section_id, entry_id),
                    )
                status = "duplicate"
            elif action == "save_as_variant" and match is not None:
                parent_id = int(match.get("root_entry_id") or match["entry_id"])
                if PracticeStore._resolve_explicit_match(conn, parent_id) is None:
                    parent_id = int(match["entry_id"])
                tier = str(question.get("variant_tier") or "basic")
                if target_mode == "mistakes":
                    entry_id, created = record_mistake_in_conn(
                        conn,
                        {
                            **question,
                            "origin_type": "external_import",
                            "origin_ref": "practice-import",
                            "source": "import",
                            "material_id": material_id,
                            "material_title": filename,
                            "textbook_section_id": section_id,
                            "parent_entry_id": parent_id,
                            "lineage_relation": "variant",
                            "variant_tier": tier,
                            "exclude_merge_ids": {parent_id, int(match["entry_id"])},
                        },
                        now,
                    )
                    status = "imported_variant" if created else "updated_mistake"
                else:
                    entry_id, created = PracticeStore._import_bank_question(
                        conn,
                        question,
                        filename,
                        material_id,
                        section_id,
                        now,
                        parent_entry_id=parent_id,
                        lineage_relation="variant",
                        variant_tier=tier,
                    )
                    status = "imported_variant" if created else "duplicate"
            else:
                force_standalone = requested_action == "save_new" and match is not None
                q_payload = dict(question)
                if force_standalone:
                    q_payload["question_id"] = (
                        f"{question['question_id']}:new:{int(now * 1000)}:{idx}"
                    )
                if target_mode == "mistakes":
                    entry_id, created = record_mistake_in_conn(
                        conn,
                        {
                            **q_payload,
                            "origin_type": "external_import",
                            "origin_ref": "practice-import",
                            "source": "import",
                            "material_id": material_id,
                            "material_title": filename,
                            "textbook_section_id": section_id,
                            "force_standalone": force_standalone,
                        },
                        now,
                    )
                    status = "imported" if created else "updated_mistake"
                else:
                    entry_id, created = PracticeStore._import_bank_question(
                        conn, q_payload, filename, material_id, section_id, now
                    )
                    status = "imported" if created else "duplicate"

            for tag in question["tags"]:
                conn.execute(
                    "INSERT OR IGNORE INTO notebook_categories(name, created_at) VALUES(?, ?)",
                    (tag, now),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO notebook_entry_categories(entry_id, category_id) SELECT ?, id FROM notebook_categories WHERE name=?",
                    (entry_id, tag),
                )
            outcomes.append((entry_id, created, status))
        return outcomes

    @staticmethod
    def _import_bank_question(
        conn: sqlite3.Connection,
        question: dict,
        filename: str,
        material_id: str,
        section_id: str | None,
        now: float,
        *,
        parent_entry_id: int | None = None,
        lineage_relation: str = "",
        variant_tier: str = "",
    ) -> tuple[int, bool]:
        digest = mistake_content_hash(
            question["question"], question.get("options") or {}, question["question_id"]
        )
        entry_cols = {row[1] for row in conn.execute("PRAGMA table_info(notebook_entries)")}
        has_lineage = "parent_entry_id" in entry_cols
        lineage_cols = (
            ", parent_entry_id, lineage_relation, variant_tier" if has_lineage else ""
        )
        lineage_vals = ", ?, ?, ?" if has_lineage else ""
        lineage_params = (
            (parent_entry_id, lineage_relation, variant_tier) if has_lineage else ()
        )
        cursor = conn.execute(
            f"""
                INSERT OR IGNORE INTO notebook_entries(
                    session_id, origin_type, origin_ref, question_id, question, question_type,
                    options_json, parts_json, correct_answer, explanation, difficulty, user_answer, source,
                    result, assessment_type, mistake_content_hash, created_at, updated_at,
                    material_title, material_id, textbook_section_id{lineage_cols})
                VALUES(NULL, 'external_import', 'practice-import', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'import', 'ungraded', 'quiz', ?, ?, ?, ?, ?, ?{lineage_vals})
            """,  # nosec B608
            (
                question["question_id"],
                question["question"],
                question["question_type"],
                json.dumps(question["options"], ensure_ascii=False),
                json.dumps(question.get("parts") or [], ensure_ascii=False),
                question["correct_answer"],
                question["explanation"],
                question["difficulty"],
                question["user_answer"],
                digest,
                now,
                now,
                filename,
                material_id,
                section_id,
                *lineage_params,
            ),
        )
        entry_id = conn.execute(
            """SELECT id FROM notebook_entries
                WHERE origin_type='external_import' AND origin_ref='practice-import'
                  AND question_id=? AND turn_id=''""",
            (question["question_id"],),
        ).fetchone()[0]
        if not cursor.rowcount and section_id:
            conn.execute(
                "UPDATE notebook_entries SET textbook_section_id=? "
                "WHERE id=? AND textbook_section_id IS NULL",
                (section_id, entry_id),
            )
        return entry_id, bool(cursor.rowcount)
