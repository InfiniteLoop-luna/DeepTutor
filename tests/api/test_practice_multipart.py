"""Exercise one multipart question through the public import, paper and exam APIs."""

import csv
from io import StringIO
import json

import pytest

from deeptutor.services.practice.answers import evaluate_answer
from deeptutor.services.practice.importing import normalize_question

SAMPLE = {
    "question": "Given $f(x)=x^2$, answer both questions.",
    "parts": [
        {
            "question": "Find $f(2)$",
            "type": "single_choice",
            "options": ["4", "8"],
            "answer": "A",
            "points": 2,
            "explanation": "Square two.",
            "knowledge_points": ["Evaluation"],
        },
        {
            "question": "Find $f(3)$",
            "type": "fill_blank",
            "answer": "9",
            "points": 6,
            "explanation": "Square three.",
            "textbook_section_id": "b1-2.2",
        },
    ],
}


def _import(client, question=SAMPLE, target="bank"):
    preview = client.post(
        "/practice/import/preview",
        files={"file": ("multi.json", json.dumps([question]).encode())},
        data={"target": target},
    ).json()
    assert not preview["errors"], preview
    saved = client.post("/practice/import/commit", json={"token": preview["token"]})
    assert saved.is_success, saved.text
    return client.get("/bank/entries").json()["items"][0]


def test_multipart_import_review_and_scoring(phase1_app):
    _, repo, client = phase1_app
    entry = _import(client)
    eid = entry["id"]
    assert entry["shared_stem"] == SAMPLE["question"]
    assert entry["parts"][0]["knowledge_points"] == ["Evaluation"]
    assert entry["parts"][1]["textbook_section_id"] == "b1-2.2"
    assert _import(client)["id"] == eid
    assert repo.overview("UTC")["total"] == 1
    url = f"/practice/questions/{eid}"
    assert client.get(url).json()["entry"]["parts"] == entry["parts"]
    assert client.post(url + "/check", json={"answer": '["A"]'}).status_code == 422
    check = client.post(
        url + "/check", json={"answer": '["B", "3^2"]', "include_verdict": True}
    ).json()
    assert check["verdict"] == "partial"
    assert [r["earned_points"] for r in check["part_results"]] == [0, 6]
    body = {
        "answer": '["B","9"]',
        "rating": "good",
        "version": 0,
        "request_id": "multi-rating-check",
    }
    assert client.post(url + "/review", json=body).status_code == 422
    reviewed = client.post(url + "/review", json={**body, "rating": "hard"})
    assert reviewed.is_success and reviewed.json()["verdict"] == "partial"
    assert repo.state(eid)["review_count"] == 1
    assert repo.state(eid)["is_mistake"] == 1


def test_multipart_snapshot_answers_stay_private_and_scores_follow_weights(phase1_app):
    _, repo, client = phase1_app
    entry = _import(client, target="mistakes")
    eid = entry["id"]
    made = client.post("/practice/sets", json={"name": "Test", "entry_ids": [eid]}).json()
    url = "/practice/sets/" + made["id"]
    assert client.get(url).json()["items"][0]["points"] == 8
    assembled = client.post(
        "/practice/sets/assemble",
        json={"blueprint": {"name": "Test", "type_counts": {"multipart": 1}}},
    )
    assert assembled.json()["items"][0]["points"] == 8
    saved = client.put(
        url,
        json={
            "version": 0,
            "name": "Rescaled",
            "items": [{"entry_id": eid, "points": 4}],
            "duration_minutes": 10,
        },
    )
    assert saved.is_success, saved.text
    assert [p["points"] for p in client.get(url + "/print").json()["items"][0]["parts"]] == [1, 3]
    paper = client.post(
        url + "/papers", json={"version": 1, "request_id": "multipart-paper-one"}
    ).json()
    exam = client.post(
        url + "/exams", json={"version": 1, "request_id": "multipart-exam-one"}
    ).json()
    for attempt in (paper, exam):
        assert "correct_answer" not in json.dumps(attempt) and "Square three." not in json.dumps(
            attempt
        )
        assert [p["points"] for p in attempt["items"][0]["parts"]] == [1, 3]
    old_version = repo.state(eid)["version"]
    edited = client.patch(
        f"/bank/entries/{eid}",
        json={"parts": [entry["parts"][0], {**entry["parts"][1], "correct_answer": "10"}]},
    )
    assert edited.is_success, edited.text
    assert repo.state(eid)["version"] == old_version + 1
    graded = client.post(
        f"/practice/papers/{paper['id']}/questions/{eid}/check", json={"answer": '["A","9"]'}
    ).json()
    assert graded["earned_points"] == 4
    assert graded["part_results"][1]["correct_answer"] == "9"
    attempt = "/practice/exams/" + exam["id"]
    assert (
        client.post(
            attempt + "/save", json={"version": 0, "answers": [{"entry_id": eid, "answer": "bad"}]}
        ).status_code
        == 422
    )
    answer = '["A","0"]'
    saved = client.post(
        attempt + "/save", json={"version": 0, "answers": [{"entry_id": eid, "answer": answer}]}
    )
    assert saved.is_success and client.get(attempt).json()["items"][0]["answer"] == answer
    submitted = client.post(attempt + "/submit", json={"version": 1, "answers": []}).json()
    result = submitted["items"][0]["result"]
    assert result["earned_points"] == 1 and result["verdict"] == "partial"
    assert [p["earned_points"] for p in result["part_results"]] == [1, 0]
    assert client.post(attempt + "/mistakes", json={"entry_ids": [eid]}).json()["skipped"] == 1


def test_csv_mixed_pending_and_missing_answers():
    from deeptutor.services.practice.importing import preview

    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["题目", "小问"])
    parts = [
        SAMPLE["parts"][0],
        {"question": "Explain", "type": "short_answer", "answer": "reason"},
    ]
    writer.writerow(["Shared", json.dumps(parts)])
    q = preview(buffer.getvalue().encode(), "parts.csv")["questions"][0]
    pending = evaluate_answer(q, '["A","my reasoning"]')
    assert pending.verdict is None and pending.part_results[0]["earned_points"] == 2
    assert pending.part_results[1]["earned_points"] is None
    assert evaluate_answer(q, "").verdict == "incorrect"
    assert evaluate_answer(q, '["A",""]').verdict == "partial"


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [{}],
        [{"parts": []}],
        [SAMPLE["parts"][0]] * 21,
        [{**SAMPLE["parts"][0], "points": 0}],
        [{**SAMPLE["parts"][0], "points": "inf"}],
        [{**SAMPLE["parts"][0], "knowledge_points": [{}]}],
    ],
)
def test_invalid_parts_fail_as_one_row(bad):
    with pytest.raises(ValueError):
        normalize_question({"question": "x", "parts": bad})


@pytest.mark.parametrize("ai", [False, True])
def test_grading_only_fills_pending_parts(phase1_app, monkeypatch, ai):
    from deeptutor.services.practice import exam_grading

    _, _, client = phase1_app
    parts = [
        SAMPLE["parts"][0],
        {"question": "Explain.", "type": "short_answer", "answer": "reason", "points": 3},
        {"question": "Prove it.", "type": "short_answer", "answer": "proof", "points": 5},
    ]
    entry = _import(client, {"question": "Show your work", "parts": parts})
    eid = entry["id"]
    saved = client.post("/practice/sets", json={"name": "Mixed", "entry_ids": [eid]}).json()
    opened = client.post(
        f"/practice/sets/{saved['id']}/exams",
        json={"version": 0, "request_id": "mixed-grading-abc", "duration_minutes": 5},
    )
    assert opened.is_success, opened.text
    url = f"/practice/exams/{opened.json()['id']}"
    submitted = client.post(
        url + "/submit",
        json={"version": 0, "answers": [{"entry_id": eid, "answer": '["A","idea","derivation"]'}]},
    ).json()
    before = submitted["items"][0]["result"]
    assert [p["earned_points"] for p in before["part_results"]] == [2, None, None]
    grade_url = f"{url}/questions/{eid}/grade"
    for invalid in (1, [1], [2, 6], [0, 0, 1]):
        assert client.post(grade_url, json={"earned_points": invalid}).status_code == 422
    if ai:

        async def complete(prompt, **_kwargs):
            data = json.loads(prompt)
            assert [p["answer"] for p in data["pending_parts"]] == ["idea", "derivation"]
            return json.dumps(
                {"earned_points": [1, 5], "feedback": "Good proof", "error_causes": []}
            )

        monkeypatch.setattr(exam_grading, "complete", complete)
    res = client.post(grade_url, json={"earned_points": None if ai else [1, 5]})
    assert res.is_success, res.text
    result = res.json()["items"][0]["result"]
    assert result["earned_points"] == 8 and result["verdict"] == "partial"
    assert [p["earned_points"] for p in result["part_results"]] == [2, 1, 5]
    assert result["part_results"][0] == before["part_results"][0]
    assert client.post(grade_url, json={"earned_points": [0, 0]}).status_code == 409


def test_part_sections_use_the_importing_workspace(phase1_app):
    _, _, client = phase1_app
    created = client.post(
        "/bank/curriculum/custom",
        json={
            "title": "Algebra",
            "subject_id": "custom-algebra",
            "spec_text": "1 函数\n1.1 二次函数\n1.2 一次函数\n",
        },
    )
    assert created.is_success, created.text
    sections = created.json()["volumes"][0]["chapters"][0]["sections"]
    part = {**SAMPLE["parts"][0], "textbook_section_id": sections[0]["id"]}
    entry = _import(client, {"question": "Compute", "parts": [part]})
    url = f"/bank/entries/{entry['id']}"
    assert entry["parts"][0]["textbook_section_id"] == sections[0]["id"]
    part["textbook_section_id"] = sections[1]["id"]
    assert client.patch(url, json={"parts": [part]}).is_success
    part["textbook_section_id"] = "unknown-subject-v1-2.3"
    assert client.patch(url, json={"parts": [part]}).status_code == 422
