"""Incremental, workspace-local import of reviewed high-school mathematics."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import practice
from deeptutor.services.practice import douyin, douyin_extract
from deeptutor.services.practice.douyin import DouyinStore, SyncRequest
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.fixture
def bank(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "bank.db")
    monkeypatch.setattr(practice, "get_sqlite_session_store", lambda: store)
    app = FastAPI()
    app.include_router(practice.router)
    with TestClient(app) as client:
        yield DouyinStore(store.db_path), client


def question(n=2, **changes):
    return {
        "status": "ready",
        "location": "例题 1",
        "knowledge_points": ["导数"],
        "question": f"求 x^{n} 在 x=1 处的导数。",
        "derived_answer": str(n),
        "supplement": f"求导得 {n}x^({n}-1)，代入 1。",
        "check": "由导数定义复核。",
        **changes,
    }


def work(*items, **changes):
    return {
        "title": "高二期中考试数学",
        "stage": "高中数学",
        "video_id": "7398000000000000123",
        "items": list(items) or [question()],
        **changes,
    }


def test_school_level_word_boundaries():
    assert not douyin.excluded("高二期中考试·高中考点")
    assert douyin.excluded("高、中考数学")
    assert douyin.excluded("中 考数学")


def test_preview_and_retries_link_more_sources_without_resetting_progress(bank):
    store, client = bank
    note = {
        "status": "note",
        "location": "说明",
        "knowledge_points": ["导数"],
        "summary": "切线的斜率是切点处的导数。",
    }
    payload = {"works": [work(question(), note), work(video_id="7398000000000000124")]}
    preview = client.post("/douyin/preview", json=payload).json()
    assert preview["created"] == 1 and preview["notes"] == 1
    assert client.get("/douyin").json()["works"] == []
    result = client.post("/douyin/sync", json=payload).json()
    assert result["applied"] and result["preview"] == preview["preview"]
    history = client.get("/douyin").json()
    assert history["sets"][0]["size"] == 1
    assert len(history["works"]) == 2
    (row_id,) = {w["questions"][0]["id"] for w in history["works"]}
    with store.connect() as db:
        original = dict(
            db.execute("SELECT * FROM notebook_entries WHERE id=?", (row_id,)).fetchone()
        )
        assert original["result"] == "ungraded"
        assert store.overview("UTC")["mistakes"] == 0
        db.execute("UPDATE practice_sets SET name='我的练习'")
    first = store.state(row_id)
    store.review(row_id, "my-review", first["version"], "good", "2")
    state = store.state(row_id)
    retry = client.post("/douyin/sync", json=payload).json()
    assert retry["skipped"] == 3 and not retry["preview"]
    assert store.history() == {**history, "sets": [{**history["sets"][0], "name": "我的练习"}]}
    extra = store.sync(
        SyncRequest(works=[work(question(), question(3)), work(video_id="9")]), commit=True
    )
    assert (extra["created"], extra["linked"], extra["skipped"]) == (1, 1, 1)
    assert store.state(row_id) == state
    assert store.history()["sets"] == [{**history["sets"][0], "size": 2, "name": "我的练习"}]
    assert len(store.history()["works"]) == 3


@pytest.mark.parametrize(
    "bad",
    [
        work(stage="待确认"),
        work(title="中 考 压轴题"),
        work(title="初高中衔接"),
        work(question(), question(3, check="初三题")),
        work(title="９年级数学"),
        work(title="初升高暑期班"),
        work(stage="初中数学"),
    ],
)
def test_rejects_entire_mixed_work_and_duplicates_in_same_batch(bank, bad):
    store, _ = bank
    result = store.sync(SyncRequest(works=[bad, work()]), commit=True)
    assert result["excluded"] == 1 and not store.history()["works"]


def test_invalid_clips_conflicting_answers_and_unknown_fields(bank):
    store, client = bank
    assert client.post("/douyin/sync", json={"works": [work(video_id=123)]}).status_code == 422
    assert client.post("/douyin/sync", json={"works": [work(url="bogus")]}).status_code == 422
    bad = work(
        question(status="needs_review"),
        question(location=""),
        question(check=""),
        question(video_answer="2"),
        question(supplement=""),
        question(knowledge_points=[]),
        question(textbook_section_id="unknown"),
        question(),
        question(derived_answer="9"),
    )
    r = store.sync(SyncRequest(works=[bad]), commit=True)
    assert len(r["issues"]) == 8 and not store.history()["works"]
    store.sync(SyncRequest(works=[work()]), commit=True)
    changed = store.sync(
        SyncRequest(works=[work(question(derived_answer="4"), video_id="123")]), commit=True
    )
    assert changed["issues"] and len(store.history()["works"]) == 1


def test_parallel_updates_and_atomic_rollback(bank, monkeypatch):
    store, _ = bank
    request = SyncRequest(works=[work()])
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: store.sync(request, commit=True), range(3)))
    assert sum(r["created"] for r in results) == 1
    assert sum(r["skipped"] for r in results) == 2
    before = store.history()

    def fail(*args):
        raise RuntimeError("set not saved")

    monkeypatch.setattr(douyin, "_append_sets", fail)
    with pytest.raises(RuntimeError):
        store.sync(SyncRequest(works=[work(question(5))]), commit=True)
    assert before == store.history()
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM notebook_entries").fetchone()[0] == 1


def test_full_set_and_workspace_isolation(bank, tmp_path):
    store, _ = bank
    store.sync(SyncRequest(works=[work(*(question(n) for n in range(2, 202)))]), commit=True)
    store.sync(SyncRequest(works=[work(question(300))]), commit=True)
    assert [s["size"] for s in store.history()["sets"]] == [200, 1]
    other = SQLiteSessionStore(tmp_path / "other.db")
    assert not DouyinStore(other.db_path).history()["works"]


def test_extract_and_frames_are_explicit_drafts_only(bank, monkeypatch):
    store, client = bank
    llm = AsyncMock()
    monkeypatch.setattr(douyin_extract, "get_llm_client", lambda: llm)

    def draft(text):
        return client.post("/douyin/extract", json={"title": "高二数学", "text": text})

    assert draft("中考题").json() == []
    llm.complete.assert_not_called()
    llm.complete.return_value = json.dumps({"stage": "高中数学", "items": [question()]})
    response = draft("导数题")
    assert response.status_code == 200 and response.json()[0]["derived_answer"] == "2"
    llm.complete.return_value = json.dumps({"stage": "高中数学", "items": [question(check="初中")]})
    assert draft("导数题").json() == []
    llm.complete.return_value = "invalid JSON"
    assert draft("导数题").status_code == 422
    monkeypatch.setattr(practice, "read_frames", lambda data: "题面")
    files = [("frames", ("p.png", b"test", "image/png"))]
    assert client.post("/douyin/frames", files=files).json() == {"text": "题面"}
    assert client.post("/douyin/frames", files=files * 5).status_code == 422
    assert not store.history()["works"]


def test_numeric_answers_and_empty_fields_are_allowed_only_in_model_drafts(bank, monkeypatch):
    store, client = bank
    llm = AsyncMock()
    monkeypatch.setattr(douyin_extract, "get_llm_client", lambda: llm)
    rows = [
        question(0, video_answer=None, derived_answer=0, options=[], textbook_section_id=None),
        question(
            question_type="single_choice",
            options={"A": 1, "B": 2},
            video_answer="B",
            derived_answer=None,
        ),
        {"status": "note", "location": "画面 3", "summary": "幂函数求导", "question_type": ""},
    ]
    llm.complete.return_value = json.dumps({"stage": "高中数学", "items": rows})
    payload = {"title": "高二数学", "text": "导数题"}
    response = client.post("/douyin/extract", json=payload)
    assert response.status_code == 200
    first, second, note = response.json()
    assert first["derived_answer"] == "0" and first["video_answer"] == ""
    assert first["options"] == {} and first["textbook_section_id"] == ""
    assert second["options"] == {"A": "1", "B": "2"} and second["video_answer"] == "B"
    assert note["status"] == "note"
    assert client.post("/douyin/sync", json={"works": [work(*rows)]}).status_code == 422
    llm.complete.return_value = json.dumps(
        {"stage": "高中数学", "items": [question(derived_answer=False)]}
    )
    assert client.post("/douyin/extract", json=payload).status_code == 422
    assert not store.history()["works"]
