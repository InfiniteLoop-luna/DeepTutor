"""Question-bank AI variants: generate for one entry, review, then file the picks."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

FastAPI = pytest.importorskip("fastapi").FastAPI
TestClient = pytest.importorskip("fastapi.testclient").TestClient
notebook_router = importlib.import_module("deeptutor.api.routers.question_notebook").router
variants_module = importlib.import_module("deeptutor.services.practice.variants")

from deeptutor.services.llm import LLMAPIError
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

PREFIX = "/api/question-notebook"


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    store = SQLiteSessionStore(db_path=tmp_path / "bank.db")
    monkeypatch.setattr(
        "deeptutor.api.routers.question_notebook.get_sqlite_session_store",
        lambda: store,
    )
    app = FastAPI()
    app.include_router(notebook_router, prefix=PREFIX)
    with TestClient(app) as test_client:
        test_client.store = store  # type: ignore[attr-defined]
        yield test_client


def _seed_source(client, *, correct_answer: str = "-1", explanation: str | None = None) -> int:
    store: SQLiteSessionStore = client.store
    resolved_explanation = (
        r"配方得 $f(x)=(x-1)^2-1$，所以最小值为 $-1$。"
        if explanation is None
        else explanation
    )

    async def run() -> int:
        session = await store.create_session(title="Variants")
        await store.upsert_notebook_entries(
            session["id"],
            [
                {
                    "turn_id": "t1",
                    "question_id": "q-source",
                    "question": r"求函数 $f(x)=x^2-2x$ 的最小值。",
                    "question_type": "short_answer",
                    "options": {},
                    "correct_answer": correct_answer,
                    "explanation": resolved_explanation,
                    "is_correct": False,
                    "result": "incorrect",
                }
            ],
        )
        return (await store.list_notebook_entries())["items"][0]["id"]

    return asyncio.run(run())


def _variant_rows() -> list[dict]:
    return [
        {
            "question": r"求函数 $g(x)=x^2+4x+1$ 的最小值，并写出取最小值时 $x=\pm$ 的取值。",
            "question_type": "fill_blank",
            "options": {},
            "correct_answer": "-3",
            "explanation": r"【思路点拨】先配方得 $g(x)=(x+2)^2-3$，代回 $x=-2$ 验证最小值为 $-3$。",
            "difficulty": "easy",
            "focus": "配方法求二次函数最值",
            "type_summary": "二次函数最值·基础巩固，考查配方法。",
            "variation": "把求最值改为同时求取最值时的取值。",
        },
        {
            "question": "下列函数中最小值是 $-1$ 的是（ ）",
            "question_type": "single_choice",
            "options": {"A": r"$y=x^2+2x$", "B": r"$y=x^2-2x+1$", "C": r"$y=x^2-2x$"},
            "correct_answer": "B",
            "explanation": r"【思路点拨】逐项配方检验：$y=x^2-2x+1=(x-1)^2\ge 0$。",
            "difficulty": "medium",
            "focus": "二次函数最值辨析",
            "type_summary": "二次函数最值·逆向辨析，考查从最值反推函数。",
            "variation": "从求最值改为在多个函数中辨认最小值。",
        },
        {
            "question": r"已知 $h(x)=x^2-2ax+a^2-1$ 在 $[0,2]$ 上最小值为 $-1$，求实数 $a$ 的范围。",
            "question_type": "short_answer",
            "options": {},
            "correct_answer": r"$[0,2]$",
            "explanation": r"【思路点拨】对称轴 $x=a$ 落在区间 $[0,2]$ 内时顶点取最小值 $-1$。",
            "difficulty": "hard",
            "focus": "含参二次函数闭区间最值",
            "type_summary": "二次函数最值·综合拔高，结合含参区间讨论。",
            "variation": "综合拔高｜叠加含参闭区间对称轴位置讨论",
        },
    ]


def _analysis_payload(reference_answer: str = "-1") -> str:
    return json.dumps(
        {
            "reference_answer": reference_answer,
            "core_method": "配方法确定顶点坐标与对称轴。",
            "summary": "这是一道二次函数最值题，核心是配方法；本次变式覆盖基础计算与逆向辨析。",
            "analysis": (
                "**考点定位**：二次函数在闭区间上的最值，配方法。\n\n"
                "**题眼**：二次项系数与对称轴的位置。\n\n"
                "**易错预警**：忽略定义域；配方后符号写错。"
            ),
            "method_table": (
                "| 常见出题形态 | 破题口诀 | 标准解题步骤（SOP） |\n"
                "| --- | --- | --- |\n"
                "| 求最值 | 一看开口，二看轴 | 配方→定轴→代入端点 |"
            ),
        },
        ensure_ascii=False,
    )


def _fenced_variant(row: dict) -> str:
    # LaTeX with an unescaped backslash inside a fenced block: what providers
    # without native JSON mode emit in real math answers.
    text = json.dumps(row, ensure_ascii=False)
    return "```json\n" + text.replace(r"\\pm", r"\pm") + "\n```"


def _save_payload() -> dict:
    return {
        "variants": [
            {key: value for key, value in row.items() if key != "focus"}
            for row in _variant_rows()[:2]
        ]
    }


def _route_complete(monkeypatch, *, tier_responses=None, analysis_response=None):
    """Route mother-analysis calls and per-tier variant calls independently."""
    calls: list[dict] = []
    rows = _variant_rows()
    tier_queues: dict[int, list] = {
        idx: list(seq)
        for idx, seq in (
            tier_responses or {idx: [_fenced_variant(rows[idx])] for idx in range(len(rows))}
        ).items()
    }
    analysis_queue = list(
        analysis_response if isinstance(analysis_response, list) else [analysis_response or _analysis_payload()]
    )

    async def complete(prompt, **kwargs):
        data = json.loads(prompt.split("\n\n")[0])
        tier_index = data.get("tier_index")
        kind = f"tier_{tier_index}" if tier_index is not None else "analysis"
        calls.append(
            {
                "kind": kind,
                "prompt": prompt,
                "data": data,
                "system_prompt": kwargs["system_prompt"],
                "reasoning_effort": kwargs.get("reasoning_effort"),
                "max_tokens": kwargs["max_tokens"],
            }
        )
        if tier_index is None:
            item = analysis_queue.pop(0) if len(analysis_queue) > 1 else analysis_queue[0]
        else:
            queue = tier_queues.setdefault(tier_index - 1, [_fenced_variant(rows[(tier_index - 1) % len(rows)])])
            item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(variants_module, "complete", complete)
    return calls


def test_generates_and_repairs_per_tier_variants_without_saving(client, monkeypatch):
    entry_id = _seed_source(client)
    calls = _route_complete(monkeypatch)

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})

    assert response.status_code == 200
    body = response.json()
    assert "二次函数最值" in body["summary"]
    assert "考点定位" in body["analysis"]
    assert "易错预警" in body["analysis"]
    assert "破题口诀" in body["method_table"]
    variants = body["variants"]
    assert [variant["question_type"] for variant in variants] == ["fill_blank", "single_choice"]
    assert variants[0]["question"] == (
        r"求函数 $g(x)=x^2+4x+1$ 的最小值，并写出取最小值时 $x=\pm$ 的取值。"
    )
    assert variants[0]["correct_answer"] == "-3"
    assert variants[0]["type_summary"] == "二次函数最值·基础巩固，考查配方法。"
    assert variants[1]["options"]["B"] == r"$y=x^2-2x+1$"
    assert variants[1]["focus"] == "二次函数最值辨析"
    # 1 mother-analysis call + 2 single-tier calls, each succeeding on the first 16K attempt.
    assert sorted(call["kind"] for call in calls) == ["analysis", "tier_1", "tier_2"]
    assert all(call["reasoning_effort"] is None for call in calls)
    assert all(call["max_tokens"] == 16384 for call in calls)
    # Generation is preview-only: nothing enters the bank until it is saved.
    assert client.get(f"{PREFIX}/entries").json()["total"] == 1


def test_prompts_enforce_backward_construction_and_derivation_before_answer(client, monkeypatch):
    entry_id = _seed_source(client)
    calls = _route_complete(monkeypatch)

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})

    assert response.status_code == 200
    analysis_call = next(c for c in calls if c["kind"] == "analysis")
    tier1_call = next(c for c in calls if c["kind"] == "tier_1")
    tier2_call = next(c for c in calls if c["kind"] == "tier_2")

    assert "考点定位" in analysis_call["system_prompt"]
    assert "通法总结表" in analysis_call["system_prompt"]
    assert "逆向构造法" in tier1_call["system_prompt"]
    assert "基础巩固" in tier1_call["system_prompt"]
    assert "条件结论互换" in tier2_call["system_prompt"]
    # Derivation ("explanation") must precede "options" and "correct_answer" in schema.
    schema_tail = tier1_call["system_prompt"].splitlines()[-1]
    assert schema_tail.index('"explanation"') < schema_tail.index('"options"')
    assert schema_tail.index('"options"') < schema_tail.index('"correct_answer"')
    assert tier1_call["data"]["question"] == r"求函数 $f(x)=x^2-2x$ 的最小值。"


def test_unanswered_source_question_anchors_reference_answer_before_fanout(client, monkeypatch):
    """Entries missing ``correct_answer`` must be solved once in Stage 1, not fail."""
    entry_id = _seed_source(client, correct_answer="", explanation="")
    calls = _route_complete(monkeypatch, analysis_response=_analysis_payload(reference_answer="-1"))

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})

    assert response.status_code == 200
    assert calls[0]["kind"] == "analysis"
    tier_calls = [c for c in calls if c["kind"].startswith("tier_")]
    assert len(tier_calls) == 2
    for call in tier_calls:
        assert call["data"]["correct_answer"] == "-1"
        assert "配方法" in call["data"]["core_method"]


def test_steps_down_max_tokens_when_provider_caps_output_at_8k(client, monkeypatch):
    """Non-reasoning models like deepseek-chat reject max_tokens > 8192 with HTTP 400."""
    entry_id = _seed_source(client)
    rows = _variant_rows()
    observed_tokens: list[int] = []

    async def complete(prompt, **kwargs):
        observed_tokens.append(kwargs["max_tokens"])
        if kwargs["max_tokens"] > 8192:
            raise LLMAPIError("Invalid max_tokens value, the valid range of max_tokens is [1, 8192]")
        data = json.loads(prompt.split("\n\n")[0])
        if data.get("tier_index") is None:
            return _analysis_payload()
        return _fenced_variant(rows[data["tier_index"] - 1])

    monkeypatch.setattr(variants_module, "complete", complete)

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 1})

    assert response.status_code == 200
    assert len(response.json()["variants"]) == 1
    assert 8192 in observed_tokens


def test_starved_tier_jumps_to_thinking_off_before_32k_rescue(client, monkeypatch):
    """A single tier starving 16K jumps straight to thinking-off visible derivation."""
    entry_id = _seed_source(client)
    rows = _variant_rows()
    calls = _route_complete(
        monkeypatch,
        tier_responses={
            0: ["", _fenced_variant(rows[0])],
        },
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 1})

    assert response.status_code == 200
    tier_calls = [c for c in calls if c["kind"] == "tier_1"]
    assert [(c["reasoning_effort"], c["max_tokens"]) for c in tier_calls] == [
        (None, 16384),
        ("none", 8192),
    ]


def test_pure_reasoner_rejecting_thinking_off_rescues_at_32k(client, monkeypatch):
    """Endpoints like deepseek-reasoner that reject thinking-off get a 32K low-effort rescue."""
    entry_id = _seed_source(client)
    rows = _variant_rows()
    calls = _route_complete(
        monkeypatch,
        tier_responses={
            0: [
                "<think>未闭合的推理截断",
                LLMAPIError("400 invalid parameter: thinking.type=disabled is not supported"),
                _fenced_variant(rows[0]),
            ],
        },
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 1})

    assert response.status_code == 200
    tier_calls = [c for c in calls if c["kind"] == "tier_1"]
    assert [(c["reasoning_effort"], c["max_tokens"]) for c in tier_calls] == [
        (None, 16384),
        ("none", 8192),
        ("low", 32768),
    ]


def test_missing_tier_is_backfilled_so_requested_count_is_met(client, monkeypatch):
    """When one tier fails completely, fast backfill tops up the missing 3rd variant."""
    entry_id = _seed_source(client)
    rows = _variant_rows()
    backfill_row = {
        "question": r"某抛物线形拱桥高度满足 $y=x^2-6x+10$，求拱底最低点的纵坐标。",
        "question_type": "short_answer",
        "options": {},
        "correct_answer": "1",
        "explanation": r"【思路点拨】配方得 $y=(x-3)^2+1$，最低点纵坐标为 $1$。",
        "difficulty": "medium",
        "focus": "二次函数最值应用",
        "type_summary": "二次函数最值·情境表征。",
        "variation": "",
    }
    _route_complete(
        monkeypatch,
        tier_responses={
            0: [_fenced_variant({**rows[0], "variation": ""})],
            1: [""] * 5,  # Tier 2 starves completely
            2: [_fenced_variant({**rows[2], "variation": ""})],
            3: [_fenced_variant(backfill_row)],  # Tier 4 (换表征) backfills the 3rd slot
        },
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 3})

    assert response.status_code == 200
    variants = response.json()["variants"]
    assert len(variants) == 3
    assert [v["variation"] for v in variants] == ["基础巩固", "综合拔高", "换表征"]


def test_persists_mother_analysis_sop_and_reuses_it_on_regeneration(client, monkeypatch):
    """Generated positioning, SOP table and variants are persisted in SQLite and reused."""
    entry_id = _seed_source(client)
    calls = _route_complete(monkeypatch)

    # Before generation, GET returns cached=False and empty list.
    initial = client.get(f"{PREFIX}/entries/{entry_id}/variants")
    assert initial.status_code == 200
    assert initial.json()["cached"] is False
    assert initial.json()["variants"] == []

    # First generation persists analysis, method_table, summary, and variants.
    generated = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})
    assert generated.status_code == 200
    assert sum(1 for c in calls if c["kind"] == "analysis") == 1

    # Re-opening the dialog loads the saved plan with zero new LLM calls.
    reloaded = client.get(f"{PREFIX}/entries/{entry_id}/variants")
    assert reloaded.status_code == 200
    body = reloaded.json()
    assert body["cached"] is True
    assert "考点定位" in body["analysis"]
    assert "破题口诀" in body["method_table"]
    assert len(body["variants"]) == 2
    assert sum(1 for c in calls if c["kind"] == "analysis") == 1

    # Bank entry listing carries variant_plan so QuestionCard renders positioning & SOP directly.
    listed = client.get(f"{PREFIX}/entries").json()["items"][0]
    assert listed["variant_plan"]["variant_count"] == 2
    assert "考点定位" in listed["variant_plan"]["analysis"]
    assert "破题口诀" in listed["variant_plan"]["method_table"]

    # Regenerating variants reuses the saved mother analysis without calling _generate_mother_analysis again.
    regenerated = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})
    assert regenerated.status_code == 200
    assert sum(1 for c in calls if c["kind"] == "analysis") == 1


def test_no_visible_text_on_any_tier_is_reported_as_reasoning_exhaustion(client, monkeypatch):
    entry_id = _seed_source(client)
    _route_complete(
        monkeypatch,
        analysis_response=[""] * 5,
        tier_responses={0: [""] * 5, 1: [""] * 5},
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})

    assert response.status_code == 502
    assert response.json()["detail"] == "variants_reasoning_exhausted"


def test_unparseable_output_is_a_distinct_502(client, monkeypatch):
    entry_id = _seed_source(client)
    _route_complete(
        monkeypatch,
        analysis_response=["the model refused"] * 4,
        tier_responses={0: ["the model refused"] * 4},
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 1})

    assert response.status_code == 502
    assert response.json()["detail"] == "variants_invalid"


def test_basic_variant_may_resemble_the_source_but_verbatim_copies_are_dropped(
    client, monkeypatch
):
    entry_id = _seed_source(client)
    basic = {
        "question": r"求函数 $f(x)=x^2-4x+1$ 的最小值。",
        "question_type": "short_answer",
        "options": {},
        "correct_answer": "-3",
        "explanation": r"配方得 $(x-2)^2-3$。",
        "difficulty": "easy",
        "focus": "配方法求最值",
        "type_summary": "二次函数最值·基础计算。",
        "variation": "基础巩固｜只改变常数",
    }
    reverse = {
        "question": r"下列函数中，最小值是 $-1$ 的是（ ）",
        "question_type": "single_choice",
        "options": {
            "A": r"$y=x^2-2x$",
            "B": r"$y=x^2+2x+2$",
            "C": r"$y=x^2-2x+1$",
        },
        "correct_answer": "A",
        "explanation": r"$y=x^2-2x=(x-1)^2-1$ 的最小值是 $-1$。",
        "difficulty": "medium",
        "focus": "二次函数最值辨析",
        "type_summary": "二次函数最值·逆向辨析。",
        "variation": "条件结论互换｜从求最值改为辨认最小值",
    }
    _route_complete(
        monkeypatch,
        tier_responses={
            0: [json.dumps(basic, ensure_ascii=False)],
            1: [json.dumps({**basic, "explanation": "几乎重复的一道题"}, ensure_ascii=False)],
            2: [json.dumps(reverse, ensure_ascii=False)],
            3: [""] * 4,  # Backfill finds nothing extra so only the 2 distinct rows remain
        },
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 3})

    assert response.status_code == 200
    variants = response.json()["variants"]
    assert [variant["question"] for variant in variants] == [
        basic["question"],
        reverse["question"],
    ]
    assert variants[0]["variation"].startswith("基础巩固")


def test_a_picture_only_question_asks_for_text_before_calling_the_model(client, monkeypatch):
    store: SQLiteSessionStore = client.store
    figure = (
        "![Question figure](/api/question-notebook/practice/pdf-imports/"
        + "a" * 32
        + "/crop/1/20/30/40/50)"
    )

    async def run() -> int:
        session = await store.create_session(title="Picture")
        await store.upsert_notebook_entries(
            session["id"],
            [
                {
                    "turn_id": "t1",
                    "question_id": "q-picture",
                    "question": figure,
                    "question_type": "short_answer",
                    "options": {},
                    "correct_answer": "",
                    "is_correct": False,
                    "result": "ungraded",
                }
            ],
        )
        return (await store.list_notebook_entries())["items"][0]["id"]

    entry_id = asyncio.run(run())

    async def fail(prompt, **kwargs):
        raise AssertionError("a picture-only question must not reach the model")

    monkeypatch.setattr(variants_module, "complete", fail)
    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 3})

    assert response.status_code == 422
    assert response.json()["detail"] == "variants_need_text"


def test_pictures_are_stripped_from_the_model_prompt(client, monkeypatch):
    entry_id = _seed_source(client)
    calls = _route_complete(monkeypatch)
    excerpt = (
        "\n\n![Original PDF question](/api/question-notebook/practice/pdf-imports/"
        + "b" * 32
        + "/excerpt/1/50/120)"
    )
    assert asyncio.run(
        client.store.update_notebook_entry(
            entry_id, {"question": f"求函数 $f(x)=x^2-2x$ 的最小值。{excerpt}"}
        )
    )

    response = client.post(f"{PREFIX}/entries/{entry_id}/variants", json={"count": 2})

    assert response.status_code == 200
    assert calls
    assert all("![" not in call["prompt"] and "x^2-2x" in call["prompt"] for call in calls)


def test_saved_variants_join_the_bank_and_inherit_the_source_filing(client):
    entry_id = _seed_source(client)
    category_id = client.post(f"{PREFIX}/categories", json={"name": "函数"}).json()["id"]
    client.post(f"{PREFIX}/entries/{entry_id}/categories", json={"category_id": category_id})
    assert asyncio.run(
        client.store.update_notebook_entry(entry_id, {"textbook_section_id": "b1-4.5.1"})
    )
    stats_before = client.get(f"{PREFIX}/stats").json()
    variants = _save_payload()["variants"]

    saved = client.post(f"{PREFIX}/entries/{entry_id}/variants/save", json={"variants": variants})

    assert saved.status_code == 200
    assert saved.json()["created"] == 2
    assert saved.json()["existing"] == 0
    ids = saved.json()["ids"]
    listing = client.get(f"{PREFIX}/entries", params={"sort": "recent"}).json()
    by_id = {item["id"]: item for item in listing["items"]}
    for entry in (by_id[entry_id_] for entry_id_ in ids):
        assert entry["source"] == "deep_question"
        assert entry["result"] == "ungraded"
        assert entry["origin_type"] == "external_import"
        assert entry["origin_ref"] == f"variants:{entry_id}"
        assert entry["textbook_section_id"] == "b1-4.5.1"
        assert [category["name"] for category in entry["categories"]] == ["函数"]
    stats_after = client.get(f"{PREFIX}/stats").json()
    assert stats_after["wrong"] == stats_before["wrong"]
    assert stats_after["total"] == stats_before["total"] + 2
    wrong = client.get(f"{PREFIX}/entries", params={"is_correct": "false"}).json()
    assert set(ids).isdisjoint({item["id"] for item in wrong["items"]})

    repeated = client.post(
        f"{PREFIX}/entries/{entry_id}/variants/save", json={"variants": variants}
    )
    assert repeated.json() == {"ids": ids, "created": 0, "existing": 2}
    assert client.get(f"{PREFIX}/entries").json()["total"] == 3


def test_resaving_does_not_reset_a_recorded_attempt(client):
    entry_id = _seed_source(client)
    variants = _save_payload()["variants"]
    saved = client.post(f"{PREFIX}/entries/{entry_id}/variants/save", json={"variants": variants})
    variant_id = saved.json()["ids"][0]
    assert asyncio.run(
        client.store.update_notebook_entry(variant_id, {"is_correct": True, "user_answer": "-3"})
    )

    client.post(f"{PREFIX}/entries/{entry_id}/variants/save", json={"variants": variants})

    kept = client.get(f"{PREFIX}/entries/{variant_id}").json()
    assert kept["is_correct"] is True
    assert kept["user_answer"] == "-3"


def test_saving_nothing_valid_is_rejected(client):
    entry_id = _seed_source(client)
    response = client.post(
        f"{PREFIX}/entries/{entry_id}/variants/save",
        json={"variants": [{"question": "只写了题干，没有答案", "correct_answer": ""}]},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "No valid variants to save"


def test_unknown_entry_is_404_for_generation_and_saving(client):
    assert client.post(f"{PREFIX}/entries/9999/variants", json={}).status_code == 404
    assert (
        client.post(
            f"{PREFIX}/entries/9999/variants/save", json={"variants": _save_payload()["variants"]}
        ).status_code
        == 404
    )
