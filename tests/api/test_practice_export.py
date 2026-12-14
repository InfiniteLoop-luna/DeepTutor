"""End-to-end checks for downloadable exercise documents, images and flashcards."""

from contextlib import closing
from io import BytesIO
import json
import sqlite3
from zipfile import ZipFile

import pymupdf
import pytest

from deeptutor.services.practice.pdf_import import PdfImportStore


def _import(client, rows):
    preview = client.post(
        "/practice/import/preview",
        files={"file": ("questions.json", json.dumps(rows).encode())},
        data={"target": "bank"},
    ).json()
    assert not preview["errors"], preview
    assert client.post("/practice/import/commit", json={"token": preview["token"]}).is_success
    return client.get("/bank/entries").json()["items"][0]["id"]


def _illustrated(repo, client):
    with pymupdf.open() as document:
        page = document.new_page(width=230, height=125)
        page.draw_polyline(
            [(25, 15), (25, 100), (205, 100), (25, 15)], color=(0.1, 0.25, 0.42), width=1.6
        )
        page.insert_text((9, 56), "3")
        page.insert_text((114, 116), "4")
        source = PdfImportStore(repo.db_path).create("triangle.pdf", document.tobytes())
    url = f"/api/question-notebook/practice/pdf-imports/{source['id']}/crop/1/0/0/1000/1000"
    return _import(
        client,
        [
            {
                "question": r"如图，直角三角形的两条直角边分别为 3 和 4。面积公式为 $S=\frac{ab}{2}$。"
                + f"\n\n![Question figure]({url})",
                "parts": [
                    {
                        "question": "求斜边的长度。",
                        "type": "single_choice",
                        "options": ["5", "7"],
                        "answer": "A",
                        "points": 2,
                        "explanation": r"根据勾股定理，$c=\sqrt{3^2+4^2}=5$。",
                        "knowledge_points": ["勾股定理"],
                    },
                    {
                        "question": "求三角形的面积。",
                        "type": "fill_blank",
                        "answer": "6",
                        "points": 4,
                        "explanation": r"代入公式，$S=\frac{3\times 4}{2}=6$。",
                    },
                ],
            }
        ],
    )


def _download(client, eid, fmt):
    response = client.post(
        "/practice/export",
        json={
            "items": [{"entry_id": eid, "points": 9}],
            "format": fmt,
            "language": "zh",
            "name": "几何练习",
        },
    )
    assert response.is_success, response.text[:160] if not response.is_success else ""
    assert response.headers["Cache-Control"] == "no-store"
    assert ("apkg" if fmt == "anki" else "zip") in response.headers["Content-Disposition"]
    return response.content


def test_template_imports_and_scales(phase1_app):
    _, _, client = phase1_app
    template = client.get("/practice/import/template?format=json").json()
    eid = _import(client, template)
    entry = client.get(f"/practice/questions/{eid}").json()["entry"]
    assert [p["points"] for p in entry["parts"]] == [2, 3]


def test_illustrated_multipart_export(phase1_app):
    _, repo, client = phase1_app
    eid = _illustrated(repo, client)
    with ZipFile(BytesIO(_download(client, eid, "word"))) as files:
        assert sorted(files.namelist()) == ["solutions.docx", "worksheet.docx"]
        for name in files.namelist():
            with ZipFile(BytesIO(files.read(name))) as doc:
                xml = doc.read("word/document.xml").decode()
                assert "<m:f>" in xml and "<m:oMath" in xml
                assert "3 分" in xml and "6 分" in xml
                assert any(n.startswith("word/media/") for n in doc.namelist())
                assert ("代入公式" in xml) == (name == "solutions.docx")
                assert ("答案" in xml) == (name == "solutions.docx")
    with ZipFile(BytesIO(_download(client, eid, "latex"))) as files:
        question, solution = (
            files.read("worksheet.tex").decode(),
            files.read("solutions.tex").decode(),
        )
        images = [name for name in files.namelist() if name.startswith("figures/")]
        assert len(images) == 1 and images[0] in question and images[0] in solution
        assert files.read(images[0]).startswith(b"\x89PNG")
        assert r"\frac{ab}{2}" in question and "勾股定理" not in question
        assert "代入公式" in solution and "6 分" in solution
    with ZipFile(BytesIO(_download(client, eid, "anki"))) as files:
        media = json.loads(files.read("media"))
        assert len(media) == 1 and files.read("0").startswith(b"\x89PNG")
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(files.read("collection.anki2"))
            assert db.execute("SELECT count(*) FROM cards").fetchone()[0] == 2
            notes = db.execute("SELECT flds FROM notes ORDER BY id").fetchall()
            assert len(notes) == 2
            for (fields,) in notes:
                front, back = fields.split("\x1f")
                assert media["0"] in front and r"\(S=\frac{ab}{2}\)" in front
                assert "答案" not in front and "答案" in back
            assert "斜边" not in notes[1][0] and "代入公式" in notes[1][0]


def test_selection_order_and_untrusted_content(phase1_app, seed_entry):
    store, _, client = phase1_app
    first = seed_entry(store, question=r"One $x$ $\input{other}$ and 50% #1 <script>")["id"]
    second = seed_entry(store, question_id="q2", question="Two")["id"]

    def download(*ids):
        return client.post(
            "/practice/export", json={"format": "latex", "items": [{"entry_id": i} for i in ids]}
        )

    assert download(999, first).status_code == 404
    assert download(first, first).status_code == 422
    assert download().status_code == 422
    with ZipFile(BytesIO(download(second, first).content)) as files:
        question = files.read("worksheet.tex").decode()
        assert question.index("Two") < question.index("One")
        assert r"\input" not in question and r"50\% \#1" in question
    with ZipFile(BytesIO(_download(client, first, "anki"))) as files:
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(files.read("collection.anki2"))
            text = db.execute("SELECT flds FROM notes").fetchone()[0]
            assert "<script>" not in text and "&lt;script&gt;" in text


@pytest.mark.parametrize(
    "url", ["https://example.invalid/a.jpg", "file:///private.png", "../private"]
)
def test_no_remote_or_arbitrary_file_access(phase1_app, seed_entry, url):
    store, _, client = phase1_app
    entry = seed_entry(store, question=f"Example ![diagram]({url})")
    result = client.post(
        "/practice/export", json={"format": "word", "items": [{"entry_id": entry["id"]}]}
    )
    assert result.status_code == 422
