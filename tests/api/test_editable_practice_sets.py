"""Editable sets preserve legacy contracts, order and atomic updates."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from deeptutor.services.practice.sets import PracticeSetStore


def test_edit_add_remove_reorder_and_legacy_contracts(phase1_app, seed_entry):
    store, _, client = phase1_app
    a, b, c = [seed_entry(store, question_id=k, question=k)["id"] for k in "abc"]
    created = client.post("/practice/sets", json={"name": " First ", "entry_ids": [a, b, a]})
    assert created.status_code == 201
    set_id = created.json()["id"]
    url = f"/practice/sets/{set_id}"
    assert created.json() == {"id": set_id, "name": "First", "entry_ids": [a, b]}
    detail = client.get(url).json()
    assert detail == {
        **created.json(),
        "version": 0,
        "duration_minutes": None,
        "blueprint": {},
        "items": [
            {"entry_id": a, "points": 1, "question": "a"},
            {"entry_id": b, "points": 1, "question": "b"},
        ],
    }
    blueprint = {"sections": ["algebra"], "weights": {"easy": 0.3}, "revision": 2}
    update = {
        "name": " Weekly ",
        "version": detail["version"],
        "duration_minutes": 25,
        "blueprint": blueprint,
        "items": [{"entry_id": c, "points": 2.5}, {"entry_id": b}],
    }
    response = client.put(url, json=update)
    assert response.status_code == 200
    saved = response.json()
    assert saved == {
        "id": set_id,
        "name": "Weekly",
        "version": 1,
        "duration_minutes": 25,
        "blueprint": blueprint,
        "entry_ids": [c, b],
        "items": [
            {"entry_id": c, "points": 2.5, "question": "c"},
            {"entry_id": b, "points": 1, "question": "b"},
        ],
    }
    assert client.get(url).json() == saved
    assert client.get("/practice/sets").json() == [
        {"id": set_id, "name": "Weekly", "entry_ids": [c, b]}
    ]
    assert client.patch(url, json={"name": "Renamed"}).json() == {"updated": True}
    assert client.get(url).json()["version"] == 2
    assert client.put(url, json={**update, "version": 1}).status_code == 409
    assert client.put(
        url,
        json={
            **update,
            "version": 2,
            "duration_minutes": None,
            "blueprint": {},
            "items": [{"entry_id": b}, {"entry_id": c, "points": 0.5}],
        },
    ).json()["entry_ids"] == [b, c]
    assert client.delete(url).json() == {"deleted": True}
    assert client.get(url).status_code == 404
    assert client.put(url, json=update).status_code == 404
    assert client.get(f"/bank/entries/{a}").is_success


@pytest.mark.parametrize(
    "invalid",
    [
        {"items": []},
        {"items": [{"entry_id": 1}] * 201},
        {"items": [{"entry_id": 1}] * 2},
        {"items": [{"entry_id": 1, "points": 0}]},
        {"items": [{"entry_id": 1, "points": -2}]},
        {"duration_minutes": 0},
        {"duration_minutes": 1.5},
        {"blueprint": []},
    ],
)
def test_invalid_edits_preserve_metadata_version_and_items(phase1_app, seed_entry, invalid):
    store, _, client = phase1_app
    eid = seed_entry(store)["id"]
    old = client.post("/practice/sets", json={"name": "Original", "entry_ids": [eid]}).json()
    url = f"/practice/sets/{old['id']}"
    original = client.get(url).json()
    response = client.put(
        url,
        json={
            "name": "Changed",
            "version": 0,
            "items": [{"entry_id": eid}],
            **invalid,
        },
    )
    assert response.status_code == 422
    assert client.get(url).json() == original


def test_two_hundred_questions_can_be_reordered(phase1_app):
    store, repo, client = phase1_app
    asyncio.run(store.ensure_notebook_session("set-session", "Practice set"))
    asyncio.run(
        store.upsert_notebook_entries(
            "set-session",
            [{"question_id": str(i), "question": f"Question {i}"} for i in range(200)],
        )
    )
    with repo.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM notebook_entries ORDER BY id")]
    created = client.post("/practice/sets", json={"name": "Full set", "entry_ids": ids})
    assert created.status_code == 201
    ordered_ids = ids[::-1]
    result = client.put(
        f"/practice/sets/{created.json()['id']}",
        json={
            "name": "Full set",
            "version": 0,
            "items": [{"entry_id": eid} for eid in ordered_ids],
        },
    )
    assert result.status_code == 200
    assert len(result.json()["items"]) == 200
    assert result.json()["entry_ids"] == ordered_ids


def test_unavailable_item_rolls_back_earlier_items_and_header(phase1_app, seed_entry):
    store, repo, client = phase1_app
    a, b = [seed_entry(store, question_id=k)["id"] for k in "ab"]
    url = (
        "/practice/sets/"
        + client.post(
            "/practice/sets",
            json={
                "name": "Original",
                "entry_ids": [a, b],
            },
        ).json()["id"]
    )
    asyncio.run(store.ensure_notebook_session("hidden", "Archived"))
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET session_id='hidden' WHERE id=?", (b,))
        conn.execute("UPDATE sessions SET deleted_at=42 WHERE id='hidden'")
    before = client.get(url).json()
    assert before["entry_ids"] == [a]
    for unavailable in (b, 9999):
        response = client.put(
            url,
            json={
                "name": "Changed",
                "version": before["version"],
                "duration_minutes": 60,
                "items": [{"entry_id": a, "points": 5}, {"entry_id": unavailable}],
            },
        )
        assert response.status_code == 404
        assert client.get(url).json() == before
    with repo.connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=NULL WHERE id='hidden'")
    assert client.get(url).json()["entry_ids"] == [a, b]


def test_concurrent_editors_get_one_success_and_one_conflict(phase1_app, seed_entry):
    store, _, client = phase1_app
    eid = seed_entry(store)["id"]
    url = (
        "/practice/sets/"
        + client.post(
            "/practice/sets",
            json={
                "name": "Original",
                "entry_ids": [eid],
            },
        ).json()["id"]
    )
    barrier = Barrier(2)

    def submit(points):
        barrier.wait(timeout=10)
        return client.put(
            url,
            json={
                "name": str(points),
                "version": 0,
                "items": [{"entry_id": eid, "points": points}],
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, (3, 9)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    successful = next(r.json() for r in responses if r.is_success)
    assert client.get(url).json() == successful
    assert successful["version"] == 1


def test_edit_preserves_archived_questions_and_their_points_for_restoration(phase1_app, seed_entry):
    store, repo, client = phase1_app
    a, b, c, d, e, x = [seed_entry(store, question_id=k)["id"] for k in "abcdex"]
    url = (
        "/practice/sets/"
        + client.post(
            "/practice/sets",
            json={
                "name": "Original",
                "entry_ids": [a, b, c, d, e],
            },
        ).json()["id"]
    )
    assert client.put(
        url,
        json={
            "name": "Original",
            "version": 0,
            "items": [
                {"entry_id": eid, "points": points}
                for eid, points in [(a, 1), (b, 2.5), (c, 1), (d, 4.5), (e, 1)]
            ],
        },
    ).is_success
    asyncio.run(store.ensure_notebook_session("archived", "Archived"))
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET session_id='archived' WHERE id IN (?,?)", (b, d))
        conn.execute("UPDATE sessions SET deleted_at=42 WHERE id='archived'")
    original = client.get(url).json()
    assert original["entry_ids"] == [a, c, e]
    metadata_edit = client.put(url, json={**original, "name": "Renamed", "duration_minutes": 5})
    assert metadata_edit.is_success
    edited = client.put(
        url,
        json={
            "name": "Renamed",
            "version": metadata_edit.json()["version"],
            "items": [{"entry_id": eid} for eid in [x, a, e]],
        },
    )
    assert edited.json()["entry_ids"] == [x, a, e]
    open_response = client.post(
        url + "/papers",
        json={
            "version": edited.json()["version"],
            "request_id": "archive-membership-test",
        },
    )
    assert [q["entry_id"] for q in open_response.json()["items"]] == [x, a, e]
    with repo.connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=NULL WHERE id='archived'")
    restored = client.get(url).json()
    assert [q["entry_id"] for q in restored["items"]] == [x, a, b, d, e]
    assert [q["points"] for q in restored["items"]] == [1, 1, 2.5, 4.5, 1]


@pytest.mark.parametrize("leave_archive", ["restore_session", "hard_delete_session"])
def test_visibility_changes_reject_stale_edit_and_open(phase1_app, seed_entry, leave_archive):
    store, repo, client = phase1_app
    a, b = [seed_entry(store, question_id=k)["id"] for k in "ab"]
    asyncio.run(store.ensure_notebook_session("sometimes-hidden", "Archive this source"))
    with repo.connect() as conn:
        conn.execute("UPDATE notebook_entries SET session_id='sometimes-hidden' WHERE id=?", (b,))

    def create(ids):
        new = client.post("/practice/sets", json={"name": "Review", "entry_ids": ids}).json()
        return "/practice/sets/" + new["id"]

    url, unaffected = create([a, b]), create([a])
    first = client.get(url).json()
    assert asyncio.run(store.soft_delete_session("sometimes-hidden"))
    hidden = client.get(url).json()
    assert hidden["version"] == first["version"] + 1 and hidden["entry_ids"] == [a]
    assert client.put(url, json=first).status_code == 409
    assert client.post(url + "/papers", json={
        "version": first["version"], "request_id": "opening-last-visible-revision",
    }).status_code == 409
    assert asyncio.run(getattr(store, leave_archive)("sometimes-hidden"))
    current = client.get(url).json()
    assert current["version"] == hidden["version"] + 1 and current["entry_ids"] == [a, b]
    assert client.put(url, json=hidden).status_code == 409
    assert client.delete(f"/bank/entries/{b}").is_success
    after_delete = client.get(url).json()
    assert after_delete["version"] == current["version"] + 1 and after_delete["entry_ids"] == [a]
    assert client.put(url, json=current).status_code == 409
    assert client.get(unaffected).json()["version"] == 0


def test_archived_questions_count_toward_capacity_when_editing(phase1_app):
    store, repo, client = phase1_app
    asyncio.run(store.ensure_notebook_session("capacity", "Capacity"))
    asyncio.run(store.ensure_notebook_session("archived", "Archived"))
    asyncio.run(
        store.upsert_notebook_entries(
            "capacity",
            [{"question_id": str(i), "question": f"Q{i}"} for i in range(201)],
        )
    )
    with repo.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM notebook_entries ORDER BY id")]
        conn.execute("UPDATE notebook_entries SET session_id='archived' WHERE id=?", (ids[0],))
    url = (
        "/practice/sets/"
        + client.post(
            "/practice/sets",
            json={
                "name": "Full",
                "entry_ids": ids[:200],
            },
        ).json()["id"]
    )
    with repo.connect() as conn:
        conn.execute("UPDATE sessions SET deleted_at=42 WHERE id='archived'")
    before = client.get(url).json()
    assert len(before["items"]) == 199
    rejected = client.put(
        url,
        json={
            "name": "Changed",
            "version": before["version"],
            "items": [{"entry_id": eid} for eid in ids[1:]],
        },
    )
    assert rejected.status_code == 422
    assert "at most 199 visible questions" in rejected.json()["detail"]
    assert client.get(url).json() == before


def test_legacy_migration_is_atomic_and_handles_concurrent_first_opens(phase1_app, seed_entry):
    store, repo, client = phase1_app
    a, b = [seed_entry(store, question_id=k, question=k)["id"] for k in "ab"]
    with repo.connect() as conn:
        conn.executescript("""
            CREATE TABLE practice_sets (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE practice_set_items (
                set_id TEXT NOT NULL REFERENCES practice_sets(id) ON DELETE CASCADE,
                entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, PRIMARY KEY (set_id, entry_id));
            INSERT INTO practice_sets VALUES ('legacy', 'Legacy', 0);
        """)
        conn.executemany("INSERT INTO practice_set_items VALUES ('legacy', ?, ?)", [(a, 9), (b, 2)])
    with repo.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        PracticeSetStore._initialize(conn)
        assert conn.in_transaction
        conn.rollback()
        assert "version" not in {row[1] for row in conn.execute("PRAGMA table_info(practice_sets)")}
    barrier = Barrier(4)

    def open_set(_):
        barrier.wait(timeout=10)
        return PracticeSetStore(store.db_path).get_set("legacy")

    with ThreadPoolExecutor(max_workers=4) as pool:
        copies = list(pool.map(open_set, range(4)))
    expected = {
        "id": "legacy",
        "name": "Legacy",
        "version": 0,
        "duration_minutes": None,
        "blueprint": {},
        "entry_ids": [b, a],
        "items": [
            {"entry_id": b, "points": 1, "question": "b"},
            {"entry_id": a, "points": 1, "question": "a"},
        ],
    }
    assert copies == [expected] * 4
    assert client.get("/practice/sets/legacy").json() == expected
