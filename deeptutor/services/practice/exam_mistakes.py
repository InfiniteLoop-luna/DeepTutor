"""Explicitly schedule missed exam questions without rewriting the original answer."""

from __future__ import annotations

import json
import time

from deeptutor.core.assessment import normalize_error_causes

from .exams import PracticeExamStore
from .papers import PaperConflict


def add_exam_mistakes(store: PracticeExamStore, exam_id: str, entry_ids: list[int]) -> dict:
    selected = set(entry_ids)
    added = 0
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        store._initialize(conn)
        exam = conn.execute(
            "SELECT report_json FROM practice_exams WHERE id=?", (exam_id,)
        ).fetchone()
        if exam is None:
            raise LookupError("Exam not found")
        if exam["report_json"] is None:
            raise PaperConflict("Submit the exam before adding mistakes")
        report = json.loads(exam["report_json"])
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_exam_mistakes (
                exam_id TEXT NOT NULL REFERENCES practice_exams(id) ON DELETE CASCADE,
                entry_id INTEGER NOT NULL,
                PRIMARY KEY (exam_id, entry_id)
            )
        """)
        # A snapshot can outlive both the set and its source. Never transfer a
        # diagnosis to another revision of the question or to an archived session.
        rows = conn.execute(
            """
            SELECT n.id, n.error_causes_json, n.unreviewed_version
            FROM practice_paper_questions q JOIN notebook_entries n ON n.id=q.entry_id
            LEFT JOIN sessions s ON s.id=n.session_id
            WHERE q.paper_id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
                AND n.question=q.question AND COALESCE(n.question_type, '')=q.question_type
                AND COALESCE(n.options_json, '{}')=q.options_json
                AND n.parts_json=q.parts_json
                AND COALESCE(n.correct_answer, '')=q.correct_answer
                AND COALESCE(n.explanation, '')=q.explanation
            """,
            (exam_id,),
        ).fetchall()
        now = time.time()
        for row in rows:
            entry_id = row["id"]
            result = report[str(entry_id)]
            if entry_id not in selected or result["verdict"] not in ("incorrect", "partial"):
                continue
            if not conn.execute(
                "INSERT OR IGNORE INTO practice_exam_mistakes VALUES (?, ?)", (exam_id, entry_id)
            ).rowcount:
                continue
            causes = normalize_error_causes(json.loads(row["error_causes_json"]))
            exam_causes = normalize_error_causes(result["error_causes"])
            merged = normalize_error_causes(causes + exam_causes)
            prev_state = conn.execute(
                "SELECT is_mistake FROM practice_review_state WHERE entry_id=?", (entry_id,)
            ).fetchone()
            was_mistake = bool(prev_state and prev_state["is_mistake"])
            conn.execute(
                """UPDATE notebook_entries SET resolved=0,
                    error_causes_json=COALESCE(?, error_causes_json) WHERE id=?""",
                (json.dumps(merged) if merged != causes else None, entry_id),
            )
            # Import is not a review. Preserve the original result, event count,
            # ease and lapse history, but make the question due immediately.
            conn.execute(
                """
                INSERT INTO practice_review_state(
                    entry_id, first_wrong_at, due_at, version, first_error_causes_json, due_reason
                )
                VALUES (?, ?, ?, ?, ?, 'exam')
                ON CONFLICT(entry_id) DO UPDATE SET
                    first_wrong_at=CASE WHEN is_mistake=0 THEN excluded.first_wrong_at
                                        ELSE first_wrong_at END,
                    first_error_causes_json=CASE
                        WHEN is_mistake=0 OR first_error_causes_json=''
                        THEN excluded.first_error_causes_json
                        ELSE first_error_causes_json
                    END,
                    is_mistake=1, due_at=MIN(due_at, excluded.due_at),
                    interval_days=1, streak=0, version=version+1, due_reason='exam'
                """,
                (entry_id, now, now, row["unreviewed_version"] + 1, json.dumps(exam_causes or merged)),
            )
            if was_mistake:
                conn.execute(
                    """INSERT INTO practice_mistake_events(
                        entry_id, occurred_at, source_kind, error_causes_json
                    ) VALUES (?, ?, 'exam', ?)""",
                    (entry_id, now, json.dumps(exam_causes or causes)),
                )
            added += 1
    return {"added": added, "skipped": len(selected) - added}
