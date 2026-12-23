"""Import only selected, graded mistakes into the current review queue."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json

from deeptutor.services.practice.exam_mistakes import add_exam_mistakes
from deeptutor.services.practice.exams import PracticeExamStore
from deeptutor.tools.question_bank import _diagnose_sync, run_question_bank


def open_exam(client, ids):
    saved = client.post("/practice/sets", json={"name": "Quiz", "entry_ids": ids}).json()
    response = client.post(
        f"/practice/sets/{saved['id']}/exams",
        json={"version": 0, "request_id": "import-exam-mistakes"},
    )
    assert response.status_code == 201
    return f"/practice/exams/{response.json()['id']}"


def test_import_is_explicit_idempotent_and_preserves_original_grade(phase1_app, seed_entry):
    store, schedules, client = phase1_app
    original = seed_entry(
        store, is_correct=True, result="correct", user_answer="C", error_causes=["strategy_stuck"],
        textbook_section_id="b1-2.2", material_id="exam-chapter",
    )
    entry_id = original["id"]
    url = open_exam(client, [entry_id])
    payload = {"entry_ids": [entry_id, entry_id]}
    assert client.post(url + "/mistakes", json=payload).status_code == 409
    assert client.post("/practice/exams/missing/mistakes", json=payload).status_code == 404
    submitted = client.post(
        url + "/submit", json={"version": 0, "answers": [{"entry_id": entry_id, "answer": "A"}]}
    ).json()
    assert submitted["items"][0]["result"]["verdict"] == "incorrect"
    assert schedules.queue("UTC") == []
    before = schedules.state(entry_id)
    assert client.post(url + "/mistakes", json=payload).json() == {"added": 1, "skipped": 0}
    after = schedules.state(entry_id)
    assert after["version"] > before["version"]
    assert after["is_mistake"] and not after["review_count"] and not after["lapses"]
    assert schedules.queue("UTC") == [entry_id]
    overview = schedules.overview("UTC")
    assert overview["mistakes"] == overview["due"] == 1
    assert overview["reviewed_today"] == 0
    stats = asyncio.run(store.question_bank_stats())
    assert stats["wrong"] == stats["unresolved"] == 1
    assert asyncio.run(store.list_question_bank_materials())[0]["unresolved_count"] == 1
    section = schedules.analytics("UTC")["curriculum_mastery"][0]["chapters"][0]["sections"][0]
    assert section["mistakes"] == section["unresolved"] == section["first_correct"] == 1
    assert _diagnose_sync(store.db_path, "UTC")["weak_sections"][0]["unresolved"] == 1
    wrong = asyncio.run(run_question_bank(action="list", filter_mode="wrong", store=store))
    assert wrong.summary["total"] == 1
    with schedules.connect() as conn:
        row = conn.execute("SELECT * FROM notebook_entries WHERE id=?", (entry_id,)).fetchone()
        assert not row["resolved"] and row["is_correct"]
        assert row["user_answer"] == "C" and row["result"] == "correct"
        assert json.loads(row["error_causes_json"]) == ["strategy_stuck"]
        conn.execute("UPDATE practice_review_state SET due_at=due_at+86400, streak=1")
    reviewed = schedules.state(entry_id)
    assert client.post(url + "/mistakes", json=payload).json() == {"added": 0, "skipped": 1}
    assert schedules.state(entry_id) == reviewed
    assert schedules.queue("UTC") == []
    assert client.patch(f"/bank/entries/{entry_id}", json={"resolved": True}).is_success
    stats = asyncio.run(store.question_bank_stats())
    assert stats["wrong"] == 1 and stats["unresolved"] == 0
    assert schedules.analytics("UTC")["curriculum_mastery"][0]["unresolved"] == 0


def test_import_skips_correct_ungraded_missing_changed_and_archived_questions(
    phase1_app, seed_entry
):
    store, schedules, client = phase1_app
    correct, changed, deleted, archived, pending = [
        seed_entry(
            store,
            question_id=str(i),
            question=f"Question {i}",
            question_type="short_answer" if i == 4 else "single_choice",
            options={} if i == 4 else {"A": "1", "B": "2", "C": "3"},
        )["id"]
        for i in range(5)
    ]
    ids = [correct, changed, deleted, archived, pending]
    url = open_exam(client, ids)
    answers = [{"entry_id": correct, "answer": "C"}, {"entry_id": pending, "answer": "essay"}]
    response = client.post(url + "/submit", json={"version": 0, "answers": answers}).json()
    assert response["items"][0]["result"]["verdict"] == "correct"
    assert response["items"][-1]["result"]["verdict"] is None
    assert client.patch(f"/bank/entries/{changed}", json={"correct_answer": "B"}).status_code == 200
    with schedules.connect() as conn:
        conn.execute("DELETE FROM notebook_entries WHERE id=?", (deleted,))
        conn.execute("UPDATE notebook_entries SET session_id=NULL WHERE id<>?", (archived,))
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='s1'")
    assert client.post(url + "/mistakes", json={"entry_ids": ids + [999]}).json() == {
        "added": 0,
        "skipped": 6,
    }
    assert schedules.queue("UTC") == []
    assert (
        client.post(f"{url}/questions/{pending}/grade", json={"earned_points": 0.5}).status_code
        == 200
    )
    assert client.post(url + "/mistakes", json={"entry_ids": [pending]}).json()["added"] == 1
    assert schedules.queue("UTC") == [pending]


def test_racing_imports_schedule_a_partial_answer_only_once(phase1_app, seed_entry):
    store, schedules, client = phase1_app
    entry_id = seed_entry(store, question_type="fill_blank", correct_answer="3;4", options={})["id"]
    url = open_exam(client, [entry_id])
    answer = {"entry_id": entry_id, "answer": "3;1"}
    result = client.post(url + "/submit", json={"version": 0, "answers": [answer]}).json()
    assert result["items"][0]["result"]["verdict"] == "partial"
    before = schedules.state(entry_id)
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(
                add_exam_mistakes, PracticeExamStore(store.db_path), result["id"], [entry_id]
            )
            for _ in range(2)
        ]
    assert sorted(f.result()["added"] for f in futures) == [0, 1]
    assert schedules.state(entry_id)["version"] == before["version"] + 1
    assert schedules.queue("UTC") == [entry_id]
