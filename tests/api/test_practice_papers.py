"""A paper keeps its own questions and marking key for the life of the snapshot."""

from concurrent.futures import ThreadPoolExecutor

from deeptutor.api.routers import practice
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


def make_set(client, ids):
    created = client.post("/practice/sets", json={"name": "Algebra", "entry_ids": ids})
    assert created.status_code == 201
    return f"/practice/sets/{created.json()['id']}"


def test_check_uses_the_opened_paper_even_after_source_edit_and_deletion(phase1_app, seed_entry):
    store, schedules, client = phase1_app
    first = seed_entry(store, correct_answer="B", explanation="Original solution")["id"]
    second = seed_entry(
        store,
        question_id="q2",
        question="Fill both blanks",
        question_type="fill_blank",
        options={},
        correct_answer="2;3",
    )["id"]
    url = make_set(client, [first, second])
    template = {
        "version": 0,
        "name": "Algebra",
        "duration_minutes": 45,
        "blueprint": {"topic": "Algebra"},
        "items": [{"entry_id": second, "points": 5}, {"entry_id": first, "points": 2.5}],
    }
    saved = client.put(url, json=template)
    assert saved.status_code == 200
    request = {"version": saved.json()["version"], "request_id": "open-immutable-001"}
    response = client.post(url + "/papers", json=request)
    assert response.status_code == 201
    paper = response.json()
    paper_url = f"/practice/papers/{paper['id']}"
    assert paper["duration_minutes"] == 45
    assert paper["blueprint"] == {"topic": "Algebra"}
    assert [item["entry_id"] for item in paper["items"]] == [second, first]
    assert paper["items"][1] == {
        "entry_id": first,
        "points": 2.5,
        "question": "Solve 2x = 6",
        "question_type": "single_choice",
        "options": {"A": "2", "B": "3", "C": "4"},
        "multiple_select": False,
    }
    assert all(
        "correct_answer" not in item and "explanation" not in item for item in paper["items"]
    )

    patch = {
        "question": "Changed stem",
        "options": {"A": "6", "B": "9"},
        "correct_answer": "A",
        "explanation": "New solution",
    }
    assert client.patch(f"/bank/entries/{first}", json=patch).status_code == 200
    assert (
        client.patch(f"/bank/entries/{second}", json={"correct_answer": "5;5"}).status_code == 200
    )
    old_state = schedules.state(first)
    graded = client.post(f"{paper_url}/questions/{first}/check", json={"answer": "B"}).json()
    assert graded == {
        "verdict": "correct",
        "matched_blanks": 1,
        "total_blanks": 1,
        "points": 2.5,
        "earned_points": 2.5,
        "correct_answer": "B",
        "explanation": "Original solution",
    }
    assert schedules.state(first) == old_state
    partial = client.post(f"{paper_url}/questions/{second}/check", json={"answer": "2;5"}).json()
    assert (partial["verdict"], partial["earned_points"]) == ("partial", 2.5)

    assert (
        client.put(
            url,
            json={
                **template,
                "version": request["version"],
                "duration_minutes": 10,
                "blueprint": {},
                "items": [{"entry_id": first, "points": 100}],
            },
        ).status_code
        == 200
    )
    assert client.get(paper_url).json() == paper
    assert client.delete(url).status_code == 200
    assert client.delete(f"/bank/entries/{first}").status_code == 200
    assert client.get(paper_url).json() == paper
    assert client.post(url + "/papers", json=request).json() == paper
    wrong = client.post(f"{paper_url}/questions/{first}/check", json={"answer": "A"}).json()
    assert (wrong["verdict"], wrong["earned_points"], wrong["explanation"]) == (
        "incorrect",
        0,
        "Original solution",
    )
    assert (
        client.post(f"{paper_url}/questions/99999/check", json={"answer": "A"}).status_code == 404
    )


def test_frozen_legacy_multi_key_answers_allow_multiple_selections(phase1_app, seed_entry):
    store, _, client = phase1_app
    legacy = seed_entry(store, correct_answer="A,C")["id"]
    option_text = seed_entry(
        store, question_id="comma-in-text", options={"A": "A,B", "B": "other"},
        correct_answer="A,B",
    )["id"]
    invalid = seed_entry(store, question_id="missing-option", correct_answer="A,Z")["id"]
    url = make_set(client, [legacy, option_text, invalid])
    opened = client.post(url + "/papers", json={"version": 0, "request_id": "paper-of-legacy-keys"})
    assert opened.status_code == 201
    paper = opened.json()
    assert [q["multiple_select"] for q in paper["items"]] == [True, False, False]
    assert all("correct_answer" not in q for q in paper["items"])
    paper_url = f"/practice/papers/{paper['id']}"
    assert client.patch(f"/bank/entries/{legacy}", json={"correct_answer": "B"}).is_success
    assert client.get(paper_url).json() == paper
    check = paper_url + f"/questions/{legacy}/check"
    assert client.post(check, json={"answer": "A"}).json()["earned_points"] == 0.5
    assert client.post(check, json={"answer": "A,C"}).json()["earned_points"] == 1
    assert client.post(check, json={"answer": "A,B"}).json()["earned_points"] == 0


def test_concurrent_retries_history_pagination_and_workspace_isolation(
    phase1_app,
    seed_entry,
    monkeypatch,
    tmp_path,
):
    store, _, client = phase1_app
    eid = seed_entry(
        store, question_type="short_answer", options={}, correct_answer="Show your work"
    )["id"]
    url = make_set(client, [eid])
    request = {"version": 0, "request_id": "opening-retry-0001"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(url + "/papers", json=request), range(2)))
    assert [response.status_code for response in responses] == [201, 201]
    original, replay = (response.json() for response in responses)
    assert replay == original
    assert client.post(url + "/papers", json={**request, "version": 1}).status_code == 409
    second = client.post(
        url + "/papers", json={**request, "request_id": "opening-retry-0002"}
    ).json()
    assert second["id"] != original["id"]
    result = client.post(
        f"/practice/papers/{original['id']}/questions/{eid}/check", json={"answer": "Proof"}
    ).json()
    assert result["verdict"] is None and result["earned_points"] is None
    assert result["correct_answer"] == "Show your work"
    assert client.delete(url).status_code == 200

    history = client.get("/practice/papers?limit=1").json()
    assert history["total"] == 2
    (newest,) = history["items"]
    assert newest["created_at"] > 0
    assert newest == {
        "id": second["id"],
        "name": "Algebra",
        "set_id": second["set_id"],
        "question_count": 1,
        "created_at": newest["created_at"],
    }
    assert (
        client.get("/practice/papers?limit=1&offset=1").json()["items"][0]["id"] == original["id"]
    )
    assert client.get("/practice/papers?offset=2").json() == {"total": 2, "items": []}

    other = SQLiteSessionStore(tmp_path / "other.db")
    monkeypatch.setattr(practice, "get_sqlite_session_store", lambda: other)
    assert client.get("/practice/papers").json() == {"total": 0, "items": []}
    assert client.get(f"/practice/papers/{original['id']}").status_code == 404
    assert (
        client.post(
            f"/practice/papers/{original['id']}/questions/{eid}/check", json={"answer": "B"}
        ).status_code
        == 404
    )


def test_failed_open_rolls_back_and_leaves_request_key_reusable(phase1_app, seed_entry):
    store, _, client = phase1_app
    eid = seed_entry(store)["id"]
    url = make_set(client, [eid])
    request = {"version": 1, "request_id": "conflicted-opening"}
    assert client.post(url + "/papers", json=request).status_code == 409
    assert client.get("/practice/papers").json()["total"] == 0
    assert client.delete(f"/bank/entries/{eid}").status_code == 200
    assert client.post(url + "/papers", json={**request, "version": 0}).status_code == 409
    assert client.get("/practice/papers").json()["total"] == 0
    replacement = seed_entry(store)["id"]
    current = client.get(url).json()
    update = client.put(
        url,
        json={
            "version": current["version"],
            "name": "Updated",
            "blueprint": {},
            "duration_minutes": None,
            "items": [{"entry_id": replacement, "points": 1}],
        },
    )
    assert update.status_code == 200
    assert (
        client.post(
            url + "/papers", json={**request, "version": update.json()["version"]}
        ).status_code
        == 201
    )
