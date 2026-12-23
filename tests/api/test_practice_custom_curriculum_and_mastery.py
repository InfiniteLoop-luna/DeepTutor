"""Regression tests for custom curriculum trees and MasteryPath bidirectional linkage."""

from __future__ import annotations

import io
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
import pytest

from deeptutor.api.routers import mastery_path, practice, question_notebook
from deeptutor.capabilities.mastery.tools import _sync_mastery_attempt_to_question_bank
from deeptutor.learning import policy as learning_policy
from deeptutor.learning.models import PendingOption, PendingQuestion
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.practice.review_plan import ReviewPlan
from deeptutor.services.practice.storage import PracticeStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


@pytest.fixture
def isolated_curriculum_env(tmp_path, monkeypatch):
    """Isolated DEEPTUTOR_HOME + temporary notebook SQLite store with all three routers."""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DEEPTUTOR_HOME", str(home))

    from deeptutor.multi_user import paths
    from deeptutor.multi_user.knowledge_access import _manager_for
    from deeptutor.services.path_service import PathService

    root = home / "data"
    monkeypatch.setattr(paths, "PROJECT_ROOT", home)
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", root)
    monkeypatch.setattr(paths, "USERS_ROOT", root / "users")
    monkeypatch.setattr(paths, "SYSTEM_ROOT", root / "system")
    monkeypatch.setattr(paths, "_path_services", {})
    monkeypatch.setattr(PathService, "_instance", None)
    _manager_for.cache_clear()

    store = SQLiteSessionStore(tmp_path / "notebook.db")
    monkeypatch.setattr("deeptutor.services.session.get_sqlite_session_store", lambda: store)
    for mod in (practice, question_notebook):
        monkeypatch.setattr(mod, "get_sqlite_session_store", lambda: store)

    app = FastAPI()
    app.include_router(question_notebook.router, prefix="/bank")
    app.include_router(practice.router, prefix="/practice")
    app.include_router(mastery_path.router, prefix="/mastery")

    with TestClient(app) as client:
        yield home, store, PracticeStore(store.db_path), client

    _manager_for.cache_clear()


def test_declarative_and_uploaded_curricula_preserve_stable_chapter_and_section_ids(
    isolated_curriculum_env, seed_entry
):
    _home, store, repo, client = isolated_curriculum_env

    # 1. Create declarative curriculum.
    created = client.post(
        "/bank/curriculum/custom",
        json={
            "title": "Linear Algebra",
            "subject_id": "linear-algebra",
            "edition": "7th Edition",
            "spec_text": (
                "1 矩阵与线性方程组\n"
                "1.1 高斯消元法\n"
                "1.2 矩阵的秩\n"
                "2 特征值与特征向量\n"
                "2.1 特征多项式\n"
                "2.2 相似对角化\n"
            ),
        },
    )
    assert created.status_code == 200, created.text
    subj = created.json()
    assert subj["id"] == "linear-algebra"
    assert subj["custom"] is True
    chaps_v1 = subj["volumes"][0]["chapters"]
    assert chaps_v1[0]["id"] == "linear-algebra-v1-1"
    assert chaps_v1[1]["id"] == "linear-algebra-v1-2"
    eigen_chap_id = chaps_v1[1]["id"]
    eigen_poly_sec_id = chaps_v1[1]["sections"][0]["id"]
    eigen_diag_sec_id = chaps_v1[1]["sections"][1]["id"]
    assert eigen_poly_sec_id == "linear-algebra-v1-2.1"
    assert eigen_diag_sec_id == "linear-algebra-v1-2.2"

    # Assign a question to 2.1 and verify chapter/subject prefix filtering works.
    q1 = seed_entry(
        store,
        question_id="la-q1",
        question="Find eigenvalues of [[2, 0], [0, 3]]",
        textbook_section_id=eigen_poly_sec_id,
    )
    listed = client.get("/bank/entries", params={"textbook_section_id": eigen_chap_id})
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [q1["id"]]
    assert repo.queue("UTC", textbook_section_id="linear-algebra", now=q1["created_at"] + 90_000) == [
        q1["id"]
    ]

    # 2. Insert a new Chapter 2 ("行列式") BEFORE "特征值与特征向量" so it becomes Chapter 3,
    # and insert a new section before "相似对角化". Existing IDs MUST stay unchanged!
    updated = client.post(
        "/bank/curriculum/custom",
        json={
            "title": "Linear Algebra",
            "subject_id": "linear-algebra",
            "edition": "7th Edition",
            "spec_text": (
                "1 矩阵与线性方程组\n"
                "1.1 高斯消元法\n"
                "1.2 矩阵的秩\n"
                "2 行列式及其性质\n"
                "2.1 行列式展开\n"
                "3 特征值与特征向量\n"
                "3.1 特征多项式\n"
                "3.2 实对称矩阵正交化\n"
                "3.3 相似对角化\n"
            ),
        },
    )
    assert updated.status_code == 200, updated.text
    chaps_v2 = updated.json()["volumes"][0]["chapters"]
    assert len(chaps_v2) == 3
    det_chap = chaps_v2[1]
    eigen_chap_after = chaps_v2[2]
    assert eigen_chap_after["number"] == "3"
    assert eigen_chap_after["id"] == eigen_chap_id
    assert det_chap["id"] != eigen_chap_id
    sec_by_title = {s["title"]: s for s in eigen_chap_after["sections"]}
    assert sec_by_title["特征多项式"]["id"] == eigen_poly_sec_id
    assert sec_by_title["相似对角化"]["id"] == eigen_diag_sec_id
    assert sec_by_title["相似对角化"]["number"] == "3.3"

    # 3. Fix a title typo at chapter number 3 without losing its chapter ID.
    typo_fixed = client.post(
        "/bank/curriculum/custom",
        json={
            "title": "Linear Algebra",
            "subject_id": "linear-algebra",
            "spec_text": (
                "1 矩阵与线性方程组\n"
                "1.1 高斯消元法\n"
                "1.2 矩阵的秩\n"
                "2 行列式及其性质\n"
                "2.1 行列式展开\n"
                "3 特征值、特征向量与谱分解\n"
                "3.1 特征多项式\n"
                "3.2 实对称矩阵正交化\n"
                "3.3 相似对角化\n"
            ),
        },
    )
    assert typo_fixed.status_code == 200
    assert typo_fixed.json()["volumes"][0]["chapters"][2]["id"] == eigen_chap_id

    # 4. Upload CSV curriculum preview and persist.
    csv_bytes = (
        "chapter_number,chapter,section_number,section\n"
        "1,操作系统概述,1.1,内核态与用户态\n"
        "1,操作系统概述,1.2,系统调用\n"
        "2,进程与线程,2.1,调度算法\n"
    ).encode("utf-8")
    uploaded = client.post(
        "/bank/curriculum/upload",
        data={"subject_id": "os-course", "title": "Operating Systems", "save": "true"},
        files={"file": ("os.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["id"] == "os-course"
    assert uploaded.json()["volumes"][0]["chapters"][1]["sections"][0]["id"] == "os-course-v1-2.1"

    catalog = client.get("/bank/curriculum").json()
    subject_ids = [s["id"] for s in catalog["subjects"]]
    assert "math" in subject_ids
    assert "linear-algebra" in subject_ids
    assert "os-course" in subject_ids

    # Built-in math cannot be deleted; custom course can.
    assert client.delete("/bank/curriculum/custom/math").status_code == 422
    assert client.delete("/bank/curriculum/custom/os-course").status_code == 200
    assert client.delete("/bank/curriculum/custom/os-course").status_code == 404


def test_generate_curriculum_tree_from_any_knowledge_base_markdown_and_pdf(
    isolated_curriculum_env,
):
    _home, _store, _repo, client = isolated_curriculum_env
    from deeptutor.multi_user.knowledge_access import current_kb_manager

    kb_manager = current_kb_manager()
    kb_dir = kb_manager.base_dir / "algorithms_kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    kb_manager.register_knowledge_base("algorithms_kb")

    # Add a Markdown syllabus file + a PDF with embedded TOC bookmarks.
    (raw_dir / "01_graphs.md").write_text(
        "# 图论算法\n\n## 1 最短路径\n### 1.1 Dijkstra 算法\n### 1.2 Bellman-Ford 算法\n",
        encoding="utf-8",
    )
    pdf_path = raw_dir / "02_dp.pdf"
    doc = pymupdf.open()
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Dynamic Programming")
    p2 = doc.new_page()
    p2.insert_text((72, 72), "Knapsack and Intervals")
    doc.set_toc(
        [
            [1, "2 动态规划", 1],
            [2, "2.1 背包问题", 1],
            [2, "2.2 区间 DP", 2],
        ]
    )
    doc.save(pdf_path)
    doc.close()

    resp = client.post(
        "/bank/curriculum/from-kb",
        json={
            "kb_ref": "algorithms_kb",
            "subject_id": "algo",
            "title": "Algorithms",
            "save": True,
        },
    )
    assert resp.status_code == 200, resp.text
    generated = resp.json()
    assert generated["id"] == "algo"
    assert "algorithms_kb" in generated["kb_ref"]
    all_chaps = [c for v in generated["volumes"] for c in v["chapters"]]
    chap_titles = {c["title"]: c for c in all_chaps}
    assert "最短路径" in chap_titles
    assert "动态规划" in chap_titles
    dp_id_before = chap_titles["动态规划"]["id"]
    knapsack_id_before = chap_titles["动态规划"]["sections"][0]["id"]

    # Add another Markdown file to the KB and regenerate -> existing chapter/section IDs remain stable!
    (raw_dir / "00_greedy.md").write_text(
        "## 1 贪心策略\n### 1.1 区间调度\n",
        encoding="utf-8",
    )
    regen = client.post(
        "/bank/curriculum/from-kb",
        json={
            "kb_ref": "algorithms_kb",
            "subject_id": "algo",
            "title": "Algorithms",
            "save": True,
        },
    )
    assert regen.status_code == 200, regen.text
    regen_chaps = {c["title"]: c for v in regen.json()["volumes"] for c in v["chapters"]}
    assert regen_chaps["动态规划"]["id"] == dp_id_before
    assert regen_chaps["动态规划"]["sections"][0]["id"] == knapsack_id_before


def test_bidirectional_mastery_path_linkage_and_frequency_adjustment(
    isolated_curriculum_env, seed_entry
):
    _home, store, repo, client = isolated_curriculum_env

    # Create custom curriculum chapter with 2 sections.
    cur = client.post(
        "/bank/curriculum/custom",
        json={
            "title": "Calculus",
            "subject_id": "calc",
            "spec_text": (
                "1 导数与微分\n"
                "1.1 链式法则\n"
                "1.2 隐函数求导\n"
            ),
        },
    ).json()
    chap = cur["volumes"][0]["chapters"][0]
    sec_chain = chap["sections"][0]["id"]
    sec_implicit = chap["sections"][1]["id"]

    t0 = 1_765_000_000.0
    m1 = seed_entry(
        store,
        question_id="calc-m1",
        question="Differentiate sin(x^2)",
        options={"A": "cos(x^2)", "B": "2x cos(x^2)", "C": "-2x cos(x^2)"},
        correct_answer="B",
        user_answer="A",
        is_correct=False,
        result="incorrect",
        textbook_section_id=sec_chain,
    )
    m2 = seed_entry(
        store,
        question_id="calc-m2",
        question="Find dy/dx for x^2 + y^2 = 1",
        options={"A": "-x/y", "B": "x/y", "C": "-y/x"},
        correct_answer="A",
        user_answer="B",
        is_correct=False,
        result="incorrect",
        textbook_section_id=sec_implicit,
    )
    # Also create a stubborn mistake (3 lapses) under verify_stubborn=True on sec_chain.
    stubborn = seed_entry(
        store,
        question_id="calc-stubborn",
        question="Differentiate exp(3x^2)",
        options={"A": "3 exp(3x^2)", "B": "6x exp(3x^2)", "C": "x exp(3x^2)"},
        correct_answer="B",
        user_answer="A",
        is_correct=False,
        result="incorrect",
        textbook_section_id=sec_chain,
    )
    for idx in range(3):
        repo.review(stubborn["id"], f"stub-miss-{idx:012d}", idx, "again", "A", now=t0 + idx * 60)
    repo.update_plan(ReviewPlan(verify_stubborn=True, balance=False), now=t0 + 300)

    # 1. Direction 1A: Handoff weak chapter with mistakes into MasteryPath.
    handoff = client.post(
        "/practice/mastery-handoff",
        json={"node_id": chap["id"]},
    )
    assert handoff.status_code == 200, handoff.text
    h_body = handoff.json()
    path_id = h_body["path_id"]
    assert h_body["created"] is True
    again = client.post("/practice/mastery-handoff", json={"node_id": chap["id"]})
    assert again.status_code == 200, again.text
    assert not again.json()["created"] and again.json()["path_id"] == path_id
    assert set(h_body["carried_mistake_ids"]) == {m1["id"], m2["id"], stubborn["id"]}

    kp_by_sec = {kp["curriculum_section_id"]: kp["id"] for kp in h_body["knowledge_points"]}
    assert set(kp_by_sec.keys()) == {sec_chain, sec_implicit}
    kp_chain_id = kp_by_sec[sec_chain]
    kp_implicit_id = kp_by_sec[sec_implicit]

    # Both notebook_entries and MasteryPath reflect the exact same knowledge_point_id!
    m1_after_handoff = client.get(f"/bank/entries/{m1['id']}").json()
    assert m1_after_handoff["mastery_path_id"] == path_id
    assert m1_after_handoff["knowledge_point_id"] == kp_chain_id

    topic_resp = client.get(f"/mastery/topics/{path_id}")
    assert topic_resp.status_code == 200
    topic_data = topic_resp.json()
    qb_sources = [s for s in topic_data["sources"] if s["kind"] == "question_bank"]
    assert {int(s["source_id"]) for s in qb_sources} == {m1["id"], m2["id"], stubborn["id"]}

    lstore = LearningStore()
    progress = lstore.load(path_id)
    assert progress is not None
    rep_chain_initial = progress.repetition_states[kp_chain_id]
    initial_lapses = rep_chain_initial.lapse_count
    assert any(er.knowledge_point_id == kp_chain_id for er in progress.error_records)

    # 2. Direction 1B: Reviewing m1 in Question Bank Practice reflects directly onto kp_chain_id!
    m1_state_0 = repo.state(m1["id"], now=t0 + 600)
    rev_fail = repo.review(
        m1["id"],
        "practice-fail-req-0001",
        m1_state_0["version"],
        "again",
        "A",
        now=t0 + 600,
    )
    assert rev_fail["mastery_sync"]["path_id"] == path_id
    assert rev_fail["mastery_sync"]["knowledge_point_id"] == kp_chain_id
    assert repo.review(
        m1["id"], "practice-fail-req-0001", m1_state_0["version"], "again", "A", now=t0 + 601
    ) == rev_fail
    progress_after_fail = lstore.load(path_id)
    assert progress_after_fail is not None
    assert progress_after_fail.repetition_states[kp_chain_id].lapse_count == initial_lapses + 1
    assert any(
        ev.evidence_id == "practice:practice-fail-req-0001" and ev.result == "incorrect"
        for ev in progress_after_fail.learning_evidence
    )

    # 3. Direction 2A: MasteryPath quiz attempt automatically writes textbook_section_id back to Question Bank!
    import asyncio

    pending_q = PendingQuestion(
        question_id="mp-chain-q1",
        knowledge_point_id=kp_chain_id,
        prompt="Compute d/dx cos(5x)",
        question_type="choice",
        expected_answer="B",
        options=[
            PendingOption(label="A", body="-sin(5x)"),
            PendingOption(label="B", body="-5 sin(5x)"),
        ],
    )
    asyncio.run(
        _sync_mastery_attempt_to_question_bank(
            path_id=path_id,
            session_id="s1",
            turn_id="t-mp-1",
            pending=pending_q,
            user_answer="B",
            is_correct=True,
        )
    )
    mp_entries = client.get(
        "/bank/entries",
        params={"source": "mastery_path", "textbook_section_id": sec_chain},
    ).json()["items"]
    assert any(item["question_id"] == "mp-chain-q1" for item in mp_entries)

    # 4. Direction 2B: Clearing objective 1, then completing the full topic ("专题通关"),
    # stretches the FSRS-5 review interval of linked Question Bank entries!
    service = LearningService(lstore)
    m1_before_pass = repo.state(m1["id"], now=t0 + 1000)
    m2_before_pass = repo.state(m2["id"], now=t0 + 1000)
    assert m1_before_pass["interval_days"] <= 1

    # Clear kp_chain_id gate via quantitative quiz attempts.
    prog_obj1 = lstore.load(path_id)
    assert prog_obj1 is not None
    for idx in range(3):
        service.grade_and_record(
            prog_obj1,
            question_id=f"gate-c-{idx}",
            knowledge_point_id=kp_chain_id,
            module_id=prog_obj1.modules[0].id,
            user_answer="2x cos(x^2)",
            expected_answer="2x cos(x^2)",
        )
    kp_chain_obj, _, _ = learning_policy.find_knowledge_point(prog_obj1, kp_chain_id)
    assert kp_chain_obj is not None and learning_policy.is_mastered(prog_obj1, kp_chain_obj)

    m1_after_obj = repo.state(m1["id"], now=t0 + 1000)
    assert m1_after_obj["due_reason"] == "mastery_objective"
    assert m1_after_obj["interval_days"] >= 3
    # Objective 2 has not cleared yet, so m2 is still on its original schedule.
    assert repo.state(m2["id"], now=t0 + 1000)["interval_days"] == m2_before_pass["interval_days"]

    # Clear kp_implicit_id gate -> full topic completion ("专题通关")!
    prog_full = lstore.load(path_id)
    assert prog_full is not None
    for idx in range(3):
        service.grade_and_record(
            prog_full,
            question_id=f"gate-i-{idx}",
            knowledge_point_id=kp_implicit_id,
            module_id=prog_full.modules[0].id,
            user_answer="-x/y",
            expected_answer="-x/y",
        )
    assert learning_policy.map_summary(prog_full)["complete"] is True

    m1_after_topic = repo.state(m1["id"], now=t0 + 1000)
    m2_after_topic = repo.state(m2["id"], now=t0 + 1000)
    assert m1_after_topic["due_reason"] == "mastery_pass"
    assert m2_after_topic["due_reason"] == "mastery_pass"
    assert m1_after_topic["interval_days"] >= 7
    assert m2_after_topic["interval_days"] >= 7
    assert m1_after_topic["due_at"] > m1_after_obj["due_at"]

    # Idempotency check: re-running sync on an already-completed topic does not re-multiply interval_days.
    from deeptutor.services.practice.mastery_bridge import sync_mastery_progress_to_practice

    second_sync = sync_mastery_progress_to_practice(prog_full, db_path=store.db_path)
    assert second_sync["adjusted_entry_ids"] == []
    assert repo.state(m1["id"], now=t0 + 1000)["interval_days"] == m1_after_topic["interval_days"]

    # Stubborn parent with verify_stubborn=True had its interval stretched, but stays unresolved
    # until independent variant verification passes!
    stubborn_entry = client.get(f"/bank/entries/{stubborn['id']}").json()
    assert stubborn_entry["resolved"] is False
    assert stubborn_entry["practice"]["requires_transfer"] is True
    assert repo.state(stubborn["id"], now=t0 + 1000)["interval_days"] >= 7

    # Analytics reflects MasteryPath topic completion on the curriculum heatmap!
    analytics_resp = client.get("/practice/analytics", params={"timezone": "UTC", "days": 30})
    assert analytics_resp.status_code == 200
    calc_subj = next(
        s for s in analytics_resp.json()["curriculum_mastery"] if s["id"] == "calc"
    )
    assert calc_subj["chapters"][0]["mastery_topic"]["path_id"] == path_id
    assert calc_subj["chapters"][0]["mastery_topic"]["complete"] is True
