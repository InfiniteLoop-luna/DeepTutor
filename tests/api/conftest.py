"""Shared fixtures for question-bank / practice API tests."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import practice, question_notebook
from deeptutor.services.practice.storage import PracticeStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.fixture
def phase1_app(tmp_path, monkeypatch):
    """Question-bank + practice routers backed by one temporary SQLite store."""
    store = SQLiteSessionStore(tmp_path / "phase1.db")
    for module in (practice, question_notebook):
        monkeypatch.setattr(module, "get_sqlite_session_store", lambda: store)
    app = FastAPI()
    app.include_router(question_notebook.router, prefix="/bank")
    app.include_router(practice.router, prefix="/practice")
    with TestClient(app) as client:
        yield store, PracticeStore(store.db_path), client


@pytest.fixture
def seed_entry():
    """Insert one notebook entry and return the stored row."""

    def _seed(store: SQLiteSessionStore, **overrides) -> dict:
        async def _run():
            await store.ensure_notebook_session("s1", "Session 1")
            item = {
                "question_id": overrides.pop("question_id", "q1"),
                "question": "Solve 2x = 6",
                "question_type": "single_choice",
                "options": {"A": "2", "B": "3", "C": "4"},
                "correct_answer": "C",
                "explanation": "Old OCR wrong key",
                "difficulty": "easy",
                "user_answer": "B",
                "is_correct": False,
                "result": "incorrect",
                **overrides,
            }
            await store.upsert_notebook_entries("s1", [item])
            return await store.find_notebook_entry("s1", item["question_id"])

        return asyncio.run(_run())

    return _seed
