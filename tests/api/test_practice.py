"""Practice must preserve source evidence while imports/reviews are retry safe."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import io
import json
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
import pytest

from deeptutor.api.routers import practice, question_notebook
from deeptutor.core.assessment import ASSESSMENT_SOURCES
from deeptutor.services.practice.importing import normalize_question, preview
from deeptutor.services.practice.scheduler import DAY, day_bounds, schedule
from deeptutor.services.practice.storage import PracticeStore, ReviewConflict
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.fixture
def bank(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "practice.db")
    for module in (practice, question_notebook):
        monkeypatch.setattr(module, "get_sqlite_session_store", lambda: store)
    app = FastAPI()
    app.include_router(question_notebook.router, prefix="/bank")
    app.include_router(practice.router, prefix="/practice")
    with TestClient(app) as client:
        yield store, PracticeStore(store.db_path), client


def seed(store, **changes):
    async def run():
        await store.ensure_notebook_session("lesson", "Lesson")
        item = {
            "question_id": "q1",
            "question": "2 + 2?",
            "question_type": "single_choice",
            "options": {"A": "3", "B": "4"},
            "correct_answer": "B",
            "user_answer": "A",
            "is_correct": False,
            **changes,
        }
        await store.upsert_notebook_entries("lesson", [item])
        return await store.find_notebook_entry("lesson", item["question_id"])

    return asyncio.run(run())


@pytest.mark.parametrize("source", sorted(ASSESSMENT_SOURCES))
def test_every_producer_enrolls_mistakes_once(bank, source):
    store, repo, _ = bank
    entry = seed(store, source=source)
    first = repo.state(entry["id"])
    assert first["due_at"] == entry["created_at"] + DAY
    repo.review(entry["id"], "first_review", first["version"], "good", "B")
    reviewed = repo.state(entry["id"])
    seed(store, source=source)  # idempotent source re-save cannot reset the schedule
    assert repo.state(entry["id"]) == reviewed


def test_ungraded_imports_are_not_mistakes_and_review_preserves_original(bank):
    store, repo, client = bank
    entry = seed(store, result="ungraded")
    assert repo.overview("UTC")["mistakes"] == 0
    payload = {"request_id": "submission_00000001", "version": 0, "rating": "again", "answer": "A"}
    assert client.post(f"/practice/questions/{entry['id']}/review", json=payload).status_code == 200
    assert repo.overview("UTC")["mistakes"] == 1
    original = asyncio.run(store.get_notebook_entry(entry["id"]))
    for field in ("user_answer", "result", "is_correct", "correct_answer", "created_at"):
        assert original[field] == entry[field]
    assert client.get("/bank/entries?mistakes_only=true").json()["total"] == 1


def test_practice_sets_preserve_order_and_only_include_available_entries(bank):
    store, _, client = bank
    first = seed(store)["id"]
    second = seed(store, question_id="q2")["id"]
    url = "/practice/sets"
    assert client.post(url, json={"name": "Missing", "entry_ids": [first, 9999]}).status_code == 404
    assert client.get(url).json() == []

    created = client.post(url, json={"name": "  Logarithms ", "entry_ids": [second, first, first]})
    assert created.status_code == 201
    item = created.json()
    assert item["name"] == "Logarithms"
    assert item["entry_ids"] == [second, first]
    item_url = f"{url}/{item['id']}"
    assert client.patch(item_url, json={"name": "Exam review"}).status_code == 200
    assert client.delete(f"/bank/entries/{second}").status_code == 200
    assert client.get(url).json() == [{**item, "name": "Exam review", "entry_ids": [first]}]
    assert client.delete(item_url).status_code == 200
    assert client.get(url).json() == []
    assert client.get(f"/bank/entries/{first}").status_code == 200


def test_textbook_sections_compose_with_filters_and_clear_survives_reimport(bank):
    _, repo, client = bank
    question = normalize_question(
        {
            "question": "Compute log base 2 of 8",
            "correct_answer": "3",
            "difficulty": "medium",
            "tags": ["教材·必修第一册 §4.3.2 对数的运算"],
        }
    )
    receipt = repo.stage_import("questions.json", "bank", [question])
    assert repo.commit_import(receipt)["created"] == 1

    response = client.get("/bank/curriculum")
    assert response.status_code == 200
    assert [book["id"] for book in response.json()["volumes"]] == ["b1", "b2", "x1", "x2", "x3"]
    params = {
        "textbook_section_id": "b1-4.3",
        "question_type": "short_answer",
        "difficulty": "medium",
    }
    (entry,) = client.get("/bank/entries", params=params).json()["items"]
    assert entry["textbook_section_id"] == "b1-4.3.2"
    assert (
        client.get("/bank/entries", params={**params, "mistakes_only": True}).json()["total"] == 0
    )
    assert client.get("/bank/entries", params={"pdf_source_id": "unknown"}).json()["total"] == 0

    entry_url = f"/bank/entries/{entry['id']}"
    assert client.patch(entry_url, json={"textbook_section_id": "b1"}).status_code == 422
    assert client.patch(entry_url, json={"textbook_section_id": ""}).status_code == 200
    receipt = repo.stage_import("questions.json", "bank", [question])
    assert repo.commit_import(receipt)["duplicates"] == 1
    assert client.get("/bank/entries", params=params).json()["total"] == 0
    (entry,) = client.get("/bank/entries", params={"textbook_unassigned": True}).json()["items"]
    assert entry["textbook_section_id"] == ""


def test_duplicate_review_and_two_tabs_cannot_advance_twice(bank):
    store, repo, _ = bank
    entry = seed(store)
    args = (entry["id"], "same_request", 0, "good", "B")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: repo.review(*args), range(2)))
    assert results[0] == results[1]
    assert repo.state(entry["id"])["review_count"] == 1
    with pytest.raises(ReviewConflict):
        repo.review(entry["id"], "other_request", 0, "easy", "B")
    with pytest.raises(ReviewConflict):
        repo.review(entry["id"], "same_request", 0, "again", "A")


def test_server_rejects_incorrect_answer_with_success_rating(bank):
    store, repo, client = bank
    entry = seed(store)
    response = client.post(
        f"/practice/questions/{entry['id']}/review",
        json={"request_id": "submission_00000001", "version": 0, "rating": "good", "answer": "A"},
    )
    assert response.status_code == 422
    assert repo.state(entry["id"])["review_count"] == 0


@pytest.mark.parametrize("kind", ["concept", "true_false"])
def test_true_false_checks_and_reviews_use_the_reference_answer(bank, kind):
    store, repo, client = bank
    entry = seed(store, question_type=kind, options={}, correct_answer="false", result="ungraded")
    endpoint = f"/practice/questions/{entry['id']}"
    assert client.post(endpoint + "/check", json={"answer": "错误"}).json() == {"correct": True}
    assert client.post(endpoint + "/check", json={"answer": "true"}).json() == {"correct": False}
    rejected = client.post(
        endpoint + "/review",
        json={
            "request_id": "wrong_true_false",
            "version": 0,
            "rating": "good",
            "answer": "true",
        },
    )
    assert rejected.status_code == 422
    assert repo.state(entry["id"])["review_count"] == 0
    payload = {"request_id": "right_true_false", "version": 0, "rating": "good", "answer": "false"}
    saved = client.post(endpoint + "/review", json=payload)
    assert saved.status_code == 200 and saved.json()["correct"] is True
    assert client.post(endpoint + "/review", json=payload).json() == saved.json()
    assert repo.state(entry["id"])["review_count"] == 1
    original = asyncio.run(store.get_notebook_entry(entry["id"]))
    for field in ("user_answer", "result", "is_correct", "correct_answer"):
        assert original[field] == entry[field]


def test_source_key_change_invalidates_open_question(bank):
    store, repo, _ = bank
    entry = seed(store)
    seed(store, correct_answer="A")
    with pytest.raises(ReviewConflict):
        repo.review(entry["id"], "stale", 0, "good", "A")


def test_timezone_due_order_and_resolved_entries(bank):
    store, repo, client = bank
    old = seed(store)
    new = seed(store, question_id="q2")
    with repo.connect() as conn:
        conn.execute("UPDATE practice_review_state SET due_at=100 WHERE entry_id=?", (old["id"],))
        conn.execute("UPDATE practice_review_state SET due_at=200 WHERE entry_id=?", (new["id"],))
    assert repo.queue("Asia/Shanghai", now=DAY) == [old["id"], new["id"]]
    asyncio.run(store.update_notebook_entry(old["id"], {"resolved": True}))
    assert repo.queue("UTC", now=DAY) == [new["id"]]
    assert repo.overview("UTC", now=DAY)["mistakes"] == 2
    with repo.connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=1 WHERE id='lesson'")
    assert repo.overview("UTC", now=DAY)["total"] == 0
    assert repo.queue("UTC", now=DAY) == []
    assert client.get(f"/practice/questions/{old['id']}").status_code == 404
    assert (
        client.post(f"/practice/questions/{old['id']}/check", json={"answer": "B"}).status_code
        == 404
    )


@pytest.mark.parametrize("total", [21, 101])
def test_due_queue_count_matches_capped_filtered_round_without_loading_entries(
    bank, monkeypatch, total
):
    store, repo, client = bank
    asyncio.run(store.ensure_notebook_session("lesson", "Lesson"))
    asyncio.run(
        store.upsert_notebook_entries(
            "lesson",
            [
                {
                    "question_id": f"q{i}",
                    "question": f"Question {i}",
                    "result": "incorrect",
                    "textbook_section_id": "b1-4.3.2",
                    "difficulty": "medium",
                    "error_causes": ["careless_reading"],
                }
                for i in range(total + 2)
            ],
        )
    )
    category = asyncio.run(store.create_category("Revision"))
    with repo.connect() as conn:
        conn.execute("UPDATE practice_review_state SET due_at=0")
        conn.execute(
            "INSERT INTO notebook_entry_categories (entry_id, category_id) "
            "SELECT id, ? FROM notebook_entries WHERE question_id != ?",
            (category["id"], f"q{total}"),
        )
        conn.execute(
            "UPDATE practice_review_state SET due_at=9999999999 WHERE entry_id IN "
            "(SELECT id FROM notebook_entries WHERE question_id=?)",
            (f"q{total + 1}",),
        )

    scope = {
        "category_id": category["id"],
        "textbook_section_id": "b1-4",
        "difficulty": "medium",
        "error_cause": "careless_reading",
        "timezone": "Asia/Shanghai",
    }
    queue = client.get("/practice/queue", params={**scope, "priority": "stubborn"})
    assert queue.status_code == 200 and len(queue.json()) == 20

    async def fail_if_hydrated(*args, **kwargs):
        pytest.fail("Queue counts must not fetch individual notebook entries")

    monkeypatch.setattr(store, "get_notebook_entry", fail_if_hydrated)
    endpoint = "/practice/queue/count"
    assert client.get(endpoint, params=scope).json() == {"total": total, "round_count": 20}
    assert client.get(endpoint, params={**scope, "limit": 100}).json() == {
        "total": total,
        "round_count": min(total, 100),
    }
    for restriction in [
        {"difficulty": "hard"},
        {"error_cause": "incomplete_cases"},
        {"category_id": -1},
        {"textbook_section_id": "x2-5"},
    ]:
        assert client.get(endpoint, params={**scope, **restriction}).json() == {
            "total": 0,
            "round_count": 0,
        }
    assert client.get(endpoint, params={"textbook_section_id": "unknown"}).status_code == 422


def test_queue_never_pairs_old_question_text_with_a_newer_review_version(bank, monkeypatch):
    store, repo, client = bank
    entry = seed(store)
    entry_id = entry["id"]
    with repo.connect() as conn:
        conn.execute("UPDATE practice_review_state SET due_at=0 WHERE entry_id=?", (entry_id,))
    previous_version = repo.state(entry_id)["version"]
    get_entry = store.get_notebook_entry

    async def edit_after_read(entry_id):
        snapshot = await get_entry(entry_id)
        await store.update_notebook_entry(entry_id, {"question": "Revised question"})
        return snapshot

    monkeypatch.setattr(store, "get_notebook_entry", edit_after_read)
    (queued,) = client.get("/practice/queue").json()
    assert queued["entry"]["question"] == entry["question"]
    assert queued["state"]["version"] == previous_version
    assert repo.state(entry_id)["version"] > previous_version


def test_first_mistake_timestamp_follows_first_failed_practice(bank):
    store, repo, _ = bank
    entry = seed(store, result="ungraded")
    repo.review(entry["id"], "correct_first", 0, "good", "B", now=100)
    repo.review(entry["id"], "wrong_later", 1, "again", "A", now=200)
    assert repo.state(entry["id"])["first_wrong_at"] == 200


def test_source_mistake_after_success_uses_the_actual_wrong_date(bank):
    store, repo, _ = bank
    entry = seed(store, result="ungraded")
    repo.review(entry["id"], "initial-success", 0, "good", "B", now=100)
    with repo.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET result='incorrect', is_correct=0, updated_at=200 WHERE id=?",
            (entry["id"],),
        )
    assert repo.state(entry["id"])["first_wrong_at"] == 200


def test_oversized_spreadsheet_dimensions_and_csv_cells_are_rejected(bank):
    _, _, client = bank
    book = Workbook()
    book.active.cell(row=1, column=1000, value="question")
    output = io.BytesIO()
    book.save(output)
    book.close()
    for name, data in [
        ("wide.xlsx", output.getvalue()),
        ("large.csv", b"question,answer\n" + b"a" * 200000 + b",yes\n"),
    ]:
        response = client.post("/practice/import/preview", files={"file": (name, data)})
        assert response.status_code == 422


def test_import_preview_commit_retries_dedup_tags_and_no_source_overwrite(bank):
    store, repo, client = bank
    data = "题目,题型,A,B,答案,标签\n2+2=?,单选题,3,4,B,数学\n".encode()
    result = client.post(
        "/practice/import/preview", files={"file": ("questions.csv", data)}, data={"target": "bank"}
    ).json()
    assert result["valid"] == 1 and result["token"]
    assert repo.overview("UTC")["total"] == 0  # preview does not alter the bank
    commit = client.post("/practice/import/commit", json={"token": result["token"]})
    assert commit.json() == {"created": 1, "duplicates": 0, "total": 1}
    assert (
        client.post("/practice/import/commit", json={"token": result["token"]}).json()
        == commit.json()
    )
    questions = [
        normalize_question({"question": "2+2=?", "A": "3", "B": "4", "answer": "B", "tags": "复习"})
    ]
    token = repo.stage_import("again.json", "mistakes", questions)
    again = repo.commit_import(token)
    assert again == {
        "created": 0,
        "imported": 0,
        "updated_mistakes": 1,
        "duplicates": 0,
        "total": 1,
    }
    assert repo.commit_import(token) == again
    listing = asyncio.run(store.list_notebook_entries())
    assert listing["total"] == 1
    entry = listing["items"][0]
    assert entry["result"] == "incorrect"
    assert entry["attempt_count"] == 1
    assert entry["practice"]["lapses"] == 0
    assert {category["name"] for category in entry["categories"]} == {"数学", "复习"}
    assert repo.overview("UTC")["mistakes"] == 1


@pytest.mark.parametrize("with_figure", [True, False])
def test_cross_origin_photo_and_chat_mistakes_reactivate_the_same_question(bank, with_figure):
    store, repo, client = bank
    entry = seed(
        store, result="ungraded", correct_answer="", explanation="", user_answer="",
        question="2 + 2?\n\n![Original PDF question](/api/question-notebook/practice/pdf-imports/old/excerpt/1/100/800)",
    )
    normalized = normalize_question(
        {
            "question": "2 + 2?",
            "options": {"B": "4", "A": "3"},
            "answer": "B",
            "user_answer": "A",
        }
    )
    image = {
        "id": "work",
        "url": "/attachments/work",
        "filename": "work.png",
        "mime_type": "image/png",
    }
    normalized.update(
        user_answer_images=[image],
        explanation="Add two pairs.",
        ai_judgment="The units were added incorrectly.",
        error_causes=["calculation_slip"],
        mark_status="partial",
        textbook_section_id="b1-4.3.2",
    )
    if with_figure:
        normalized["question"] += "\n\n![Question figure](/api/question-notebook/practice/pdf-imports/abc/crop/1/0/0/100/100)"
    assert (
        repo.commit_import(repo.stage_import("exam.jpg", "mistakes", [normalized]))[
            "updated_mistakes"
        ]
        == 1
    )
    url = f"/bank/entries/{entry['id']}"
    first = client.get(url).json()
    assert first["origin_type"] == "conversation" and first["session_id"] == "lesson"
    assert first["question"] == normalized["question"]
    assert first["result"] == "partial" and first["attempt_count"] == 1
    assert first["correct_answer"] == "B" and first["explanation"] == "Add two pairs."
    assert first["textbook_section_id"] == "b1-4.3.2"
    assert first["practice"]["first_wrong_at"] == first["updated_at"]
    assert first["practice"]["lapses"] == 0 and first["practice"]["is_mistake"]
    repo.review(entry["id"], "already-reviewed", first["practice"]["version"], "easy", "B")
    assert client.patch(url, json={"resolved": True, "bookmarked": True}).is_success
    reviewed = repo.state(entry["id"])
    chat = {
        "question_id": "q-other",
        "source": "deep_question",
        "question": "2 + 2?",
        "options": {"A": "3", "B": "4"},
        "user_answer": "3 again",
        "correct_answer": "AI disagrees",
        "explanation": "Alternative solution",
        "error_causes": ["concept_confusion", "calculation_slip"],
        "ai_judgment": "Check both pairs.",
    }
    assert asyncio.run(store.record_mistake("lesson", chat)) == (entry["id"], False)
    again = client.get(url).json()
    assert again["attempt_count"] == 2
    assert again["result"] == "incorrect" and not again["resolved"] and again["bookmarked"]
    assert again["error_causes"] == ["concept_confusion", "calculation_slip"]
    assert again["ai_judgment"] == chat["ai_judgment"]
    assert again["user_answer"] == "3 again" and again["user_answer_images"] == [image]
    assert again["correct_answer"] == "B" and again["explanation"] == "Add two pairs."
    state = again["practice"]
    assert state["lapses"] == reviewed["lapses"] and state["version"] == reviewed["version"] + 1
    assert state["first_wrong_at"] == first["practice"]["first_wrong_at"]
    assert state["due_at"] == again["updated_at"] + DAY
    assert state["streak"] == 0 and state["interval_days"] == 1
    assert client.get("/bank/categories").json() == []


def test_concurrent_chat_retries_count_once_per_turn(bank):
    store, repo, _ = bank
    entry = seed(store, is_correct=True)
    other_worker = SQLiteSessionStore(store.db_path)
    chat = {
        **entry, "turn_id": "turn-1", "question_id": "chat-question",
        "source": "deep_question", "user_answer": "A",
    }
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(
            lambda worker: asyncio.run(worker.record_mistake("lesson", chat)),
            [store, other_worker],
        ))
    assert outcomes == [(entry["id"], False)] * 2
    updated = asyncio.run(store.get_notebook_entry(entry["id"]))
    assert updated["score_trend"] == "declined" and updated["attempt_count"] == 2
    assert repo.state(entry["id"])["lapses"] == 0
    asyncio.run(store.record_mistake("lesson", {**chat, "turn_id": "turn-2"}))
    assert repo.state(entry["id"])["lapses"] == 0
    archive = {**chat, "mistake_request_id": "archive:photographed-problem"}
    for retry_turn in ["shortcut-1", "shortcut-2"]:
        asyncio.run(store.record_mistake("lesson", {**archive, "turn_id": retry_turn}))
    asyncio.run(store.record_mistake("lesson", {**chat, "turn_id": "turn-3"}))
    state = repo.state(entry["id"])
    assert state["lapses"] == state["review_count"] == 0
    assert not repo.analytics("UTC")["stubborn_questions"]
    with repo.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM practice_mistake_events").fetchone()[0] == 3
    assert repo.review(entry["id"], "retry", state["version"], "again", "A")["lapses"] == 1


def test_error_cause_upsert_filter_patch_and_migration(bank):
    store, repo, client = bank
    item = {
        "question": "Find x",
        "question_id": "q",
        "origin_type": "external_import",
        "origin_ref": "exam",
    }
    response = client.post(
        "/bank/entries/upsert", json={**item, "error_causes": ["strategy_stuck"]}
    )
    assert response.is_success
    entry_id = response.json()["id"]
    assert client.post("/bank/entries/upsert", json=item).json()["error_causes"] == [
        "strategy_stuck"
    ]
    assert client.get("/bank/entries?error_cause=strategy_stuck").json()["total"] == 1
    assert client.get("/bank/entries?error_cause=calculation_slip").json()["total"] == 0
    assert client.get("/bank/entries?error_cause=typo").status_code == 422
    assert client.patch(
        f"/bank/entries/{entry_id}", json={"error_causes": ["formula_misuse"]}
    ).is_success
    assert client.get("/bank/entries?error_cause=formula_misuse").json()["items"][0][
        "error_causes"
    ] == ["formula_misuse"]
    with repo.connect() as conn:
        conn.execute("DROP TRIGGER practice_invalidate_question")
        conn.execute("ALTER TABLE notebook_entries DROP COLUMN error_causes_json")
    migrated = SQLiteSessionStore(store.db_path)
    assert asyncio.run(migrated.get_notebook_entry(entry_id))["error_causes"] == []


def test_invalid_row_blocks_entire_import_and_reports_line(bank):
    _, repo, client = bank
    result = client.post(
        "/practice/import/preview",
        files={"file": ("file.csv", b"question,answer\ngood,yes\nbad,\n")},
    ).json()
    assert result["token"] is None
    assert result["errors"][0]["row"] == 3
    assert result["valid"] == 1
    assert repo.overview("UTC")["total"] == 0


def test_template_round_trips_and_formulas_are_rejected(bank):
    _, _, client = bank
    for format in ("csv", "xlsx"):
        data = client.get(f"/practice/import/template?format={format}").content
        assert len(preview(data, f"template.{format}")["questions"]) == 4
    book = Workbook()
    book.active.append(["question", "answer"])
    book.active.append(["=1+1", "2"])
    file = io.BytesIO()
    book.save(file)
    with pytest.raises(ValueError, match="formulas"):
        preview(file.getvalue(), "formulas.xlsx")


def test_xlsx_import_skips_active_chartsheet_and_rejects_chart_only(bank):
    _, _, client = bank

    def _workbook_with_active_chartsheet(chart_index: int | None) -> bytes:
        book = Workbook()
        ws = book.active
        ws.title = "Questions"
        ws.append(["question", "correct_answer"])
        ws.append(["2 + 2 = ?", "4"])
        chart = BarChart()
        chart.add_data(Reference(ws, min_col=2, min_row=2, max_row=2))
        chartsheet = book.create_chartsheet(title="Chart", index=chart_index)
        chartsheet.add_chart(chart)
        book.active = chartsheet
        buf = io.BytesIO()
        book.save(buf)
        book.close()
        return buf.getvalue()

    for chart_index in (0, None):
        data = _workbook_with_active_chartsheet(chart_index)
        parsed = preview(data, "with_chart.xlsx")
        assert len(parsed["questions"]) == 1
        assert parsed["questions"][0]["question"] == "2 + 2 = ?"
        response = client.post(
            "/practice/import/preview",
            files={"file": ("with_chart.xlsx", data)},
        )
        assert response.status_code == 200
        assert response.json()["valid"] == 1

    # Chart-only workbook has no ordinary worksheet and should return 422, not 500.
    chart_only = Workbook()
    ws = chart_only.active
    ws.append([1])
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=1, min_row=1, max_row=1))
    chartsheet = chart_only.create_chartsheet(title="Chart")
    chartsheet.add_chart(chart)
    chart_only.remove(ws)
    chart_only.active = chartsheet
    buf = io.BytesIO()
    chart_only.save(buf)
    chart_only.close()
    with pytest.raises(ValueError, match="no active worksheet"):
        preview(buf.getvalue(), "chart_only.xlsx")
    rejected = client.post(
        "/practice/import/preview",
        files={"file": ("chart_only.xlsx", buf.getvalue())},
    )
    assert rejected.status_code == 422

    # When an ordinary non-first worksheet is active, keep reading that active worksheet.
    multi = Workbook()
    multi.active.title = "Ignore"
    multi.active.append(["question", "correct_answer"])
    multi.active.append(["First sheet?", "No"])
    second = multi.create_sheet("Target")
    second.append(["question", "correct_answer"])
    second.append(["Active sheet?", "Yes"])
    multi.active = second
    buf = io.BytesIO()
    multi.save(buf)
    multi.close()
    parsed_multi = preview(buf.getvalue(), "multi.xlsx")
    assert parsed_multi["questions"][0]["question"] == "Active sheet?"


def test_multi_select_text_and_json_validation():
    row = normalize_question(
        {"题干": "Primes?", "题型": "多选题", "options": ["2", "3", "4"], "答案": "AB"}
    )
    assert row["correct_answer"] == "A,B"
    assert preview(json.dumps([row]).encode(), "q.json")["questions"][0]["question"] == "Primes?"
    with pytest.raises(ValueError, match="500"):
        preview(json.dumps([row] * 501).encode(), "many.json")


def test_additive_migration_is_idempotent(bank):
    store, repo, _ = bank
    entry = seed(store)
    with repo.connect() as conn:
        category = conn.execute(
            "INSERT INTO notebook_categories(name, created_at) VALUES (?, ?)",
            ("教材·必修第一册 §4.3.2 对数的运算", entry["created_at"]),
        )
        conn.execute(
            "INSERT INTO notebook_entry_categories(entry_id, category_id) VALUES (?, ?)",
            (entry["id"], category.lastrowid),
        )
        conn.execute("DROP INDEX idx_notebook_entries_textbook")
        for trigger in (
            "practice_capture_insert",
            "practice_capture_update",
            "practice_invalidate_question",
        ):
            conn.execute(f"DROP TRIGGER {trigger}")
        conn.execute("ALTER TABLE notebook_entries DROP COLUMN textbook_section_id")
        conn.execute("DROP TABLE practice_review_state")
    upgraded = SQLiteSessionStore(store.db_path)
    state = repo.state(entry["id"])
    assert state["first_wrong_at"] == entry["created_at"]
    restored = asyncio.run(upgraded.get_notebook_entry(entry["id"]))
    assert restored["textbook_section_id"] == "b1-4.3.2"
    assert restored["categories"][0]["name"] == "教材·必修第一册 §4.3.2 对数的运算"
    assert all(
        restored[key] == value for key, value in entry.items() if key != "textbook_section_id"
    )
    restarted = SQLiteSessionStore(store.db_path)
    assert asyncio.run(restarted.get_notebook_entry(entry["id"])) == restored
    assert repo.state(entry["id"]) == state
    asyncio.run(upgraded.delete_notebook_entry(entry["id"]))
    with repo.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM practice_review_state").fetchone()[0] == 0


def test_import_transaction_rolls_back(bank):
    _, repo, _ = bank
    token = repo.stage_import(
        "q.json", "bank", [normalize_question({"question": "Q", "answer": "A"})]
    )
    with repo.connect() as conn:
        conn.execute(
            "CREATE TRIGGER reject_import BEFORE INSERT ON notebook_entries BEGIN SELECT RAISE(ABORT, 'unavailable'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        repo.commit_import(token)
    assert repo.overview("UTC")["total"] == 0
    with repo.connect() as conn:
        conn.execute("DROP TRIGGER reject_import")
    assert repo.commit_import(token)["created"] == 1


def test_daily_scheduler_and_dst():
    now = datetime(2026, 3, 8, 12, tzinfo=timezone.utc).timestamp()
    start, end = day_bounds("America/New_York", now)
    assert end - start == 23 * 3600
    with pytest.raises(ValueError):
        day_bounds("not/a-zone", now)
    good = schedule({}, "good", now)
    better = schedule(good, "good", good["due_at"])
    again = schedule(better, "again", better["due_at"])
    assert good["interval_days"] < better["interval_days"]
    assert 0 < again["interval_days"] < 1
    assert again["lapses"] == 1 and again["review_count"] == 3
    assert schedule({}, "easy", now)["due_at"] > good["due_at"]
    hard = schedule(better, "hard", now)
    assert (
        schedule(hard, "good", now)["interval_days"] >= schedule(hard, "hard", now)["interval_days"]
    )


def test_malformed_files_are_validation_errors(bank):
    _, _, client = bank
    for filename, data in [
        ("broken.xlsx", b"not a workbook"),
        ("broken.json", b"{"),
        ("old.xls", b"old format"),
    ]:
        response = client.post("/practice/import/preview", files={"file": (filename, data)})
        assert response.status_code == 422


def test_import_receipts_and_questions_are_isolated_between_stores(bank, tmp_path):
    _, repo, _ = bank
    token = repo.stage_import(
        "q.json", "bank", [normalize_question({"question": "Q", "answer": "A"})]
    )
    other = SQLiteSessionStore(tmp_path / "other-user.db")
    other_repo = PracticeStore(other.db_path)
    with pytest.raises(LookupError):
        other_repo.commit_import(token)
    repo.commit_import(token)
    assert other_repo.overview("UTC")["total"] == 0
    with pytest.raises(LookupError):
        other_repo.review(1, "other-user-attempt", 0, "again", "")


def test_imports_keep_file_provenance_without_creating_sessions(bank):
    store, repo, client = bank
    question = normalize_question({"question": "Q", "answer": "A"})
    repo.commit_import(repo.stage_import("lesson.csv", "mistakes", [question]))
    listing = asyncio.run(store.list_notebook_entries())
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["session_id"] == ""
    assert item["origin_type"] == "external_import"
    assert item["origin_ref"] == "practice-import"
    assert item["material_id"].startswith("import:")
    assert repo.overview("UTC")["mistakes"] == 1
    assert asyncio.run(store.list_sessions()) == []
    assert client.get("/bank/entries").json()["total"] == 1
    assert client.get("/practice/summary").json()["mistakes"] == 1


def test_navigation_names_the_imported_file_of_each_sessionless_question(bank):
    """Imports have no session, so navigation groups them by the file they came from."""
    store, repo, _ = bank
    files = {
        "unit-4.xlsx": ["Q1", "Q2", "Q3"],
        "unit-5.csv": ["Q4", "Q5"],
    }
    for filename, texts in files.items():
        questions = [normalize_question({"question": text, "answer": "A"}) for text in texts]
        repo.commit_import(repo.stage_import(filename, "bank", questions))
    rows = asyncio.run(store.list_notebook_navigation())
    assert len(rows) == 5
    sets: dict[str, set[str]] = {}
    for row in rows:
        assert row["session_id"] is None
        assert row["origin_type"] == "external_import"
        assert row["material_id"].startswith("import:")
        sets.setdefault(row["material_title"], set()).add(row["material_id"])
    # Each file is one set, and the two files are different sets.
    assert {title: len(ids) for title, ids in sets.items()} == {"unit-4.xlsx": 1, "unit-5.csv": 1}
    assert sets["unit-4.xlsx"] != sets["unit-5.csv"]


def test_analytics_separates_creation_first_mistake_and_repeat_reviews(bank):
    store, repo, client = bank
    now = datetime(2026, 9, 19, 12, tzinfo=timezone.utc).timestamp()
    entry = seed(store, source="mastery_path", result="ungraded")
    with repo.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET created_at=? WHERE id=?", (now - 3 * DAY, entry["id"])
        )
    repo.review(entry["id"], "first-wrong", 0, "again", "A", now=now - DAY)
    repo.review(entry["id"], "second-wrong", 1, "again", "A", now=now)
    repo.review(entry["id"], "second-wrong", 1, "again", "A", now=now)
    report = repo.analytics("Asia/Shanghai", 7, now=now)
    assert report["totals"] == {"questions": 1, "mistakes": 1, "reviews": 2}
    assert len(report["daily"]) == 7
    assert report["daily"][-4] == {
        "date": "2026-09-16",
        "questions": 1,
        "mistakes": 0,
        "reviews": 0,
    }
    assert report["daily"][-2]["mistakes"] == 1
    assert report["daily"][-1]["mistakes"] == 0
    assert report["sources"] == [{"source": "mastery_path", **report["totals"]}]
    asyncio.run(store.update_notebook_entry(entry["id"], {"resolved": True}))
    assert repo.analytics("Asia/Shanghai", 7, now=now)["totals"] == report["totals"]
    assert client.get("/practice/analytics?days=8").status_code == 422
    assert client.get("/practice/analytics?timezone=not-a-zone").status_code == 422


def test_analytics_local_midnight_dst_zero_days_and_deleted_sources(bank):
    store, repo, _ = bank
    now = datetime(2026, 3, 10, 12, tzinfo=timezone.utc).timestamp()
    # These straddle local midnight during the daylight-saving transition.
    entries = [seed(store, question_id=f"dst-{i}", source="book") for i in range(2)]
    timestamps = [
        datetime(2026, 3, 8, 4, 59, tzinfo=timezone.utc).timestamp(),
        datetime(2026, 3, 8, 5, 1, tzinfo=timezone.utc).timestamp(),
    ]
    with repo.connect() as conn:
        for entry, ts in zip(entries, timestamps, strict=True):
            conn.execute("UPDATE notebook_entries SET created_at=? WHERE id=?", (ts, entry["id"]))
            conn.execute(
                "UPDATE practice_review_state SET first_wrong_at=? WHERE entry_id=?",
                (ts, entry["id"]),
            )
    data = repo.analytics("America/New_York", 7, now=now)
    by_day = {row["date"]: row for row in data["daily"]}
    assert by_day["2026-03-07"]["questions"] == by_day["2026-03-08"]["questions"] == 1
    assert by_day["2026-03-09"]["questions"] == 0
    with repo.connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=? WHERE id='lesson'", (now,))
    assert repo.analytics("America/New_York", 7, now=now)["sources"] == []


_JUDGED = {
    "result": "correct",
    "final": True,
    "is_correct": True,
    "confidence": 0.95,
    "steps": [{"label": "Total", "ok": True, "comment": "120 is right."}],
    "awarded_points": 4,
    "max_points": 4,
}


def _open_question(**changes):
    return {
        "question_type": "short_answer",
        "options": {},
        "correct_answer": "120",
        "user_answer": "",
        **changes,
    }


def test_ungraded_photo_answer_waits_for_the_judge(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    assert repo.overview("UTC")["mistakes"] == 0

    patch = {
        "is_correct": False,
        "result": "incorrect",
        "ai_verdict": {**_JUDGED, "result": "incorrect"},
    }
    assert client.patch(f"/bank/entries/{entry['id']}", json=patch).status_code == 200

    assert repo.overview("UTC")["mistakes"] == 1
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert stored["result"] == "incorrect"
    assert stored["ai_verdict"]["result"] == "incorrect"


def test_judged_correct_answer_is_not_a_mistake(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(user_answer="x = 120"))
    assert repo.overview("UTC")["mistakes"] == 1  # provisional exact-match miss

    patch = {"is_correct": True, "result": "correct", "resolved": True, "ai_verdict": _JUDGED}
    assert client.patch(f"/bank/entries/{entry['id']}", json=patch).status_code == 200

    assert repo.overview("UTC")["mistakes"] == 0
    assert client.get("/bank/entries?mistakes_only=true").json()["total"] == 0
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert stored["is_correct"] is True
    assert stored["result"] == "correct"
    assert stored["ai_verdict"] == _JUDGED


def test_partial_verdict_stays_reviewable_but_not_plain_incorrect(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    patch = {
        "is_correct": False,
        "result": "partial",
        "ai_verdict": {**_JUDGED, "result": "partial"},
    }
    client.patch(f"/bank/entries/{entry['id']}", json=patch)

    assert repo.overview("UTC")["mistakes"] == 1
    assert client.get(f"/bank/entries/{entry['id']}").json()["result"] == "partial"


def test_judge_cannot_erase_a_mistake_that_was_already_practised(bank):
    store, repo, client = bank
    entry = seed(store)
    repo.review(entry["id"], "review_once", repo.state(entry["id"])["version"], "again", "A")

    patch = {"is_correct": True, "result": "correct", "ai_verdict": _JUDGED}
    client.patch(f"/bank/entries/{entry['id']}", json=patch)

    assert repo.overview("UTC")["mistakes"] == 1


def test_plain_correctness_patch_does_not_release_mistakes(bank):
    store, repo, client = bank
    entry = seed(store)
    client.patch(f"/bank/entries/{entry['id']}", json={"is_correct": True, "result": "correct"})
    assert repo.overview("UTC")["mistakes"] == 1


def test_entry_patch_rejects_unknown_results(bank):
    store, _, client = bank
    entry = seed(store)
    response = client.patch(f"/bank/entries/{entry['id']}", json={"result": "voided-ish"})
    assert response.status_code == 422


def test_a_new_submission_drops_the_previous_verdict_without_erasing_mistakes(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(user_answer="x = 7"))
    wrong = {
        "is_correct": False,
        "result": "incorrect",
        "ai_verdict": {**_JUDGED, "result": "incorrect"},
    }
    client.patch(f"/bank/entries/{entry['id']}", json=wrong)

    # Re-recording results for the same answer keeps the verdict.
    seed(store, **_open_question(user_answer="x = 7"), result="incorrect")
    assert client.get(f"/bank/entries/{entry['id']}").json()["ai_verdict"]["result"] == "incorrect"

    # A retry with a new answer clears it, and does not wipe the first mistake.
    seed(store, **_open_question(user_answer="120"), is_correct=True, user_answer_images=[])
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert stored["ai_verdict"] is None
    assert repo.overview("UTC")["mistakes"] == 1


def test_rejudging_a_correct_answer_keeps_result_and_resolution_consistent(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    client.patch(
        f"/bank/entries/{entry['id']}",
        json={"is_correct": True, "result": "correct", "ai_verdict": _JUDGED},
    )
    assert client.get(f"/bank/entries/{entry['id']}").json()["resolved"] is True

    # An older client re-judges and only sends is_correct=False.
    client.patch(
        f"/bank/entries/{entry['id']}",
        json={"is_correct": False, "ai_verdict": {**_JUDGED, "result": "incorrect"}},
    )
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert (stored["is_correct"], stored["result"], stored["resolved"]) == (
        False,
        "incorrect",
        False,
    )
    assert repo.overview("UTC")["mistakes"] == 1


def test_ungraded_rejudge_keeps_manual_resolution(bank):
    store, _, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    client.patch(f"/bank/entries/{entry['id']}", json={"resolved": True})
    unsure = {"result": "ungraded", "final": False}
    response = client.patch(
        f"/bank/entries/{entry['id']}",
        json={"is_correct": False, "result": "ungraded", "ai_verdict": unsure},
    )
    assert response.status_code == 200
    assert client.get(f"/bank/entries/{entry['id']}").json()["resolved"] is True


def test_stale_quiz_results_cannot_turn_a_judged_answer_back_into_a_mistake(bank):
    store, repo, client = bank
    # Submit: exact matching misses the typed answer, so it is a mistake for now.
    entry = seed(store, **_open_question(user_answer="x = 120"), user_answer_images=[])
    assert repo.overview("UTC")["mistakes"] == 1
    patch = {"is_correct": True, "result": "correct", "ai_verdict": _JUDGED}
    client.patch(f"/bank/entries/{entry['id']}", json=patch)
    assert repo.overview("UTC")["mistakes"] == 0

    # ``/quiz-results`` posts carry no image list and the provisional grade;
    # one that lands after the verdict must not re-grade the judged answer.
    seed(store, **_open_question(user_answer="x = 120"))
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert (stored["is_correct"], stored["result"], stored["resolved"]) == (True, "correct", True)
    assert stored["ai_verdict"]["result"] == "correct"
    assert repo.overview("UTC")["mistakes"] == 0

    seed(store, **_open_question(user_answer="x = 120"), is_correct=True, result="correct")
    assert repo.overview("UTC")["mistakes"] == 0


def test_rejudging_correct_releases_a_stuck_provisional_mistake(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(user_answer="x = 120"))
    patch = {"is_correct": True, "result": "correct", "ai_verdict": _JUDGED}
    client.patch(f"/bank/entries/{entry['id']}", json=patch)
    # A state left behind by an earlier build: judged correct, still a mistake.
    with repo.connect() as conn:
        conn.execute(
            "UPDATE practice_review_state SET is_mistake=1 WHERE entry_id=?", (entry["id"],)
        )
    assert repo.overview("UTC")["mistakes"] == 1

    # A byte-identical re-judge heals it.
    client.patch(f"/bank/entries/{entry['id']}", json=patch)
    assert repo.overview("UTC")["mistakes"] == 0


def test_uncertain_rejudge_keeps_a_confirmed_mistake(bank):
    store, repo, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    wrong = {
        "is_correct": False,
        "result": "incorrect",
        "ai_verdict": {**_JUDGED, "result": "incorrect", "is_correct": False},
    }
    client.patch(f"/bank/entries/{entry['id']}", json=wrong)
    assert repo.overview("UTC")["mistakes"] == 1

    unsure = {
        "is_correct": False,
        "result": "ungraded",
        "ai_verdict": {
            "result": "ungraded",
            "final": False,
            "is_correct": None,
            "confidence": 0.4,
            "steps": [],
            "reason": "low_confidence",
        },
    }
    assert client.patch(f"/bank/entries/{entry['id']}", json=unsure).status_code == 200
    assert repo.overview("UTC")["mistakes"] == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"is_correct": False, "result": "correct"},
        {"is_correct": True, "result": "partial"},
        {"result": "voided"},
        {"ai_verdict": {}},
        {"ai_verdict": {"result": "probably", "final": True}},
        {"ai_verdict": {"result": "ungraded", "final": True}},
        {"ai_verdict": {"result": "correct", "final": True, "feedback": "x" * 40_000}},
    ],
)
def test_entry_patch_rejects_contradictory_or_malformed_grades(bank, patch):
    store, _, client = bank
    entry = seed(store)
    assert client.patch(f"/bank/entries/{entry['id']}", json=patch).status_code == 422


def test_entry_patch_rejects_non_finite_verdict_numbers(bank):
    store, _, client = bank
    entry = seed(store)
    # ``json.loads`` accepts these literals; stored, they would break every read.
    body = '{"ai_verdict": {"result": "correct", "final": true, "awarded_points": N}}'
    for literal in ("Infinity", "NaN", "1e999"):
        response = client.patch(
            f"/bank/entries/{entry['id']}",
            content=body.replace("N", literal),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 422
    stored = client.get(f"/bank/entries/{entry['id']}")
    assert stored.status_code == 200
    assert stored.json()["ai_verdict"] is None


def test_entry_patch_derives_correctness_from_the_result(bank):
    store, _, client = bank
    entry = seed(store, **_open_question(result="ungraded"))
    client.patch(f"/bank/entries/{entry['id']}", json={"result": "correct"})
    stored = client.get(f"/bank/entries/{entry['id']}").json()
    assert (stored["is_correct"], stored["result"], stored["resolved"]) == (True, "correct", True)
