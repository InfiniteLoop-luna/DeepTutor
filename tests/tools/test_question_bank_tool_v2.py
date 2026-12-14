"""Tests for the chat question bank, including diagnostics, assembly and variants."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.agents._shared.tool_composition import user_has_question_bank
from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext, WorkspaceRuntimeContext
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.services.practice.sets import PracticeSetStore
from deeptutor.services.practice.storage import PracticeStore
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
    assert empty_diag.summary["practice"]["timezone"] == "UTC"
    assert empty_diag.summary["practice"]["stubborn_due"] == 0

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
            },
            {
                "question_id": "repeated_original",
                "question": "Repeated original attempts without review lapses",
                "result": "incorrect",
                "is_correct": False,
                "attempt_count": 8,
            },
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
    assert [row["id"] for row in diag.summary["stubborn_mistakes"]] == [entry["id"]]


@pytest.mark.asyncio
async def test_diagnose_tool_uses_the_practice_days_of_the_turn(
    store: SQLiteSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    midnight = datetime(2026, 1, 10, 16, tzinfo=UTC).timestamp()  # Jan 11, 00:00 in Shanghai
    session = await store.create_session()
    await store.upsert_notebook_entries(
        session["id"], [{"question_id": "q", "question": "1 + 1?", "result": "incorrect"}]
    )
    entry = await store.find_notebook_entry(session["id"], "q")
    entry_id = entry["id"]
    practice = PracticeStore(store.db_path)
    practice.review(entry_id, "earlier", 0, "again", "", now=midnight - 120, self_report=True)
    with practice.connect() as conn:
        conn.execute(
            "UPDATE practice_review_state SET due_at = ? WHERE entry_id = ?",
            (midnight - 90, entry_id),
        )

    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    context = UnifiedContext(runtime=TurnRuntimeContext(workspace=WorkspaceRuntimeContext()))
    for zone, now, overdue, reviewed in [
        (context.timezone, midnight + 1, 0, 1),
        ("Asia/Shanghai", midnight - 1, 0, 1),
        ("Asia/Shanghai", midnight + 1, 1, 0),
    ]:
        context.timezone = zone
        monkeypatch.setattr("deeptutor.services.practice.storage.time", SimpleNamespace(time=lambda: now))
        kwargs = pipeline._augment_tool_kwargs("question_bank", {"action": "diagnose"}, context)
        result = await QuestionBankTool().execute(**kwargs)
        assert result.success, result.content
        reported = result.metadata["question_bank"]["practice"]
        assert reported == practice.overview(zone, now)
        assert (reported["due"], reported["overdue"], reported["reviewed_today"]) == (1, overdue, reviewed)


@pytest.mark.asyncio
async def test_assemble_set_preserves_scope_filters_and_retries_in_chat(
    store: SQLiteSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    monkeypatch.setattr("deeptutor.services.workspace.context.current_workspace_id", lambda: "ws_a")
    session = await store.create_session()
    await store.upsert_notebook_entries(session["id"], [
        {
            "question_id": "derivative",
            "question": "Find f'(0) for f(x) = 3x.",
            "question_type": "fill_blank",
            "difficulty": "medium",
            "correct_answer": "3",
            "explanation": "private explanation",
            "result": "incorrect",
            "error_causes": ["calculation_slip"],
        },
    ])
    entry = await store.find_notebook_entry(session["id"], "derivative")
    await store.update_notebook_entry(entry["id"], {"textbook_section_id": "x2-5.2"})
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    tool = QuestionBankTool()
    pipeline.registry = ToolRegistry()
    pipeline.registry.register(tool)
    context = UnifiedContext(
        session_id=session["id"],
        timezone="Asia/Shanghai",
        runtime=TurnRuntimeContext(turn_id="quiz", workspace=WorkspaceRuntimeContext()),
    )
    schema = pipeline._build_llm_tool_schemas(["question_bank"], context)[0]["function"]["parameters"]
    assert "assemble_set" in schema["properties"]["action"]["enum"]
    fields = schema["properties"]["blueprint"]["properties"]
    assert "fill_blank" in fields["type_counts"]["properties"]
    assert "medium" in fields["difficulty_weights"]["properties"]
    for lang in ("en", "zh"):
        assert "assemble_set" in tool.get_prompt_hints(lang).input_format

    plan = {
        "name": "导数和圆锥曲线",
        "preset": "chapter",
        "section_ids": ["导数", "圆锥曲线"],
        "type_counts": {"fill_blank": 1, "single_choice": 1},
        "difficulty_weights": {"medium": 1, "hard": 1},
        "duration_minutes": 30,
    }
    args = pipeline._augment_tool_kwargs(
        "question_bank", {"action": "assemble_set", "blueprint": plan}, context
    )
    sets = PracticeSetStore(store.db_path)
    for extra in ({}, {"save_to_bank": False}, {"save_to_bank": "false"}):
        preview = await tool.execute(**args, **extra)
        assert preview.success, preview.content
        summary = preview.metadata["question_bank"]
        assert summary["selected"] == 1
        assert summary["requested"] == 2
        assert summary["set_id"] is None and summary["href"] is None
        assert summary["missing"] == 1
        assert summary["missing_types"] == {"single_choice": 1}
        assert summary["missing_difficulties"] == {"hard": 1}
        assert "single_choice=1" in preview.content and "hard=1" in preview.content
    assert sets.list_sets() == []
    saved = await tool.execute(**args, save_to_bank=True)
    assert saved.success, saved.content
    info = saved.metadata["question_bank"]
    assert info["action"] == "assemble_set"
    assert info["href"] == f"/space/questions?view=sets&set={info['set_id']}&dt_workspace=ws_a"
    assert f"({info['href']})" in saved.content
    assert "private explanation" not in saved.content
    assert "items" not in info
    stored = sets.get_set(info["set_id"])
    assert stored["entry_ids"] == [entry["id"]]
    assert stored["duration_minutes"] == 30
    assert stored["blueprint"]["section_ids"] == ["x2-5", "x1-3"]
    assert plan["section_ids"] == ["导数", "圆锥曲线"]
    retry = await tool.execute(**args, save_to_bank=True)
    assert retry.metadata == saved.metadata
    assert len(sets.list_sets()) == 1
    another = await tool.execute(**{**args, "blueprint": {**plan, "name": "Another"}}, save_to_bank=True)
    assert another.metadata["question_bank"]["set_id"] != info["set_id"]
    assert len(sets.list_sets()) == 2


@pytest.mark.asyncio
async def test_weekly_assembly_follows_the_turn_timezone_and_only_generates_on_save(
    store: SQLiteSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.practice import assembler, assembly_variants

    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    # At 00:01 Monday in Shanghai it is still Sunday in UTC.
    now = datetime(2026, 1, 11, 16, 1, tzinfo=UTC).timestamp()
    monkeypatch.setattr(assembler, "time", SimpleNamespace(time=lambda: now))
    session = await store.create_session()
    await store.upsert_notebook_entries(session["id"], [
        {"question_id": key, "question": key, "result": "incorrect"}
        for key in ("sunday", "monday")
    ])
    monday = await store.find_notebook_entry(session["id"], "monday")
    with PracticeStore(store.db_path).connect() as conn:
        conn.execute(
            "UPDATE practice_review_state SET first_wrong_at=CASE WHEN entry_id=? THEN ? ELSE ? END",
            (monday["id"], now, now - 120),
        )

    generated = []

    async def fill(store, *, seeds, language, missing, **kwargs):
        generated.append(([item["entry_id"] for item in seeds], language, missing))
        return [], ["No suitable variant"]

    monkeypatch.setattr(assembly_variants, "fill_variant_gaps", fill)
    pipeline = AgenticChatPipeline.__new__(AgenticChatPipeline)
    context = UnifiedContext(
        session_id=session["id"], timezone="Asia/Shanghai",
        runtime=TurnRuntimeContext(turn_id="weekly", workspace=WorkspaceRuntimeContext()),
    )
    plan = {"preset": "weekly", "name": "This week", "generate_variants": True, "count": 2}
    args = pipeline._augment_tool_kwargs(
        "question_bank", {"action": "assemble_set", "blueprint": plan, "language": "en"}, context
    )
    tool = QuestionBankTool()
    preview = await tool.execute(**args)
    assert preview.success, preview.content
    assert preview.metadata["question_bank"]["selected"] == 1
    assert generated == []
    saved = await tool.execute(**args, save_to_bank=True)
    assert saved.success, saved.content
    assert "No suitable variant" in saved.content
    assert saved.metadata["question_bank"]["missing"] == 1
    retry = await tool.execute(**args, save_to_bank=True)
    assert retry.metadata == saved.metadata
    assert generated == [([monday["id"]], "en", 1)]


@pytest.mark.asyncio
async def test_assembly_never_broadens_invalid_scopes_or_links_an_empty_set(store) -> None:
    for blueprint in (
        None,
        {"name": "Unknown", "section_ids": ["Imaginary section"]},
        {"name": "Ambiguous", "section_ids": ["函数"]},
        {"name": "Missing cause", "preset": "weakness"},
    ):
        failed = await run_question_bank(
            action="assemble_set", blueprint=blueprint, save_to_bank=True, store=store
        )
        assert not failed.ok and failed.error
    empty = await run_question_bank(
        action="assemble_set",
        blueprint={"name": "Empty", "preset": "weekly", "count": 4},
        save_to_bank=True, store=store,
    )
    assert empty.ok, empty.error
    assert empty.summary["missing"] == 4
    assert not empty.summary["set_id"] and not empty.summary["href"]
    assert "/space/questions" not in empty.text
    assert PracticeSetStore(store.db_path).list_sets() == []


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
