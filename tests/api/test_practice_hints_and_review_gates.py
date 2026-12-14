"""Tiered hints cache, verdict rating gates, transfer candidates and targeted queues."""

from __future__ import annotations

import hashlib
import json

import pytest

from deeptutor.api.routers.quiz_judge import extract_judge_verdict
from deeptutor.services.practice.scheduler import DAY
from deeptutor.services.practice.variants import QuestionVariantStore


@pytest.mark.parametrize(
    "change",
    [
        {"question_type": "multi_choice"},
        {"correct_answer": "B"},
        {"explanation": "Use a different derivation"},
    ],
    ids=lambda change: next(iter(change)),
)
def test_hints_use_current_key_solution_and_mother_analysis(
    phase1_app, seed_entry, monkeypatch, change
):
    store, _repo, client = phase1_app
    entry = seed_entry(store)
    eid = entry["id"]
    plans = QuestionVariantStore(store.db_path)
    plans.save(
        entry,
        {
            "analysis": "Original analysis",
            "core_method": "Original method",
            "reference_answer": "C",
        },
    )
    prompts = []

    async def complete(prompt, **kwargs):
        prompts.append(json.loads(prompt))
        return json.dumps({"hint_1": f"Direction {len(prompts)}", "hint_2": "Try the first step"})

    monkeypatch.setattr("deeptutor.services.practice.hints.complete", complete)
    hints_url = f"/practice/questions/{eid}/hints"
    assert client.post(hints_url, json={}).json()["hint_1"] == "Direction 1"
    assert prompts[0]["core_method"] == "Original method"
    # A different method for the same mother question also changes the hints.
    plans.save(entry, {"analysis": "Second analysis", "core_method": "Second method"})
    assert client.post(hints_url, json={}).json()["hint_1"] == "Direction 2"
    assert prompts[1]["mother_analysis"] == "Second analysis"
    assert client.patch(f"/bank/entries/{eid}", json={"difficulty": "hard"}).is_success
    assert client.post(hints_url, json={}).json()["cached"] is True

    assert client.patch(f"/bank/entries/{eid}", json=change).is_success
    updated = client.get(f"/bank/entries/{eid}").json()
    assert updated["variant_plan"] is None
    assert plans.get(updated) is None
    assert client.post(hints_url, json={}).json()["hint_1"] == "Direction 3"
    assert all(prompts[-1][field] == value for field, value in change.items())
    assert "mother_analysis" not in prompts[-1] and "core_method" not in prompts[-1]
    assert client.post(hints_url, json={}).json()["cached"] is True
    assert len(prompts) == 3
    # A partial new plan cannot inherit the old solution or method.
    plans.save(updated, {"analysis": "New content"})
    assert plans.get(updated)["core_method"] == ""
    assert plans.get(updated)["reference_answer"] == ""


def test_legacy_stem_only_cache_is_not_used_after_upgrade(phase1_app, seed_entry, monkeypatch):
    store, repo, client = phase1_app
    entry = seed_entry(store)
    legacy_digest = hashlib.sha256(
        json.dumps(
            {"q": entry["question"], "o": entry["options"]},
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    with repo.connect() as conn:
        conn.execute(
            """INSERT INTO question_variant_plans (entry_id, question_digest, analysis, updated_at)
               VALUES (?, ?, 'unverified old solution', 0)""",
            (entry["id"], legacy_digest),
        )
        conn.execute(
            """INSERT INTO practice_question_hints VALUES (?, ?, 'old hint', 'old method', 'zh', 0)""",
            (entry["id"], legacy_digest),
        )

    async def complete(prompt, **kwargs):
        assert "unverified old solution" not in prompt
        return '{"hint_1":"New direction","hint_2":"New first step"}'

    monkeypatch.setattr("deeptutor.services.practice.hints.complete", complete)
    assert QuestionVariantStore(store.db_path).get(entry) is None
    fresh = client.post(f"/practice/questions/{entry['id']}/hints", json={}).json()
    assert fresh["cached"] is False and fresh["hint_1"] == "New direction"


def test_hints_cache_invalidate_on_stem_edit(phase1_app, seed_entry, monkeypatch) -> None:
    store, _repo, client = phase1_app
    entry = seed_entry(
        store,
        question_id="hinted_q",
        question="Which values satisfy x^2 = 1?",
        question_type="multi_choice",
        options={"A": "1", "B": "0", "C": "-1"},
        correct_answer="A,C",
    )

    llm_calls = 0

    async def _fake_complete(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        return '{"hint_1": "想一想平方等于正数的实数有几个符号？", "hint_2": "移项因式分解 $(x-1)(x+1)=0$。"}'

    monkeypatch.setattr("deeptutor.services.practice.hints.complete", _fake_complete)

    first = client.post(f"/practice/questions/{entry['id']}/hints", json={"language": "zh"})
    assert first.status_code == 200
    assert first.json()["cached"] is False
    assert "实数" in first.json()["hint_1"]

    cached = client.post(f"/practice/questions/{entry['id']}/hints", json={"language": "zh"})
    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert llm_calls == 1

    # A different language must not reuse the cached Chinese pair.
    english = client.post(f"/practice/questions/{entry['id']}/hints", json={"language": "en"})
    assert english.status_code == 200
    assert english.json()["language"] == "en"
    assert english.json()["cached"] is False
    assert llm_calls == 2

    # Editing the stem changes the digest, so stale hints must be regenerated.
    edit = client.patch(
        f"/bank/entries/{entry['id']}",
        json={"question": "Which real values satisfy x^2 = 4?"},
    )
    assert edit.status_code == 200
    refreshed = client.post(f"/practice/questions/{entry['id']}/hints", json={"language": "zh"})
    assert refreshed.status_code == 200
    assert refreshed.json()["cached"] is False
    assert llm_calls == 3


def test_partial_verdict_and_hint_review_gates_and_transfer_candidates(
    phase1_app, seed_entry, monkeypatch
) -> None:
    store, repo, client = phase1_app
    mother = seed_entry(
        store,
        question_id="multi_q",
        question="Which values satisfy x^2 = 1?",
        question_type="multi_choice",
        options={"A": "1", "B": "0", "C": "-1"},
        correct_answer="A,C",
        textbook_section_id="b1-2.3",
        error_causes=["incomplete_cases"],
    )
    # Add 1 linked unmastered variant.
    client.post(
        f"/bank/entries/{mother['id']}/variants/save",
        json={
            "variants": [
                {
                    "question": "If x^2 = a has roots 2 and -2, find a.",
                    "question_type": "fill_blank",
                    "options": {},
                    "correct_answer": "4",
                    "explanation": "Substitute x=2 into x^2=a -> a=4.",
                    "difficulty": "medium",
                    "variation": "条件结论互换｜反求参数",
                }
            ]
        },
    )

    # Legacy callers still receive the strict boolean, without the verdict frame.
    legacy = client.post(f"/practice/questions/{mother['id']}/check", json={"answer": "A"}).json()
    assert legacy == {"correct": False}

    # Opting into verdicts detects the partially-correct subset.
    chk = client.post(
        f"/practice/questions/{mother['id']}/check",
        json={"answer": "A", "include_verdict": True},
    )
    assert chk.status_code == 200
    assert chk.json()["verdict"] == "partial"
    assert chk.json()["correct"] is False
    assert chk.json()["matched_blanks"] == 1
    assert chk.json()["total_blanks"] == 2

    # Partial answer rejects rating="good", accepts rating="hard".
    ver = repo.state(mother["id"])["version"]
    bad_partial = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_partial_good_01",
            "version": ver,
            "rating": "good",
            "answer": "A",
        },
    )
    assert bad_partial.status_code == 422

    ok_partial = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_partial_hard_01",
            "version": ver,
            "rating": "hard",
            "answer": "A",
        },
    )
    assert ok_partial.status_code == 200
    assert ok_partial.json()["verdict"] == "partial"
    # A partial answer keeps the question flagged as a mistake for another round.
    assert ok_partial.json()["is_mistake"] is True

    # A fully correct answer with hints used also rejects "good".
    ver2 = repo.state(mother["id"])["version"]
    bad_hinted = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_hinted_good_01",
            "version": ver2,
            "rating": "good",
            "answer": "A,C",
            "hints_used": 1,
        },
    )
    assert bad_hinted.status_code == 422

    ok_hinted = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_hinted_hard_01",
            "version": ver2,
            "rating": "hard",
            "answer": "A,C",
            "hints_used": 1,
        },
    )
    assert ok_hinted.status_code == 200
    body = ok_hinted.json()
    assert body["hints_used"] == 1
    assert len(body["unmastered_variants"]) == 1
    assert body["unmastered_variants"][0]["variant_tier"] == "reverse"

    # Replaying the same request_id is idempotent and returns the stored outcome.
    replay = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_hinted_hard_01",
            "version": ver2,
            "rating": "hard",
            "answer": "A,C",
            "hints_used": 1,
        },
    )
    assert replay.status_code == 200
    assert replay.json()["due_at"] == body["due_at"]

    # The same request_id with a different hint count is a conflict.
    conflict = client.post(
        f"/practice/questions/{mother['id']}/review",
        json={
            "request_id": "req_hinted_hard_01",
            "version": ver2,
            "rating": "hard",
            "answer": "A,C",
            "hints_used": 0,
        },
    )
    assert conflict.status_code == 409


def test_targeted_queue_filters_and_stubborn_priority(phase1_app, seed_entry) -> None:
    store, repo, client = phase1_app
    q1 = seed_entry(
        store,
        question_id="q_easy",
        question="Easy set problem",
        textbook_section_id="b1-1.2",
        error_causes=["careless_reading"],
    )
    q2 = seed_entry(
        store,
        question_id="q_stubborn",
        question="Stubborn derivative problem",
        textbook_section_id="x2-5.3",
        error_causes=["incomplete_cases"],
        difficulty="hard",
    )
    now = repo.state(q1["id"])["due_at"] + DAY
    with repo.connect() as conn:
        conn.execute(
            "UPDATE practice_review_state SET due_at=?, lapses=0 WHERE entry_id=?",
            (100.0, q1["id"]),
        )
        conn.execute(
            "UPDATE practice_review_state SET due_at=?, lapses=4 WHERE entry_id=?",
            (200.0, q2["id"]),
        )

    assert repo.overview("UTC", now=now)["stubborn_due"] == 1
    # Overdue first -> q1 (due_at=100) before q2 (due_at=200).
    assert repo.queue("UTC", now=now, priority="overdue") == [q1["id"], q2["id"]]
    # Stubborn first -> q2 (lapses=4) before q1 (lapses=0).
    assert repo.queue("UTC", now=now, priority="stubborn") == [q2["id"], q1["id"]]
    # Filter by chapter prefix "x2-5" (recursive descendant matching).
    assert repo.queue("UTC", now=now, textbook_section_id="x2-5") == [q2["id"]]
    # Filter by error cause.
    assert repo.queue("UTC", now=now, error_cause="incomplete_cases") == [q2["id"]]
    # Filter by difficulty.
    assert repo.queue("UTC", now=now, difficulty="easy") == [q1["id"]]

    # The HTTP surface forwards section, cause and priority filters.
    http_q = client.get(
        "/practice/queue",
        params={
            "timezone": "UTC",
            "textbook_section_id": "b1-1",
            "error_cause": "careless_reading",
            "priority": "stubborn",
        },
    )
    assert http_q.status_code == 200
    assert [item["entry"]["id"] for item in http_q.json()] == [q1["id"]]

    assert client.get("/practice/summary", params={"timezone": "UTC"}).json()["stubborn_due"] >= 1
    unknown = client.get(
        "/practice/queue", params={"timezone": "UTC", "textbook_section_id": "nope-9"}
    )
    assert unknown.status_code == 422


def test_extract_judge_verdict_and_causes() -> None:
    v1, c1 = extract_judge_verdict("✅ 正确：推导完全无误。")
    assert v1 == "correct" and c1 == []

    v2, c2 = extract_judge_verdict("⚠️ 部分正确：求导正确，但忽略了定义域导致分类讨论漏解。")
    assert v2 == "partial"
    assert "incomplete_cases" in c2

    v3, c3 = extract_judge_verdict("❌ Incorrect: sign error during arithmetic calculation.")
    assert v3 == "incorrect"
    assert "calculation_slip" in c3
