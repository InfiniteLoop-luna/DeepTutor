"""Acceptance tests for Learning Analytics 2.0: curriculum heatmap, 30d error-cause trends, and stubborn Top 10."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

FastAPI = pytest.importorskip("fastapi").FastAPI
TestClient = pytest.importorskip("fastapi.testclient").TestClient

practice_router = importlib.import_module("deeptutor.api.routers.practice").router
notebook_router = importlib.import_module("deeptutor.api.routers.question_notebook").router

from deeptutor.services.practice.analytics import analytics
from deeptutor.services.practice.storage import PracticeStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

PRAC_PREFIX = "/api/question-notebook/practice"
NB_PREFIX = "/api/question-notebook"


def test_learning_analytics_v2_heatmap_coverage_event_date_trends_and_stubborn_top10(
    tmp_path: Path, monkeypatch
):
    db_path = tmp_path / "analytics_v2.db"
    store = SQLiteSessionStore(db_path=db_path)
    practice = PracticeStore(db_path)

    now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc).timestamp()
    day = 86400.0

    session = asyncio.run(store.create_session(title="Analytics Seed"))
    asyncio.run(
        store.upsert_notebook_entries(
            session["id"],
            [
                # 1. Single-attempt correct on b1-2.2 (基本不等式) -> first_attempt = True
                {
                    "turn_id": "t1",
                    "question_id": "q-correct-1",
                    "question": "基本不等式第一题",
                    "correct_answer": "4",
                    "user_answer": "4",
                    "is_correct": True,
                    "textbook_section_id": "b1-2.2",
                },
                # 2. 2-attempt improved on b1-2.2 -> attempt #1 was False!
                {
                    "turn_id": "t1",
                    "question_id": "q-improved-2",
                    "question": "基本不等式第二题",
                    "correct_answer": "2",
                    "user_answer": "2",
                    "is_correct": True,
                    "attempt_count": 2,
                    "textbook_section_id": "b1-2.2",
                },
                # 3. Old mistake (45 days ago -> outside 30d window) with concept_confusion,
                #    then failed review 4 days ago with calculation_slip, and lapses=4 -> Stubborn Top 10!
                {
                    "turn_id": "t1",
                    "question_id": "q-stubborn-4",
                    "question": "导数单调区间顽固题",
                    "question_type": "short_answer",
                    "correct_answer": "(0, +inf)",
                    "user_answer": "(-inf, +inf)",
                    "is_correct": False,
                    "error_causes": ["concept_confusion"],
                    "textbook_section_id": "x2-5.3",
                },
                # 4. Mistake with lapses=2 (should NOT appear in Stubborn Top 10 which requires lapses >= 3)
                {
                    "turn_id": "t1",
                    "question_id": "q-lapses-2",
                    "question": "遗忘两次还不满三次的题",
                    "correct_answer": "A",
                    "user_answer": "B",
                    "is_correct": False,
                    "error_causes": ["careless_reading"],
                    "textbook_section_id": "b1-2.2",
                },
                # 5. Legacy overwritten >=3 attempts -> excluded from first-attempt accuracy denominator
                {
                    "turn_id": "t1",
                    "question_id": "q-legacy-3",
                    "question": "早期三次覆盖作答记录",
                    "correct_answer": "1",
                    "user_answer": "1",
                    "is_correct": True,
                    "attempt_count": 3,
                    "textbook_section_id": "b1-2.2",
                },
            ],
        )
    )
    # Mark q-improved-2 score_trend='improved' and q-legacy-3 score_trend='unchanged',
    # plus add 1 ungraded unattempted bank entry and 1 ungraded bank entry with a first review event.
    items = {
        item["question_id"]: int(item["id"])
        for item in asyncio.run(store.list_notebook_entries())["items"]
    }
    with practice.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET score_trend='improved', attempt_count=2 WHERE id=?",
            (items["q-improved-2"],),
        )
        conn.execute(
            "UPDATE notebook_entries SET score_trend='unchanged', attempt_count=3 WHERE id=?",
            (items["q-legacy-3"],),
        )
        # Insert 2 initially-ungraded bank imports (1 unattempted, 1 practiced once right).
        cur_unattempted = conn.execute(
            """
            INSERT INTO notebook_entries(
                session_id, origin_type, origin_ref, turn_id, question_id,
                question, question_type, options_json, correct_answer, result,
                source, textbook_section_id, created_at, updated_at
            ) VALUES (NULL, 'external_import', 'practice-import', '', 'imp-unattempted',
                      '尚未作答的导入题', 'fill_blank', '{}', '10', 'ungraded', 'import', 'b1-2.2', ?, ?)
            """,
            (now - 2 * day, now - 2 * day),
        )
        assert cur_unattempted.lastrowid

        cur_practiced = conn.execute(
            """
            INSERT INTO notebook_entries(
                session_id, origin_type, origin_ref, turn_id, question_id,
                question, question_type, options_json, correct_answer, result,
                source, created_at, updated_at
            ) VALUES (NULL, 'external_import', 'practice-import', '', 'imp-practiced',
                      '未归类章节但首次练习答对的导入题', 'fill_blank', '{}', '5', 'ungraded', 'import', ?, ?)
            """,
            (now - 2 * day, now - 2 * day),
        )
        practiced_id = int(cur_practiced.lastrowid)
        conn.execute(
            """
            INSERT INTO practice_review_events(
                request_id, entry_id, rating, answer, reviewed_at, outcome_json, verdict, error_causes_json
            ) VALUES ('req-imp-1', ?, 'good', '5', ?, '{}', 'correct', '[]')
            """,
            (practiced_id, now - 1 * day),
        )

        # Configure stubborn-4: first_wrong_at 45 days ago (concept_confusion),
        # failed review 4 days ago (calculation_slip + incomplete_cases), lapses = 4.
        # Even if updated_at is today (stem typo edit), concept_confusion from 45 days ago must stay in previous_30d!
        stubborn_id = items["q-stubborn-4"]
        conn.execute(
            """
            UPDATE practice_review_state
            SET first_wrong_at = ?, first_error_causes_json = ?, lapses = 4, review_count = 5, due_at = ?
            WHERE entry_id = ?
            """,
            (now - 45 * day, json.dumps(["concept_confusion"]), now - 3600, stubborn_id),
        )
        conn.execute(
            """
            UPDATE notebook_entries
            SET updated_at = ?, error_causes_json = ?
            WHERE id = ?
            """,
            (
                now,
                json.dumps(["concept_confusion", "calculation_slip", "incomplete_cases"]),
                stubborn_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO practice_review_events(
                request_id, entry_id, rating, answer, reviewed_at, outcome_json, verdict, error_causes_json
            ) VALUES ('req-stub-fail', ?, 'again', 'wrong', ?, '{}', 'incorrect', ?)
            """,
            (
                stubborn_id,
                now - 4 * day,
                json.dumps(["calculation_slip", "incomplete_cases"]),
            ),
        )

        # Configure lapses-2: first_wrong_at 2 days ago (careless_reading), lapses = 2 (below Top 10 threshold 3)
        conn.execute(
            """
            UPDATE practice_review_state
            SET first_wrong_at = ?, first_error_causes_json = ?, lapses = 2, review_count = 2
            WHERE entry_id = ?
            """,
            (now - 2 * day, json.dumps(["careless_reading"]), items["q-lapses-2"]),
        )

        report = analytics(conn, "UTC", 30, now)

    # 1. Verify First-Attempt Coverage disclosure
    cov = report["first_attempt_coverage"]
    assert cov["total_questions"] == 7
    assert cov["unattempted_questions"] == 1
    assert cov["legacy_overwritten_questions"] == 1
    assert cov["covered_questions"] == 5
    # Correct on first attempt: q-correct-1 (True) + imp-practiced (True) = 2 of 5 (0.4)
    # Wrong on first attempt: q-improved-2 (False), q-stubborn-4 (False), q-lapses-2 (False)
    assert cov["first_attempt_correct"] == 2
    assert cov["first_attempt_accuracy"] == pytest.approx(0.4)
    assert report["unassigned_section_questions"] == 1

    # 2. Verify Curriculum Mastery Heatmap rollup
    subjects = report["curriculum_mastery"]
    assert len(subjects) >= 1
    math_subj = subjects[0]
    chapters_by_id = {ch["id"]: ch for ch in math_subj["chapters"]}
    assert "b1-2" in chapters_by_id
    b1_ch2 = chapters_by_id["b1-2"]
    assert b1_ch2["total"] == 5  # q-correct-1, q-improved-2, q-lapses-2, q-legacy-3, imp-unattempted
    assert b1_ch2["covered"] == 3  # excludes imp-unattempted & q-legacy-3
    assert b1_ch2["first_correct"] == 1
    assert b1_ch2["first_attempt_accuracy"] == pytest.approx(1 / 3, rel=1e-3)

    # 3. Verify 6-dimension 30-day Error-Cause Trends counted strictly by event date
    trend = report["error_cause_trend"]
    assert trend["window_days"] == 30
    causes_by_key = {c["cause"]: c for c in trend["causes"]}
    assert set(causes_by_key) == {
        "careless_reading",
        "concept_confusion",
        "strategy_stuck",
        "formula_misuse",
        "calculation_slip",
        "incomplete_cases",
    }
    # concept_confusion occurred 45 days ago -> previous_30d == 1, count_30d == 0 despite stem edit today!
    assert causes_by_key["concept_confusion"]["count_30d"] == 0
    assert causes_by_key["concept_confusion"]["previous_30d"] == 1
    # 4 days ago review failure had calculation_slip + incomplete_cases; 2 days ago initial mistake had careless_reading
    assert causes_by_key["calculation_slip"]["count_30d"] == 1
    assert causes_by_key["incomplete_cases"]["count_30d"] == 1
    assert causes_by_key["careless_reading"]["count_30d"] == 1
    assert trend["total_events"] == 3

    day_minus_4 = datetime.fromtimestamp(now - 4 * day, timezone.utc).date().isoformat()
    daily_by_date = {d["date"]: d for d in trend["daily"]}
    assert daily_by_date[day_minus_4]["counts"]["calculation_slip"] == 1
    assert daily_by_date[day_minus_4]["counts"]["incomplete_cases"] == 1

    # 4. Verify Stubborn Top 10 (lapses >= 3)
    stubborn = report["stubborn_questions"]
    assert [s["entry_id"] for s in stubborn] == [stubborn_id]
    assert stubborn[0]["lapses"] == 4
    assert "5.3" in stubborn[0]["textbook_section_title"]

    # 5. Verify FastAPI router contract serialization
    monkeypatch.setattr(
        "deeptutor.api.routers.practice.get_sqlite_session_store",
        lambda: store,
    )
    app = FastAPI()
    app.include_router(notebook_router, prefix=NB_PREFIX)
    app.include_router(practice_router, prefix=PRAC_PREFIX)
    with TestClient(app) as client:
        resp = client.get(f"{PRAC_PREFIX}/analytics", params={"timezone": "UTC", "days": 7})
        assert resp.status_code == 200
        api_data = resp.json()
        assert api_data["days"] == 7
        assert api_data["error_cause_trend"]["window_days"] == 30
        assert len(api_data["stubborn_questions"]) == 1
