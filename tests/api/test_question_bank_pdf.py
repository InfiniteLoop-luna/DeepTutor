"""PDF review writes canonical questions and private source evidence together."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf

from deeptutor.api.routers import question_bank_pdf
from deeptutor.services.practice.importing import normalize_question
from deeptutor.services.practice.pdf_import import pdf_sources_for_entries
from deeptutor.services.practice.storage import PracticeStore
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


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
        first, second = draft["questions"]
        assert (first["page"], first["number"], first["approved"]) == (1, "1", True)
        assert second["approved"] is True
        first.update(approved=True, correct_answer="3")
        second.update(approved=False)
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
        assert partial["result"] == {"imported": 0, "duplicates": 1, "total": 1}
        assert partial["questions"][0]["entry_id"] == original_id
        with practice.connect() as conn:
            assert pdf_sources_for_entries(conn, [original_id])[original_id] == [
                dict(
                    document_id=draft["id"],
                    filename="worksheet.pdf",
                    page=1,
                    end_page=1,
                    number="1",
                )
            ]
        second.update(approved=True, correct_answer="4")
        request = {"revision": partial["revision"], "questions": [second]}
        finished = client.post(import_path + "/commit", json=request).json()
        assert finished["status"] == "imported"
        assert finished["result"] == {"imported": 1, "duplicates": 1, "total": 2}
        assert client.post(import_path + "/commit", json=request).json() == finished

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
    from deeptutor.services.practice.pdf_math import extract_page_math_lines, normalize_math_markdown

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
