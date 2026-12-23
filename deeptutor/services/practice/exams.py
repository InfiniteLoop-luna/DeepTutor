"""Timed attempts backed by a private, immutable practice paper."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import time

from deeptutor.core.assessment import normalize_error_causes

from .answers import AnswerEvaluation, evaluate_answer
from .papers import PaperConflict, PracticePaperStore
from .parts import decode_answers

_MAX_EXAM_IMAGE_BYTES = 32 * 1024 * 1024


class PracticeExamStore(PracticePaperStore):
    @contextmanager
    def _transaction(self):
        # Even reading a timed-out attempt can submit it. Take the lock before
        # checking the clock, so a queued write cannot use a stale timestamp.
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._initialize(conn)
            yield conn

    def start(
        self, set_id: str, version: int, request_id: str, duration_minutes: int | None = None
    ) -> dict:
        with self._transaction() as conn:
            # Register the exam before the new snapshot can be seen by ordinary paper readers.
            exam_id = self._open_snapshot(conn, set_id, request_id, version, exam=True)
            timing = conn.execute(
                """
                SELECT p.duration_minutes AS suggested, e.duration_minutes AS actual
                FROM practice_papers p LEFT JOIN practice_exams e ON e.id = p.id
                WHERE p.id = ?
                """,
                (exam_id,),
            ).fetchone()
            minutes = (
                duration_minutes if duration_minutes is not None else timing["suggested"] or 45
            )
            if not 1 <= minutes <= 2**63 - 1:
                raise ValueError("Invalid exam duration")
            if timing["actual"] is None:
                causes = {
                    str(row["entry_id"]): normalize_error_causes(
                        json.loads(row["error_causes_json"])
                    )
                    for row in conn.execute(
                        """
                        SELECT q.entry_id, n.error_causes_json
                        FROM practice_paper_questions q JOIN notebook_entries n ON n.id = q.entry_id
                        WHERE q.paper_id = ?
                        """,
                        (exam_id,),
                    )
                }
                now = time.time()
                conn.execute(
                    """
                    INSERT INTO practice_exams
                        (id, duration_minutes, started_at, deadline_at, error_causes_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (exam_id, minutes, now, now + minutes * 60, json.dumps(causes)),
                )
            elif timing["actual"] != minutes:
                raise PaperConflict("Request already used with another duration")
            return self._attempt(conn, exam_id)

    def get(self, exam_id: str) -> dict:
        with self._transaction() as conn:
            return self._attempt(conn, exam_id)

    def save(self, exam_id: str, version: int, answers: list[dict]) -> dict:
        with self._transaction() as conn:
            return self._attempt(conn, exam_id, version, answers)

    def submit(self, exam_id: str, version: int, answers: list[dict]) -> dict:
        with self._transaction() as conn:
            return self._attempt(conn, exam_id, version, answers, submit=True)

    def _attempt(
        self,
        conn: sqlite3.Connection,
        exam_id: str,
        version: int | None = None,
        answers: list[dict] | None = None,
        *,
        submit: bool = False,
    ) -> dict:
        exam = conn.execute("SELECT * FROM practice_exams WHERE id = ?", (exam_id,)).fetchone()
        if exam is None:
            raise LookupError("Exam not found")
        now = time.time()
        paper = self._public_paper(conn, exam_id, exam=True)
        drafts = json.loads(exam["answers_json"])
        report = json.loads(exam["report_json"] or "{}")
        submitted_at = exam["submitted_at"]
        revision = exam["version"]
        if submitted_at is None:
            if now >= exam["deadline_at"]:
                # Ignore every part of the incoming patch, even on a submit retry.
                submitted_at = exam["deadline_at"]
            elif answers is not None:
                if version != revision:
                    raise PaperConflict("Exam answers changed. Reload before editing.")
                self._patch(drafts, answers, paper["items"])
                if submit:
                    submitted_at = now
                elif answers:
                    conn.execute(
                        "UPDATE practice_exams SET answers_json = ?, version = version + 1 WHERE id = ?",
                        (json.dumps(drafts, ensure_ascii=False), exam_id),
                    )
                    revision += 1
            if submitted_at is not None:
                report = self._finalize(conn, exam, drafts, submitted_at)
                revision += 1

        for item in paper["items"]:
            key = str(item["entry_id"])
            item.update(drafts.get(key, {"answer": "", "flagged": False, "answer_images": []}))
            item["result"] = report.get(key)
        return {
            "id": exam_id,
            "set_id": paper["set_id"],
            "name": paper["name"],
            "duration_minutes": exam["duration_minutes"],
            "started_at": exam["started_at"],
            "deadline_at": exam["deadline_at"],
            "server_now": now,
            "submitted_at": submitted_at,
            "version": revision,
            "items": paper["items"],
        }

    @staticmethod
    def _patch(drafts: dict, answers: list[dict], items: list[dict]) -> None:
        valid = {item["entry_id"]: item for item in items}
        for patch in answers:
            entry_id = patch["entry_id"]
            if entry_id not in valid:
                raise ValueError("Invalid or duplicate exam question")
            item = valid.pop(entry_id)
            if item.get("parts") and "answer" in patch:
                decode_answers(patch["answer"], len(item["parts"]))
            draft = drafts.setdefault(
                str(entry_id), {"answer": "", "flagged": False, "answer_images": []}
            )
            for field in draft:
                if field in patch:
                    draft[field] = patch[field]

        # Count the merged attempt, including images saved in previous requests.
        # The API already validated the base64. Avoid decoding all images again.
        image_bytes = 0
        for draft in drafts.values():
            for image in draft["answer_images"]:
                encoded = image["base64"]
                padding = 2 if encoded.endswith("==") else int(encoded.endswith("="))
                image_bytes += len(encoded) // 4 * 3 - padding
                if image_bytes > _MAX_EXAM_IMAGE_BYTES:
                    raise ValueError("All answer images in this exam must total at most 32 MiB")

    def _finalize(
        self, conn: sqlite3.Connection, exam: sqlite3.Row, drafts: dict, submitted_at: float
    ) -> dict:
        causes = json.loads(exam["error_causes_json"])
        report = {}
        questions = conn.execute(
            """
            SELECT entry_id, points, question_type, options_json, correct_answer, explanation, parts_json
            FROM practice_paper_questions WHERE paper_id = ?
            """,
            (exam["id"],),
        )
        for question in questions:
            key = str(question["entry_id"])
            draft = drafts.get(key, {})
            answer = draft.get("answer", "")
            if draft.get("answer_images"):
                evaluation = AnswerEvaluation(None)
            elif not answer.strip() and question["question_type"] != "multipart":
                evaluation = AnswerEvaluation("incorrect")
            else:
                evaluation = evaluate_answer(dict(question), answer)
            result = self._score(question, evaluation)
            result["error_causes"] = (
                causes.get(key, []) if evaluation.verdict in ("incorrect", "partial") else []
            )
            report[key] = result
        conn.execute(
            """
            UPDATE practice_exams SET submitted_at = ?, answers_json = ?, report_json = ?,
                version = version + 1 WHERE id = ?
            """,
            (
                submitted_at,
                json.dumps(drafts, ensure_ascii=False),
                json.dumps(report, ensure_ascii=False),
                exam["id"],
            ),
        )
        return report

    def history(self, limit: int, offset: int) -> dict:
        with self._transaction() as conn:
            now = time.time()
            total = conn.execute("SELECT COUNT(*) FROM practice_exams").fetchone()[0]
            rows = conn.execute(
                """
                SELECT e.id, p.name, e.started_at, e.deadline_at, e.submitted_at,
                    (SELECT COUNT(*) FROM practice_paper_questions q WHERE q.paper_id = e.id)
                        AS question_count
                FROM practice_exams e JOIN practice_papers p ON e.id = p.id
                ORDER BY e.started_at DESC, e.id DESC LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
            items = [dict(row) for row in rows]
            for item in items:
                if item["submitted_at"] is None and now >= item["deadline_at"]:
                    exam = conn.execute(
                        "SELECT * FROM practice_exams WHERE id = ?", (item["id"],)
                    ).fetchone()
                    item["submitted_at"] = item["deadline_at"]
                    self._finalize(
                        conn, exam, json.loads(exam["answers_json"]), item["submitted_at"]
                    )
            return {"total": total, "items": items}
