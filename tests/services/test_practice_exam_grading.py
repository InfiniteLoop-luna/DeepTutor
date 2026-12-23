"""Submitted exam grading against temporary stores and stubbed model responses."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.services.practice import exam_grading
from deeptutor.services.practice.exam_grading import ExamGradingUnavailable, grade_exam_question
from deeptutor.services.practice.exams import PracticeExamStore
from deeptutor.services.practice.papers import PaperConflict
from deeptutor.services.practice.sets import PracticeSetStore

pytestmark = pytest.mark.asyncio

_IMAGES = [
    {"base64": "YWJj", "filename": "first.png", "mime_type": "image/png"},
    {"base64": "ZGVm", "filename": "next.jpg", "mime_type": "image/jpeg"},
]


async def _exam(store, *, images=None, submit=True, extra_written=0):
    await store.ensure_notebook_session("exam", "Exam")
    ids = []
    questions = [
        ("open", "short_answer", "Solve x² = 4", "±2"),
        ("objective", "fill_blank", "Sum of 2 and 3", "5"),
        ("other", "short_answer", "Describe a square", "four equal sides, four right angles"),
    ]
    questions.extend(
        (f"extra-{i}", "short_answer", f"Explain why {2 * i} is even", f"2 × {i}")
        for i in range(1, extra_written + 1)
    )
    for key, kind, question, correct in questions:
        await store.upsert_notebook_entries(
            "exam",
            [
                {
                    "question_id": key,
                    "question": question,
                    "question_type": kind,
                    "correct_answer": correct,
                    "explanation": f"Solution for {key}",
                    "result": "incorrect",
                    "error_causes": ["calculation_slip"],
                }
            ],
        )
        ids.append((await store.find_notebook_entry("exam", key))["id"])
    sets = PracticeSetStore(store.db_path)
    template = sets.get_set(sets.create_set("Exam", ids)["id"])
    updated = sets.update_set(
        template["id"],
        version=template["version"],
        name="Exam",
        duration_minutes=30,
        blueprint={},
        items=[(i, 4) for i in ids],
    )
    exams = PracticeExamStore(store.db_path)
    paper = exams.start(updated["id"], updated["version"], "request")
    if not submit:
        return paper
    return exams.submit(
        paper["id"],
        paper["version"],
        [
            {"entry_id": ids[0], "answer": "" if images else "2", "answer_images": images or []},
            {"entry_id": ids[1], "answer": "5"},
            {"entry_id": ids[2], "answer": "four equal sides"},
            *({"entry_id": eid, "answer": "divisible by 2"} for eid in ids[3:]),
        ],
    )


async def _grade(store, exam, index, score=None):
    return await grade_exam_question(
        store, exam["id"], exam["items"][index]["entry_id"], earned_points=score, language="zh"
    )


async def test_requires_submission_and_pending_result(sqlite_store, monkeypatch):
    complete = AsyncMock()
    monkeypatch.setattr(exam_grading, "complete", complete)
    paper = await _exam(sqlite_store, submit=False)
    with pytest.raises(PaperConflict):
        await _grade(sqlite_store, paper, 0)
    with pytest.raises(PaperConflict):
        await exam_grading.grade_pending_exam(sqlite_store, paper["id"], language="zh")
    exams = PracticeExamStore(sqlite_store.db_path)
    submitted = exams.submit(
        paper["id"], paper["version"], [{"entry_id": paper["items"][1]["entry_id"], "answer": "5"}]
    )
    for index in (0, 1):
        for score in (None, 1):
            with pytest.raises(PaperConflict):
                await _grade(sqlite_store, submitted, index, score)
    with pytest.raises(LookupError):
        await grade_exam_question(sqlite_store, paper["id"], 999, earned_points=2, language="en")
    with pytest.raises(LookupError):
        await grade_exam_question(sqlite_store, "unknown", 1, earned_points=None, language="en")
    assert exams.get(paper["id"])["version"] == submitted["version"]
    complete.assert_not_awaited()


async def test_whole_exam_limits_parallel_grading_and_retries_only_failures(
    sqlite_store, monkeypatch
):
    exam = await _exam(sqlite_store, extra_written=4)
    exam = await _grade(sqlite_store, exam, 0, 0)
    pending = [q["question"] for q in exam["items"][2:]]
    failed = pending[1]
    active = peak = 0
    calls = []
    first_wave = asyncio.Event()

    async def complete(prompt, **kwargs):
        nonlocal active, peak
        question = json.loads(prompt)["question"]
        calls.append(question)
        active += 1
        peak = max(peak, active)
        if active == 3:
            first_wave.set()
        try:
            await asyncio.wait_for(first_wave.wait(), 5)
            # Keep the first wave busy while any unbounded extra requests start.
            await asyncio.sleep(0.05)
            if question == failed and calls.count(failed) == 1:
                raise TimeoutError()
            return json.dumps({"earned_points": 3, "feedback": question})
        finally:
            active -= 1

    monkeypatch.setattr(exam_grading, "complete", complete)
    first = await exam_grading.grade_pending_exam(sqlite_store, exam["id"], language="zh")
    assert peak == 3
    assert sorted(calls) == sorted(pending)
    assert first["items"][:2] == exam["items"][:2]
    assert first["submitted_at"] == exam["submitted_at"]
    for before, after in zip(exam["items"][2:], first["items"][2:], strict=True):
        if before["question"] == failed:
            assert after == before
        else:
            assert after["result"]["feedback"] == before["question"]
            assert after["result"]["earned_points"] == 3
    assert PracticeExamStore(sqlite_store.db_path).get(exam["id"])["items"] == first["items"]

    calls_before_retry = len(calls)
    second = await exam_grading.grade_pending_exam(sqlite_store, exam["id"], language="zh")
    assert calls[calls_before_retry:] == [failed]
    assert all(q["result"]["earned_points"] == 3 for q in second["items"][2:])
    again = await exam_grading.grade_pending_exam(sqlite_store, exam["id"], language="zh")
    assert again["items"] == second["items"]
    assert again["version"] == second["version"]
    assert calls[calls_before_retry:] == [failed]


async def test_concurrent_whole_exam_request_skips_in_flight_questions(sqlite_store, monkeypatch):
    exam = await _exam(sqlite_store, extra_written=3)
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def complete(prompt, **kwargs):
        calls.append(json.loads(prompt)["question"])
        if len(calls) == 3:
            started.set()
        await asyncio.wait_for(release.wait(), 5)
        return '{"earned_points":4,"feedback":"Correct."}'

    monkeypatch.setattr(exam_grading, "complete", complete)
    first = asyncio.create_task(
        exam_grading.grade_pending_exam(sqlite_store, exam["id"], language="zh")
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        other = PracticeExamStore(sqlite_store.db_path)
        duplicate = await exam_grading.grade_pending_exam(other, exam["id"], language="zh")
        assert duplicate["items"] == exam["items"]
        assert len(calls) == 3
    finally:
        release.set()
        graded = await first
    assert sorted(calls) == sorted(
        q["question"] for q in exam["items"] if q["result"]["verdict"] is None
    )
    assert all(q["result"]["earned_points"] == 4 for q in graded["items"])


async def test_self_assessment_bounds_and_single_write(sqlite_store, monkeypatch):
    complete = AsyncMock()
    monkeypatch.setattr(exam_grading, "complete", complete)
    exam = await _exam(sqlite_store, images=_IMAGES)
    for invalid in (-1, True, "2", 4.1, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            await _grade(sqlite_store, exam, 0, invalid)
    first = await _grade(sqlite_store, exam, 0, 1.5)
    assert first["version"] == exam["version"] + 1
    assert first["items"][0]["answer_images"] == _IMAGES
    assert first["items"][0]["result"] == {
        **exam["items"][0]["result"],
        "earned_points": 1.5,
        "verdict": "partial",
        "error_causes": ["calculation_slip"],
    }
    for score in (1.5, 4, None):
        with pytest.raises(PaperConflict):
            await _grade(sqlite_store, exam, 0, score)
    final = await _grade(sqlite_store, exam, 2, 4)
    assert final["items"][2]["result"]["verdict"] == "correct"
    assert final["items"][2]["result"]["error_causes"] == []
    assert final["items"][1] == exam["items"][1]
    assert final["items"][0] == first["items"][0]
    assert final["submitted_at"] == exam["submitted_at"]
    complete.assert_not_awaited()


async def test_image_grading_uses_only_one_frozen_question(sqlite_store, monkeypatch):
    exam = await _exam(sqlite_store, images=_IMAGES)
    exams = PracticeExamStore(sqlite_store.db_path)
    with exams.connect() as conn:
        conn.execute(
            "UPDATE notebook_entries SET correct_answer='changed', question='new question'"
        )
    complete = AsyncMock(
        return_value=json.dumps(
            {
                "earned_points": 2,
                "feedback": "遗漏负根。",
                "error_causes": ["unknown", "漏解", "incomplete_cases"],
                "correct_answer": "invented key",
            }
        )
    )
    monkeypatch.setattr(exam_grading, "complete", complete)
    monkeypatch.setattr(
        exam_grading, "get_llm_config", lambda: SimpleNamespace(binding="openai", model="gpt-4o")
    )
    monkeypatch.setattr(exam_grading, "supports_vision", lambda *_: False)
    with pytest.raises(ExamGradingUnavailable):
        await _grade(sqlite_store, exam, 0)
    complete.assert_not_awaited()
    monkeypatch.setattr(exam_grading, "supports_vision", lambda *_: True)
    graded = await _grade(sqlite_store, exam, 0)
    complete.assert_awaited_once()
    kwargs = complete.await_args.kwargs
    assert kwargs["allow_image_fallback"] is False
    blocks = kwargs["messages"][1]["content"]
    assert [part["image_url"]["url"] for part in blocks[1:]] == [
        "data:image/png;base64,YWJj",
        "data:image/jpeg;base64,ZGVm",
    ]
    assert json.loads(blocks[0]["text"]) == {
        "question": "Solve x² = 4",
        "question_type": "short_answer",
        "options": {},
        "answer": "",
        "points": 4,
        "correct_answer": "±2",
        "explanation": "Solution for open",
    }
    assert graded["items"][0]["result"] == {
        **exam["items"][0]["result"],
        "earned_points": 2,
        "verdict": "partial",
        "feedback": "遗漏负根。",
        "error_causes": ["incomplete_cases"],
    }
    assert graded["items"][1:] == exam["items"][1:]
    assert exams.get(exam["id"])["items"] == graded["items"]


async def test_unusable_model_responses_leave_submission_intact(sqlite_store, monkeypatch):
    exam = await _exam(sqlite_store)
    complete = AsyncMock(
        side_effect=[
            TimeoutError(),
            RuntimeError("provider internals"),
            "cannot tell",
            '{"earned_points":5,"feedback":"invalid"}',
            '{"earned_points":true,"feedback":"invalid"}',
            '{"earned_points":null,"feedback":"unclear"}',
            '{"earned_points":2,"feedback":"  "}',
            '{"earned_points":4,"feedback":"valid","error_causes":["formula"]}',
        ]
    )
    monkeypatch.setattr(exam_grading, "complete", complete)
    for _ in range(7):
        with pytest.raises(ExamGradingUnavailable) as exc:
            await _grade(sqlite_store, exam, 0)
        assert "provider internals" not in str(exc.value)
        now = PracticeExamStore(sqlite_store.db_path).get(exam["id"])
        assert now["items"] == exam["items"]
        assert now["version"] == exam["version"]
    graded = await _grade(sqlite_store, exam, 0)
    assert graded["items"][0]["result"]["verdict"] == "correct"
    assert graded["items"][0]["result"]["error_causes"] == []


async def test_other_worker_claim_expires_and_old_owner_cannot_overwrite(sqlite_store, monkeypatch):
    exam = await _exam(sqlite_store)
    worker = PracticeExamStore(sqlite_store.db_path)
    key = (exam["id"], exam["items"][0]["entry_id"])
    clock = SimpleNamespace(time=lambda: 1000)
    monkeypatch.setattr(exam_grading, "time", clock)
    complete = AsyncMock(return_value='{"earned_points":2,"feedback":"One root missing."}')
    monkeypatch.setattr(exam_grading, "complete", complete)
    exam_grading._reserve_inference(worker, *key, "first")
    with pytest.raises(PaperConflict, match="already being graded"):
        await _grade(sqlite_store, exam, 0)
    complete.assert_not_awaited()
    clock.time = lambda: 1200
    exam_grading._reserve_inference(worker, *key, "second")
    exam_grading._release_inference(worker, *key, "first")
    with pytest.raises(PaperConflict, match="superseded"):
        exam_grading._record(worker, *key, {"earned_points": 4, "verdict": "correct"}, "first")
    with pytest.raises(PaperConflict, match="already being graded"):
        await _grade(sqlite_store, exam, 0)
    clock.time = lambda: 1400
    graded = await _grade(sqlite_store, exam, 0)
    assert graded["items"][0]["result"]["earned_points"] == 2
    complete.assert_awaited_once()


async def test_cancelled_inference_releases_claim_for_retry(sqlite_store, monkeypatch):
    exam = await _exam(sqlite_store)
    complete = AsyncMock(
        side_effect=[asyncio.CancelledError(), '{"earned_points":1,"feedback":"Partial."}']
    )
    monkeypatch.setattr(exam_grading, "complete", complete)
    with pytest.raises(asyncio.CancelledError):
        await _grade(sqlite_store, exam, 0)
    graded = await _grade(sqlite_store, exam, 0)
    assert graded["items"][0]["result"]["earned_points"] == 1


@pytest.mark.parametrize("same_question", [False, True])
async def test_late_model_response_cannot_undo_manual_grade(
    sqlite_store, monkeypatch, same_question
):
    exam = await _exam(sqlite_store)
    started, resume = asyncio.Event(), asyncio.Event()

    async def complete(*args, **kwargs):
        started.set()
        await asyncio.wait_for(resume.wait(), 5)
        return '{"earned_points":3,"feedback":"One step missing."}'

    monkeypatch.setattr(exam_grading, "complete", complete)
    pending = asyncio.create_task(_grade(sqlite_store, exam, 0))
    await asyncio.wait_for(started.wait(), 5)
    try:
        with pytest.raises(PaperConflict):
            await _grade(sqlite_store, exam, 0)
        manual_index = 0 if same_question else 2
        await _grade(sqlite_store, exam, manual_index, 0)
    finally:
        resume.set()
    if same_question:
        with pytest.raises(PaperConflict):
            await pending
    else:
        await pending
    saved = PracticeExamStore(sqlite_store.db_path).get(exam["id"])
    assert saved["version"] == exam["version"] + (1 if same_question else 2)
    assert saved["items"][manual_index]["result"]["verdict"] == "incorrect"
    assert saved["items"][0]["result"]["earned_points"] == (0 if same_question else 3)
