"""Timed exam API contracts, with an isolated question bank and no live model."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.services.practice import exam_grading, exams

_START = {"version": 1, "request_id": "exam-request-0001", "duration_minutes": 15}
_IMAGE = {
    "id": "page1",
    "mime_type": "image/png",
    "filename": "work.png",
    "base64": (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
        "/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    ),
}


@pytest.fixture
def exam(phase1_app, seed_entry):
    store, _, client = phase1_app
    choice = seed_entry(store, correct_answer="B", explanation="Divide by 2")["id"]
    blanks = seed_entry(
        store,
        question_id="b",
        question_type="fill_blank",
        options={},
        question="First two primes",
        correct_answer="2;3",
        explanation="Start at two",
        error_causes=["calculation_slip"],
    )["id"]
    written = seed_entry(
        store,
        question_id="c",
        question_type="short_answer",
        options={},
        question="Explain why 8 is even",
        correct_answer="8 = 2 × 4",
        explanation="Factor out 2",
    )["id"]
    created = client.post(
        "/practice/sets", json={"name": "Math", "entry_ids": [choice, blanks, written]}
    )
    assert created.status_code == 201
    url = f"/practice/sets/{created.json()['id']}"
    saved = client.put(
        url,
        json={
            "name": "Math",
            "version": 0,
            "duration_minutes": 10,
            "blueprint": {},
            "items": [
                {"entry_id": choice, "points": 2},
                {"entry_id": blanks, "points": 5},
                {"entry_id": written, "points": 3},
            ],
        },
    )
    assert saved.status_code == 200
    response = client.post(url + "/exams", json=_START)
    assert response.status_code == 201
    paper = response.json()
    return client, f"/practice/exams/{paper['id']}", paper, (choice, blanks, written)


def test_start_retry_history_and_isolation_from_ordinary_paper_checks(exam):
    client, url, paper, (choice, _, written) = exam
    template = f"/practice/sets/{paper['set_id']}"
    assert paper["deadline_at"] == paper["started_at"] + 15 * 60
    assert paper["version"] == 0 and paper["submitted_at"] is None
    assert all(
        q["result"] is None and "correct_answer" not in q and "explanation" not in q
        for q in paper["items"]
    )
    assert client.post(template + "/exams", json=_START).json()["id"] == paper["id"]
    for change, status in [
        ({"duration_minutes": 0}, 422),
        ({"duration_minutes": 12}, 409),
        ({"version": 0}, 409),
    ]:
        assert client.post(template + "/exams", json={**_START, **change}).status_code == status
    assert client.post(template + "/papers", json=_START).status_code == 409
    assert client.get("/practice/papers").json() == {"total": 0, "items": []}
    ordinary = f"/practice/papers/{paper['id']}"
    assert client.get(ordinary).status_code == 404
    assert (
        client.post(f"{ordinary}/questions/{choice}/check", json={"answer": "B"}).status_code == 404
    )
    assert (
        client.post(f"{url}/questions/{written}/grade", json={"earned_points": 1}).status_code
        == 409
    )
    history = client.get("/practice/exams?limit=1").json()
    assert history["total"] == 1
    (summary,) = history["items"]
    assert summary["id"] == paper["id"] and summary["question_count"] == 3
    assert summary["submitted_at"] is None and "items" not in summary
    assert client.get("/practice/exams/unknown").status_code == 404


def test_draft_mixed_submission_grading_failure_and_self_assessment(exam, monkeypatch):
    client, url, _, (choice, blanks, written) = exam
    complete = AsyncMock(side_effect=RuntimeError("private provider detail"))
    monkeypatch.setattr(exam_grading, "complete", complete)
    monkeypatch.setattr(
        exam_grading, "get_llm_config", lambda: SimpleNamespace(binding="openai", model="gpt-4o")
    )
    monkeypatch.setattr(exam_grading, "supports_vision", lambda *_: True)
    draft = {
        "version": 0,
        "answers": [
            {"entry_id": choice, "answer": "B"},
            {"entry_id": written, "answer_images": [_IMAGE]},
        ],
    }
    saved = client.post(url + "/save", json=draft)
    assert saved.status_code == 200 and saved.json()["version"] == 1
    for action in ("/save", "/submit"):
        assert client.post(url + action, json=draft).status_code == 409
    resumed = client.get(url).json()
    assert resumed["items"] == saved.json()["items"] and resumed["items"][2]["answer_images"] == [
        _IMAGE
    ]
    assert all(q["result"] is None for q in resumed["items"])
    submission = {
        "version": 1,
        "answers": [
            {"entry_id": blanks, "answer": "2;5"},
            {"entry_id": written, "flagged": True},
        ],
    }
    submitted = client.post(url + "/submit", json=submission)
    assert submitted.status_code == 200
    report = submitted.json()
    assert report["version"] == 2 and report["submitted_at"] is not None
    assert report["items"][2]["flagged"] and report["items"][2]["answer_images"] == [_IMAGE]
    results = [q["result"] for q in report["items"]]
    assert [(r["verdict"], r["earned_points"]) for r in results] == [
        ("correct", 2),
        ("partial", 2.5),
        (None, None),
    ]
    assert (results[1]["matched_blanks"], results[1]["total_blanks"]) == (1, 2)
    assert results[1]["error_causes"] == ["calculation_slip"]
    assert results[2]["correct_answer"] == "8 = 2 × 4"
    for action in ("/save", "/submit"):
        replay = client.post(
            url + action, json={"version": 2, "answers": [{"entry_id": choice, "answer": "A"}]}
        ).json()
        assert replay["version"] == 2 and replay["items"] == report["items"]
    for eid, status in [(choice, 409), (blanks, 409), (999, 404)]:
        assert (
            client.post(f"{url}/questions/{eid}/grade", json={"earned_points": None}).status_code
            == status
        )
    grade_url = f"{url}/questions/{written}/grade"
    for invalid in [{}, *({"earned_points": n} for n in (-1, 4, True, "2"))]:
        assert client.post(grade_url, json=invalid).status_code == 422
    complete.assert_not_awaited()
    failed = client.post(grade_url, json={"earned_points": None})
    assert failed.status_code == 503 and "private provider detail" not in failed.text
    complete.assert_awaited_once()
    assert client.get(url).json()["items"] == report["items"]
    marked = client.post(grade_url, json={"earned_points": 1.5}).json()
    assert marked["version"] == 3 and marked["submitted_at"] == report["submitted_at"]
    assert marked["items"][2]["result"]["verdict"] == "partial"
    assert marked["items"][2]["result"]["earned_points"] == 1.5
    assert client.post(grade_url, json={"earned_points": 3}).status_code == 409
    assert client.get(url).json()["items"] == marked["items"]
    assert (
        client.get("/practice/exams").json()["items"][0]["submitted_at"] == report["submitted_at"]
    )


def test_ai_feedback_survives_reopening_a_submitted_exam(exam, monkeypatch):
    client, url, _, (_, _, written) = exam
    complete = AsyncMock(
        return_value='{"earned_points":1,"feedback":"Il manque la preuve.","error_causes":["concept"]}'
    )
    monkeypatch.setattr(exam_grading, "complete", complete)
    response = client.post(
        url + "/submit",
        json={"version": 0, "answers": [{"entry_id": written, "answer": "8 est pair"}]},
    )
    assert response.status_code == 200
    complete.assert_not_awaited()
    graded = client.post(
        f"{url}/questions/{written}/grade", json={"earned_points": None, "language": "fr"}
    )
    assert graded.status_code == 200
    complete.assert_awaited_once()
    assert "locale code fr" in complete.await_args.kwargs["system_prompt"]
    result = graded.json()["items"][2]["result"]
    assert result["feedback"] == "Il manque la preuve."
    assert result["error_causes"] == ["concept_confusion"]
    assert result["verdict"] == "partial" and result["earned_points"] == 1
    assert client.get(url).json()["items"][2]["result"] == result


def test_batch_grading_requires_submission_and_only_retries_pending(exam, monkeypatch):
    client, url, _, (_, _, written) = exam
    complete = AsyncMock(
        side_effect=[
            TimeoutError(),
            '{"earned_points":2,"feedback":"Partial","error_causes":["concept"]}',
        ]
    )
    monkeypatch.setattr(exam_grading, "complete", complete)
    assert client.post(url + "/grade", json={}).status_code == 409
    submitted = client.post(
        url + "/submit", json={"version": 0, "answers": [{"entry_id": written, "answer": "4+4"}]}
    ).json()
    complete.assert_not_awaited()
    first = client.post(url + "/grade", json={"language": "ja"}).json()
    assert first["items"] == submitted["items"]
    retry = client.post(url + "/grade", json={"language": "ja"}).json()
    assert retry["items"][-1]["result"]["earned_points"] == 2
    assert retry["items"][:2] == submitted["items"][:2]
    assert "locale code ja" in complete.await_args.kwargs["system_prompt"]
    assert client.post(url + "/grade", json={}).json()["items"] == retry["items"]
    assert complete.await_count == 2


def test_invalid_images_or_invalid_patches_cannot_partially_save(exam):
    client, url, paper, (choice, _, written) = exam
    first = {"entry_id": choice, "answer": "B"}
    invalid = [
        [{**_IMAGE, "base64": "#invalid"}],
        [{**_IMAGE, "mime_type": "image/jpeg"}],
        [{**_IMAGE, "mime_type": "image/svg+xml"}],
        [_IMAGE] * 5,
    ]
    for patch in [
        first,
        {"entry_id": 999},
        *({"entry_id": written, "answer_images": images} for images in invalid),
    ]:
        response = client.post(url + "/save", json={"version": 0, "answers": [first, patch]})
        assert response.status_code == 422
    current = client.get(url).json()
    assert current["version"] == 0 and current["items"] == paper["items"]


def test_compact_autosave_keeps_images_and_returns_full_report_on_timeout(exam, monkeypatch):
    client, url, paper, (_, _, written) = exam
    for version, patch in enumerate([{"answer_images": [_IMAGE]}, {"answer": "8 = 4 + 4"}]):
        saved = client.post(
            url + "/save?compact=true",
            json={"version": version, "answers": [{"entry_id": written, **patch}]},
        )
        assert saved.json() == {"version": version + 1, "submitted_at": None}
    monkeypatch.setattr(exams, "time", SimpleNamespace(time=lambda: paper["deadline_at"]))
    report = client.post(
        url + "/save?compact=true",
        json={"version": 2, "answers": [{"entry_id": written, "answer_images": []}]},
    ).json()
    assert report["submitted_at"] == paper["deadline_at"]
    item = report["items"][-1]
    assert item["answer_images"] == [_IMAGE] and item["answer"] == "8 = 4 + 4"
    assert item["result"]["earned_points"] is None


def test_history_finalizes_expired_draft_and_late_submit_cannot_change_it(exam, monkeypatch):
    client, url, paper, (choice, _, _) = exam
    saved = client.post(
        url + "/save", json={"version": 0, "answers": [{"entry_id": choice, "answer": "B"}]}
    )
    assert saved.status_code == 200
    monkeypatch.setattr(exams, "time", SimpleNamespace(time=lambda: paper["deadline_at"]))
    summary = client.get("/practice/exams").json()["items"][0]
    assert summary["submitted_at"] == paper["deadline_at"]
    late = client.post(
        url + "/submit", json={"version": 1, "answers": [{"entry_id": choice, "answer": "C"}]}
    )
    assert late.json()["items"][0]["answer"] == "B"
    assert late.json()["items"][0]["result"]["earned_points"] == 2
    assert late.json()["submitted_at"] == paper["deadline_at"]
    assert client.get("/practice/exams?offset=1").json() == {"items": [], "total": 1}
