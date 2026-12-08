"""Transactional review history and import staging in the user's notebook DB."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Literal
import unicodedata
import uuid

from deeptutor.core.assessment import ERROR_CAUSES, normalize_error_causes

from .curriculum import textbook_descendant_prefixes, textbook_section_from_legacy_tags
from .scheduler import DAY, Rating, day_bounds, schedule

# Legacy correct or manually mastered questions start with a three-day interval.
# Once reviewed, the saved adaptive schedule is authoritative.
_DUE_AT_SQL = """(CASE WHEN (n.resolved=1 OR n.is_correct=1)
    AND COALESCE(r.review_count, 0)=0 THEN n.updated_at + 259200
    ELSE COALESCE(r.due_at, n.created_at) END)"""


class ReviewConflict(ValueError):
    """A different tab or source changed this question since it was opened."""


def initialize_practice(conn: sqlite3.Connection) -> None:
    from .pdf_import import initialize_pdf_imports

    initialize_pdf_imports(conn)
    if "mistake_content_hash" not in {
        row[1] for row in conn.execute("PRAGMA table_info(notebook_entries)")
    }:
        conn.execute("ALTER TABLE notebook_entries ADD COLUMN mistake_content_hash TEXT")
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
        CREATE TRIGGER IF NOT EXISTS practice_capture_insert
        AFTER INSERT ON notebook_entries
        WHEN NEW.is_correct = 0 AND COALESCE(NEW.result, '') != 'ungraded'
        BEGIN
            INSERT INTO practice_review_state(entry_id, first_wrong_at, due_at)
            SELECT NEW.id, NEW.created_at, NEW.created_at + 86400
            WHERE NOT EXISTS(SELECT 1 FROM practice_review_state WHERE entry_id=NEW.id);
        END;
        CREATE TRIGGER IF NOT EXISTS practice_invalidate_question
        AFTER UPDATE OF question, options_json, correct_answer ON notebook_entries
        WHEN OLD.question != NEW.question OR OLD.options_json != NEW.options_json OR OLD.correct_answer != NEW.correct_answer
        BEGIN
            UPDATE practice_review_state SET version=version+1 WHERE entry_id=NEW.id;
        END;
        DROP TRIGGER IF EXISTS practice_capture_update;
        CREATE TRIGGER practice_capture_update
        AFTER UPDATE OF is_correct, result ON notebook_entries
        WHEN NEW.is_correct = 0 AND COALESCE(NEW.result, '') != 'ungraded'
        BEGIN
            INSERT INTO practice_review_state(entry_id, first_wrong_at, due_at)
            SELECT NEW.id, NEW.updated_at, NEW.updated_at + 86400
            WHERE NOT EXISTS(SELECT 1 FROM practice_review_state WHERE entry_id=NEW.id);
            UPDATE practice_review_state SET
                first_wrong_at = CASE WHEN is_mistake=0 THEN NEW.updated_at ELSE first_wrong_at END,
                is_mistake = 1,
                due_at = NEW.updated_at + 86400, interval_days = 1, streak = 0,
                version = version + 1
            WHERE entry_id = NEW.id AND (OLD.is_correct = 1 OR OLD.result = 'ungraded');
        END;
    """)
    if not existing:
        # Additive migration: original IDs, answers, timestamps and categories stay intact.
        conn.execute("""
            INSERT OR IGNORE INTO practice_review_state(entry_id, first_wrong_at, due_at)
            SELECT id, created_at, created_at + 86400 FROM notebook_entries
            WHERE is_correct = 0 AND COALESCE(result, '') != 'ungraded'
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


_PDF_IMPORT_PATH = r"/api/question-notebook/practice/pdf-imports/[\w-]+"
_PDF_EXCERPT_IMAGE = re.compile(r"!\[[^\]\n]*\]\(" + _PDF_IMPORT_PATH + r"/excerpt/[\d/]+(?:\?[^)]*)?\)")
_FIGURE_IMAGE = re.compile(r"!\[Question figure\]\(" + _PDF_IMPORT_PATH + r"/crop/[\d/]+(?:\?[^)]*)?\)")


def mistake_content_hash(question: str, options: dict, question_id: str = "") -> str:
    """Identify a problem independently of the answer, grading and import URL."""

    def normalized(text: str) -> str:
        return " ".join(unicodedata.normalize("NFC", str(text)).split())

    stem = normalized(_FIGURE_IMAGE.sub("", _PDF_EXCERPT_IMAGE.sub("", question)))
    # For an image-only PDF excerpt the importer supplies a digest-based ID.
    identity = (
        stem or question_id or question,
        {normalized(key).upper(): normalized(value) for key, value in options.items()},
    )
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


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
    existing = conn.execute(
        """SELECT n.id, n.question, n.error_causes_json, r.is_mistake, r.version, r.lapses,
                  (n.origin_type=:origin AND n.origin_ref=:ref
                   AND n.turn_id=:turn AND n.question_id=:qid) AS same_origin
           FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
           LEFT JOIN practice_review_state r ON r.entry_id=n.id
           WHERE (n.mistake_content_hash=:digest OR (n.origin_type=:origin AND n.origin_ref=:ref
                   AND n.turn_id=:turn AND n.question_id=:qid)) AND s.deleted_at IS NULL
           ORDER BY same_origin DESC, n.updated_at DESC, n.id DESC LIMIT 1""",
        {
            "digest": digest,
            "origin": item["origin_type"],
            "ref": item["origin_ref"],
            "turn": item.get("turn_id") or "",
            "qid": item["question_id"],
        },
    ).fetchone()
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
        cursor = conn.execute(
            """
            INSERT INTO notebook_entries(
                session_id, origin_type, origin_ref, turn_id, question_id, question,
                question_type, options_json, correct_answer, explanation, difficulty,
                user_answer, user_answer_images_json, ai_judgment, error_causes_json,
                source, material_id, material_title, textbook_section_id, result,
                assessment_type, mistake_content_hash, created_at, updated_at)
            VALUES(:session, :origin_type, :origin_ref, :turn, :qid, :question,
                :kind, :options, :answer, :explanation, :difficulty,
                :user_answer, :images, :judgment, :causes,
                :source, :material, :title, :section, :result, 'quiz', :digest, :now, :now)
            """,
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
                "difficulty": item.get("difficulty") or "",
                "source": item["source"],
                "material": item.get("material_id") or "",
                "title": item.get("material_title") or "",
                "digest": digest,
            },
        )
        # practice_capture_insert enrolls the first mistake for tomorrow.
        return cursor.lastrowid, True

    entry_id = existing["id"]
    previous_causes = json.loads(existing["error_causes_json"])
    fields["causes"] = json.dumps(normalize_error_causes([*previous_causes, *causes]))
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
    conn.execute(
        """UPDATE practice_review_state SET is_mistake=1,
               first_wrong_at=CASE WHEN ? THEN first_wrong_at ELSE ? END,
               due_at=?, interval_days=1, streak=0, lapses=?, version=?
           WHERE entry_id=?""",
        (
            existing["is_mistake"] or 0,
            now,
            now + DAY,
            (existing["lapses"] or 0) + (existing["is_mistake"] or 0),
            (existing["version"] or 0) + 1,
            entry_id,
        ),
    )
    return entry_id, False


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

    def overview(self, timezone: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        start, end = day_bounds(timezone, now)
        with self.connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                    COALESCE(SUM(r.is_mistake = 1), 0) AS mistakes,
                    COALESCE(SUM({_DUE_AT_SQL} <= ?), 0) AS due,
                    COALESCE(SUM({_DUE_AT_SQL} <= ?), 0) AS overdue,
                    COALESCE(SUM({_DUE_AT_SQL} <= ? AND COALESCE(r.lapses, 0) >= 2), 0) AS stubborn_due,
                    MIN({_DUE_AT_SQL}) AS next_due_at
                FROM notebook_entries n LEFT JOIN sessions s ON s.id = n.session_id
                LEFT JOIN practice_review_state r ON r.entry_id = n.id WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,  # nosec B608 - fixed scope SQL; values bound
                [now, start, now],
            ).fetchone()  # nosec B608 - bound scope values
            completed = conn.execute(
                """
                SELECT COUNT(DISTINCT e.entry_id) FROM practice_review_events e
                JOIN notebook_entries n ON n.id = e.entry_id LEFT JOIN sessions s ON s.id = n.session_id
                WHERE e.reviewed_at >= ? AND e.reviewed_at < ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,  # nosec B608 - fixed scope SQL; values bound
                [start, end],
            ).fetchone()[0]  # nosec B608
        return {**dict(row), "reviewed_today": completed, "day_end": end, "timezone": timezone}

    def analytics(
        self,
        timezone: str,
        days: int = 30,
        now: float | None = None,
    ) -> dict:
        from .analytics import analytics

        with self.connect() as conn:
            return analytics(conn, timezone, days, time.time() if now is None else now)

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
        now = time.time() if now is None else now
        day_bounds(timezone, now)
        scope = "(n.session_id IS NULL OR s.deleted_at IS NULL)"
        params: list[int | str] = []
        if category_id is not None:
            scope += " AND EXISTS(SELECT 1 FROM notebook_entry_categories c WHERE c.entry_id=n.id AND c.category_id=?)"
            params.append(category_id)
        clean_section = (textbook_section_id or "").strip()
        if clean_section:
            prefixes = textbook_descendant_prefixes(clean_section)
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
        order_sql = (
            f"COALESCE(r.lapses, 0) DESC, {_DUE_AT_SQL} ASC, n.id ASC"
            if priority == "stubborn"
            else f"{_DUE_AT_SQL}, n.id"
        )
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT n.id FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
                LEFT JOIN practice_review_state r ON r.entry_id=n.id
                WHERE {_DUE_AT_SQL} <= ? AND {scope}
                ORDER BY {order_sql} LIMIT ?
            """,  # nosec B608 - fixed scope SQL; values bound
                [now, *params, limit],
            ).fetchall()  # nosec B608
        return [row["id"] for row in rows]

    def state(self, entry_id: int) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM practice_review_state WHERE entry_id=?", (entry_id,)
            ).fetchone()
        return (
            dict(row)
            if row
            else {
                "entry_id": entry_id,
                "is_mistake": 0,
                "version": 0,
                "review_count": 0,
                "interval_days": 1,
                "due_at": None,
            }
        )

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
            state = dict(row) if row else {"version": 0}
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

            next_state = schedule(state, rating, now)
            mistake = bool(state.get("is_mistake")) or rating == "again" or verdict == "partial"
            conn.execute(
                """
                INSERT INTO practice_review_state(entry_id, is_mistake, first_wrong_at, due_at,
                    interval_days, ease, streak, lapses, review_count, last_review_at, version)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET is_mistake=excluded.is_mistake, due_at=excluded.due_at,
                    first_wrong_at=CASE WHEN practice_review_state.is_mistake=0 AND excluded.is_mistake=1
                        THEN excluded.first_wrong_at ELSE practice_review_state.first_wrong_at END,
                    interval_days=excluded.interval_days, ease=excluded.ease, streak=excluded.streak,
                    lapses=excluded.lapses, review_count=excluded.review_count,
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
                ),
            )
            if rating == "again":
                conn.execute("UPDATE notebook_entries SET resolved=0 WHERE id=?", (entry_id,))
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

            unmastered_variants: list[dict] = []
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
                    ORDER BY n.created_at ASC, n.id ASC
                    """,
                    (entry_id,),
                ).fetchall()
                for vrow in variant_rows:
                    v_last = str(vrow["last_rating"] or "")
                    v_mastered = v_last in {"good", "easy"} or (
                        bool(vrow["is_correct"]) and str(vrow["result"] or "") == "correct"
                    )
                    if not v_mastered:
                        unmastered_variants.append(
                            {
                                "id": int(vrow["id"]),
                                "variant_tier": str(vrow["variant_tier"] or ""),
                                "difficulty": str(vrow["difficulty"] or ""),
                                "question_preview": " ".join(
                                    str(vrow["question_preview"] or "").split()
                                ),
                            }
                        )

            outcome = {
                **next_state,
                "entry_id": entry_id,
                "is_mistake": mistake,
                "correct": correct,
                "verdict": verdict or ("self_report" if self_report else ""),
                "rating": rating,
                "self_report": self_report,
                "hints_used": clean_hints,
                "mastered": rating in {"good", "easy"},
                "unmastered_variants": unmastered_variants,
            }
            conn.execute(
                """
                INSERT INTO practice_review_events(
                    request_id, entry_id, rating, answer, reviewed_at, outcome_json,
                    hints_used, verdict, ai_judgment, answer_images_json, error_causes_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ),
            )
        return outcome

    def stage_import(self, filename: str, target: str, questions: list[dict]) -> str:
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
                    json.dumps({"questions": questions}, ensure_ascii=False),
                    now,
                ),
            )
        return token

    def commit_import(self, token: str) -> dict:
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
            questions = payload if isinstance(payload, list) else payload["questions"]
            outcomes = self._apply_import(
                conn,
                questions,
                staged["filename"],
                staged["target"],
                "import:" + token,
                now,
            )
            created = sum(created for _, created in outcomes)
            skipped = len(outcomes) - created
            result = {"created": created, "duplicates": skipped, "total": created + skipped}
            if staged["target"] == "mistakes":
                result.update(imported=created, updated_mistakes=skipped, duplicates=0)
            conn.execute(
                "UPDATE practice_imports SET result_json=?, payload_json='[]' WHERE token=?",
                (json.dumps(result), token),
            )
        return result

    @staticmethod
    def _apply_import(
        conn: sqlite3.Connection,
        questions: list[dict],
        filename: str,
        target: str,
        material_id: str,
        now: float,
    ) -> list[tuple[int, bool]]:
        # All practice-file imports share one durable origin namespace.
        # ``question_id`` is a content hash, so re-importing the same
        # question remains idempotent without tying ownership to an
        # ephemeral preview receipt or a synthetic chat session.
        outcomes = []
        for question in questions:
            section_id = question.get("textbook_section_id") or textbook_section_from_legacy_tags(
                question["tags"]
            )
            if target == "mistakes":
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
                    },
                    now,
                )
            else:
                entry_id, created = PracticeStore._import_bank_question(
                    conn, question, filename, material_id, section_id, now
                )
            for tag in question["tags"]:
                conn.execute(
                    "INSERT OR IGNORE INTO notebook_categories(name, created_at) VALUES(?, ?)",
                    (tag, now),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO notebook_entry_categories(entry_id, category_id) SELECT ?, id FROM notebook_categories WHERE name=?",
                    (entry_id, tag),
                )
            outcomes.append((entry_id, created))
        return outcomes

    @staticmethod
    def _import_bank_question(
        conn: sqlite3.Connection,
        question: dict,
        filename: str,
        material_id: str,
        section_id: str | None,
        now: float,
    ) -> tuple[int, bool]:
        cursor = conn.execute(
            """
                INSERT OR IGNORE INTO notebook_entries(
                    session_id, origin_type, origin_ref, question_id, question, question_type,
                    options_json, correct_answer, explanation, difficulty, user_answer, source,
                    result, assessment_type, created_at, updated_at, material_title,
                    material_id, textbook_section_id)
                VALUES(NULL, 'external_import', 'practice-import', ?, ?, ?, ?, ?, ?, ?, ?, 'import', 'ungraded', 'quiz', ?, ?, ?, ?, ?)
            """,
            (
                question["question_id"],
                question["question"],
                question["question_type"],
                json.dumps(question["options"], ensure_ascii=False),
                question["correct_answer"],
                question["explanation"],
                question["difficulty"],
                question["user_answer"],
                now,
                now,
                filename,
                material_id,
                section_id,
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
