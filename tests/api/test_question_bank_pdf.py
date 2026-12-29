"""PDF review writes canonical questions and private source evidence together."""

import asyncio
from io import BytesIO
import json
import sqlite3
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pymupdf

from deeptutor.api.routers import question_bank_pdf, question_notebook
from deeptutor.services.llm import config as llm_config
from deeptutor.services.llm import factory as llm_factory
from deeptutor.services.practice.importing import normalize_question
from deeptutor.services.practice.pdf_import import PdfImportStore, pdf_sources_for_entries
from deeptutor.services.practice.storage import PracticeStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.workbench import textbooks


def test_pdf_review_reuses_existing_question_and_commits_only_approved_rows(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "student.db")
    other = SQLiteSessionStore(tmp_path / "other.db")
    practice = PracticeStore(store.db_path)
    existing = normalize_question({"question": "How many sides has a triangle?", "answer": "3"})
    token = practice.stage_import("prior.csv", "bank", [existing])
    assert practice.commit_import(token)["created"] == 1
    original_id = practice.queue("UTC")[0]

    active = [store]
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: active[0])
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_textbox(
            (60, 60, 550, 300),
            "1. How many sides has a triangle?\n2. How many sides has a square?",
        )
        data = document.tobytes()
    with TestClient(app) as client:
        response = client.post("/pdf-imports", files={"file": ("worksheet.pdf", data)})
        assert response.status_code == 202
        import_path = f"/pdf-imports/{response.json()['id']}"
        draft = client.get(import_path).json()
        assert draft["status"] == "draft"
        assert draft["category"] is None
        first, second = draft["questions"]
        assert (first["page"], first["number"], first["approved"]) == (1, "1", True)
        assert second["approved"] is True
        first.update(approved=True, correct_answer="3")
        second.update(approved=False)
        categorized = client.patch(import_path, json={"category": "  高一数学  "})
        assert categorized.status_code == 200
        assert categorized.json() == {"category": "高一数学"}
        assert client.patch(import_path, json={"category": "x" * 101}).status_code == 422
        rejected = client.post(
            import_path + "/commit",
            json={
                "revision": draft["revision"],
                "questions": [first, {**second, "approved": True, "question": ""}],
            },
        )
        assert rejected.status_code == 422
        with practice.connect() as conn:
            assert pdf_sources_for_entries(conn, [original_id]) == {}

        partial = client.post(
            import_path + "/commit",
            json={"revision": draft["revision"], "questions": [first, second]},
        ).json()
        assert partial["status"] == "draft"
        assert partial["pending_count"] == 1
        assert partial["result"] == {"imported": 0, "duplicates": 1, "total": 1}
        assert partial["questions"][0]["entry_id"] == original_id
        assert client.post(import_path + "/retry", json={"revision": partial["revision"]}).status_code == 409
        with practice.connect() as conn:
            assert pdf_sources_for_entries(conn, [original_id])[original_id] == [
                dict(
                    document_id=draft["id"],
                    filename="worksheet.pdf",
                    page=1,
                    end_page=1,
                    number="1",
                    source_kind="pdf",
                )
            ]
        second.update(approved=True, correct_answer="4")
        request = {"revision": partial["revision"], "questions": [second]}
        finished = client.post(import_path + "/commit", json=request).json()
        assert finished["status"] == "imported"
        assert finished["pending_count"] == 0
        assert finished["category"] == "高一数学"
        assert finished["result"] == {"imported": 1, "duplicates": 1, "total": 2}
        assert client.post(import_path + "/commit", json=request).json() == finished
        assert client.get("/pdf-imports").json()[0]["category"] == "高一数学"
        assert client.patch(import_path, json={"category": None}).json() == {"category": None}
        assert client.get(import_path).json() == {**finished, "category": None}

        source = client.get(import_path + "/source", headers={"Range": "bytes=0-9"})
        assert source.status_code == 206
        assert source.content == data[:10]

        uploaded_again = client.post("/pdf-imports", files={"file": ("worksheet.pdf", data)})
        second_id = uploaded_again.json()["id"]
        assert second_id != draft["id"]
        repeat_path = f"/pdf-imports/{second_id}"
        repeat_draft = client.get(repeat_path).json()
        repeat_first = {**repeat_draft["questions"][0], "approved": True, "correct_answer": "3"}
        repeated = client.post(repeat_path + "/commit", json={"questions": [repeat_first]}).json()
        assert repeated["result"] == {"imported": 0, "duplicates": 1, "total": 1}
        with practice.connect() as conn:
            assert {
                item["document_id"]
                for item in pdf_sources_for_entries(conn, [original_id])[original_id]
            } == {draft["id"], second_id}

        active[0] = other
        assert client.get("/pdf-imports").json() == []
        assert client.get(import_path + "/source").status_code == 404
        assert client.patch(import_path, json={"category": "Math"}).status_code == 404


def test_photo_import_reviews_rotated_and_unnumbered_questions(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    store = SQLiteSessionStore(tmp_path / "photos.db")
    other = SQLiteSessionStore(tmp_path / "other.db")
    active = [store]
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: active[0])

    class PhotoVision:
        async def complete(self, prompt, *, image_filename, **kwargs):
            assert "[QUESTION]" in prompt
            assert kwargs["image_mime_type"] == "image/png"
            if image_filename == "page-1.png":
                return "1. Compute $2^3$.\nAnswer: 8\n[QUESTION] What is a prime number?"
            return ""

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", PhotoVision)
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=lambda **kwargs: object()))
    monkeypatch.setattr(
        pdf_import, "_ocr_rows",
        lambda page, engine: "下列哪个是质数？\nA. 2\nB. 4",
    )

    first = BytesIO()
    with Image.new("RGB", (80, 40), "white") as image:
        exif = image.getexif()
        exif[274] = 6
        image.save(first, format="JPEG", exif=exif)
    second = BytesIO()
    with Image.new("RGBA", (60, 90)) as image:
        image.save(second, format="PNG")

    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    with TestClient(app) as client:
        bad = client.post("/pdf-imports/photos", files={"files": ("fake.jpg", b"not an image")})
        assert bad.status_code == 422
        assert client.get("/pdf-imports").json() == []
        upload = client.post("/pdf-imports/photos", files=[
            ("files", ("worksheet.jpg", first.getvalue(), "image/jpeg")),
            ("files", ("exercise.png", second.getvalue(), "image/png")),
        ])
        assert upload.status_code == 202
        assert upload.json()["status"] == "processing"
        assert upload.json()["photo_filenames"] == ["worksheet.jpg", "exercise.png"]
        source_id = upload.json()["id"]
        path = f"/pdf-imports/{source_id}"
        draft = client.get(path).json()
        assert draft["source_kind"] == "photo" and draft["page_count"] == 2
        assert draft["photo_filenames"] == ["worksheet.jpg", "exercise.png"]
        assert client.get("/pdf-imports").json()[0]["photo_filenames"] == [
            "worksheet.jpg",
            "exercise.png",
        ]
        assert draft["status"] == "draft"
        numbered, no_number, local = draft["questions"]
        assert (numbered["page"], numbered["number"], numbered["correct_answer"]) == (1, "1", "8")
        assert numbered["question"] == "Compute $2^3$."
        assert no_number["question"] == "What is a prime number?"
        assert local["question"] == "下列哪个是质数？"
        assert (local["page"], local["number"], local["correct_answer"]) == (2, "", "")
        assert local["question_type"] == "single_choice" and local["options"] == {"A": "2", "B": "4"}
        assert all(not row["approved"] for row in draft["questions"])
        assert client.post(path + "/commit", json=draft).status_code == 422
        assert client.get(path + "/photo/3").status_code == 404
        photo = client.get(path + "/photo/1")
        assert photo.headers["content-type"] == "image/jpeg"
        with Image.open(BytesIO(photo.content)) as image:
            assert image.size == (40, 80)

        local["approved"] = True
        saved = client.post(path + "/commit", json=draft).json()
        assert saved["result"] == {"imported": 1, "duplicates": 0, "total": 1}
        entry_id = next(row["entry_id"] for row in saved["questions"] if row["approved"])
        entry = asyncio.run(store.get_notebook_entry(entry_id))
        assert entry["correct_answer"] == ""
        assert entry["pdf_sources"][0] == {
            "document_id": source_id, "filename": "exercise.png", "page": 2,
            "end_page": 2, "number": "", "source_kind": "photo",
        }

        active[0] = other
        assert client.get(path + "/photo/1").status_code == 404
        assert client.get("/pdf-imports").json() == []


def test_pdf_retry_reuses_old_source_and_keeps_draft_on_empty_recognition(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    store = SQLiteSessionStore(tmp_path / "retry.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    original = pdf_import.extract_pdf_draft
    attempts = []

    def extract(path, *, source_id, filename, **_kwargs):
        attempts.append((path, source_id, filename))
        if len(attempts) == 2:
            return [], ["No questions were recognized."]
        return original(path, source_id=source_id, filename=filename, use_vision=False)

    monkeypatch.setattr(pdf_import, "extract_pdf_draft", extract)
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((60, 70), "1. Find the sum of two numbers.")
        data = document.tobytes()

    with TestClient(app) as client:
        created = client.post("/pdf-imports", files={"file": ("draft.pdf", data)}).json()
        path = f"/pdf-imports/{created['id']}"
        draft = client.get(path).json()
        questions = [{**draft["questions"][0], "question": "Manually edited question"}]
        saved = client.put(path, json={"revision": draft["revision"], "questions": questions}).json()
        client.patch(path, json={"category": "Worksheet"})
        with sqlite3.connect(store.db_path) as conn:
            conn.execute("UPDATE practice_pdf_imports SET created_at=1 WHERE id=?", (draft["id"],))

        assert client.post(path + "/retry", json={"revision": draft["revision"]}).status_code == 409
        retry = client.post(path + "/retry", json={"revision": saved["revision"]})
        assert retry.status_code == 202
        assert retry.json()["status"] == "processing"
        previous = client.get(path).json()
        assert previous["status"] == "draft"
        assert previous["questions"] == saved["questions"]
        assert "previous review draft" in previous["warnings"][0]

        assert client.post(path + "/retry", json={"revision": previous["revision"]}).status_code == 202
        rebuilt = client.get(path).json()
        assert rebuilt["questions"][0]["question"] == draft["questions"][0]["question"]
        assert rebuilt["status"] == "draft"
        assert rebuilt["created_at"] == 1
        assert rebuilt["category"] == "Worksheet"
        assert rebuilt["pending_count"] == 1
        assert [item["id"] for item in client.get("/pdf-imports").json()] == [draft["id"]]
        assert client.get(path + "/source").content == data
        assert attempts == [attempts[0]] * 3

        published = client.post(path + "/commit", json=rebuilt).json()
        assert published["status"] == "imported"
        assert client.post(path + "/retry", json={"revision": published["revision"]}).status_code == 409


def test_pdf_import_deletion_is_reversible_and_preserves_question_excerpts(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    store = SQLiteSessionStore(tmp_path / "trash.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: None)
    monkeypatch.setattr(pdf_import, "prefill_pdf_topics", lambda *_args, **_kwargs: None)
    app = FastAPI()
    root = "/api/question-notebook/practice/pdf-imports"
    app.include_router(question_bank_pdf.router, prefix=root)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((45, 60), "1. Evaluate the expression.")
        formula = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 20), False)
        formula.clear_with(0)
        page.insert_image(pymupdf.Rect(186, 44, 218, 64), stream=formula.tobytes())
        page.insert_text((45, 109), "【答案】42", fontname="china-ss")
        page.insert_text((45, 145), "【解析】See the displayed work.", fontname="china-ss")
        data = pdf.tobytes()

    with TestClient(app) as client:
        created = client.post(root, files={"file": ("worksheet.pdf", data)}).json()
        document_id = created["id"]
        path = f"{root}/{document_id}"
        client.patch(path, json={"category": "Worksheet"})
        draft = client.get(path).json()
        assert draft["pending_count"] == 1
        assert client.delete(path, params={"revision": created["revision"]}).status_code == 409
        removed = client.delete(path, params={"revision": draft["revision"]}).json()
        assert removed["deleted_at"] is not None
        assert client.get(root).json() == []
        assert client.get(root, params={"include_deleted": True}).json() == [removed]
        assert client.get(path).status_code == 404
        assert client.post(path + "/retry", json={"revision": removed["revision"]}).status_code == 404

        restored = client.post(path + "/restore", params={"revision": removed["revision"]}).json()
        assert restored["deleted_at"] is None
        assert restored["category"] == "Worksheet"
        assert restored["pending_count"] == 1
        resumed = client.get(path).json()
        assert resumed["questions"] == draft["questions"]
        (question,) = resumed["questions"]
        published = client.post(
            path + "/commit",
            json={"revision": restored["revision"], "questions": [{**question, "approved": True}]},
        ).json()
        assert published["status"] == "imported"
        entry_id = published["questions"][0]["entry_id"]
        assert client.delete(path, params={"revision": published["revision"]}).status_code == 200
        assert client.get(root).json() == []
        assert client.get(path + "/source").content == data
        for field in ("question", "explanation"):
            clip = question[field].split("](")[-1].rstrip(")")
            assert client.get(clip).headers["content-type"] == "image/png"
        with PdfImportStore(store.db_path).connect() as conn:
            assert pdf_sources_for_entries(conn, [entry_id])[entry_id][0]["document_id"] == document_id
        listing = asyncio.run(store.list_notebook_entries(pdf_source_id=document_id))
        assert [row["id"] for row in listing["items"]] == [entry_id]

        processing = PdfImportStore(store.db_path).create("scanning.pdf", data)
        assert client.delete(
            f"{root}/{processing['id']}", params={"revision": processing["revision"]}
        ).status_code == 409


def test_pdf_import_category_migration_preserves_import_history(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE practice_pdf_imports (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                page_count INTEGER NOT NULL,
                created_at REAL NOT NULL,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0,
                warnings_json TEXT NOT NULL DEFAULT '[]',
                questions_json TEXT NOT NULL DEFAULT '[]',
                result_json TEXT
            );
            INSERT INTO practice_pdf_imports
                (id, filename, page_count, created_at, status, revision, result_json)
            VALUES ('legacy', 'worksheet.pdf', 3, 1, 'imported', 2,
                    '{"imported": 3, "duplicates": 1, "total": 4}');
        """)

    SQLiteSessionStore(path)
    store = PdfImportStore(path)
    (document,) = store.list_imports()
    assert document["filename"] == "worksheet.pdf"
    assert document["status"] == "imported"
    assert document["category"] is None
    assert document["result"] == {"imported": 3, "duplicates": 1, "total": 4}

    store.set_category("legacy", "Math")
    SQLiteSessionStore(path)
    assert store.list_imports() == [{**document, "category": "Math"}]


def test_pdf_topics_are_suggested_before_review_and_manual_choices_survive_import(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "topics.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: object())
    model_calls = []

    async def classify(_config, prompt, **_kwargs):
        model_calls.append(json.loads(prompt))
        return '{"1":"x2-4.2","2":"b1","99":"b1-1.1"}'

    monkeypatch.setattr(llm_factory, "complete_with_config", classify)
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 60), "1. 计算对数的值。", fontname="china-ss")
        page.insert_text((60, 100), "2. 求这个函数的定义域。", fontname="china-ss")
        page.insert_text((60, 140), "3. Three consecutive terms differ by the same amount.")
        page.insert_text((60, 180), "4. Translate this sentence into English.")
        data = pdf.tobytes()

    with TestClient(app) as client:
        uploaded = client.post("/pdf-imports", files={"file": ("topics.pdf", data)})
        assert uploaded.status_code == 202
        source_id = uploaded.json()["id"]
        path = f"/pdf-imports/{source_id}"
        draft = client.get(path).json()
        questions = draft["questions"]
        assert [q["textbook_section_id"] for q in questions] == ["b1-4.3.2", "b1-3.1", "x2-4.2", ""]
        assert list(model_calls[0]) == ["1", "2"]
        assert model_calls[0]["1"]["question"].startswith("Three consecutive terms")
        assert all(q["approved"] for q in questions)

        questions[0]["textbook_section_id"] = "b1-4.3.1"
        questions[1]["textbook_section_id"] = ""
        saved = client.put(path, json={"revision": draft["revision"], "questions": questions}).json()
        committed = client.post(
            path + "/commit", json={"revision": saved["revision"], "questions": saved["questions"]}
        )
        assert committed.status_code == 200
        assert committed.json()["result"]["imported"] == 4

    assigned = asyncio.run(store.list_notebook_entries(pdf_source_id=source_id, textbook_section_id="b1-4.3.1"))
    assert [item["textbook_section_id"] for item in assigned["items"]] == ["b1-4.3.1"]
    all_entries = asyncio.run(store.list_notebook_entries(pdf_source_id=source_id))
    assert sorted(item["textbook_section_id"] for item in all_entries["items"]) == ["", "", "b1-4.3.1", "x2-4.2"]
    assert len(model_calls) == 1


def test_pdf_import_and_bank_share_science_textbook_sections(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "science.db")
    for router in (question_bank_pdf, question_notebook):
        monkeypatch.setattr(router, "get_sqlite_session_store", lambda: store)

    catalogs = []
    for subject, number, chapter, section_id, title in (
        ("physics", 4, "运动和力的关系", "physics-b1-4.3", "牛顿第二定律"),
        ("chemistry", 1, "物质及其变化", "chemistry-b1-1.2", "离子反应"),
    ):
        catalogs.append(
            textbooks.TextbookCatalog(
                subject=subject,
                edition="人教版",
                kb_ref=f"account:kb:{subject}",
                volumes=[textbooks.TextbookVolume(
                    id=f"{subject}-b1",
                    title="必修第一册",
                    filename=f"{subject}.pdf",
                    sha256="0" * 64,
                    page_count=1,
                    chapters=[textbooks.TextbookChapter(
                        number=number,
                        title=chapter,
                        sections=[textbooks.TextbookSection(
                            id=section_id, title=title, number=section_id.split(".")[1],
                            page=1, end_page=1, printed_page=1, printed_end_page=1,
                        )],
                    )],
                )],
            )
        )
    monkeypatch.setattr(textbooks, "list_textbook_catalogs", lambda: catalogs)
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: object())
    prompts = []

    async def classify(_config, _prompt, *, system_prompt, **_kwargs):
        prompts.append(system_prompt)
        return '{"1":"chemistry-b1"}'  # A volume is a filter, not a classification.

    monkeypatch.setattr(llm_factory, "complete_with_config", classify)
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    app.include_router(question_notebook.router, prefix="/bank")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 60), "1. 用牛顿第二定律求加速度。", fontname="china-ss")
        page.insert_text((60, 100), "2. 写出对应的离子方程式。", fontname="china-ss")
        page.insert_text((60, 140), "3. 计算对数的值。", fontname="china-ss")
        page.insert_text((60, 180), "4. Explain your reasoning.")
        data = pdf.tobytes()

    with TestClient(app) as client:
        curriculum = client.get("/bank/curriculum").json()
        assert [row["id"] for row in curriculum["subjects"]] == ["math", "physics", "chemistry"]
        assert curriculum["subjects"][1]["kb_ref"] == "account:kb:physics"
        uploaded = client.post("/pdf-imports", files={"file": ("理综练习.pdf", data)})
        assert uploaded.status_code == 202
        source_id = uploaded.json()["id"]
        path = f"/pdf-imports/{source_id}"
        draft = client.get(path).json()
        assert [q["textbook_section_id"] for q in draft["questions"]] == [
            "physics-b1-4.3", "chemistry-b1-1.2", "b1-4.3.2", "",
        ]
        (prompt,) = prompts
        assert all(locator in prompt for locator in ("physics-b1-4.3", "chemistry-b1-1.2", "b1-4.3.2"))
        commit = client.post(
            path + "/commit", json={"revision": draft["revision"], "questions": draft["questions"]}
        )
        assert commit.status_code == 200
        assert commit.json()["result"]["imported"] == 4

        def list_questions(**params):
            response = client.get("/bank/entries", params={"pdf_source_id": source_id, **params})
            assert response.status_code == 200
            listing = response.json()
            assert listing["total"] == len(listing["items"])
            return listing["items"]

        for locator, expected in (
            ("math", "b1-4.3.2"),
            ("b1", "b1-4.3.2"),
            ("physics", "physics-b1-4.3"),
            ("physics-b1", "physics-b1-4.3"),
            ("physics-b1-4", "physics-b1-4.3"),
            ("physics-b1-4.3", "physics-b1-4.3"),
            ("chemistry", "chemistry-b1-1.2"),
            ("chemistry-b1", "chemistry-b1-1.2"),
        ):
            assert [row["textbook_section_id"] for row in list_questions(textbook_section_id=locator)] == [expected]

        (unassigned,) = list_questions(textbook_unassigned=True)
        entry_url = f"/bank/entries/{unassigned['id']}"
        assert client.patch(entry_url, json={"textbook_section_id": "chemistry-b1"}).status_code == 422
        assert client.patch(entry_url, json={"textbook_section_id": "chemistry-b1-1"}).status_code == 200
        assert len(list_questions(textbook_section_id="chemistry-b1-1")) == 2
        assert len(list_questions(textbook_section_id="chemistry-b1-1.2")) == 1
        assert not list_questions(textbook_unassigned=True)


def test_pdf_fallback_keeps_source_excerpts_scoped_and_stable_across_uploads(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    active = [SQLiteSessionStore(tmp_path / "excerpts.db")]
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: active[0])
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: None)
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/api/question-notebook/practice/pdf-imports")
    root = "/api/question-notebook/practice/pdf-imports"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((45, 60), "1. Evaluate", fontsize=11)
        formula = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 20), False)
        formula.clear_with(0)
        page.insert_image(pymupdf.Rect(116, 44, 152, 64), stream=formula.tobytes("png"))
        page.insert_text((45, 109), "【答案】", fontname="china-ss", fontsize=11)
        page.draw_rect(pymupdf.Rect(95, 92, 105, 112), fill=(0, 0, 0))
        answer_marker_top = page.search_for("【答案】")[0].y0
        content = document.tobytes()

    with TestClient(app) as client:
        for expected in ("imported", "duplicate"):
            created = client.post(root, files={"file": ("formulas.pdf", content)}).json()
            path = f"{root}/{created['id']}"
            draft = client.get(path).json()
            (row,) = draft["questions"]
            assert row["approved"] is False
            assert "Original PDF excerpts" in " ".join(draft["warnings"])
            stem_url = row["question"].split("](")[-1].rstrip(")")
            solution_url = row["explanation"].split("](")[-1].rstrip(")")
            assert stem_url.startswith(path + "/excerpt/1/")
            assert int(stem_url.rsplit("/", 1)[-1]) < answer_marker_top - 8
            assert solution_url.startswith(path + "/excerpt/1/")
            image = client.get(stem_url)
            assert image.status_code == 200
            assert image.headers["content-type"] == "image/png"
            with pymupdf.open(stream=image.content, filetype="png") as rendered:
                assert rendered[0].rect.height > 0
            assert client.get(path + "/excerpt/1/80/50").status_code == 422
            saved = client.post(path + "/commit", json={"questions": [{**row, "approved": True}]})
            assert saved.status_code == 200
            assert saved.json()["questions"][0]["status"] == expected

        active[0] = SQLiteSessionStore(tmp_path / "another-user.db")
        assert client.get(stem_url).status_code == 404


def test_pdf_printed_solutions_attach_to_questions_across_page_boundaries(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    store = SQLiteSessionStore(tmp_path / "worked-solutions.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: object())
    monkeypatch.setattr(llm_config, "get_llm_config", lambda: None)

    def transcribe(page, **_kwargs):
        # OCR provides searchable text. The original image controls the displayed math.
        assert page.number == 0
        return [
            "练习卷", "一、选择题", "1．Incorrect transcription", "A．One B．Two",
            "2．Which is correct?",
        ]

    monkeypatch.setattr(pdf_import, "transcribe_page_with_vision", transcribe)
    with pymupdf.open() as document:
        first = document.new_page()
        first.insert_text((45, 40), "练习卷", fontname="china-ss")
        first.insert_text((45, 70), "一、选择题", fontname="china-ss")
        first.insert_text((45, 110), "1．计算下式的值。", fontname="china-ss")
        formula = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 30), False)
        formula.clear_with(0)
        first.insert_image(
            pymupdf.Rect(170, 91, 200, 121), stream=formula.tobytes(), keep_proportion=False
        )
        first.insert_text((45, 153), "A. One   B. Two")
        first.insert_text((45, 710), "2．Which is correct?", fontname="china-ss")

        second = document.new_page()
        second.insert_text((45, 60), "A. Red   B. Blue")
        second.insert_text((45, 125), "参考答案与试题解析", fontname="china-ss")
        second.insert_text((45, 166), "一、选择题", fontname="china-ss")
        second.insert_text((45, 193), "题号 1 2", fontname="china-ss")
        second.insert_text((45, 215), "答案 B A", fontname="china-ss")
        second.insert_text((45, 260), "一、选择题", fontname="china-ss")
        second.insert_text((45, 290), "1．计算下式的值。", fontname="china-ss")
        second.insert_text((45, 318), "A. One   B. Two")
        second.insert_text((45, 348), "【答案】B", fontname="china-ss")
        second.insert_text((45, 375), "【分析】See the original calculation.", fontname="china-ss")
        second.insert_image(
            pymupdf.Rect(170, 400, 200, 427), stream=formula.tobytes(), keep_proportion=False
        )
        second.insert_text((45, 414), "Step:", fontsize=11)
        second.insert_text((45, 460), "2. Which is correct?")
        second.insert_text((45, 490), "【答案】A", fontname="china-ss")
        second.insert_text((45, 517), "【解答】Compare the options.", fontname="china-ss")
        data = document.tobytes()

    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/api/question-notebook/practice/pdf-imports")
    root = "/api/question-notebook/practice/pdf-imports"
    with TestClient(app) as client:
        draft_id = client.post(root, files={"file": ("example.pdf", data)}).json()["id"]
        path = f"{root}/{draft_id}"
        draft = client.get(path).json()
        first, second = draft["questions"]
        assert (first["number"], second["number"]) == ("1", "2")
        assert (second["page"], second["end_page"]) == (1, 2)
        assert second["options"] == {"A": "Red", "B": "Blue"}
        assert [row["correct_answer"] for row in draft["questions"]] == ["B", "A"]
        assert "See the original calculation." in first["explanation"]
        assert "【答案】" not in second["question"]
        assert "![Original PDF question]" in first["question"]
        assert second["question"].count("![Original PDF question]") == 2
        assert "![Original PDF solution]" in first["explanation"]
        first_stem_url = first["question"].split("](")[-1].rstrip(")")
        second_stem_url = second["question"].split("](")[-1].rstrip(")")
        first_solution_url = first["explanation"].split("](")[-1].rstrip(")")
        assert int(first_stem_url.split("/")[-2]) <= 91
        assert int(first_stem_url.split("/")[-1]) >= 121
        assert int(second_stem_url.split("/")[-1]) < 125
        assert int(first_solution_url.split("/")[-2]) > 318
        assert int(first_solution_url.split("/")[-1]) < 460
        assert client.get(first_solution_url).headers["content-type"] == "image/png"


def test_pdf_commit_allows_empty_answers_and_blank_formula_options(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "relaxed.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/pdf-imports")
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_textbox(
            (60, 60, 550, 300),
            "1. Solve x + 1 = 2.\n"
            "2. Choose the right formula.\n"
            "A.   B.   C.   D.\n",
        )
        data = document.tobytes()

    with TestClient(app) as client:
        created = client.post("/pdf-imports", files={"file": ("no-answers.pdf", data)})
        assert created.status_code == 202
        import_path = f"/pdf-imports/{created.json()['id']}"
        draft = client.get(import_path).json()
        assert len(draft["questions"]) == 2
        q1, q2 = draft["questions"]
        assert q1["approved"] is True and q2["approved"] is True
        assert q1["correct_answer"] == ""
        assert q2["question_type"] == "single_choice"
        assert list(q2["options"].keys()) == ["A", "B", "C", "D"]
        assert q2["correct_answer"] == ""

        # Commit directly as extracted (already approved by default, no answers required).
        committed = client.post(
            import_path + "/commit",
            json={
                "revision": draft["revision"],
                "questions": [q1, q2],
            },
        )
        assert committed.status_code == 200, committed.text
        body = committed.json()
        assert body["status"] == "imported"
        assert body["result"] == {"imported": 2, "duplicates": 0, "total": 2}


def test_pdf_extract_auto_imports_trailing_inline_and_tabular_answers(tmp_path):
    from deeptutor.services.practice.pdf_import import extract_pdf_draft

    # 1. Inline semicolon-separated trailing answer key (Chinese exam style + multi-choice + blank options)
    cjk_pdf = tmp_path / "worksheet-trailing.pdf"
    with pymupdf.open() as document:
        p1 = document.new_page()
        p1.insert_textbox(
            (40, 40, 555, 780),
            "Weekly Practice\n"
            "一．选择题（共2 小题）\n"
            "1．Evaluate 1 + 1.\n"
            "A．1   B．2   C．3   D．4\n"
            "2．Formula choice:\n"
            "A．   B．   C．   D．\n"
            "二．多选题（共1 小题）\n"
            "（多选）3．Select primes:\n"
            "A．2   B．4   C．3   D．5\n"
            "三．填空题（共2 小题）\n"
            "4．ab = ___\n"
            "5．Range of a is ___\n"
            "四．解答题（共2 小题）\n"
            "6．Find monotonicity.\n"
            "7．Find value of a.\n"
            "第1 页（共2 页）\n",
            fontname="china-ss",
            fontsize=10,
        )
        p2 = document.new_page()
        p2.insert_textbox(
            (40, 40, 555, 780),
            "Weekly Practice\n"
            "参考答案\n"
            "一．选择题（共2 小题）\n"
            "1．B； 2．C；\n"
            "二．多选题（共1 小题）\n"
            "3．ACD；\n"
            "三．填空题（共2 小题）\n"
            "4．2e； 5．0<=a<=1；\n"
            "四．解答题（共2 小题）\n"
            "6．(1) (-inf, -1)；\n"
            "(2) [0, +inf). ；  7．(1) a=4；\n"
            "(2) (0, 1).\n"
            "声明：试题解析著作权属测试所有，未经书面同意，不得复制\n"
            "第2 页（共2 页）\n",
            fontname="china-ss",
            fontsize=10,
        )
        document.save(cjk_pdf)

    questions, warnings = extract_pdf_draft(cjk_pdf)
    assert warnings == []
    assert [q["number"] for q in questions] == ["1", "2", "3", "4", "5", "6", "7"]
    assert questions[0]["correct_answer"] == "B"
    assert questions[1]["correct_answer"] == "C"
    assert list(questions[1]["options"].keys()) == ["A", "B", "C", "D"]
    assert questions[2]["question_type"] == "multi_choice"
    assert questions[2]["correct_answer"] == "A,C,D"
    assert questions[3]["question_type"] == "fill_blank"
    assert questions[3]["correct_answer"] == "2e"
    assert questions[4]["correct_answer"] == r"$0\le a\le 1$"
    assert "(1) (-inf, -1)" in questions[5]["correct_answer"]
    assert "(2) [0, +inf)." in questions[5]["correct_answer"]
    assert "$a=4$" in questions[6]["correct_answer"]
    assert "$(0, 1)$" in questions[6]["correct_answer"]
    assert "著作权" not in questions[6]["correct_answer"]

    # 2. Tabular choice answer key + block 【答案】/【解析】
    tabular_pdf = tmp_path / "tabular-answers.pdf"
    with pymupdf.open() as document:
        p1 = document.new_page()
        p1.insert_textbox(
            (40, 40, 555, 780),
            "1. First choice\nA. one  B. two\n"
            "2. Second choice\nA. red  B. blue\n"
            "3. Fill blank value.\n",
            fontname="china-ss",
            fontsize=10,
        )
        p2 = document.new_page()
        p2.insert_textbox(
            (40, 40, 555, 780),
            "参考答案\n"
            "1   2\n"
            "A   B\n"
            "3. 【答案】42\n"
            "【解析】Multiply 6 by 7.\n",
            fontname="china-ss",
            fontsize=10,
        )
        document.save(tabular_pdf)

    t_questions, _ = extract_pdf_draft(tabular_pdf)
    assert [q["number"] for q in t_questions] == ["1", "2", "3"]
    assert t_questions[0]["correct_answer"] == "A"
    assert t_questions[1]["correct_answer"] == "B"
    assert t_questions[2]["correct_answer"] == "42"
    assert t_questions[2]["explanation"] == "Multiply 6 by 7."


def test_pdf_extract_restarted_section_numbering_and_english_answer_key(tmp_path):
    from deeptutor.services.practice.pdf_import import extract_pdf_draft

    restarted_pdf = tmp_path / "restarted.pdf"
    with pymupdf.open() as document:
        p1 = document.new_page()
        p1.insert_textbox(
            (40, 40, 555, 780),
            "一、选择题\n"
            "1. Choice one\nA. x  B. y\n"
            "2. Choice two\nA. p  B. q\n"
            "二、填空题\n"
            "1. Blank one\n"
            "2. Blank two\n",
            fontname="china-ss",
            fontsize=10,
        )
        p2 = document.new_page()
        p2.insert_textbox(
            (40, 40, 555, 780),
            "参考答案\n"
            "一、选择题\n"
            "1. A; 2. B;\n"
            "二、填空题\n"
            "1. 10; 2. 20;\n",
            fontname="china-ss",
            fontsize=10,
        )
        document.save(restarted_pdf)

    questions, _ = extract_pdf_draft(restarted_pdf)
    assert len(questions) == 4
    assert [q["correct_answer"] for q in questions] == ["A", "B", "10", "20"]

    en_pdf = tmp_path / "english-key.pdf"
    with pymupdf.open() as document:
        p1 = document.new_page()
        p1.insert_textbox(
            (40, 40, 555, 780),
            "1. Capital of France?\n"
            "2. 2 + 2 = ?\n"
            "Answer Key\n"
            "1. Paris\n"
            "2. 4\n",
        )
        document.save(en_pdf)

    en_questions, _ = extract_pdf_draft(en_pdf)
    assert [q["correct_answer"] for q in en_questions] == ["Paris", "4"]


def test_split_inequality_does_not_swallow_following_formulas(tmp_path):
    from deeptutor.services.practice.exporting import Figures
    from deeptutor.services.practice.pdf_math import (
        normalize_math_markdown,
        repair_split_inequalities,
    )

    raw = "且 $x_1\ne x_2$。两点到直线" + r"$y=\frac12$的距离相等"
    expected = r"且 $x_1\ne x_2$。两点到直线$y=\frac12$的距离相等"
    assert normalize_math_markdown(raw) == expected
    assert normalize_math_markdown(expected) == expected
    legacy = "且 $$x_1$\r\n$e x_2$$。两点到直线" + r"$$y=\frac12$$的距离相等"
    assert list(Figures(tmp_path).tokens(legacy)) == [
        ("text", "且 "), ("math", r"x_1\ne x_2"), ("text", "。两点到直线"),
        ("math", r"y=\frac12"), ("text", "的距离相等"),
    ]
    assert normalize_math_markdown("$a\neq b$") == r"$a\neq b$"
    untouched = "$x$\n$e y$\n$$x\ne y$$\n```text\n$x\ne y$\n```"
    assert repair_split_inequalities(untouched) == untouched


def test_pdf_math_normalization_pua_and_span_scripts(tmp_path):
    from deeptutor.services.llm.capabilities import supports_vision
    from deeptutor.services.practice.pdf_import import extract_pdf_draft
    from deeptutor.services.practice.pdf_math import decode_pua, normalize_math_markdown

    assert supports_vision("ollama", "omniedu-27b:latest") is True

    # PUA symbol decoding + LaTeX normalization
    decoded = decode_pua("x \uf0ce \uf07b 1, 2 \uf07d, x \uf0a3 \uf0a5")
    assert decoded == "x ∈ { 1, 2 }, x ≤ ∞"
    formatted = normalize_math_markdown(
        r"已知实数 a，b 满足 \(a=0.3^a\)，b＝﹣log_{0.3}a，则 \[x^2+1\ge 1\]"
    )
    assert "$a=0.3^a$" in formatted
    assert r"$b=-\log_{0.3}a$" in formatted
    assert r"$$x^2+1\ge 1$$" in formatted
    assert "实数 $a$，$b$" in formatted

    # Span-level superscript/subscript reconstruction from a real PyMuPDF page
    script_pdf = tmp_path / "scripts.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 80), "1. y = e", fontsize=11)
        page.insert_text((94, 75), "x", fontsize=7.5)
        page.insert_text((102, 80), " + x", fontsize=11)
        page.insert_text((122, 83), "1", fontsize=7.5)
        page.insert_text((130, 80), " = 0", fontsize=11)
        document.save(script_pdf)

    qs, warnings = extract_pdf_draft(script_pdf, use_vision=False)
    assert warnings == []
    assert len(qs) == 1
    assert "$y = e^x + x_1 = 0$" in qs[0]["question"]


def test_pdf_positioned_equation_rules_and_topic_headings_preserve_original(tmp_path):
    from math import floor

    from deeptutor.services.practice.pdf_import import extract_pdf_draft
    from deeptutor.services.practice.pdf_math import extract_page_math_lines

    path = tmp_path / "positioned-equations.pdf"
    with pymupdf.open() as doc:
        first = doc.new_page()
        first.insert_text((45, 50), "考点一：选择题", fontname="china-ss")
        first.insert_text((45, 80), "1. Select the following.")
        first.insert_text((45, 100), "A.", fontsize=11)
        first.insert_text((65, 100), "x", fontname="tiro", fontsize=11)
        first.draw_rect(pymupdf.Rect(65, 92, 71, 92.6), color=None, fill=(0, 0, 0))
        first.insert_text((45, 120), "B. None")
        first.insert_text((45, 200), "考点二：计算", fontname="china-ss")
        math_font = next(font[0] for font in first.get_fonts() if font[4] == "tiro")

        second = doc.new_page()
        second.insert_text((45, 80), "2. Evaluate the expression.")
        second.insert_text((45, 125), "3. Evaluate")
        second.insert_text((114, 117), "7", fontname="tiro", fontsize=8)
        second.insert_text((114, 131), "9", fontname="tiro", fontsize=8)
        second.draw_rect(pymupdf.Rect(113, 120, 120, 120.6), color=None, fill=(0, 0, 0))
        # Give the PDF's positioned equation spans a distinct font name.
        second_math_font = next(font[0] for font in second.get_fonts() if font[4] == "tiro")
        for font in {math_font, second_math_font}:
            doc.xref_set_key(font, "BaseFont", "/ExampleMath")
        doc.save(path)

    with pymupdf.open(path) as doc:
        assert extract_page_math_lines(doc[0])[1]
        numerator_top = floor(doc[1].search_for("7")[0].y0)

    questions, warnings = extract_pdf_draft(
        path, source_id="a" * 32, use_vision=False, use_topic_model=False
    )
    assert [q["number"] for q in questions] == ["1", "2", "3"]
    first, second, third = questions
    assert first["options"]["B"] == "None"
    assert (first["page"], first["end_page"]) == (1, 1)
    assert (second["page"], second["end_page"]) == (2, 2)
    assert "7" not in second["question"].split("\n\n")[0]
    assert all("![Original PDF question]" in q["question"] for q in questions)
    assert all(not q["approved"] for q in questions)
    assert any("Original PDF excerpts" in warning for warning in warnings)
    assert int(second["question"].rsplit("/", 1)[-1][:-1]) < numerator_top
    assert int(third["question"].rsplit("/", 2)[-2]) <= numerator_top


def test_pdf_vision_transcription_recovers_formula_images_and_falls_back(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import

    # Build a PDF containing a small embedded formula-sized image on page 1.
    img_pdf = tmp_path / "formula-img.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), False)
    pix.clear_with(255)
    png_bytes = pix.tobytes("png")
    with pymupdf.open() as document:
        p1 = document.new_page()
        p1.insert_text((40, 60), "1. Compute f(x) =", fontsize=11)
        p1.insert_image(pymupdf.Rect(150, 45, 220, 65), stream=png_bytes)
        p1.insert_text((40, 90), "A.   B.", fontsize=11)
        document.save(img_pdf)

    class _FakeVision:
        def supports_multimodal_images(self) -> bool:
            return True

        async def complete(self, *args, **kwargs) -> str:
            return (
                "```markdown\n"
                "**1.** Compute \\(f(x)=\\frac{1}{x+1}\\).\n"
                "**A.** $\\frac{1}{2}$  **B.** $\\frac{1}{3}$\n"
                "### 参考答案\n"
                "**1.** A；\n"
                "```"
            )

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: _FakeVision())
    qs, warnings = pdf_import.extract_pdf_draft(img_pdf, use_vision=True)
    assert warnings == []
    assert len(qs) == 1
    assert r"$\frac{1}{x+1}$" in qs[0]["question"] or r"$f(x)=\frac{1}{x+1}$" in qs[0]["question"]
    assert qs[0]["options"] == {"A": r"$\frac{1}{2}$", "B": r"$\frac{1}{3}$"}
    assert qs[0]["correct_answer"] == "A"
    assert qs[0]["approved"] is True

    # Graceful fallback when vision client errors out
    class _BrokenVision:
        def supports_multimodal_images(self) -> bool:
            return True

        async def complete(self, *args, **kwargs) -> str:
            raise RuntimeError("offline")

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: _BrokenVision())
    fallback_qs, fallback_warnings = pdf_import.extract_pdf_draft(img_pdf, use_vision=True)
    assert len(fallback_qs) == 1
    assert fallback_qs[0]["approved"] is False
    assert any("embedded formula images" in w for w in fallback_warnings)


def test_pdf_vector_formula_glyphs_trigger_vision_and_infer_types(tmp_path, monkeypatch):
    from deeptutor.services.practice import pdf_import
    from deeptutor.services.practice.pdf_math import (
        extract_page_math_lines,
        normalize_math_markdown,
    )

    vec_pdf = tmp_path / "vector-math.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 80), "1. Known", fontsize=11)
        page.insert_text((150, 80), "holds, choose (   )", fontsize=11)
        # Draw glyph-sized cubic Bezier curves inside the inline gap on the text row.
        shape = page.new_shape()
        shape.draw_bezier((112, 72), (116, 68), (120, 82), (124, 78))
        shape.draw_bezier((124, 78), (126, 74), (128, 82), (130, 76))
        shape.finish(color=(0, 0, 0))
        shape.draw_bezier((132, 72), (136, 68), (140, 82), (144, 78))
        shape.draw_bezier((144, 78), (146, 74), (148, 82), (149, 76))
        shape.finish(color=(0, 0, 0))
        shape.commit()
        page.insert_text((50, 110), "【答案】C", fontname="china-ss", fontsize=11)
        page.insert_text((50, 140), "2. .", fontsize=11)
        document.save(vec_pdf)

    with pymupdf.open(vec_pdf) as doc:
        _, needs_vision = extract_page_math_lines(doc[0])
        assert needs_vision is True

    # Without vision available, fallback questions are unapproved and graphical choice is inferred.
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: None)
    fallback_qs, fallback_warnings = pdf_import.extract_pdf_draft(vec_pdf, use_vision=True)
    assert any("vector math" in w for w in fallback_warnings)
    assert fallback_qs[0]["question_type"] == "single_choice"
    assert list(fallback_qs[0]["options"].keys()) == ["A", "B", "C", "D"]
    assert fallback_qs[0]["approved"] is False
    assert fallback_qs[1]["approved"] is False

    # With vision available, vector math, markdown bold tags, graphical choice, and fill-blank work.
    class _VectorVision:
        def supports_multimodal_images(self) -> bool:
            return True

        async def complete(self, *args, **kwargs) -> str:
            return (
                "**1.** 函数 $y = \\log_{\\frac{1}{9}} |x|$ 的大致图象是（　　）\n"
                "**【答案】** **C**\n"
                "**【分析】** 利用奇偶性判断.\n"
                "**2.** 函数 $f(x) = \\ln(x+1) + \\sqrt{4-x^2}$ 的定义域为 ____.\n"
                "**【答案】** $(-1, 2]$\n"
                "**【解析】** 解不等式组即可.\n"
            )

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: _VectorVision())
    qs, warnings = pdf_import.extract_pdf_draft(vec_pdf, use_vision=True)
    assert warnings == []
    assert len(qs) == 2
    assert qs[0]["question_type"] == "single_choice"
    assert qs[0]["correct_answer"] == "C"
    assert list(qs[0]["options"].keys()) == ["A", "B", "C", "D"]
    assert "利用奇偶性判断" in qs[0]["explanation"]
    assert qs[0]["approved"] is True
    assert qs[1]["question_type"] == "fill_blank"
    assert qs[1]["correct_answer"] == "$(-1, 2]$"
    assert qs[1]["approved"] is True

    # Multi-line cases/array LaTeX stays intact on a single inline math line.
    multiline_cases = normalize_math_markdown(
        "因为 $f(x) = \\begin{cases}\nx, & x \\ge 0 \\\\\n-x, & x < 0\n\\end{cases}$，"
        "且 $g(x) = \\left\\{\\begin{array}{ll} 1, & x > 0 \\\\ 0, & x \\le 0 \\end{array}\\right.$"
    )
    assert "\n" not in multiline_cases
    assert r"\begin{cases} x, & x \ge 0 \\ -x, & x < 0 \end{cases}" in multiline_cases
    assert r"\begin{array}{ll}" in multiline_cases

    # Existing LaTeX keeps a literal "/" instead of nesting \frac groups.
    assert (
        normalize_math_markdown(r"【答案】$\frac{13}{3}/4\frac{1}{3}$")
        == r"【答案】$\frac{13}{3}/4\frac{1}{3}$"
    )
    assert normalize_math_markdown("$x/2$") == r"$\frac{x}{2}$"


def test_format_exercise_text_normalizes_plain_text_math_and_choices():
    from deeptutor.services.practice.pdf_math import format_exercise_text

    choice_stem = (
        "2级第1题：p:(x-m)²<1，q:x²-8x+12<0，则m范围是（ ）。"
        "A.3<m<5；B.3≤m≤5；C.m>5或m<3；D.m≥5或m≤3。"
    )
    formatted_choice = format_exercise_text(choice_stem)
    assert "$p:(x-m)^2<1$，$q:x^2-8x+12<0$" in formatted_choice
    assert "\n\n- A. $3<m<5$\n- B. $3\\le m\\le 5$\n" in formatted_choice
    assert "- D. $m\\ge 5$或$m\\le 3$" in formatted_choice

    piecewise = format_exercise_text(
        "已知k≥0，函数y={-x+k+1（x≥0）；2/(-x+k)（x<0）}，求(C_R A)∩B与a∈{-2,0}，2^|B|=4。"
    )
    assert r"\begin{cases} -x+k+1, & x\ge 0 \\ \frac{2}{-x+k}, & x<0 \end{cases}" in piecewise
    assert r"$(\complement_{\mathbb{R}} A)\cap B$" in piecewise
    assert r"$a\in \{-2,0\}$" in piecewise
    assert r"$2^{|B|}=4$" in piecewise

    ordered = format_exercise_text("1. a=0时，题号 L1-Q1，集合A={x|x≤−2或x≥1}，6 m/s。", split_choices=False)
    assert ordered.startswith("1. $a=0$时，题号 L1-Q1，")
    assert r"$A=\{x \mid x\le -2\;\text{或}\;x\ge 1\}$" in ordered
    assert "6 m/s" in ordered


def test_native_pdf_clusters_2d_vector_diagrams_into_local_figure_crops(tmp_path):
    """Native digital PDFs cluster straight-line/curve 2D vector diagrams into local figure_crop boxes."""
    from deeptutor.services.practice.pdf_import import extract_pdf_draft

    pdf_path = tmp_path / "vector-physics.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        # Decorative header rule (must be ignored by 2D figure clustering)
        page.draw_line((40, 35), (560, 35))

        # Q1: Left stem + right-side straight-line incline + pulley vector diagram (x=390..530, y=65..140)
        page.insert_text((45, 78), "1. 如图所示，物块 M 静止在粗糙斜面上。", fontname="china-ss", fontsize=11)
        page.insert_text((45, 108), "A. 10 N   B. 20 N   C. 30 N   D. 40 N", fontsize=11)
        page.draw_polyline([(395, 135), (525, 135), (395, 72), (395, 135)])
        page.draw_circle((390, 67), 6)
        page.draw_rect(pymupdf.Rect(435, 92, 462, 112))
        page.insert_text((443, 106), "M", fontsize=10)
        page.insert_text((445, 150), "图1", fontname="china-ss", fontsize=9)

        # Q2: Pure text question (must have figure_crop == None)
        page.insert_text((45, 220), "2. 一物体做自由落体运动，求第 2 s 末的速度。", fontname="china-ss", fontsize=11)
        page.insert_text((45, 248), "A. 10 m/s   B. 20 m/s   C. 30 m/s   D. 40 m/s", fontsize=11)

        # Q3: Two side-by-side vector sub-figures below stem (x=120..220 and x=240..340, y=340..410)
        page.insert_text((45, 315), "3. 如图甲、乙所示为两物体的运动图象。", fontname="china-ss", fontsize=11)
        page.draw_rect(pymupdf.Rect(120, 340, 220, 405))
        page.draw_line((120, 405), (220, 345))
        page.insert_text((158, 418), "图甲", fontname="china-ss", fontsize=9)
        page.draw_rect(pymupdf.Rect(240, 340, 340, 405))
        page.draw_circle((290, 372), 24)
        page.insert_text((278, 418), "图乙", fontname="china-ss", fontsize=9)
        page.insert_text((45, 448), "A. 甲正确   B. 乙正确   C. 都正确   D. 都不正确", fontname="china-ss", fontsize=11)

        doc.save(pdf_path)

    questions, _ = extract_pdf_draft(
        pdf_path, source_id="b" * 32, use_vision=False, use_topic_model=False
    )
    assert [q["number"] for q in questions] == ["1", "2", "3"]
    q1, q2, q3 = questions

    # Q1 gets a local right-side 2D figure_crop (excluding left-side stem at x=45/600=75‰) and absorbs "图1"
    assert q1["figure_crop"] is not None
    assert q1["figure_crop"][0] >= 600  # 360/600 = 600‰ -> strictly right half!
    assert q1["figure_crop"][2] <= 910
    assert q1["figure_crop"][3] >= round(148 * 1000 / 800)

    # Q2 pure text question has no figure_crop
    assert q2["figure_crop"] is None

    # Q3 merges both side-by-side 图甲 (x=120/600=200‰) and 图乙 (x=340/600=567‰) without overlapping Q3 stem or options
    assert q3["figure_crop"] is not None
    assert q3["figure_crop"][0] <= 205 and q3["figure_crop"][2] >= 560
    assert q3["figure_crop"][1] >= round(320 * 1000 / 800)
    assert q3["figure_crop"][3] <= round(438 * 1000 / 800)
