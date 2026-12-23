"""Only new, independent attempts may verify stubborn questions."""

import pytest

from deeptutor.services.practice.review_plan import ReviewPlan
from deeptutor.services.practice.storage import ReviewConflict


def _stubborn(store, repo, seed_entry):
    parent = seed_entry(store)["id"]
    for index in range(3):
        result = repo.review(parent, f"miss-{index}", index, "again", "A")
        assert result["lapses"] == index + 1
    return parent


def _variant(store, seed_entry, parent):
    return seed_entry(
        store,
        question_id="variant",
        question="Evaluate 2 + 2",
        user_answer="",
        result="ungraded",
        parent_entry_id=parent,
        lineage_relation="variant",
    )["id"]


def test_opt_in_guards_manual_resolution_regrade_and_resubmission(phase1_app, seed_entry):
    store, repo, client = phase1_app
    parent = _stubborn(store, repo, seed_entry)
    url = f"/bank/entries/{parent}"
    assert client.patch(url, json={"resolved": True}).is_success
    assert client.patch(url, json={"resolved": False}).is_success
    plan = repo.update_plan(ReviewPlan(verify_stubborn=True))
    assert client.get(url).json()["practice"]["requires_transfer"] is True
    assert client.patch(url, json={"resolved": True}).status_code == 409
    assert client.patch(url, json={"correct_answer": "B", "regrade_current": True}).is_success
    edited = client.get(url).json()
    assert edited["is_correct"] and not edited["resolved"]
    seed_entry(store, user_answer="C", result="correct", is_correct=True)
    assert not client.get(url).json()["resolved"]
    repo.update_plan(plan.model_copy(update={"verify_stubborn": False}))
    assert client.patch(url, json={"resolved": True}).is_success


def test_attempt_after_parent_required_even_for_previously_mastered_variant(phase1_app, seed_entry):
    store, repo, client = phase1_app
    parent = _stubborn(store, repo, seed_entry)
    child = _variant(store, seed_entry, parent)
    url = f"/bank/entries/{parent}"
    repo.update_plan(ReviewPlan(verify_stubborn=True))
    assert repo.review(child, "earlier", 0, "good", "C")["transfer"] is None
    result = repo.review(parent, "independent", 3, "good", "C")
    assert result["transfer"] == "pending" and not result["mastered"]
    assert not result["unmastered_variants"] and result["verification_variant"]["id"] == child
    assert not client.get(url).json()["resolved"]
    before = repo.state(parent)
    for version, (rating, answer, options) in enumerate(
        [
            ("again", "A", {}),
            ("good", "", {"self_report": True}),
            ("hard", "C", {"hints_used": 1}),
            ("hard", "C", {}),
        ],
        start=1,
    ):
        attempt = repo.review(child, f"attempt-{version}", version, rating, answer, **options)
        assert attempt["transfer"] == "failed" and not attempt["mastered"]
        assert not client.get(url).json()["resolved"]
    verified = repo.review(child, "success", 5, "easy", "C")
    assert verified["mastered"] and verified["transfer"] == "passed"
    assert client.get(url).json()["resolved"]
    assert not client.get(url).json()["practice"]["requires_transfer"]
    assert repo.review(child, "success", 5, "easy", "C") == verified
    assert repo.state(parent) == {**before, "version": before["version"] + 1}
    with pytest.raises(ReviewConflict):
        repo.review(parent, "stale", before["version"], "again", "A")
    with repo.connect() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM practice_review_events WHERE entry_id=?", (parent,)
            ).fetchone()[0]
            == 4
        )


def test_missing_variant_and_subsequent_edit_invalidate_old_evidence(phase1_app, seed_entry):
    store, repo, client = phase1_app
    parent = _stubborn(store, repo, seed_entry)
    url = f"/bank/entries/{parent}"
    repo.update_plan(ReviewPlan(verify_stubborn=True))
    own = repo.review(parent, "self", 3, "good", "", self_report=True)
    assert own["transfer"] == "retry_parent" and not own["mastered"]
    pending = repo.review(parent, "correct", 4, "good", "C")
    assert pending["transfer"] == "no_variant" and not pending["mastered"]
    assert not pending["verification_variant"] and not client.get(url).json()["resolved"]
    child = _variant(store, seed_entry, parent)
    assert client.patch(url, json={"question": "Solve x + 2 = 6"}).is_success
    assert repo.review(child, "after-edit", 0, "good", "C")["transfer"] is None
    assert not client.get(url).json()["resolved"]
    assert (
        repo.review(parent, "retry", repo.state(parent)["version"], "good", "C")["transfer"]
        == "pending"
    )
    assert repo.review(child, "retry-child", 1, "good", "C")["transfer"] == "passed"
    assert client.get(url).json()["resolved"]


def test_can_finish_with_a_new_variant_but_not_an_unrelated_question(phase1_app, seed_entry):
    store, repo, client = phase1_app
    parent = _stubborn(store, repo, seed_entry)
    repo.update_plan(ReviewPlan(verify_stubborn=True))
    assert repo.review(parent, "solved", 3, "easy", "C")["transfer"] == "no_variant"
    unrelated = seed_entry(store, question_id="unrelated", result="ungraded")["id"]
    assert repo.review(unrelated, "other", 0, "good", "C")["transfer"] is None
    assert not client.get(f"/bank/entries/{parent}").json()["resolved"]
    child = _variant(store, seed_entry, parent)
    response = client.post(
        f"/practice/questions/{child}/review",
        json={"request_id": "new-variant-pass", "version": 0, "rating": "good", "answer": "C"},
    )
    assert response.status_code == 200 and response.json()["transfer"] == "passed"
    assert client.get(f"/bank/entries/{parent}").json()["resolved"]


def test_disabling_verification_clears_pending_checks(phase1_app, seed_entry):
    store, repo, client = phase1_app
    parent = _stubborn(store, repo, seed_entry)
    child = _variant(store, seed_entry, parent)
    plan = repo.update_plan(ReviewPlan(verify_stubborn=True))
    first = repo.review(parent, "correct", 3, "good", "C")
    assert first["verification_variant"]["id"] == child
    plan = repo.update_plan(plan.model_copy(update={"verify_stubborn": False}))
    repo.update_plan(plan.model_copy(update={"verify_stubborn": True}))
    assert repo.review(child, "after-reset", 0, "good", "C")["transfer"] is None
    assert not client.get(f"/bank/entries/{parent}").json()["resolved"]
