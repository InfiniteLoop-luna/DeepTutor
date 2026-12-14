"""Acceptance tests for math-aware import deduplication and FTS5 + Vector RRF search."""

from __future__ import annotations

import asyncio
import importlib
import io
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

FastAPI = pytest.importorskip("fastapi").FastAPI
TestClient = pytest.importorskip("fastapi.testclient").TestClient

notebook_router = importlib.import_module("deeptutor.api.routers.question_notebook").router
practice_router = importlib.import_module("deeptutor.api.routers.practice").router
pdf_router = importlib.import_module("deeptutor.api.routers.question_bank_pdf").router

from deeptutor.services.practice.pdf_import import PdfImportStore
from deeptutor.services.practice.search_index import set_search_embedder_for_testing
from deeptutor.services.practice.similarity import (
    canonical_question_hash,
    normalize_math_text,
    skeleton_similarity,
)
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

NB_PREFIX = "/api/question-notebook"
PRAC_PREFIX = "/api/question-notebook/practice"
PDF_PREFIX = "/api/question-notebook/practice/pdf-imports"


@pytest.fixture
def app_client(tmp_path: Path, monkeypatch):
    store = SQLiteSessionStore(db_path=tmp_path / "bank.db")
    monkeypatch.setattr(
        "deeptutor.api.routers.question_notebook.get_sqlite_session_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "deeptutor.api.routers.practice.get_sqlite_session_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "deeptutor.api.routers.question_bank_pdf.get_sqlite_session_store",
        lambda: store,
    )
    app = FastAPI()
    app.include_router(notebook_router, prefix=NB_PREFIX)
    app.include_router(practice_router, prefix=PRAC_PREFIX)
    app.include_router(pdf_router, prefix=PDF_PREFIX)
    try:
        with TestClient(app) as client:
            client.store = store  # type: ignore[attr-defined]
            yield client
    finally:
        set_search_embedder_for_testing(None)


def test_math_canonical_hash_unifies_equivalent_latex_and_separates_parameter_variants():
    latex_a = r"求函数 $f(x)=\dfrac{1}{2}x^{2}+\left(x-1\right)$ 在 $x \geqslant 0$ 时的最小值。"
    latex_b = r"求函数 \( f(x) = \frac12 x^2 + (x - 1) \) 在 \(x\ge 0\) 时的最小值？"
    param_variant = r"求函数 $f(x) = \frac{1}{3}x^2 + (x - 2)$ 在 $x \ge 0$ 时的最小值。"
    dot_vec = r"已知向量 $\vec{a}\cdot\vec{b} = 2$，求夹角。"
    cross_vec = r"已知向量 $\vec{a}\times\vec{b} = 2$，求夹角。"

    assert normalize_math_text(latex_a) == normalize_math_text(latex_b)
    assert canonical_question_hash(latex_a) == canonical_question_hash(latex_b)
    assert canonical_question_hash(latex_a) != canonical_question_hash(param_variant)
    assert skeleton_similarity(latex_a, param_variant) >= 0.85
    assert canonical_question_hash(dot_vec) != canonical_question_hash(cross_vec)


def test_table_import_merges_equivalent_latex_and_saves_parameter_variant_without_false_merge(
    app_client,
):
    store: SQLiteSessionStore = app_client.store
    session = asyncio.run(store.create_session(title="Calculus"))
    asyncio.run(
        store.upsert_notebook_entries(
            session["id"],
            [
                {
                    "turn_id": "t1",
                    "question_id": "mother-1",
                    "question": r"求函数 $f(x) = \frac{1}{2}x^2 - 2x + 3$ 在 $x \ge 0$ 时的最小值。",
                    "question_type": "fill_blank",
                    "correct_answer": "1",
                    "user_answer": "3",
                    "is_correct": False,
                    "error_causes": ["calculation_slip"],
                    "textbook_section_id": "b1-2.3",
                }
            ],
        )
    )
    mother = asyncio.run(store.list_notebook_entries())["items"][0]
    mother_id = int(mother["id"])

    rows = [
        {
            "question": r"求函数 \( f(x)=\dfrac12 x^{2} - 2x + 3 \) 在 \(x \geqslant 0\) 时的最小值？",
            "question_type": "fill_blank",
            "correct_answer": "1",
            "user_answer": "2",
            "tags": ["二次函数"],
        },
        {
            "question": r"求函数 $f(x) = \frac{1}{2}x^2 - 4x + 9$ 在 $x \ge 0$ 时的最小值。",
            "question_type": "fill_blank",
            "correct_answer": "1",
            "user_answer": "5",
            "tags": ["变式练习"],
        },
    ]
    payload_bytes = json.dumps(rows, ensure_ascii=False).encode("utf-8")
    preview = app_client.post(
        f"{PRAC_PREFIX}/import/preview",
        data={"target": "mistakes"},
        files={"file": ("mistakes.json", io.BytesIO(payload_bytes), "application/json")},
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["valid"] == 2
    assert len(body["dedup_matches"]) == 2

    exact_row, variant_row = body["dedup_matches"]
    assert exact_row["match"]["entry_id"] == mother_id
    assert exact_row["match"]["match_kind"] == "exact"
    assert exact_row["dedup_action"] == "merge_mistake"

    assert variant_row["match"]["entry_id"] == mother_id
    assert variant_row["match"]["match_kind"] == "similar"
    assert variant_row["match"]["parameters_differ"] is True
    assert variant_row["dedup_action"] == "save_as_variant"

    committed = app_client.post(
        f"{PRAC_PREFIX}/import/commit",
        json={"token": body["token"]},
    )
    assert committed.status_code == 200
    result = committed.json()
    # Row 0 merged as new mistake attempt on mother; Row 1 saved as linked variant (not falsely merged!).
    assert result["updated_mistakes"] == 1
    assert result["created"] == 1
    assert result["variants"] == 1

    all_items = app_client.get(f"{NB_PREFIX}/entries").json()["items"]
    assert len(all_items) == 2
    by_id = {int(item["id"]): item for item in all_items}
    assert by_id[mother_id]["user_answer"] == "2"
    variant_item = next(item for eid, item in by_id.items() if eid != mother_id)
    assert variant_item["parent_entry_id"] == mother_id
    assert variant_item["lineage_relation"] == "variant"


def test_pdf_draft_distinguishes_merge_mistake_and_save_as_variant(app_client):
    store: SQLiteSessionStore = app_client.store
    session = asyncio.run(store.create_session(title="Conics"))
    asyncio.run(
        store.upsert_notebook_entries(
            session["id"],
            [
                {
                    "turn_id": "t1",
                    "question_id": "conic-mother",
                    "question": r"已知椭圆 $\frac{x^2}{4} + \frac{y^2}{3} = 1$，求椭圆的离心率。",
                    "question_type": "fill_blank",
                    "correct_answer": "1/2",
                    "user_answer": "3/4",
                    "is_correct": False,
                }
            ],
        )
    )
    mother_id = int(asyncio.run(store.list_notebook_entries())["items"][0]["id"])

    pdf_store = PdfImportStore(store.db_path)
    source_id = "a" * 32
    with pdf_store.connect() as conn:
        conn.execute(
            """
            INSERT INTO practice_pdf_imports(
                id, filename, source_kind, page_count, created_at, status,
                revision, questions_json, warnings_json, target, filter_mode, auto_solve
            ) VALUES (?, 'exam.pdf', 'pdf', 1, 100.0, 'draft', 1, ?, '[]', 'mistakes', 'by_marks', 0)
            """,
            (
                source_id,
                json.dumps(
                    [
                        {
                            "id": "q_same_latex",
                            "page": 1,
                            "end_page": 1,
                            "number": "1",
                            "question": r"已知椭圆 \(\dfrac{x^{2}}{4}+\dfrac{y^{2}}{3}=1\)，求椭圆的离心率？",
                            "correct_answer": "1/2",
                            "question_type": "fill_blank",
                            "options": {},
                            "explanation": "",
                            "difficulty": "medium",
                            "tags": [],
                            "textbook_section_id": "",
                            "approved": True,
                            "status": "pending",
                            "entry_id": None,
                            "user_answer": "1/4",
                            "mark_status": "wrong",
                        },
                        {
                            "id": "q_param_variant",
                            "page": 1,
                            "end_page": 1,
                            "number": "2",
                            "question": r"已知椭圆 $\frac{x^2}{16} + \frac{y^2}{12} = 1$，求椭圆的离心率。",
                            "correct_answer": "1/2",
                            "question_type": "fill_blank",
                            "options": {},
                            "explanation": "",
                            "difficulty": "medium",
                            "tags": [],
                            "textbook_section_id": "",
                            "approved": True,
                            "status": "pending",
                            "entry_id": None,
                            "user_answer": "1/3",
                            "mark_status": "wrong",
                        },
                    ],
                    ensure_ascii=False,
                ),
            ),
        )

    draft = app_client.get(f"{PDF_PREFIX}/{source_id}")
    assert draft.status_code == 200
    questions = draft.json()["questions"]
    assert questions[0]["dedup_match"]["match_kind"] == "exact"
    assert questions[0]["dedup_match"]["suggested_action"] == "merge_mistake"
    assert questions[1]["dedup_match"]["match_kind"] == "similar"
    assert questions[1]["dedup_match"]["suggested_action"] == "save_as_variant"

    # Commit using explicit actions on the two reviewed questions.
    commit_questions = []
    for q, chosen in zip(questions, ("merge_mistake", "save_as_variant"), strict=True):
        payload = {k: v for k, v in q.items() if k not in {"status", "entry_id", "dedup_match"}}
        payload["dedup_action"] = chosen
        payload["dedup_target_id"] = mother_id
        commit_questions.append(payload)

    committed = app_client.post(
        f"{PDF_PREFIX}/{source_id}/commit",
        json={"revision": 1, "questions": commit_questions},
    )
    assert committed.status_code == 200
    c_body = committed.json()
    assert c_body["questions"][0]["status"] == "updated_mistake"
    assert c_body["questions"][0]["entry_id"] == mother_id
    assert c_body["questions"][1]["status"] == "imported"
    variant_id = c_body["questions"][1]["entry_id"]
    assert variant_id != mother_id

    saved_variant = app_client.get(f"{NB_PREFIX}/entries/{variant_id}").json()
    assert saved_variant["parent_entry_id"] == mother_id
    assert saved_variant["lineage_relation"] == "variant"


def test_hybrid_rrf_search_handles_natural_language_vector_fusion_and_similar_lookup(
    app_client,
):
    # Deterministic semantic embedding stub mapping conceptual domains to orthogonal axes.
    def fake_embedder(texts: list[str], input_type: str) -> tuple[str, list[list[float]]]:
        del input_type
        vectors: list[list[float]] = []
        for text in texts:
            low = text.lower()
            v_lhopital = (
                1.0
                if any(k in low for k in ("洛必达", "振荡", "sin x", "sinx", "\\sin", "极限"))
                else 0.0
            )
            v_conic = (
                1.0
                if any(k in low for k in ("圆锥曲线", "椭圆", "斜率", "x^2/4", "\\frac{x^2}"))
                else 0.0
            )
            v_ineq = (
                1.0 if any(k in low for k in ("基本不等式", "均值", "\\sqrt{ab}", "最小值")) else 0.0
            )
            v_eng = 1.0 if any(k in low for k in ("photosynthesis", "chlorophyll")) else 0.0
            if v_lhopital == v_conic == v_ineq == v_eng == 0.0:
                vectors.append([0.0, 0.0, 0.0, 0.0, 1.0])
            else:
                vectors.append([v_lhopital, v_conic, v_ineq, v_eng, 0.05])
        return "mock:semantic-v1:5", vectors

    set_search_embedder_for_testing(fake_embedder)

    store: SQLiteSessionStore = app_client.store
    session = asyncio.run(store.create_session(title="Hybrid Bank"))
    asyncio.run(
        store.upsert_notebook_entries(
            session["id"],
            [
                {
                    "turn_id": "t1",
                    "question_id": "q-conic-1",
                    "question": r"过点 $P(2,0)$ 作直线与椭圆 $\frac{x^2}{4}+y^2=1$ 相交于 $A,B$ 两点，求弦长范围。",
                    "explanation": "设直线方程 $y=k(x-2)$ 联立前，必须先单独讨论直线斜率不存在（即 $x=2$）的临界情况。",
                    "error_causes": ["incomplete_cases"],
                    "textbook_section_id": "x1-3.1",
                    "is_correct": False,
                },
                {
                    "turn_id": "t1",
                    "question_id": "q-conic-2",
                    "question": r"过焦点 $F(1,0)$ 的直线交椭圆 $\frac{x^2}{9}+\frac{y^2}{8}=1$ 于 $M,N$ 两点，求三角形面积最大值。",
                    "explanation": "同样要注意斜率不存在时直线垂直于 x 轴的情形。",
                    "error_causes": ["incomplete_cases"],
                    "textbook_section_id": "x1-3.1",
                    "is_correct": False,
                },
                {
                    "turn_id": "t1",
                    "question_id": "q-limit",
                    "question": r"计算极限 $\lim_{x \to +\infty} \frac{x + \sin x}{x}$。",
                    "explanation": "分子求导后 $1 + \cos x$ 振荡无极限，不能盲目套用法则，应拆项化简得 1。",
                    "error_causes": ["formula_misuse"],
                    "is_correct": False,
                },
                {
                    "turn_id": "t1",
                    "question_id": "q-ineq",
                    "question": r"已知正实数 $a,b$ 满足 $a+b=4$，利用 $a+b \ge 2\sqrt{ab}$ 求 $ab$ 的最大值。",
                    "correct_answer": "4",
                    "textbook_section_id": "b1-2.2",
                    "is_correct": True,
                },
                {
                    "turn_id": "t1",
                    "question_id": "q-bio",
                    "question": "Where does photosynthesis occur in plant cells?",
                    "correct_answer": "Chloroplasts",
                    "is_correct": True,
                },
            ],
        )
    )

    # 1. Natural-language query via FTS5 + Vector RRF
    nl_conic = app_client.get(
        f"{NB_PREFIX}/entries",
        params={"search": "容易漏讨论斜率不存在的圆锥曲线题"},
    ).json()
    conic_qids = [item["question_id"] for item in nl_conic["items"]]
    assert conic_qids[:2] == ["q-conic-1", "q-conic-2"] or set(conic_qids[:2]) == {
        "q-conic-1",
        "q-conic-2",
    }
    assert "q-bio" not in conic_qids

    # 2. Pure semantic description matched via vector + FTS RRF ("洛必达法则失效的振荡极限题" -> q-limit stem doesn't contain "洛必达")
    nl_limit = app_client.get(
        f"{NB_PREFIX}/entries",
        params={"search": "洛必达法则失效的振荡极限题"},
    ).json()
    assert nl_limit["total"] >= 1
    assert nl_limit["items"][0]["question_id"] == "q-limit"

    # 3. Concept bridge search ("基本不等式" -> finds formula $a+b \ge 2\sqrt{ab}$)
    nl_ineq = app_client.get(
        f"{NB_PREFIX}/entries",
        params={"search": "基本不等式"},
    ).json()
    assert nl_ineq["total"] >= 1
    assert nl_ineq["items"][0]["question_id"] == "q-ineq"

    # 4. "Find similar in bank" (similar_to) returns q-conic-2 for q-conic-1, excluding self and unrelated bio
    conic_1_id = next(
        item["id"] for item in nl_conic["items"] if item["question_id"] == "q-conic-1"
    )
    similar = app_client.get(
        f"{NB_PREFIX}/entries",
        params={"similar_to": conic_1_id},
    ).json()
    similar_qids = [item["question_id"] for item in similar["items"]]
    assert "q-conic-1" not in similar_qids
    assert similar_qids[0] == "q-conic-2"
    assert "q-bio" not in similar_qids
