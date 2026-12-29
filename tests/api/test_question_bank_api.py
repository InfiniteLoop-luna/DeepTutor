"""Question-bank API surface added for triage: search, sort, inbox, bulk, stats."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from typing import get_args

import pytest

pytest.importorskip("fastapi")

FastAPI = pytest.importorskip("fastapi").FastAPI
TestClient = pytest.importorskip("fastapi.testclient").TestClient
notebook_router = importlib.import_module("deeptutor.api.routers.question_notebook").router

from deeptutor.services.session.sqlite_store import SQLiteSessionStore

PREFIX = "/api/question-notebook"


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    store = SQLiteSessionStore(db_path=tmp_path / "bank.db")
    monkeypatch.setattr(
        "deeptutor.api.routers.question_notebook.get_sqlite_session_store",
        lambda: store,
    )
    app = FastAPI()
    app.include_router(notebook_router, prefix=PREFIX)
    with TestClient(app) as test_client:
        test_client.store = store  # type: ignore[attr-defined]
        yield test_client


def _seed(client) -> list[int]:
    store: SQLiteSessionStore = client.store

    async def run() -> list[int]:
        session_id = (await store.create_session(title="Drill"))["id"]
        await store.upsert_notebook_entries(
            session_id,
            [
                {
                    "turn_id": "t1",
                    "question_id": "q1",
                    "question": "What is 50% of 8?",
                    "correct_answer": "4",
                    "user_answer": "5",
                    "is_correct": False,
                },
                {
                    "turn_id": "t1",
                    "question_id": "q2",
                    "question": "Name the a_b convention",
                    "correct_answer": "snake_case",
                    "user_answer": "snake_case",
                    "is_correct": True,
                },
            ],
        )
        listing = await store.list_notebook_entries()
        return [int(i["id"]) for i in listing["items"]]

    return asyncio.run(run())


def test_stats_reports_the_triage_counts(client):
    _seed(client)
    body = client.get(f"{PREFIX}/stats").json()
    assert body == {
        "total": 2,
        "wrong": 1,
        "unresolved": 1,
        "bookmarked": 0,
        "uncategorized": 2,
    }


@pytest.mark.parametrize(
    "source",
    get_args(importlib.import_module("deeptutor.api.routers.question_notebook").AssessmentSource),
)
def test_every_assessment_source_can_be_saved_and_filtered(client, source):
    _seed(client)
    session_id = asyncio.run(client.store.create_session(title="Source filter"))["id"]
    saved = client.post(
        f"{PREFIX}/entries/upsert",
        json={
            "session_id": session_id,
            "question_id": "source-question",
            "question": "Which source?",
            "source": source,
        },
    )
    assert saved.status_code == 200
    response = client.get(f"{PREFIX}/entries", params={"source": source})
    assert response.status_code == 200
    items = response.json()["items"]
    assert saved.json()["id"] in {item["id"] for item in items}
    assert all(item["source"] == source for item in items)


def test_unknown_assessment_source_is_rejected(client):
    response = client.get(f"{PREFIX}/entries", params={"source": "unknown"})
    assert response.status_code == 422


def test_document_entry_without_session_is_idempotent_and_lookupable(client):
    payload = {
        "origin_type": "document_analysis",
        "origin_ref": "book:linear-algebra:section-2",
        "question_id": "focus-1",
        "question": "What is the rank?",
        "source": "book",
        "material_id": "linear-algebra",
        "material_title": "Linear Algebra",
        "section_title": "Rank",
    }
    first = client.post(f"{PREFIX}/entries/upsert", json=payload)
    second = client.post(
        f"{PREFIX}/entries/upsert",
        json={**payload, "user_answer": "2"},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["session_id"] == ""
    assert second.json()["origin_type"] == "document_analysis"
    assert second.json()["origin_ref"] == payload["origin_ref"]
    assert second.json()["user_answer"] == "2"

    lookup = client.get(
        f"{PREFIX}/entries/lookup/by-question",
        params={
            "origin_type": "document_analysis",
            "origin_ref": payload["origin_ref"],
            "question_id": payload["question_id"],
        },
    )
    assert lookup.status_code == 200
    assert lookup.json()["id"] == first.json()["id"]
    assert client.get(f"{PREFIX}/entries").json()["total"] == 1


def test_independent_entry_requires_a_stable_origin_reference(client):
    response = client.post(
        f"{PREFIX}/entries/upsert",
        json={
            "origin_type": "external_import",
            "question_id": "q-1",
            "question": "Imported?",
        },
    )
    assert response.status_code == 422


def test_listing_carries_each_entry_categories(client):
    ids = _seed(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "Set A"}).json()["id"]
    client.post(f"{PREFIX}/entries/{ids[0]}/categories", json={"category_id": category_id})

    items = client.get(f"{PREFIX}/entries").json()["items"]
    by_id = {item["id"]: item for item in items}
    assert [c["name"] for c in by_id[ids[0]]["categories"]] == ["Set A"]
    assert by_id[ids[1]]["categories"] == []


def test_search_treats_wildcards_literally(client):
    _seed(client)
    hits = client.get(f"{PREFIX}/entries", params={"search": "50%"}).json()
    assert hits["total"] == 1
    assert "50%" in hits["items"][0]["question"]

    underscore = client.get(f"{PREFIX}/entries", params={"search": "a_b"}).json()
    assert underscore["total"] == 1


def test_editing_the_stem_keeps_the_answer_and_review_history(client):
    _seed(client)
    entry = client.get(f"{PREFIX}/entries", params={"mistakes_only": True}).json()["items"][0]

    patched = client.patch(
        f"{PREFIX}/entries/{entry['id']}",
        json={"question": "  What is 25% of 8?\n"},
    )

    assert patched.status_code == 200
    edited = client.get(f"{PREFIX}/entries/{entry['id']}").json()
    assert edited["id"] == entry["id"]
    assert edited["question"] == "What is 25% of 8?"
    assert edited["user_answer"] == entry["user_answer"]
    assert edited["correct_answer"] == entry["correct_answer"]
    # The open-review version moves so a practice tab holding the old stem
    # reloads instead of grading against text the learner just replaced.
    assert edited["practice"]["version"] == entry["practice"]["version"] + 1
    assert client.get(f"{PREFIX}/entries", params={"search": "25%"}).json()["total"] == 1
    assert client.get(f"{PREFIX}/entries", params={"search": "50%"}).json()["total"] == 0


@pytest.mark.parametrize("stem", ["", "   \n\t "])
def test_editing_the_stem_rejects_blank_text(client, stem):
    _seed(client)
    entry_id = client.get(f"{PREFIX}/entries").json()["items"][0]["id"]
    response = client.patch(f"{PREFIX}/entries/{entry_id}", json={"question": stem})
    assert response.status_code == 422


def test_editing_the_stem_rejects_oversized_text(client):
    _seed(client)
    entry_id = client.get(f"{PREFIX}/entries").json()["items"][0]["id"]
    response = client.patch(f"{PREFIX}/entries/{entry_id}", json={"question": "x" * 20001})
    assert response.status_code == 422


def test_editing_a_missing_entry_is_404(client):
    assert client.patch(f"{PREFIX}/entries/9999", json={"question": "Ghost?"}).status_code == 404


def test_review_provenance_filters_resolution_and_materials(client):
    store: SQLiteSessionStore = client.store

    async def run() -> None:
        session_id = (await store.create_session(title="Sources"))["id"]
        await store.upsert_notebook_entries(
            session_id,
            [
                {
                    "turn_id": "t1",
                    "question_id": "q1",
                    "question": "Mastery?",
                    "is_correct": False,
                    "source": "mastery_path",
                    "material_id": "path-1",
                    "material_title": "Algebra",
                    "section_id": "kp-1",
                },
                {
                    "turn_id": "t1",
                    "question_id": "q2",
                    "question": "Reading?",
                    "is_correct": True,
                    "source": "immersive_reading",
                    "material_id": "book-1",
                    "material_title": "EPUB",
                },
            ],
        )

    asyncio.run(run())

    mastery = client.get(
        f"{PREFIX}/entries",
        params={"source": "mastery_path", "material_id": "path-1", "resolved": "false"},
    ).json()
    assert [item["question_id"] for item in mastery["items"]] == ["q1"]

    materials = client.get(f"{PREFIX}/materials").json()
    assert [(item["material_id"], item["unresolved_count"]) for item in materials] == [
        ("path-1", 1),
        ("book-1", 0),
    ]

    entry_id = mastery["items"][0]["id"]
    patched = client.patch(f"{PREFIX}/entries/{entry_id}", json={"resolved": True})
    assert patched.status_code == 200
    reopened = client.patch(f"{PREFIX}/entries/{entry_id}", json={"resolved": False})
    assert reopened.status_code == 200
    unresolved = client.get(
        f"{PREFIX}/entries", params={"is_correct": "false", "resolved": "false"}
    ).json()
    assert [item["id"] for item in unresolved["items"]] == [entry_id]


def test_uncategorized_filter_is_the_inbox(client):
    ids = _seed(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "Set A"}).json()["id"]
    client.post(f"{PREFIX}/entries/{ids[0]}/categories", json={"category_id": category_id})

    inbox = client.get(f"{PREFIX}/entries", params={"uncategorized": True}).json()
    assert [item["id"] for item in inbox["items"]] == [ids[1]]


def test_explicit_category_wins_over_uncategorized(client):
    ids = _seed(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "Set A"}).json()["id"]
    client.post(f"{PREFIX}/entries/{ids[0]}/categories", json={"category_id": category_id})

    both = client.get(
        f"{PREFIX}/entries", params={"uncategorized": True, "category_id": category_id}
    ).json()
    assert [item["id"] for item in both["items"]] == [ids[0]]


def test_sort_is_stable_across_a_same_timestamp_batch(client):
    _seed(client)
    recent = [
        i["id"] for i in client.get(f"{PREFIX}/entries", params={"sort": "recent"}).json()["items"]
    ]
    oldest = [
        i["id"] for i in client.get(f"{PREFIX}/entries", params={"sort": "oldest"}).json()["items"]
    ]
    assert recent == list(reversed(oldest))


def test_bulk_link_and_unlink(client):
    ids = _seed(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "Set A"}).json()["id"]

    added = client.post(
        f"{PREFIX}/entries/categories/bulk",
        json={"entry_ids": ids, "category_id": category_id},
    ).json()
    assert added["changed"] == len(ids)

    repeat = client.post(
        f"{PREFIX}/entries/categories/bulk",
        json={"entry_ids": ids, "category_id": category_id},
    ).json()
    assert repeat["changed"] == 0

    removed = client.post(
        f"{PREFIX}/entries/categories/bulk",
        json={"entry_ids": ids, "category_id": category_id, "link": False},
    ).json()
    assert removed["changed"] == len(ids)


def test_bulk_route_is_not_shadowed_by_the_per_entry_route(client):
    ids = _seed(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "Set A"}).json()["id"]
    response = client.post(
        f"{PREFIX}/entries/categories/bulk",
        json={"entry_ids": ids, "category_id": category_id},
    )
    # A shadowed literal path would try to parse "categories" as an int id.
    assert response.status_code == 200


def test_bulk_rejects_an_empty_batch(client):
    _seed(client)
    response = client.post(
        f"{PREFIX}/entries/categories/bulk", json={"entry_ids": [], "category_id": 1}
    )
    assert response.status_code == 422


def test_invalid_sort_is_rejected(client):
    _seed(client)
    assert client.get(f"{PREFIX}/entries", params={"sort": "sideways"}).status_code == 422


def test_case_only_duplicate_category_is_rejected(client):
    assert client.post(f"{PREFIX}/categories", json={"name": "Math"}).status_code == 201
    clash = client.post(f"{PREFIX}/categories", json={"name": "  math  "})
    # "Math" and "math" read as one pile to a learner, and the agent resolves
    # names case-insensitively — allowing both makes the two disagree.
    assert clash.status_code == 409
    assert "already exists" in clash.json()["detail"]
    assert len(client.get(f"{PREFIX}/categories").json()) == 1


def test_rename_onto_an_existing_name_is_a_conflict_not_a_crash(client):
    first = client.post(f"{PREFIX}/categories", json={"name": "Math"}).json()
    second = client.post(f"{PREFIX}/categories", json={"name": "Physics"}).json()

    clash = client.patch(f"{PREFIX}/categories/{second['id']}", json={"name": "Math"})
    # The UNIQUE index used to raise straight through as a 500.
    assert clash.status_code == 409
    assert "already exists" in clash.json()["detail"]

    # Renaming a category to the name it already has is not a clash.
    same = client.patch(f"{PREFIX}/categories/{first['id']}", json={"name": "Math"})
    assert same.status_code == 200

    moved = client.patch(f"{PREFIX}/categories/{first['id']}", json={"name": "Calculus"})
    assert moved.status_code == 200
    assert sorted(c["name"] for c in client.get(f"{PREFIX}/categories").json()) == [
        "Calculus",
        "Physics",
    ]


def test_renaming_a_missing_category_is_404(client):
    assert client.patch(f"{PREFIX}/categories/9999", json={"name": "Ghost"}).status_code == 404


def test_explanation_retry_persists_without_changing_grades_or_losing_on_resubmit(
    client, monkeypatch
):
    import json
    from unittest.mock import AsyncMock

    from deeptutor.services.practice.variants import QuestionVariantStore

    _seed(client)
    entry = next(
        i for i in client.get(f"{PREFIX}/entries").json()["items"] if i["question_id"] == "q1"
    )
    path = f"{PREFIX}/entries/{entry['id']}"
    plans = QuestionVariantStore(client.store.db_path)
    plans.save(entry, {"summary": "Percentages", "variants": []})
    complete = AsyncMock(
        side_effect=['{"explanation":"N/A"}', '{"solution":"Half of $8$ is $4$."}']
    )
    monkeypatch.setattr("deeptutor.services.practice.explanations.complete", complete)
    response = client.post(path + "/explanation")
    assert response.status_code == 200, response.text
    saved = client.get(path).json()
    assert saved["explanation"] == "Half of $8$ is $4$."
    assert saved["variant_plan"]["summary"] == "Percentages"
    for k in ("question", "correct_answer", "user_answer", "is_correct", "result", "updated_at"):
        assert saved[k] == entry[k]
    assert "user_answer" not in json.loads(complete.call_args.args[0])
    assert client.post(path + "/explanation").json() == response.json()
    assert complete.await_count == 2
    asyncio.run(
        client.store.upsert_notebook_entries(entry["session_id"], [{**entry, "explanation": "N/A"}])
    )
    assert client.get(path).json()["explanation"] == saved["explanation"]
    asyncio.run(
        client.store.upsert_notebook_entries(
            entry["session_id"], [{**entry, "question": "New stem"}]
        )
    )
    assert client.get(path).json()["explanation"] == ""


def test_explanation_never_overwrites_concurrent_edits_or_saves_placeholders(client, monkeypatch):
    from unittest.mock import AsyncMock

    entry_id = _seed(client)[0]
    path = f"{PREFIX}/entries/{entry_id}"
    complete = AsyncMock(return_value='{"explanation":"暂无解析"}')
    monkeypatch.setattr("deeptutor.services.practice.explanations.complete", complete)
    assert client.post(path + "/explanation").status_code == 422
    assert client.get(path).json()["explanation"] == ""

    async def edit(*args, **kwargs):
        await client.store.update_notebook_entry(entry_id, {"explanation": "Teacher's solution"})
        return '{"explanation":"Late result"}'

    complete.side_effect = edit
    assert client.post(path + "/explanation").status_code == 409
    assert client.get(path).json()["explanation"] == "Teacher's solution"


def test_explanation_fills_only_missing_parts(client, monkeypatch):
    import json
    from unittest.mock import AsyncMock

    entry_id = _seed(client)[0]
    path = f"{PREFIX}/entries/{entry_id}"
    parts = [
        {
            "question": "Double 2",
            "question_type": "short_answer",
            "correct_answer": "4",
            "explanation": "Add two twos.",
        },
        {
            "question": "Double 3",
            "question_type": "short_answer",
            "correct_answer": "6",
            "explanation": "",
        },
    ]
    response = client.patch(path, json={"question": "Compute.", "parts": parts})
    assert response.status_code == 200, response.text
    complete = AsyncMock(return_value='{"parts":{"1":"Do not replace","2":"Add two threes."}}')
    monkeypatch.setattr("deeptutor.services.practice.explanations.complete", complete)
    response = client.post(path + "/explanation")
    assert response.status_code == 200, response.text
    assert json.loads(complete.call_args.args[0])["missing_parts"] == ["2"]
    saved = client.get(path).json()
    assert saved["parts"][0]["explanation"] == "Add two twos."
    assert saved["parts"][1]["explanation"] == "Add two threes."
    assert saved["explanation"] == "(1) Add two twos.\n\n(2) Add two threes."


def test_explanation_preserves_source_notes_and_skips_unavailable_figure(client, monkeypatch):
    from unittest.mock import AsyncMock

    entry_id = _seed(client)[0]
    path = f"{PREFIX}/entries/{entry_id}"
    complete = AsyncMock(return_value='{"explanation":"Use the definition."}')
    monkeypatch.setattr("deeptutor.services.practice.explanations.complete", complete)
    client.patch(path, json={"explanation": "题源：期末练习"})
    response = client.post(path + "/explanation")
    assert response.json()["explanation"] == "题源：期末练习\n\nUse the definition."
    client.patch(
        path, json={"question": "如图，求面积。![figure](/missing.png)", "explanation": ""}
    )
    assert client.post(path + "/explanation").status_code == 422
    assert complete.await_count == 1
