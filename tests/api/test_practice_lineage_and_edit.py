"""Full-field question editing and mother/variant lineage persistence."""

from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import practice, question_notebook
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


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
