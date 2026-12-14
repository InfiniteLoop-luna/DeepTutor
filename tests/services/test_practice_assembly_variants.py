"""Opt-in paper assembly backfill uses isolated temporary notebook stores."""

import asyncio
import json

import pytest

from deeptutor.services.llm import LLMConfigError
from deeptutor.services.practice import assembly_variants, variants
from deeptutor.services.practice.assembler import assemble_set
from deeptutor.services.practice.assembly_variants import fill_variant_gaps
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

pytestmark = pytest.mark.asyncio


async def _source(store, question="Solve 2x = 6", *, name="algebra"):
    await store.ensure_notebook_session(name, name)
    await store.upsert_notebook_entries(
        name,
        [
            {
                "question_id": name,
                "question": question,
                "question_type": "short_answer",
                "correct_answer": "3",
                "difficulty": "easy",
                "textbook_section_id": "b1-4.5.1",
                "error_causes": ["careless_reading"],
                "result": "incorrect",
            }
        ],
    )
    return await store.find_notebook_entry(name, name)


def _row(number=4, **extra):
    return {
        "question": f"Solve 3x = {3 * number}",
        "correct_answer": str(number),
        "question_type": "fill_blank",
        "difficulty": "hard",
        "explanation": f"Dividing by three gives {number}.",
        **extra,
    }


async def _fill(store, *entries, count=1, language="en"):
    return await fill_variant_gaps(
        store,
        seeds=[{"entry_id": entry["id"]} for entry in entries],
        missing=count,
        missing_types={"fill_blank": count},
        missing_difficulties={"hard": count},
        language=language,
    )


async def test_concurrent_saves_create_one_link_and_keep_prior_attempts(sqlite_store):
    source = await _source(sqlite_store)
    other_worker = SQLiteSessionStore(sqlite_store.db_path)
    results = await asyncio.gather(
        *(
            variants.save_variants(worker, source, [_row()])
            for worker in (sqlite_store, other_worker)
        )
    )
    assert sorted(r["created"] for r in results) == [0, 1]
    assert sorted(r["existing"] for r in results) == [0, 1]
    assert results[0]["ids"] == results[1]["ids"]
    (child_id,) = results[0]["ids"]
    child = await sqlite_store.get_notebook_entry(child_id)
    assert child["parent_entry_id"] == source["id"] and child["textbook_section_id"] == "b1-4.5.1"
    await sqlite_store.upsert_notebook_entries(
        None,
        [
            {
                **child,
                "result": "correct",
                "is_correct": True,
                "user_answer": "4",
                "attempt_count": 3,
            }
        ],
    )
    repeated = await variants.save_variants(other_worker, source, [_row()])
    assert repeated == {"ids": [child_id], "created": 0, "existing": 1}
    checked = await sqlite_store.get_notebook_entry(child_id)
    assert checked["result"] == "correct" and checked["user_answer"] == "4"
    assert checked["attempt_count"] == 3


async def test_different_assemblies_racing_for_same_variant_count_one_insert(
    sqlite_store, monkeypatch
):
    await _source(sqlite_store)
    barrier = asyncio.Barrier(2)

    async def complete(*args, **kwargs):
        await asyncio.wait_for(barrier.wait(), 5)
        return json.dumps(_row())

    monkeypatch.setattr(variants, "complete", complete)
    plan = {"name": "Same question", "type_counts": {"fill_blank": 1}, "generate_variants": True}
    results = await asyncio.gather(
        *(
            assemble_set(worker, plan, timezone="UTC", save=True, request_id=f"assembly-{index}")
            for index, worker in enumerate((sqlite_store, SQLiteSessionStore(sqlite_store.db_path)))
        )
    )
    assert results[0]["id"] != results[1]["id"]
    assert results[0]["items"] == results[1]["items"]
    assert len(results[0]["items"]) == 1
    assert sorted(r["generated_count"] for r in results) == [0, 1]
    assert all(not r["warnings"] for r in results)
    assert (await sqlite_store.list_notebook_entries())["total"] == 2


async def test_uses_matching_cached_variant_once_without_overwriting_analysis(
    sqlite_store, monkeypatch
):
    source = await _source(sqlite_store)
    plans = variants.QuestionVariantStore(sqlite_store.db_path)
    plans.save(
        source,
        {
            "analysis": "Existing analysis",
            "method_table": "Divide by a coefficient",
            "variants": [_row(2, difficulty="medium"), _row(4, question_type="fill_in_blank")],
        },
    )
    before = plans.get(source)

    async def no_model(*args, **kwargs):
        pytest.fail("the cached candidate already satisfies the gap")

    monkeypatch.setattr(variants, "complete", no_model)
    ids, warnings = await _fill(sqlite_store, source)
    assert len(ids) == 1 and not warnings
    child = await sqlite_store.get_notebook_entry(ids[0])
    assert child["parent_entry_id"] == source["id"]
    assert child["textbook_section_id"] == source["textbook_section_id"]
    assert child["result"] == "ungraded"
    assert child["question_type"] == "fill_blank"
    assert child["correct_answer"] == "4"
    assert plans.get(source) == before

    async def duplicate(*args, **kwargs):
        return json.dumps(_row(4))

    monkeypatch.setattr(variants, "complete", duplicate)
    ids, warnings = await _fill(sqlite_store, source)
    assert not ids and warnings
    assert (await sqlite_store.list_notebook_entries())["total"] == 2


@pytest.mark.parametrize(
    "invalid",
    [
        _row(question_type="short_answer"),
        _row(difficulty="easy"),
        _row(explanation=""),
        _row(correct_answer=""),
        _row(question="Solve 2x = 6"),
    ],
)
async def test_invalid_or_off_blueprint_output_never_enters_bank(
    sqlite_store, monkeypatch, invalid
):
    entry = await _source(sqlite_store)

    async def complete(prompt, **kwargs):
        request, _ = json.JSONDecoder().raw_decode(prompt)
        assert request["target_question_type"] == "fill_blank"
        assert request["target_difficulty"] == "hard"
        return json.dumps(invalid)

    monkeypatch.setattr(variants, "complete", complete)
    ids, warnings = await _fill(sqlite_store, entry)
    assert not ids and warnings
    assert (await sqlite_store.list_notebook_entries())["total"] == 1


async def test_generation_limit_and_partial_success_when_model_goes_offline(
    sqlite_store, monkeypatch
):
    entry = await _source(sqlite_store)
    attempts = 0

    async def complete(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == variants.MAX_VARIANTS + 2:
            raise LLMConfigError("sensitive provider details")
        return json.dumps(_row(4 + attempts))

    monkeypatch.setattr(variants, "complete", complete)
    ids, warnings = await _fill(sqlite_store, entry, count=100)
    assert attempts == len(ids) == variants.MAX_VARIANTS and warnings
    partial, warnings = await _fill(sqlite_store, entry, count=3, language="zh")
    assert len(partial) == 1 and warnings
    assert "sensitive" not in warnings[0]
    assert (await sqlite_store.get_notebook_entry(partial[0]))["parent_entry_id"] == entry["id"]


@pytest.mark.parametrize("change", ["archive", "edit"])
async def test_discards_response_if_mother_changed_during_generation(
    sqlite_store, monkeypatch, change
):
    entry = await _source(sqlite_store)

    async def complete(*args, **kwargs):
        if change == "archive":
            await sqlite_store.soft_delete_session("algebra")
        else:
            await sqlite_store.update_notebook_entry(entry["id"], {"correct_answer": "7"})
        return json.dumps(_row())

    monkeypatch.setattr(variants, "complete", complete)
    ids, warnings = await _fill(sqlite_store, entry)
    assert not ids and warnings
    assert not (await sqlite_store.get_notebook_entry(entry["id"]))["variant_children"]


async def test_no_gap_no_seed_and_image_only_source_do_not_call_model(sqlite_store, monkeypatch):
    entry = await _source(sqlite_store, "![Original PDF question](/excerpt)")

    async def fail(*args, **kwargs):
        pytest.fail("no usable source")

    monkeypatch.setattr(variants, "complete", fail)
    assert await _fill(sqlite_store, entry, count=0) == ([], [])
    for sources in ([], [entry]):
        ids, warnings = await _fill(sqlite_store, *sources)
        assert not ids and warnings


async def test_skips_unreadable_and_archived_sources_without_spending_a_slot(
    sqlite_store, monkeypatch
):
    image = await _source(sqlite_store, "![PDF](/excerpt)", name="image")
    hidden = await _source(sqlite_store, "Archived question", name="hidden")
    await sqlite_store.soft_delete_session("hidden")
    source = await _source(sqlite_store)

    async def complete(prompt, **kwargs):
        request, _ = json.JSONDecoder().raw_decode(prompt)
        assert request["question"] == source["question"]
        return json.dumps(_row())

    monkeypatch.setattr(variants, "complete", complete)
    ids, warnings = await _fill(sqlite_store, image, hidden, source)
    assert len(ids) == 1 and not warnings
    assert (await sqlite_store.get_notebook_entry(ids[0]))["parent_entry_id"] == source["id"]


async def test_stalled_generation_returns_already_saved_variants(sqlite_store, monkeypatch):
    source = await _source(sqlite_store)
    plans = variants.QuestionVariantStore(sqlite_store.db_path)
    plans.save(source, {"variants": [_row()]})

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(assembly_variants, "_GENERATION_TIMEOUT", 0)
    monkeypatch.setattr(variants, "complete", stalled)
    ids, warnings = await _fill(sqlite_store, source, count=2)
    assert len(ids) == 1 and warnings
    assert (await sqlite_store.get_notebook_entry(ids[0]))["correct_answer"] == "4"


async def test_empty_preview_fills_on_save_via_eligible_parent_and_replays_once(
    sqlite_store, monkeypatch
):
    source = await _source(sqlite_store)
    calls = 0

    async def complete(prompt, **kwargs):
        nonlocal calls
        calls += 1
        request, _ = json.JSONDecoder().raw_decode(prompt)
        assert request["question"] == source["question"]
        return json.dumps(_row())

    monkeypatch.setattr(variants, "complete", complete)
    blueprint = {
        "name": "Targeted quiz",
        "preset": "weakness",
        "error_causes": ["careless_reading"],
        "type_counts": {"fill_blank": 1},
        "difficulty_weights": {"hard": 1},
        "generate_variants": True,
    }
    preview = await assemble_set(sqlite_store, blueprint, timezone="Asia/Shanghai", save=False)
    assert preview["missing"] == 1 and not preview["items"] and calls == 0
    args = {"timezone": "Asia/Shanghai", "save": True, "request_id": "same-paper-request"}
    saved = await assemble_set(sqlite_store, blueprint, **args)
    assert saved["id"] and saved["missing"] == 0 and saved["generated_count"] == 1
    assert saved["items"][0]["is_variant"] and "correct_answer" not in saved["items"][0]
    assert await assemble_set(sqlite_store, blueprint, **args) == saved
    assert calls == 1
