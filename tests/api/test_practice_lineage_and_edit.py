"""Full-field question editing and mother/variant lineage persistence."""

from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import practice, question_notebook
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.mark.parametrize("has_schedule", [True, False], ids=["scheduled", "unreviewed"])
@pytest.mark.parametrize(
    "patch",
    [
        {"question": "Select the solution"},
        {"question_type": "multi_choice"},
        {"options": {"A": "1", "B": "3", "C": "4"}},
        {"correct_answer": "B"},
        {"explanation": "Divide by two"},
        {"difficulty": "hard"},
        {"textbook_section_id": "b1-1.2"},
        {"ai_judgment": "Misread the equation"},
        {"error_causes": ["careless_reading"]},
    ],
    ids=lambda patch: next(iter(patch)),
)
def test_each_edit_invalidates_open_review_without_rescheduling(
    phase1_app, seed_entry, has_schedule, patch
) -> None:
    store, repo, client = phase1_app
    entry = seed_entry(store, result="incorrect" if has_schedule else "ungraded")
    eid = entry["id"]
    state = client.get(f"/practice/questions/{eid}").json()["state"]

    assert client.patch(f"/bank/entries/{eid}", json=patch).status_code == 200
    assert client.patch(f"/bank/entries/{eid}", json=patch).status_code == 200
    new_state = client.get(f"/practice/questions/{eid}").json()["state"]
    assert new_state == {**state, "version": state["version"] + 1}
    assert client.get(f"/bank/entries/{eid}").json()["updated_at"] == entry["updated_at"]
    if not has_schedule:
        assert client.get(f"/bank/entries/{eid}").json()["practice"] is None

    review = {
        "request_id": "review-after-edit",
        "version": state["version"],
        "rating": "again",
        "answer": "B",
    }
    assert client.post(f"/practice/questions/{eid}/review", json=review).status_code == 409
    review["version"] = new_state["version"]
    saved = client.post(f"/practice/questions/{eid}/review", json=review)
    assert saved.status_code == 200
    assert saved.json()["version"] == repo.state(eid)["version"] == new_state["version"] + 1


def test_review_cannot_pair_old_question_with_new_version(phase1_app, seed_entry, monkeypatch):
    store, _repo, client = phase1_app
    eid = seed_entry(store)["id"]
    get_entry = store.get_notebook_entry

    async def edit_after_loading(entry_id):
        old_entry = await get_entry(entry_id)
        await store.update_notebook_entry(entry_id, {"correct_answer": "B"})
        return old_entry

    monkeypatch.setattr(store, "get_notebook_entry", edit_after_loading)
    opened = client.get(f"/practice/questions/{eid}").json()
    assert opened["entry"]["correct_answer"] == "C"
    response = client.post(
        f"/practice/questions/{eid}/review",
        json={
            "request_id": "old-question-in-flight",
            "version": opened["state"]["version"],
            "rating": "again",
            "answer": "C",
        },
    )
    assert response.status_code == 409


def test_upgrade_replaces_legacy_trigger_and_preserves_review_state(phase1_app, seed_entry):
    store, repo, client = phase1_app
    eid = seed_entry(store)["id"]
    repo.review(eid, "pre-migration", 0, "again", "A")
    before = repo.state(eid)
    with repo.connect() as conn:
        conn.executescript("""
            DROP TRIGGER practice_capture_update;
            DROP TRIGGER practice_invalidate_question;
            DROP TRIGGER practice_release_voided;
            ALTER TABLE notebook_entries DROP COLUMN unreviewed_version;
            CREATE TRIGGER practice_invalidate_question
            AFTER UPDATE OF question, options_json, correct_answer ON notebook_entries
            BEGIN
                UPDATE practice_review_state SET version=version+1 WHERE entry_id=NEW.id;
            END;
        """)
    SQLiteSessionStore(store.db_path)
    SQLiteSessionStore(store.db_path)
    assert repo.state(eid) == before
    assert client.patch(f"/bank/entries/{eid}", json={"explanation": "Edited"}).is_success
    assert repo.state(eid) == {**before, "version": before["version"] + 1}


def test_withdrawing_an_edited_grade_preserves_version_and_does_not_add_a_mistake(
    phase1_app, seed_entry
):
    store, repo, client = phase1_app
    entry = seed_entry(store, is_correct=True, result="correct")
    eid = entry["id"]
    assert client.patch(f"/bank/entries/{eid}", json={"explanation": "Edited"}).is_success
    assert repo.state(eid)["version"] == 1
    with repo.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET result='voided', is_correct=0 WHERE id=?", (eid,)
        )
    state = repo.state(eid)
    assert state["version"] == 2 and not state["is_mistake"]
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET result='incorrect' WHERE id=?", (eid,))
    state = repo.state(eid)
    assert state["version"] == 3 and state["is_mistake"]


def test_regrade_first_mistake_carries_unreviewed_version(phase1_app, seed_entry):
    store, repo, client = phase1_app
    entry = seed_entry(store, correct_answer="B", is_correct=True, result="correct")
    url = f"/bank/entries/{entry['id']}"
    assert client.patch(url, json={"explanation": "Reviewed original"}).is_success
    assert repo.state(entry["id"])["version"] == 1
    assert client.patch(url, json={"correct_answer": "C", "regrade_current": True}).is_success
    state = repo.state(entry["id"])
    assert state["version"] == 2 and state["is_mistake"]
    # Merging a fresh diagnosis in a review must publish one version, too.
    reviewed = repo.review(entry["id"], "new-diag", 2, "again", "B", ai_judgment="Try substitution")
    assert reviewed["version"] == repo.state(entry["id"])["version"] == 3


def test_full_field_edit_bumps_review_version_and_supports_optional_regrade(
    phase1_app, seed_entry
) -> None:
    store, repo, client = phase1_app
    entry = seed_entry(store)
    initial_state = repo.state(entry["id"])
    assert initial_state["version"] == 0

    # Edit type, options, answer key, explanation, difficulty, diagnosis and
    # error causes without asking for a re-grade. The learner's stored verdict
    # and the review anchor must stay untouched.
    res = client.patch(
        f"/bank/entries/{entry['id']}",
        json={
            "question_type": "multi_choice",
            "options": {"A": "2", "B": "3", "C": "4", "D": "5"},
            "correct_answer": "B,D",
            "explanation": "Divide both sides by 2.",
            "difficulty": "medium",
            "error_causes": ["calculation_slip"],
            "ai_judgment": "OCR had wrong answer key.",
        },
    )
    assert res.status_code == 200
    updated = client.get(f"/bank/entries/{entry['id']}").json()
    assert updated["question_type"] == "multi_choice"
    assert updated["options"] == {"A": "2", "B": "3", "C": "4", "D": "5"}
    assert updated["correct_answer"] == "B,D"
    assert updated["explanation"] == "Divide both sides by 2."
    assert updated["difficulty"] == "medium"
    assert updated["error_causes"] == ["calculation_slip"]
    assert updated["ai_judgment"] == "OCR had wrong answer key."
    assert updated["is_correct"] is False
    assert updated["result"] == "incorrect"
    assert updated["updated_at"] == entry["updated_at"]
    assert repo.state(entry["id"])["version"] == 1

    # Now fix the answer key to match the saved answer AND ask for a re-grade.
    regraded = client.patch(
        f"/bank/entries/{entry['id']}",
        json={"correct_answer": "B", "regrade_current": True},
    )
    assert regraded.status_code == 200
    after_regrade = client.get(f"/bank/entries/{entry['id']}").json()
    assert after_regrade["correct_answer"] == "B"
    assert after_regrade["is_correct"] is True
    assert after_regrade["result"] == "correct"
    assert after_regrade["resolved"] is True
    assert after_regrade["score_trend"] == "improved"
    assert repo.state(entry["id"])["version"] == 2


def test_regrade_requires_an_existing_user_answer(phase1_app, seed_entry) -> None:
    store, repo, client = phase1_app
    entry = seed_entry(store, question_id="unanswered", user_answer="")
    res = client.patch(
        f"/bank/entries/{entry['id']}",
        json={"correct_answer": "A", "regrade_current": True},
    )
    assert res.status_code == 200
    after = client.get(f"/bank/entries/{entry['id']}").json()
    assert after["correct_answer"] == "A"
    # Nothing to re-grade, so the stored verdict is left as it was.
    assert after["is_correct"] is False
    assert after["result"] == "incorrect"


def test_switching_choice_to_fill_blank_clears_stale_options(phase1_app, seed_entry) -> None:
    store, _repo, client = phase1_app
    entry = seed_entry(store)

    res = client.patch(
        f"/bank/entries/{entry['id']}",
        json={"question_type": "fill_blank", "correct_answer": "3"},
    )
    assert res.status_code == 200
    after = client.get(f"/bank/entries/{entry['id']}").json()
    assert after["question_type"] == "fill_blank"
    # The stale A/B/C labels must not survive, or the learner would be graded
    # as a multiple-choice answer instead of an equivalent blank value.
    assert after["options"] == {}
    graded = client.post(
        f"/practice/questions/{entry['id']}/check",
        json={"answer": "3.0", "include_verdict": True},
    ).json()
    assert graded["verdict"] == "correct"


def test_lineage_backfill_hydration_and_family_filter(tmp_path, monkeypatch, seed_entry) -> None:
    db_file = tmp_path / "legacy_lineage.db"
    store = SQLiteSessionStore(db_file)
    mother = seed_entry(store, question_id="mother_1", question="Mother quadratic problem?")

    # Simulate a legacy pre-Phase-1 saved variant row (parent_entry_id=NULL,
    # origin_ref='variants:<id>') whose tier only survives in the explanation.
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            """
            INSERT INTO notebook_entries (
                session_id, origin_type, origin_ref, turn_id, question_id,
                question, question_type, options_json, correct_answer, explanation,
                difficulty, source, result, is_correct, created_at, updated_at
            ) VALUES (
                NULL, 'external_import', ?, '', 'legacy_var_1',
                'Legacy reverse variant?', 'short_answer', '{}', '4',
                '【变式定位】条件结论互换｜已知最值反求参数\n\n详细解析',
                'medium', 'deep_question', 'ungraded', 0, 200.0, 200.0
            )
            """,
            (f"variants:{mother['id']}",),
        )
        conn.commit()

    # Re-open the store to run the idempotent lineage backfill migration.
    migrated_store = SQLiteSessionStore(db_file)
    for module in (practice, question_notebook):
        monkeypatch.setattr(module, "get_sqlite_session_store", lambda: migrated_store)
    app = FastAPI()
    app.include_router(question_notebook.router, prefix="/bank")
    app.include_router(practice.router, prefix="/practice")

    with TestClient(app) as client:
        # Also save a brand-new variant through the variants/save API.
        save_res = client.post(
            f"/bank/entries/{mother['id']}/variants/save",
            json={
                "variants": [
                    {
                        "question": "Brand new comprehensive variant?",
                        "question_type": "fill_blank",
                        "options": {},
                        "correct_answer": "1/2",
                        "explanation": "Step-by-step check.",
                        "difficulty": "hard",
                        "variation": "综合拔高｜融合对数性质",
                    }
                ]
            },
        )
        assert save_res.status_code == 200
        new_var_id = save_res.json()["ids"][0]

        mother_detail = client.get(f"/bank/entries/{mother['id']}").json()
        assert len(mother_detail["variant_children"]) == 2
        tiers = {child["variant_tier"] for child in mother_detail["variant_children"]}
        assert tiers == {"reverse", "comprehensive"}

        child_detail = client.get(f"/bank/entries/{new_var_id}").json()
        assert child_detail["parent_entry_id"] == mother["id"]
        assert child_detail["lineage_relation"] == "variant"
        assert child_detail["variant_tier"] == "comprehensive"
        assert child_detail["parent_summary"]["id"] == mother["id"]

        # The list endpoint hydrates lineage in one batch and the family filter
        # returns exactly the mother and her variants.
        seed_entry(migrated_store, question_id="unrelated", question="Unrelated matrix problem?")
        family = client.get("/bank/entries", params={"family_root_id": mother["id"]}).json()
        assert family["total"] == 3
        # An imported child can predate its mother. Even a one-row family
        # page must open on the mother, in either chronological sort.
        for sort in ("oldest", "recent"):
            first = client.get(
                "/bank/entries", params={"family_root_id": mother["id"], "limit": 1, "sort": sort}
            ).json()
            assert first["items"][0]["id"] == mother["id"]
        assert {item["id"] for item in family["items"]} == {
            mother["id"],
            *(c["id"] for c in mother_detail["variant_children"]),
        }

        # Re-opening the store must not duplicate or re-parent anything.
        SQLiteSessionStore(db_file)
        again = client.get(f"/bank/entries/{mother['id']}").json()
        assert {c["id"] for c in again["variant_children"]} == {
            c["id"] for c in mother_detail["variant_children"]
        }
