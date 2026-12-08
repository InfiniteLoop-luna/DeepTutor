"""Tests for QuestionBankTool 2.0: empty-bank text mount, diagnose, and generate_variants."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.agents._shared.tool_composition import user_has_question_bank
from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext, WorkspaceRuntimeContext
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.tools.builtin import QuestionBankTool
from deeptutor.tools.question_bank import run_question_bank


@pytest.fixture
def store(tmp_path: Path) -> SQLiteSessionStore:
    return SQLiteSessionStore(db_path=tmp_path / "qb_tool_v2.db")


@pytest.mark.asyncio
async def test_empty_bank_mounts_question_bank_on_plain_text_chat_turn(
    store: SQLiteSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(
        "deeptutor.agents._shared.tool_composition.module_enabled",
        lambda name: name == "questions",
    )
    session = await store.create_session(title="Plain text homework chat")
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    pipeline.registry = ToolRegistry()
    pipeline.registry.register(QuestionBankTool())

    # Empty bank + zero attachments + default workspace -> must STILL mount question_bank!
    context = UnifiedContext(
        session_id=session["id"],
        active_capability="chat",
        user_message="这道极限题我算成了 0，帮我记到错题本",
        attachments=[],
        runtime=TurnRuntimeContext(turn_id="t_plain_1", workspace=WorkspaceRuntimeContext()),
    )
    assert store.has_question_bank_entries() is False
    # The mount gate itself opens for an empty bank while the module is enabled…
    assert user_has_question_bank() is True
    assert "question_bank" in pipeline._compose_enabled_tools(context)

    # …and stays closed once the questions module is disabled.
    monkeypatch.setattr(
        "deeptutor.agents._shared.tool_composition.module_enabled",
        lambda name: False,
    )
    assert user_has_question_bank() is False


@pytest.mark.asyncio
async def test_diagnose_reports_weak_sections_error_causes_and_stubborn_mistakes(
    store: SQLiteSessionStore,
) -> None:
    empty_diag = await run_question_bank(action="diagnose", store=store)
    assert empty_diag.ok
    assert "empty" in empty_diag.text.lower()

    await store.ensure_notebook_session("s1", "Calculus")
    await store.upsert_notebook_entries(
        "s1",
        [
            {
                "question_id": "q_deriv",
                "question": "Find extrema of f(x) = x^3 - 3x",
                "question_type": "short_answer",
                "correct_answer": "max 2, min -2",
                "user_answer": "max 2",
                "is_correct": False,
                "result": "incorrect",
                "attempt_count": 3,
                "error_causes": ["incomplete_cases", "calculation_slip"],
            }
        ],
    )
    entry = await store.find_notebook_entry("s1", "q_deriv")
    assert entry is not None
    await store.update_notebook_entry(entry["id"], {"textbook_section_id": "x2-5.3"})
    with store._connect() as conn:
        conn.execute(
            "UPDATE practice_review_state SET lapses = 3, due_at = 100 WHERE entry_id = ?",
            (entry["id"],),
        )
        conn.commit()

    diag = await run_question_bank(action="diagnose", store=store)
    assert diag.ok
    assert "x2-5.3" in diag.text
    assert "incomplete_cases" in diag.text
    assert f"[{entry['id']}]" in diag.text
    assert diag.summary["weak_sections"][0]["section_id"] == "x2-5.3"
    assert diag.summary["stubborn_mistakes"][0]["id"] == entry["id"]


@pytest.mark.asyncio
async def test_generate_variants_action_creates_and_links_saved_variants(
    store: SQLiteSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store.ensure_notebook_session("s1", "Quadratics")
    await store.upsert_notebook_entries(
        "s1",
        [
            {
                "question_id": "q_mother",
                "question": "Find the minimum value of f(x) = x^2 - 2x + 3.",
                "question_type": "fill_blank",
                "correct_answer": "2",
                "explanation": "f(x) = (x-1)^2 + 2 >= 2.",
                "is_correct": False,
                "result": "incorrect",
            }
        ],
    )
    mother = await store.find_notebook_entry("s1", "q_mother")
    assert mother is not None

    async def _fake_generate(entry, count, language, cached_plan=None):
        return {
            "summary": "配方法求二次函数最值。",
            "analysis": "**考点定位**：二次函数最值",
            "method_table": "| 形态 | 口诀 |\n| --- | --- |\n| 配方 | 看对称轴 |",
            "reference_answer": "2",
            "core_method": "配方法",
            "variants": [
                {
                    "question": "若 f(x) = x^2 - 4x + a 的最小值为 1，求 a。",
                    "question_type": "fill_blank",
                    "options": {},
                    "correct_answer": "5",
                    "explanation": "(x-2)^2 + a - 4 的最小值为 a-4=1，故 a=5。",
                    "difficulty": "medium",
                    "focus": "逆向求参数",
                    "type_summary": "已知二次函数最值反求常数项",
                    "variation": "条件结论互换｜已知最小值反求参数 a",
                }
            ],
        }

    monkeypatch.setattr(
        "deeptutor.services.practice.variants.generate_variants",
        _fake_generate,
    )

    missing_id = await run_question_bank(action="generate_variants", store=store)
    assert not missing_id.ok

    outcome = await run_question_bank(
        action="generate_variants",
        entry_id=mother["id"],
        count=1,
        save_to_bank=True,
        category="二次函数专项",
        store=store,
    )
    assert outcome.ok, outcome.error
    assert outcome.summary["mother_entry_id"] == mother["id"]
    assert outcome.summary["saved_to_bank"] is True
    saved_ids = outcome.summary["saved_ids"]
    assert len(saved_ids) == 1

    child = await store.get_notebook_entry(saved_ids[0])
    assert child is not None
    assert child["parent_entry_id"] == mother["id"]
    assert child["lineage_relation"] == "variant"
    assert child["variant_tier"] == "reverse"
    assert [c["name"] for c in child["categories"]] == ["二次函数专项"]
