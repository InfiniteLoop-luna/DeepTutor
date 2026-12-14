"""Immutable papers opened from a learner's saved practice sets."""

from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid

from .answers import AnswerEvaluation, allows_multiple_selections, evaluate_answer
from .parts import public_parts, shared_stem
from .sets import PracticeSetStore
from .storage import PracticeStore


class PaperConflict(Exception):
    """A changed set or reused request key prevents opening the requested paper."""


class PracticePaperStore(PracticeStore):
    @staticmethod
    def _initialize(conn: sqlite3.Connection) -> None:
        # Only the paper owns its questions. Deleting either source must
        # leave the opened paper and its marking key intact.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_papers (
                id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL UNIQUE,
                set_id TEXT NOT NULL,
                set_version INTEGER NOT NULL,
                name TEXT NOT NULL,
                duration_minutes INTEGER,
                blueprint_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_paper_questions (
                paper_id TEXT NOT NULL REFERENCES practice_papers(id) ON DELETE CASCADE,
                entry_id INTEGER NOT NULL,
                position INTEGER NOT NULL,
                points REAL NOT NULL,
                question TEXT NOT NULL,
                question_type TEXT NOT NULL,
                options_json TEXT NOT NULL,
                correct_answer TEXT NOT NULL,
                explanation TEXT NOT NULL,
                PRIMARY KEY (paper_id, entry_id)
            )
        """)

        if "parts_json" not in {row[1] for row in conn.execute("PRAGMA table_info(practice_paper_questions)")}:
            conn.execute("ALTER TABLE practice_paper_questions ADD COLUMN parts_json TEXT NOT NULL DEFAULT '[]'")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_exams (
                id TEXT PRIMARY KEY REFERENCES practice_papers(id) ON DELETE CASCADE,
                duration_minutes INTEGER NOT NULL,
                started_at REAL NOT NULL,
                deadline_at REAL NOT NULL,
                submitted_at REAL,
                version INTEGER NOT NULL DEFAULT 0,
                answers_json TEXT NOT NULL DEFAULT '{}',
                report_json TEXT,
                error_causes_json TEXT NOT NULL
            )
        """)

    def open_paper(self, set_id: str, request_id: str, version: int) -> dict:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._initialize(conn)
            paper_id = self._open_snapshot(conn, set_id, request_id, version, exam=False)
            return self._public_paper(conn, paper_id)

    @staticmethod
    def _open_snapshot(
        conn: sqlite3.Connection, set_id: str, request_id: str, version: int, *, exam: bool
    ) -> str:
        """Freeze the template in the caller's transaction, including its mode on replay."""
        previous = conn.execute(
            """
            SELECT p.id, p.set_id, p.set_version, e.id IS NOT NULL AS exam
            FROM practice_papers p LEFT JOIN practice_exams e ON e.id = p.id
            WHERE p.request_id = ?
            """,
            (request_id,),
        ).fetchone()
        if previous:
            if (
                previous["set_id"] != set_id
                or previous["set_version"] != version
                or previous["exam"] != exam
            ):
                raise PaperConflict("Request already used to open another paper")
            return previous["id"]

        PracticeSetStore._initialize(conn)
        template = conn.execute("SELECT * FROM practice_sets WHERE id = ?", (set_id,)).fetchone()
        if template is None:
            raise LookupError("Practice set not found")
        if template["version"] != version:
            raise PaperConflict("Practice set has changed")
        paper_id = uuid.uuid4().hex
        conn.execute(
            """
            INSERT INTO practice_papers
                (id, request_id, set_id, set_version, name, duration_minutes, blueprint_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                paper_id,
                request_id,
                set_id,
                version,
                template["name"],
                template["duration_minutes"],
                template["blueprint_json"],
                time.time(),
            ),
        )
        copied = conn.execute(
            """
            INSERT INTO practice_paper_questions
                (paper_id, entry_id, position, points, question, question_type,
                 options_json, correct_answer, explanation, parts_json)
            SELECT ?, i.entry_id, i.position, i.points, n.question, COALESCE(n.question_type, ''),
                   COALESCE(n.options_json, '{}'), COALESCE(n.correct_answer, ''), COALESCE(n.explanation, ''), n.parts_json
            FROM practice_set_items i
            JOIN notebook_entries n ON n.id = i.entry_id
            LEFT JOIN sessions s ON s.id = n.session_id
            WHERE i.set_id = ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,
            (paper_id, set_id),
        )
        if not copied.rowcount:
            raise PaperConflict("Practice set has no available questions")
        return paper_id

    @staticmethod
    def _public_paper(conn: sqlite3.Connection, paper_id: str, *, exam: bool = False) -> dict:
        paper = conn.execute(
            """
            SELECT id, set_id, name, duration_minutes, blueprint_json FROM practice_papers p
            WHERE p.id = ? AND EXISTS(SELECT 1 FROM practice_exams e WHERE e.id = p.id) = ?
            """,
            (paper_id, exam),
        ).fetchone()
        if paper is None:
            raise LookupError("Practice paper not found")
        questions = conn.execute(
            """
            SELECT entry_id, points, question, question_type, options_json, correct_answer, parts_json
            FROM practice_paper_questions WHERE paper_id = ? ORDER BY position
            """,
            (paper_id,),
        )
        result = dict(paper)
        result["blueprint"] = json.loads(result.pop("blueprint_json"))
        items = []
        for row in questions:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            if parts := json.loads(item.pop("parts_json")):
                item["shared_stem"] = shared_stem(item["question"], parts)
                item["parts"] = public_parts(parts, item["points"])
            item["multiple_select"] = allows_multiple_selections(
                item["question_type"], item["options"], item.pop("correct_answer")
            )
            items.append(item)
        result["items"] = items
        return result

    def get_paper(self, paper_id: str) -> dict:
        with self.connect() as conn:
            self._initialize(conn)
            return self._public_paper(conn, paper_id)

    def list_papers(self, limit: int, offset: int) -> dict:
        with self.connect() as conn:
            self._initialize(conn)
            conn.execute("BEGIN")
            total = conn.execute("""
                SELECT COUNT(*) FROM practice_papers p
                WHERE NOT EXISTS(SELECT 1 FROM practice_exams e WHERE e.id = p.id)
            """).fetchone()[0]
            rows = conn.execute(
                """
                SELECT p.id, p.set_id, p.name, p.created_at,
                    (SELECT COUNT(*) FROM practice_paper_questions q WHERE q.paper_id = p.id) AS question_count
                FROM practice_papers p
                WHERE NOT EXISTS(SELECT 1 FROM practice_exams e WHERE e.id = p.id)
                ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
            return {"total": total, "items": [dict(row) for row in rows]}

    def check(self, paper_id: str, entry_id: int, answer: str) -> dict:
        with self.connect() as conn:
            self._initialize(conn)
            question = conn.execute(
                """
                SELECT points, question_type, options_json, correct_answer, explanation, parts_json
                FROM practice_paper_questions q WHERE paper_id = ? AND entry_id = ?
                AND NOT EXISTS(SELECT 1 FROM practice_exams e WHERE e.id = q.paper_id)
                """,
                (paper_id, entry_id),
            ).fetchone()
        if question is None:
            raise LookupError("Question not found in this paper")
        return self._score(question, evaluate_answer(dict(question), answer))

    @staticmethod
    def _score(question: sqlite3.Row, evaluation: AnswerEvaluation) -> dict:
        points = question["points"]
        earned_points = None
        if evaluation.verdict == "correct":
            earned_points = points
        elif evaluation.verdict == "incorrect":
            earned_points = 0
        elif evaluation.verdict == "partial":
            earned_points = (
                math.fsum(p["earned_points"] for p in evaluation.part_results)
                if evaluation.part_results else points * (evaluation.matched_blanks / evaluation.total_blanks)
            )
        return {
            **({"part_results": list(evaluation.part_results)} if evaluation.part_results else {}),
            "verdict": evaluation.verdict,
            "matched_blanks": evaluation.matched_blanks,
            "total_blanks": evaluation.total_blanks,
            "points": points,
            "earned_points": earned_points,
            "correct_answer": question["correct_answer"],
            "explanation": question["explanation"],
        }
