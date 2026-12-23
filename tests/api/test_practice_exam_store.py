"""Timed attempts, isolated snapshots and server-side exam deadlines."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from deeptutor.services.practice import exams
from deeptutor.services.practice.exams import PracticeExamStore
from deeptutor.services.practice.papers import PaperConflict, PracticePaperStore
from deeptutor.services.practice.sets import PracticeSetStore


@pytest.fixture
def exam_clock(monkeypatch):
    clock = SimpleNamespace(now=1_800_000_000.0)
    monkeypatch.setattr(exams, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def test_exam_is_private_and_legacy_papers_remain_available(phase1_app, seed_entry, tmp_path):
    store, _, _ = phase1_app
    entry_id = seed_entry(store, correct_answer="B")["id"]
    set_id = PracticeSetStore(store.db_path).create_set("Quiz", [entry_id])["id"]
    papers = PracticePaperStore(store.db_path)
    regular = papers.open_paper(set_id, "ordinary", 0)
    with papers.connect() as conn:
        # Simulate a notebook opened before timed attempts were introduced.
        conn.execute("DROP TABLE practice_exams")
    attempts = PracticeExamStore(store.db_path)
    with pytest.raises(PaperConflict):
        attempts.start(set_id, 0, "ordinary")
    with pytest.raises(ValueError):
        attempts.start(set_id, 0, "exam", 0)
    assert papers.list_papers(10, 0)["total"] == 1

    exam = attempts.start(set_id, 0, "exam")
    assert exam["duration_minutes"] == 45
    assert exam["version"] == 0
    assert exam["submitted_at"] is None
    (question,) = exam["items"]
    assert question["result"] is None
    assert "correct_answer" not in question and "explanation" not in question
    assert papers.get_paper(regular["id"]) == regular
    assert papers.check(regular["id"], entry_id, "B")["verdict"] == "correct"
    assert [p["id"] for p in papers.list_papers(10, 0)["items"]] == [regular["id"]]
    assert papers.list_papers(10, 0)["total"] == 1
    with pytest.raises(PaperConflict):
        papers.open_paper(set_id, "exam", 0)
    with pytest.raises(LookupError):
        papers.get_paper(exam["id"])
    with pytest.raises(LookupError):
        papers.check(exam["id"], entry_id, "B")
    with pytest.raises(LookupError):
        attempts.get(regular["id"])
    other = PracticeExamStore(tmp_path / "other.db")
    assert other.history(10, 0) == {"items": [], "total": 0}
    with pytest.raises(LookupError):
        other.get(exam["id"])


def test_frozen_key_points_causes_and_incremental_drafts(phase1_app, seed_entry, exam_clock):
    store, _, _ = phase1_app
    choice = seed_entry(store, correct_answer="B", explanation="Original")["id"]
    blanks = seed_entry(
        store,
        question_id="q2",
        question_type="fill_blank",
        options={},
        correct_answer="1;2",
        error_causes=["concept_confusion"],
    )["id"]
    essay = seed_entry(
        store, question_id="q3", question_type="short_answer", options={}, correct_answer="Proof"
    )["id"]
    blank = seed_entry(store, question_id="q4", question_type="short_answer", options={})["id"]
    image = seed_entry(store, question_id="q5", correct_answer="B")["id"]
    sets = PracticeSetStore(store.db_path)
    ids = [choice, blanks, essay, blank, image]
    set_id = sets.create_set("Quiz", ids)["id"]
    sets.update_set(
        set_id,
        version=0,
        name="Geometry",
        duration_minutes=30,
        blueprint={},
        items=[(entry_id, 5 if entry_id == blanks else 2.5) for entry_id in ids],
    )
    attempts = PracticeExamStore(store.db_path)
    exam = attempts.start(set_id, 1, "exam")
    assert exam["duration_minutes"] == 30
    assert exam["deadline_at"] == exam_clock.now + 1800
    assert attempts.start(set_id, 1, "other-exam", 5)["duration_minutes"] == 5
    with pytest.raises(PaperConflict):
        attempts.start(set_id, 1, "exam", 5)
    assert sets.delete_set(set_id)
    with attempts.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET correct_answer='1;3', error_causes_json='[]' WHERE id=?",
            (blanks,),
        )
        conn.execute("DELETE FROM notebook_entries WHERE id=?", (choice,))
    exam_id = exam["id"]
    images = [{"mime_type": "image/png", "base64": "YWJj"}]
    first = attempts.save(
        exam_id,
        0,
        [
            {"entry_id": choice, "answer": "B", "flagged": True},
            {"entry_id": image, "answer": "B", "answer_images": images},
        ],
    )
    assert first["version"] == 1 and all(item["result"] is None for item in first["items"])
    with pytest.raises(PaperConflict):
        attempts.save(exam_id, 0, [{"entry_id": choice, "answer": "C"}])
    with pytest.raises(PaperConflict):
        attempts.submit(exam_id, 0, [])
    for invalid_id in (choice, 9999):
        with pytest.raises(ValueError):
            attempts.save(
                exam_id, 1, [{"entry_id": choice, "answer": "C"}, {"entry_id": invalid_id}]
            )
    assert attempts.start(set_id, 1, "exam") == first
    second = attempts.save(exam_id, 1, [{"entry_id": blanks, "answer": "1;3"}])
    assert PracticeExamStore(store.db_path).get(exam_id) == second

    exam_clock.now += 8
    submitted = attempts.submit(exam_id, 2, [{"entry_id": essay, "answer": "Proof"}])
    assert submitted["version"] == 3
    assert submitted["submitted_at"] == exam_clock.now
    assert submitted["name"] == "Geometry"
    assert [q["entry_id"] for q in submitted["items"]] == ids
    correct, partial, pending, empty, drawing = submitted["items"]
    assert correct["answer"] == "B" and correct["flagged"]
    assert correct["result"]["earned_points"] == 2.5
    assert correct["result"]["explanation"] == "Original"
    assert partial["result"]["verdict"] == "partial"
    assert partial["result"]["earned_points"] == 2.5
    assert partial["result"]["correct_answer"] == "1;2"
    assert partial["result"]["error_causes"] == ["concept_confusion"]
    assert empty["result"]["earned_points"] == 0
    assert empty["result"]["verdict"] == "incorrect"
    assert drawing["answer_images"] == images
    for item in (pending, drawing):
        assert item["result"]["verdict"] is None
        assert item["result"]["earned_points"] is None
    assert attempts.submit(exam_id, 2, [{"entry_id": choice, "answer": "A"}]) == submitted
    assert attempts.save(exam_id, 3, [{"entry_id": choice, "answer": "A"}]) == submitted


def test_image_limit_counts_saved_drafts_and_rolls_back_oversized_patches(
    phase1_app, seed_entry, exam_clock, monkeypatch
):
    store, _, _ = phase1_app
    first = seed_entry(store)["id"]
    second = seed_entry(store, question_id="q2")["id"]
    set_id = PracticeSetStore(store.db_path).create_set("Quiz", [first, second])["id"]
    attempts = PracticeExamStore(store.db_path)
    exam_id = attempts.start(set_id, 0, "with-images")["id"]
    assert exams._MAX_EXAM_IMAGE_BYTES == 32 * 1024 * 1024
    # Exercise both padding lengths without allocating a 32 MiB fixture.
    monkeypatch.setattr(exams, "_MAX_EXAM_IMAGE_BYTES", 5)

    def drawing(entry_id, value):
        return {"entry_id": entry_id, "answer_images": [{"base64": value}]}

    saved = attempts.save(exam_id, 0, [drawing(first, "YWJjZA==")])  # 4 bytes
    for change in (attempts.save, attempts.submit):
        with pytest.raises(ValueError, match="32 MiB"):
            change(exam_id, 1, [drawing(second, "YWI=")])  # 4 + 2
        assert attempts.get(exam_id) == saved
    # Replacing the first image frees room for the second in the same patch.
    submitted = attempts.submit(exam_id, 1, [drawing(first, "YWJj"), drawing(second, "YWI=")])
    assert submitted["submitted_at"] == exam_clock.now
    assert all(item["result"]["verdict"] is None for item in submitted["items"])


@pytest.mark.parametrize("trigger", ["get", "save", "submit", "history", "start"])
def test_deadline_freezes_last_saved_draft(phase1_app, seed_entry, exam_clock, trigger):
    store, _, _ = phase1_app
    entry_id = seed_entry(store, correct_answer="B")["id"]
    set_id = PracticeSetStore(store.db_path).create_set("Quiz", [entry_id])["id"]
    attempts = PracticeExamStore(store.db_path)
    exam = attempts.start(set_id, 0, "exam", 1)
    exam_id = exam["id"]
    exam_clock.now += 59
    assert attempts.save(exam_id, 0, [{"entry_id": entry_id, "answer": "A"}])["version"] == 1
    exam_clock.now += 1
    late = [{"entry_id": entry_id, "answer": "B"}]
    if trigger == "history":
        assert attempts.history(10, 0)["items"][0]["submitted_at"] == exam_clock.now
        with attempts.connect() as conn:
            assert (
                conn.execute("SELECT submitted_at FROM practice_exams").fetchone()[0]
                == exam_clock.now
            )
    elif trigger == "start":
        assert attempts.start(set_id, 0, "exam", 1)["submitted_at"] == exam_clock.now
    elif trigger == "get":
        assert attempts.get(exam_id)["submitted_at"] == exam_clock.now
    else:
        assert getattr(attempts, trigger)(exam_id, 1, late)["submitted_at"] == exam_clock.now

    exam_clock.now += 10
    frozen = attempts.submit(exam_id, 1, late)
    assert frozen["server_now"] == exam_clock.now
    assert frozen["version"] == 2
    assert frozen["submitted_at"] == exam["deadline_at"]
    assert frozen["items"][0]["answer"] == "A"
    assert frozen["items"][0]["result"]["earned_points"] == 0


def test_concurrent_start_and_submit_once_and_history_pagination(
    phase1_app, seed_entry, exam_clock
):
    store, _, _ = phase1_app
    entry_id = seed_entry(store)["id"]
    set_id = PracticeSetStore(store.db_path).create_set("Quiz", [entry_id])["id"]
    attempts = PracticeExamStore(store.db_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(lambda _: attempts.start(set_id, 0, "same-id"), range(2))
        assert first == retry
        submitted, replay = pool.map(
            lambda answer: attempts.submit(
                first["id"], 0, [{"entry_id": entry_id, "answer": answer}]
            ),
            ["A", "B"],
        )
        assert submitted == replay
        assert submitted["version"] == 1
    exam_clock.now += 1
    newest = attempts.start(set_id, 0, "newest")
    page = attempts.history(1, 0)
    assert page["total"] == 2
    assert page["items"] == [
        {
            "id": newest["id"],
            "name": "Quiz",
            "started_at": exam_clock.now,
            "deadline_at": newest["deadline_at"],
            "submitted_at": None,
            "question_count": 1,
        }
    ]
    assert attempts.history(1, 1)["items"][0]["id"] == first["id"]
    assert attempts.history(1, 2) == {"total": 2, "items": []}
