"""Exercise the full blueprint, worksheet and snapshot routes against a real bank."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from zoneinfo import ZoneInfo

import pytest

from deeptutor.services.practice import assembler, assembly_variants

ROUTE = "/practice/sets/assemble"


def test_joint_quotas_move_a_flexible_slot_before_declaring_a_gap(phase1_app, seed_entry):
    store, _, client = phase1_app
    # Greedily taking easy single-choice first would make the fill impossible.
    seed_entry(store, question_id="e1", difficulty="easy", question="Easy choice")
    hard = seed_entry(store, question_id="h1", difficulty="hard", question="Hard choice")
    blank = seed_entry(
        store, question_id="f", question="Easy fill", question_type="fill_in_blank",
        difficulty="easy", options={}, correct_answer="7", explanation="An explanation",
    )
    plan = {
        "name": "Combined quotas",
        "type_counts": {"single_choice": 1, "fill_blank": 1},
        "difficulty_weights": {"easy": 1, "hard": 1},
        "duration_minutes": 20,
    }
    preview = client.post(ROUTE, json={"blueprint": plan}).json()
    assert preview["id"] is None and preview["missing"] == 0
    assert [q["entry_id"] for q in preview["items"]] == [hard["id"], blank["id"]]
    assert all("correct_answer" not in q for q in preview["items"])
    assert client.get("/practice/sets").json() == []
    body = {"blueprint": plan, "save": True, "request_id": "save-same-selection"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(ROUTE, json=body), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    saved = responses[0].json()
    assert saved == responses[1].json()
    assert saved == {**preview, "id": saved["id"]}
    assert len(client.get("/practice/sets").json()) == 1
    assert client.post(ROUTE, json={**body, "blueprint": {"name": "other"}}).status_code == 409
    url = f"/practice/sets/{saved['id']}"
    detail = client.get(url).json()
    assert detail["duration_minutes"] == 20
    assert detail["blueprint"]["type_counts"] == plan["type_counts"]
    worksheet = client.get(url + "/print").json()
    assert worksheet["name"] == plan["name"] and worksheet["duration_minutes"] == 20
    assert [q["id"] for q in worksheet["items"]] == detail["entry_ids"]
    assert worksheet["items"][1]["explanation"] == "An explanation"
    snapshot = client.post(url + "/papers", json={"request_id": "snapshot-after-assembly", "version": 0})
    assert snapshot.status_code == 201
    assert snapshot.json()["blueprint"] == detail["blueprint"]
    assert snapshot.json()["items"][1]["question"] == "Easy fill"
    changed = client.patch(
        f"/bank/entries/{blank['id']}", json={"question": "A new question", "difficulty": "hard"}
    )
    assert changed.is_success
    assert client.post(ROUTE, json=body).status_code == 409
    assert len(client.get("/practice/sets").json()) == 1


def test_unrequested_types_do_not_crowd_out_a_section(phase1_app, seed_entry):
    store, repo, client = phase1_app
    for index, section in enumerate(("b1-1.1", "b1-1.1", "b1-1.2", "b1-1.2", "b1-1.1")):
        item = seed_entry(store, question_id=str(index), options={},
                          question_type="short_answer" if index < 2 else "fill_blank")
        with repo.connect() as conn:
            conn.execute("UPDATE notebook_entries SET textbook_section_id=? WHERE id=?", (section, item["id"]))
    plan = {"name": "Both sections", "preset": "chapter", "section_ids": ["b1-1"],
            "type_counts": {"fill_blank": 2}}
    result = client.post(ROUTE, json={"blueprint": plan}).json()
    assert [item["entry_id"] for item in result["items"]] == [3, 5]


def test_chapter_sampling_includes_descendants_balances_sections_and_reports_gaps(
    phase1_app, seed_entry,
):
    store, repo, client = phase1_app
    for number, section in enumerate(("b1-1.1", "b1-1.1", "b1-1.2", "b1-2.1")):
        entry = seed_entry(store, question_id=f"q{number}", difficulty="easy")
        with repo.connect() as conn:
            conn.execute("UPDATE notebook_entries SET textbook_section_id=? WHERE id=?", (section, entry["id"]))
    plan = {"name": "Chapter test", "preset": "chapter", "section_ids": ["b1-1"], "count": 2}
    result = client.post(ROUTE, json={"blueprint": plan}).json()
    assert [q["entry_id"] for q in result["items"]] == [1, 3]
    plan.pop("count")
    result = client.post(ROUTE, json={"blueprint": plan}).json()
    assert result["requested"] == 17 and result["missing"] == 14
    assert result["missing_types"] == {"single_choice": 5, "multi_choice": 3, "fill_blank": 3, "short_answer": 3}
    assert result["missing_difficulties"] == {"easy": 2, "medium": 9, "hard": 3}
    plan.update({"count": 4, "section_ids": ["b1-1", "b1-1.1", "b1-2"]})
    result = client.post(ROUTE, json={"blueprint": plan}).json()
    assert len({item["entry_id"] for item in result["items"]}) == 4


def test_week_starts_at_local_monday_and_keeps_old_stubborn_mistakes(
    phase1_app, seed_entry, monkeypatch,
):
    store, repo, client = phase1_app
    now = datetime(2026, 12, 7, 0, 10, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    monkeypatch.setattr(assembler.time, "time", lambda: now)
    for idx, (age, lapses) in enumerate([(300, 0), (3600, 1), (864000, 2)]):
        item = seed_entry(store, question_id=f"q{idx}")
        with repo.connect() as conn:
            conn.execute(
                "UPDATE practice_review_state SET first_wrong_at=?, due_at=?, lapses=? WHERE entry_id=?",
                (now-age, now-age+86400, lapses, item["id"]),
            )
    plan = {"name": "Monday review", "preset": "weekly", "count": 4}
    for zone, expected in [("Asia/Shanghai", [3, 1]), ("UTC", [3, 2, 1])]:
        response = client.post(ROUTE, json={"timezone": zone, "blueprint": plan}).json()
        assert [q["entry_id"] for q in response["items"]] == expected
        assert response["missing"] == 4 - len(expected)
        assert response["missing_types"] == response["missing_difficulties"] == {}


def test_weakness_can_opt_into_related_variants_but_never_archived_mothers(
    phase1_app, seed_entry,
):
    store, repo, client = phase1_app
    source = seed_entry(store, question_id="mother", error_causes=["incomplete_cases"])
    other = seed_entry(store, question_id="other", error_causes=["calculation_slip"])
    for parent in (source, other):
        seed_entry(store, question_id=f"child-{parent['id']}", parent_entry_id=parent["id"],
                   lineage_relation="variant", result="ungraded", attempt_count=0)
    plan = {"name": "Targeted", "preset": "weakness", "error_causes": ["incomplete_cases"], "count": 2}
    preview = client.post(ROUTE, json={"blueprint": plan}).json()
    assert preview["missing"] == 1
    plan["use_variants"] = True
    preview = client.post(ROUTE, json={"blueprint": plan}).json()
    assert [q["entry_id"] for q in preview["items"]] == [source["id"], 3]
    assert [q["is_variant"] for q in preview["items"]] == [False, True]
    asyncio.run(store.ensure_notebook_session("hidden", "Archived"))
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET session_id='hidden' WHERE id=?", (source["id"],))
        conn.execute("UPDATE sessions SET deleted_at=100 WHERE id='hidden'")
    result = client.post(ROUTE, json={"blueprint": plan, "save": True}).json()
    assert result["items"] == [] and result["missing"] == 2 and result["id"] is None
    assert client.get("/practice/sets").json() == []


def test_preview_and_concurrent_retry_never_duplicate_generation(phase1_app, seed_entry, monkeypatch):
    store, _, client = phase1_app
    seed_entry(store)
    started, finish = Event(), Event()
    calls = []

    async def generate(store, **kwargs):
        calls.append(kwargs["missing"])
        started.set()
        await asyncio.to_thread(finish.wait, 5)
        return [], ["No valid match"]

    monkeypatch.setattr(assembly_variants, "fill_variant_gaps", generate)
    plan = {"name": "Retry", "count": 3, "generate_variants": True}
    preview = client.post(ROUTE, json={"blueprint": plan}).json()
    assert preview["missing"] == 2 and not calls
    body = {"blueprint": plan, "save": True, "request_id": "once"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, ROUTE, json=body)
        assert started.wait(5)
        try:
            assert client.post(ROUTE, json=body).status_code == 409
        finally:
            finish.set()
        saved = first.result().json()
    assert saved["warnings"] == ["No valid match"] and saved["id"]
    assert client.post(ROUTE, json=body).json() == saved
    assert calls == [2]


@pytest.mark.asyncio
async def test_cancellation_waits_for_pending_claim_before_releasing(phase1_app, monkeypatch):
    store, repo, _ = phase1_app
    started, finish = Event(), Event()
    original = assembler._AssemblyStore.select

    def blocked(*args):
        started.set()
        assert finish.wait(5)
        return original(*args)

    monkeypatch.setattr(assembler._AssemblyStore, "select", blocked)
    plan = {"name": "Cancelled", "generate_variants": True}
    task = asyncio.create_task(assembler.assemble_set(
        store, plan, timezone="UTC", save=True, request_id="retry-after-cancellation"
    ))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    with repo.connect() as conn:
        assert conn.execute("SELECT count(*) FROM practice_assemblies").fetchone()[0] == 0


@pytest.mark.parametrize("fields", [
    {"preset": "weakness"}, {"preset": "chapter"}, {"section_ids": ["bad-id"]},
    {"count": 0}, {"count": 201}, {"type_counts": {"fill_blank": 0}},
    {"type_counts": {"short_answer": 110, "single_choice": 110}},
    {"count": 1, "type_counts": {"fill_blank": 3}}, {"difficulty_weights": {"easy": 0}},
    {"difficulty_weights": {"medium": -1}}, {"error_causes": ["invalid"]},
    {"generate_variants": "true"}, {"duration_minutes": -1}, {"types": ["unknown"]},
])
def test_invalid_blueprint_retains_bank_without_creating_sets(phase1_app, fields):
    _, _, client = phase1_app
    assert client.post(ROUTE, json={"blueprint": {"name": "Bad", **fields}, "save": True}).status_code == 422
    assert client.get("/practice/sets").json() == []
