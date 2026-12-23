"""Exercise FSRS migration, calendar boundaries and the public practice endpoints."""

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from deeptutor.services.practice.review_plan import ReviewPlan
from deeptutor.services.practice.scheduler import DAY, retrievability, schedule
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


def test_fsrs5_reference_sequence():
    # py-fsrs 5.1.3 with learning steps and fuzzing disabled. Practice has its
    # own ten-minute relearning deadline, independent of the memory transition.
    state = {}
    for day, rating, stability, difficulty, days in [
        (0, "good", 3.173, 5.282434422319005, 3),
        (0, "hard", 2.664816680910697, 6.0349502556102195, 3),
        (2, "good", 7.227490771664682, 6.022022191745521, 7),
        (16, "again", 2.031948028237093, 7.294201457582474, 600 / DAY),
        (16, "good", 2.8605179439948842, 7.275480838188703, 3),
        (17, "easy", 8.156652613808097, 6.8167813447437835, 8),
    ]:
        state = schedule(state, rating, day * DAY)
        assert state["stability"] == pytest.approx(stability)
        assert state["memory_difficulty"] == pytest.approx(difficulty)
        assert state["interval_days"] == pytest.approx(days)
    assert state["lapses"] == 1 and state["review_count"] == 6
    assert retrievability(None, None, 0) is None
    assert retrievability(2, 0, 2 * DAY) == pytest.approx(0.9)
    assert schedule({}, "good", 0, 0.98)["interval_days"] < 3
    assert schedule({}, "good", 0, 0.75)["interval_days"] > 3


def test_replay_corrects_import_lapses_without_changing_deadlines_or_receipts(
    phase1_app, seed_entry
):
    store, repo, _ = phase1_app
    entry = seed_entry(store)["id"]
    imported = seed_entry(store, question_id="q2")["id"]
    partial = seed_entry(store, question_id="partial")["id"]
    repo.review(entry, "first", 0, "again", "A", now=DAY)
    outcome = repo.review(entry, "second", 1, "good", "C", now=DAY)
    with repo.connect() as conn:
        conn.execute("UPDATE practice_review_state SET lapses=lapses+3, due_at=1234567")
        conn.execute(
            "UPDATE practice_review_state SET review_count=2, last_review_at=? WHERE entry_id=?",
            (DAY, partial),
        )
        conn.execute("UPDATE practice_review_events SET outcome_json='{\"legacy\":true}'")
        conn.execute("DROP INDEX idx_practice_introduced")
        conn.execute("ALTER TABLE practice_review_events DROP COLUMN introduced")
        for name in ("stability", "memory_difficulty", "due_reason"):
            conn.execute(f"ALTER TABLE practice_review_state DROP COLUMN {name}")
    for _ in range(2):
        SQLiteSessionStore(store.db_path)
        migrated = repo.state(entry)
        assert migrated["stability"] == pytest.approx(outcome["stability"])
        assert migrated["memory_difficulty"] == pytest.approx(outcome["memory_difficulty"])
        assert migrated["lapses"] == 1 and migrated["version"] == migrated["review_count"] == 2
        assert migrated["due_at"] == 1234567 and migrated["due_reason"] == "legacy"
        assert repo.state(imported)["lapses"] == 0
        assert repo.state(imported)["stability"] is None
        assert repo.state(partial)["stability"] is None
        assert repo.state(partial)["memory_difficulty"] is None
        assert repo.state(partial)["lapses"] <= 2
        assert repo.review(entry, "second", 1, "good", "C") == {"legacy": True}
        with repo.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM practice_review_events").fetchone()[0] == 2
    result = repo.review(entry, "third", 2, "good", "C", now=3 * DAY)
    assert result["stability"] == pytest.approx(schedule(outcome, "good", 3 * DAY)["stability"])
    fresh = repo.review(partial, "relearn", 0, "good", "C", now=3 * DAY)
    assert fresh["stability"] == pytest.approx(3.173)
    assert fresh["review_count"] == 3


def test_settings_version_validation_budget_and_dst(phase1_app, seed_entry):
    store, repo, client = phase1_app
    zone = "America/New_York"
    today = datetime(2026, 3, 8, 0, 1, tzinfo=ZoneInfo(zone))
    now = today.timestamp()
    ids = [
        seed_entry(store, question_id=f"new-{i}", result="ungraded", difficulty=level)["id"]
        for i, level in enumerate(("easy", "hard", "hard"))
    ]
    mistake = seed_entry(store, question_id="wrong")["id"]
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET created_at=?", (now - DAY,))
        conn.execute("UPDATE practice_review_state SET due_at=?", (now - DAY,))
    plan = {"daily_new_limit": 1, "desired_retention": 0.96, "balance": False, "timezone": zone}
    saved = client.put("/practice/plan", json=plan)
    assert saved.status_code == 200 and saved.json()["version"] == 1
    assert client.put("/practice/plan", json=plan).status_code == 409
    for invalid in (
        {"daily_new_limit": -1},
        {"desired_retention": 1.0},
        {"timezone": "bad/zone"},
        {"section_ids": ["b1-2"]},
        {"exam_date": "2001-02-03"},
        {
            "exam_date": str(datetime.now(timezone.utc).date() + timedelta(days=3)),
            "section_ids": ["bogus"],
        },
    ):
        assert client.put("/practice/plan", json={**saved.json(), **invalid}).status_code == 422
    assert client.get("/practice/summary").json()["plan"] == saved.json()
    assert repo.queue_count(zone, now=now) == repo.overview(zone, now)["due"] == 2
    assert repo.queue(zone, now=now, difficulty="hard") == [ids[1]]
    assert repo.queue_count(zone, now=now, difficulty="hard") == 1
    assert set(repo.queue(zone, now=now)) == {ids[0], mistake}
    result = repo.review(ids[0], "first", 0, "good", "C", now=now)
    assert result["interval_days"] == 1 and result["desired_retention"] == 0.96
    assert repo.queue(zone, now=now) == [mistake]
    assert repo.overview(zone, now)["remaining_new"] == 0
    tomorrow = (today + timedelta(days=1)).timestamp()
    assert tomorrow == now + 23 * 3600
    assert repo.overview(zone, tomorrow)["remaining_new"] == 1
    assert repo.queue_count(zone, now=tomorrow) == 2
    assert repo.overview(zone, tomorrow)["due"] == 2
    # New question limits don't hold back exam mistakes or retries.
    client.put("/practice/plan", json={**saved.json(), "daily_new_limit": 0}).raise_for_status()
    assert repo.queue(zone, now=tomorrow) == [mistake]
    assert repo.review(mistake, "again", 0, "again", "A", now=tomorrow)["due_at"] == tomorrow + 600
    assert repo.queue(zone, now=tomorrow + 600) == [mistake]


def test_zero_limit_does_not_promise_paused_new_questions_tomorrow(phase1_app, seed_entry):
    store, repo, client = phase1_app
    seed_entry(store, result="ungraded")
    repo.update_plan(ReviewPlan(daily_new_limit=0))
    summary = client.get("/practice/summary").json()
    assert summary["total"] == 1 and summary["due"] == 0
    assert summary["next_due_at"] is None


def test_balancing_and_retention_coverage(phase1_app, seed_entry):
    store, repo, client = phase1_app
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    ids = [
        seed_entry(store, question_id=f"q{i}", textbook_section_id="b1-2.2")["id"] for i in range(4)
    ]
    attempts = [repo.review(key, f"r{key}", 0, "good", "C", now=now) for key in ids[:3]]
    assert [a["interval_days"] for a in attempts] == [3, 2, 4]
    assert attempts[1]["due_reason"] == "balanced"
    assert attempts[1]["model_interval_days"] == 3
    assert repo.review(ids[1], f"r{ids[1]}", 0, "good", "C", now=now) == attempts[1]
    report = repo.analytics("UTC", now=now + 3.173 * DAY)
    subj = report["curriculum_mastery"][0]
    chapter = subj["chapters"][0]
    for level in (report, subj, chapter, chapter["sections"][0]):
        assert level["average_retention"] == pytest.approx(0.9)
        assert level["retention_count"] == 3
    assert client.get("/practice/analytics").json()["retention_count"] == 3
    assert repo.analytics("UTC", now=now + 7 * DAY)["average_retention"] < 0.9
    assert repo.update_plan(ReviewPlan(balance=False)).version == 1
    assert repo.review(ids[3], "last", 0, "good", "C", now=now)["interval_days"] == 3


def test_sprint_uses_chapter_descendants_local_days_and_reversible_deadlines(
    phase1_app, seed_entry
):
    store, repo, _ = phase1_app
    zone = "Asia/Shanghai"
    local = datetime(2026, 12, 13, 20, tzinfo=ZoneInfo(zone))
    now = local.timestamp()
    ids = [
        seed_entry(store, question_id=f"q{i}", textbook_section_id=chapter)["id"]
        for i, chapter in enumerate(("b1-2.2", "b1-2.1", "b1-2.2", "b1-2.1", "x2-5.3"))
    ]
    with repo.connect() as conn:
        conn.execute("UPDATE practice_review_state SET due_at=?", (now + 30 * DAY,))
        conn.execute("UPDATE practice_review_state SET lapses=3 WHERE entry_id=?", (ids[0],))
    plan = repo.update_plan(
        ReviewPlan(timezone=zone, section_ids=["b1-2"], exam_date=local.date() + timedelta(days=2)),
        now=now,
    )
    assert repo.overview(zone, now)["sprint_remaining"] == 4
    assert repo.queue(zone, now=now) == [ids[0], ids[2]]
    assert repo.state(ids[1], now=now)["due_at"] == now + 4 * 3600
    assert repo.queue_count(zone, now=now + 4 * 3600) == 4
    assert repo.queue_count(zone, now=now + 28 * 3600) == 0
    report = repo.analytics(zone, now=now)
    assert report["curriculum_mastery"][0]["due"] == 2
    assert report["stubborn_questions"][0]["due_at"] == now
    result = repo.review(ids[0], "first", 0, "easy", "C", now=now)
    plan = repo.update_plan(plan.model_copy(update={"desired_retention": 0.97}), now=now)
    assert repo.overview(zone, now)["sprint_remaining"] == 3
    assert repo.queue(zone, now=now) == [ids[2]]
    repo.update_plan(ReviewPlan(version=plan.version), now=now)
    assert repo.queue(zone, now=now) == []
    assert repo.state(ids[2], now=now)["due_at"] == now + 30 * DAY
    assert repo.state(ids[0], now=now)["due_at"] == result["due_at"]
    assert asyncio.run(store.get_notebook_entry(ids[0]))["result"] == "incorrect"
