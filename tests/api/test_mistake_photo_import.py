"""Marked worksheets keep a clean stem, graded work and review state together."""

import asyncio
from io import BytesIO
import json
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pymupdf
import pytest

from deeptutor.api.routers import question_bank_pdf
from deeptutor.services.practice import answer_images, mistake_analyzer, pdf_import
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.storage import LocalDiskAttachmentStore


@pytest.fixture
def worksheet(tmp_path, monkeypatch):
    store = SQLiteSessionStore(tmp_path / "notebook.db")
    monkeypatch.setattr(question_bank_pdf, "get_sqlite_session_store", lambda: store)
    monkeypatch.setattr(
        answer_images,
        "get_attachment_store",
        lambda: LocalDiskAttachmentStore(tmp_path / "attachments"),
    )
    app = FastAPI()
    app.include_router(question_bank_pdf.router, prefix="/imports")
    raw = BytesIO()
    with Image.new("RGB", (200, 100), "navy") as image:
        image.save(raw, "PNG")
    with TestClient(app) as client:

        def upload(image_bytes=None, **options):
            response = client.post(
                "/imports/photos",
                files={"files": ("math.png", image_bytes or raw.getvalue(), "image/png")},
                data={"target": "mistakes", **options},
            )
            assert response.status_code == 202, response.text
            path = f"/imports/{response.json()['id']}"
            return path, client.get(path).json()

        yield store, client, upload


@pytest.mark.parametrize(
    ("statuses", "mode", "selected"),
    [
        (["partial", "wrong", "correct", "unmarked"], "by_marks", [True, True, False, False]),
        (["unmarked", "unmarked"], "by_marks", [True, True]),
        (["unmarked"] * 3, "by_marks", [False] * 3),
        (["correct", "unmarked"], "by_marks", [False, False]),
        (["correct", "unmarked"], "all_as_mistakes", [True, True]),
    ],
)
def test_mark_selection(statuses, mode, selected):
    rows = [{"mark_status": status} for status in statuses]
    pdf_import._select_mistakes(rows, mode)
    assert [row["approved"] for row in rows] == selected


def test_main_vision_model_can_read_pages_if_image_profile_is_unavailable(monkeypatch):
    from deeptutor.services.llm import client, image_description

    monkeypatch.setenv("DEEPTUTOR_PDF_VISION_ENABLED", "1")
    text_model = SimpleNamespace(supports_multimodal_images=lambda: False)
    main_model = SimpleNamespace(supports_multimodal_images=lambda: True)
    monkeypatch.setattr(image_description, "get_image_description_client", lambda: text_model)
    monkeypatch.setattr(client, "get_llm_client", lambda: main_model)
    assert pdf_import.resolve_pdf_vision_client() is main_model


def test_explicit_local_ocr_retry(worksheet, monkeypatch):
    _, client, upload = worksheet
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: None)
    pages = []
    monkeypatch.setitem(
        sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=lambda **kwargs: object())
    )

    def ocr(page, engine):
        pages.append(page.number)
        return "1. Compute 2+2."

    monkeypatch.setattr(pdf_import, "_ocr_rows", ocr)
    path, draft = upload(auto_solve="false")
    assert draft["status"] == "needs_vision" and pages == []
    assert draft["target"] == "mistakes" and draft["filter_mode"] == "by_marks"
    retried = client.post(
        path + "/retry",
        json={
            "revision": draft["revision"],
            "use_ocr_fallback": True,
            "filter_mode": "all_as_mistakes",
        },
    )
    assert retried.status_code == 202
    recognized = client.get(path).json()
    assert recognized["status"] == "draft" and pages == [0]
    assert recognized["filter_mode"] == "all_as_mistakes" and not recognized["auto_solve"]
    (question,) = recognized["questions"]
    assert question["approved"] and question["mark_status"] == "unmarked"
    assert "OCR" in recognized["warnings"][0]


def test_real_ocr_and_handwriting_crop_are_saved_offline(worksheet, monkeypatch, tmp_path):
    store, client, upload = worksheet
    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", lambda: None)
    monkeypatch.setattr(
        mistake_analyzer, "get_llm_client", lambda: pytest.fail("Unexpected model call")
    )
    # Rasterize text so the photo contains no embedded text layer.
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=900, height=400)
        page.insert_text((50, 100), "1. What is 2 + 3?", fontsize=44)
        page.insert_text((50, 240), "4", fontsize=44, color=(0.1, 0.2, 0.7))
        photo = page.get_pixmap().tobytes("png")
    path, draft = upload(photo, auto_solve="false")
    assert draft["status"] == "needs_vision"
    retry = client.post(
        path + "/retry", json={"revision": draft["revision"], "use_ocr_fallback": True}
    )
    assert retry.status_code == 202
    draft = client.get(path).json()
    (question,) = draft["questions"]
    assert "2+3" in question["question"].replace(" ", "")
    question.update(user_answer="4", correct_answer="5", answer_crop=[30, 470, 130, 650])
    preview = client.get(path + "/crop/1/30/470/130/650")
    assert preview.status_code == 200
    saved = client.post(path + "/commit", json=draft).json()
    assert saved["result"] == {"imported": 1, "duplicates": 0, "updated_mistakes": 0, "total": 1}
    entry = asyncio.run(store.get_notebook_entry(saved["questions"][0]["entry_id"]))
    assert entry["user_answer"] == "4" and entry["correct_answer"] == "5"
    assert entry["pdf_sources"][0]["document_id"] == draft["id"]
    (attachment,) = entry["user_answer_images"]
    (crop_file,) = (tmp_path / "attachments").rglob("*.png")
    assert attachment["mime_type"] == "image/png" and crop_file.read_bytes() == preview.content
    assert entry["attempt_count"] == 1 and entry["result"] == "incorrect"


def test_transcribe_solve_crop_commit_and_repeat(worksheet, monkeypatch):
    store, client, upload = worksheet
    calls = []

    class Vision:
        async def complete(self, prompt, **kwargs):
            assert "mark_status" in prompt and kwargs["image_data"]
            return json.dumps(
                {
                    "questions": [
                        {
                            "number": "7",
                            "question": "求函数 $f(x)=x^2$ 的导数。",
                            "mark_status": "partial",
                            "user_answer": "$x$",
                            "printed_or_corrected_answer": "$2x$",
                            "figure_bbox": [250, 0, 750, 500],
                            "answer_bbox": [50, 500, 800, 950],
                        },
                        {
                            "number": "8",
                            "question": "已知集合 A，求元素个数。",
                            "mark_status": "correct",
                            "figure_bbox": [10, 10, 15, 14],
                        },
                    ]
                },
                ensure_ascii=False,
            )

    class Reason:
        def supports_multimodal_images(self):
            return True

        async def complete(self, prompt, **kwargs):
            payload = json.loads(prompt)
            calls.append(payload)
            assert kwargs["image_data"] and payload["number"] == "7"
            return json.dumps(
                {
                    "correct_answer": "overridden",
                    "explanation": "Apply the power rule.",
                    "ai_judgment": "The coefficient is missing.",
                    "difficulty": "easy",
                    "error_causes": ["formula_misuse", "other"],
                }
            )

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", Vision)
    monkeypatch.setattr(mistake_analyzer, "get_llm_client", Reason)
    path, draft = upload()
    first, second = draft["questions"]
    assert len(calls) == 1
    assert first["approved"] and not second["approved"] and second["figure_crop"] is None
    assert first["answer_source"] == "photo" and first["correct_answer"] == "$2x$"
    assert first["explanation_source"] == "ai" and first["error_causes"] == ["formula_misuse"]
    assert first["difficulty"] == "easy" and first["textbook_section_id"]
    assert first["user_answer"] == "$x$" and first["user_answer"] not in first["question"]
    assert client.get(path + "/crop/1/10/0/19/1000").status_code == 422
    assert client.get(path + "/crop/2/0/0/1000/1000").status_code == 422
    assert client.get(path + "/crop/1/0/0/1001/1000").status_code == 422
    crop = client.get(path + "/crop/1/250/0/750/500")
    assert crop.headers["content-type"] == "image/png"
    with Image.open(BytesIO(crop.content)) as image:
        assert image.size == (300, 150)
    first.update(user_answer="newly transcribed answer")
    solved = client.post(path + "/questions/" + first["id"] + "/solve", json=first)
    assert solved.status_code == 200
    assert calls[-1]["user_answer"] == first["user_answer"]
    assert client.get(path).json()["revision"] == draft["revision"]

    body = {"revision": draft["revision"], "questions": [solved.json()]}
    committed = client.post(path + "/commit", json=body)
    assert committed.status_code == 200, committed.text
    saved = committed.json()
    assert saved["result"] == {"imported": 1, "updated_mistakes": 0, "duplicates": 0, "total": 1}
    assert client.post(path + "/commit", json=body).json() == saved
    entry_id = saved["questions"][0]["entry_id"]
    entry = asyncio.run(store.get_notebook_entry(entry_id))
    assert entry["result"] == "partial" and entry["attempt_count"] == 1
    assert entry["user_answer"] == first["user_answer"]
    assert entry["pdf_sources"][0]["document_id"] == draft["id"]
    assert "/crop/1/250/0/750/500" in entry["question"]
    assert entry["user_answer_images"][0]["mime_type"] == "image/png"
    assert entry["ai_judgment"] and entry["error_causes"] == ["formula_misuse"]

    another_path, another = upload(auto_solve="false")
    assert len(calls) == 2
    again = client.post(another_path + "/commit", json=another).json()
    assert again["result"] == {"imported": 0, "updated_mistakes": 1, "duplicates": 0, "total": 1}
    assert again["questions"][0]["entry_id"] == entry_id
    assert again["questions"][0]["status"] == "updated_mistake"
    assert asyncio.run(store.get_notebook_entry(entry_id))["attempt_count"] == 2


def test_the_draft_is_reviewable_while_ai_analysis_runs(worksheet, monkeypatch):
    """Stage 1 publishes the draft; answers and diagnoses are merged afterwards."""
    store, client, upload = worksheet

    class Vision:
        async def complete(self, prompt, **kwargs):
            return json.dumps(
                {
                    "questions": [
                        {
                            "number": "3",
                            "question": "已知集合，求子集个数。",
                            "mark_status": "wrong",
                        }
                    ]
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(pdf_import, "resolve_pdf_vision_client", Vision)
    seen: dict = {}

    def fake_analyze(questions, warnings, path, document):
        rows = pdf_import.PdfImportStore(store.db_path).list_imports()
        seen["row"] = rows[0]
        seen["published"] = [dict(question) for question in questions]
        if questions:
            questions[0].update(
                correct_answer="4",
                answer_source="ai",
                explanation="子集数为 $2^2$。",
                explanation_source="ai",
                ai_judgment="漏算空集。",
                textbook_section_id="b1-1.2",
            )

    monkeypatch.setattr(pdf_import, "analyze_mistakes", fake_analyze)
    path, draft = upload()
    assert draft["analysis_pending"] is False

    published = seen["row"]
    assert published["status"] == "draft" and published["analysis_pending"] is True
    assert seen["published"][0]["question"] and not seen["published"][0]["correct_answer"]

    reviewed = client.get(path).json()
    (question,) = reviewed["questions"]
    assert question["correct_answer"] == "4" and question["answer_source"] == "ai"
    assert question["explanation"] == "子集数为 $2^2$。"
    assert question["textbook_section_id"] == "b1-1.2"


def test_old_analysis_cannot_finish_a_restarted_recognition(worksheet, monkeypatch):
    sqlite_store, _, upload = worksheet
    store = pdf_import.PdfImportStore(sqlite_store.db_path)
    question = pdf_import._mistake_question({"question": "Original worksheet"}, 1)
    question["approved"] = True
    monkeypatch.setattr(pdf_import, "extract_mistakes", lambda *args, **kwargs: ([question], []))
    restarted = {}

    def restart_during_analysis(questions, warnings, path, document):
        source_id = document["id"]
        draft = store.get(source_id)
        retry = store.retry_extraction(source_id, draft["revision"])
        replacement = {**questions[0], "question": "New transcription"}
        store._publish_draft(
            source_id, retry["revision"], "draft", [], [replacement], analysis_pending=True
        )
        restarted.update(store.get(source_id))
        questions[0]["ai_judgment"] = "Old diagnosis"
        warnings.append("Old analysis warning")

    monkeypatch.setattr(pdf_import, "analyze_mistakes", restart_during_analysis)
    _, result = upload()
    assert result["analysis_pending"] is True
    assert result["revision"] == restarted["revision"]
    assert result["warnings"] == []
    assert result["questions"][0]["question"] == "New transcription"
    assert result["questions"][0]["ai_judgment"] == ""


def test_analysis_only_merges_questions_whose_inputs_still_match(worksheet, monkeypatch):
    sqlite_store, _, upload = worksheet
    store = pdf_import.PdfImportStore(sqlite_store.db_path)
    questions = []
    for number in range(1, 4):
        row = pdf_import._mistake_question(
            {"question": f"Question {number}", "user_answer": "A"}, 1
        )
        row["approved"] = True
        questions.append(row)
    monkeypatch.setattr(pdf_import, "extract_mistakes", lambda *args, **kwargs: (questions, []))
    revisions = []

    def edit_during_analysis(analyzed, warnings, path, document):
        draft = store.get(document["id"])
        first, second, third = draft["questions"]
        first["question"] = "Revised question"
        second["user_answer"] = "C"
        third["tags"] = ["Exam"]
        saved = store.save(document["id"], draft["questions"], draft["revision"], commit=False)
        revisions.append(saved["revision"])
        for row in analyzed:
            row.update(
                correct_answer="B",
                answer_source="ai",
                ai_judgment="Diagnosis",
                error_causes=["careless_reading"],
            )

    monkeypatch.setattr(pdf_import, "analyze_mistakes", edit_during_analysis)
    _, result = upload()
    assert result["analysis_pending"] is False
    assert result["revision"] == revisions[0] + 1
    first, second, third = result["questions"]
    assert first["question"] == "Revised question" and second["user_answer"] == "C"
    for edited in (first, second):
        assert edited["ai_judgment"] == "" and edited["error_causes"] == []
        assert edited["correct_answer"] == ""
    assert third["tags"] == ["Exam"] and third["ai_judgment"] == "Diagnosis"
    assert third["correct_answer"] == "B" and third["error_causes"] == ["careless_reading"]


def test_photo_solution_retries_answer_only_without_losing_answer(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    complete = AsyncMock(side_effect=['{"correct_answer":"4"}', '{"explanation":"Add two twos."}'])
    client = SimpleNamespace(complete=complete, supports_multimodal_images=lambda: False)
    monkeypatch.setattr(mistake_analyzer, "get_llm_client", lambda: client)
    question = {"question": "2+2?", "question_type": "short_answer"}
    updated = asyncio.run(mistake_analyzer.solve_mistake(question, tmp_path / "test.pdf"))
    assert updated["correct_answer"] == "4"
    assert updated["explanation"] == "Add two twos."
    assert complete.await_count == 2


def test_calibrated_grid_grounding_recovers_touching_diagram_and_drops_blank_answer_box():
    """Stage-2 grid grounding restores diagrams omitted in Stage 1 and drops blank answer crops."""
    from deeptutor.services.practice import photo_crop

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=1000, height=800)
        page.insert_text((420, 120), "1. As shown in the figure, block P slides on an incline.", fontsize=20)
        # Draw a printed black-ink triangle diagram on the right (x=720..880, y=140..280).
        shape = page.new_shape()
        shape.draw_line((720, 280), (880, 280))
        shape.draw_line((880, 280), (880, 150))
        shape.draw_line((720, 280), (880, 150))
        shape.draw_rect(pymupdf.Rect(780, 195, 830, 235))
        shape.finish(color=(0, 0, 0), width=3)
        shape.commit()

        class GroundingClient:
            async def complete(self, prompt, **kwargs):
                assert "calibrated 0-1000 coordinate grid" in prompt
                assert kwargs["image_data"]
                # On a 1000x800 page, (720..880, 150..280) is (720..880, 188..350) in 0-1000 coords.
                # Propose a slightly clipped figure box and an empty-paper answer box on the blank left side.
                return '{"boxes":[{"index":0,"figure_bbox":[730,195,875,345],"answer_bbox":[50,500,200,650]}]}'

        records = [
            {
                "number": "1",
                "question": "如图所示，物块 P 沿斜面下滑。",
                "options": {"A": "1", "B": "2"},
                "figure_bbox": None,
                "answer_bbox": [50, 500, 200, 650],
            }
        ]
        # Bypass RapidOCR ROI crop in this synthetic geometric test so ROI is full page (0,0,W,H).
        orig_detect = photo_crop.detect_content_roi
        photo_crop.detect_content_roi = lambda img_np: (0, 0, img_np.shape[1], img_np.shape[0], [])
        try:
            refined = photo_crop.refine_mistake_page_crops(page, records, GroundingClient(), 30.0)
        finally:
            photo_crop.detect_content_roi = orig_detect

        fig = refined[0]["figure_bbox"]
        assert fig is not None
        # CV connected-ink refinement expands the slightly clipped [730, 195, 875, 345] to cover (720..880, 188..350).
        assert fig[0] <= 720 and fig[1] <= 188 and fig[2] >= 880 and fig[3] >= 350
        # Blank answer box on empty white paper is dropped automatically.
        assert refined[0]["answer_bbox"] is None


def test_som_layout_proposals_merge_multipart_figures_and_trim_stem_prose(monkeypatch):
    """Set-of-Mark F1..Fn proposals merge multi-part printed figures while excluding stem prose and scratch sketches."""
    from deeptutor.services.practice import photo_crop

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=1000, height=1000)
        # Printed stem line just above the figure (y=220..244).
        page.insert_text((380, 238), "11. Four water balloons stop a bullet as shown below.", fontsize=18)
        shape = page.new_shape()
        # Sub-figure F1 (left launcher, x=580..615, y=265..330)
        shape.draw_rect(pymupdf.Rect(580, 275, 614, 300))
        shape.draw_rect(pymupdf.Rect(580, 300, 594, 328))
        # Sub-figure F2 (right 4 targets, x=630..750, y=258..342)
        for idx in range(4):
            cx = 645 + idx * 30
            shape.draw_circle((cx, 300), 14)
        # Student scratch sketch F3 below on notebook paper (x=430..530, y=420..510)
        shape.draw_line((435, 500), (525, 425))
        shape.draw_line((435, 500), (525, 500))
        shape.finish(color=(0, 0, 0), width=3)
        shape.commit()

        fake_ocr_1000 = [
            (380.0, 220.0, 760.0, 246.0, "11. Four water balloons stop a bullet as shown below."),
            (638.0, 344.0, 654.0, 360.0, "甲"),
            (728.0, 344.0, 744.0, 360.0, "丁"),
        ]
        monkeypatch.setattr(
            photo_crop,
            "detect_content_roi",
            lambda img_np: (
                0,
                0,
                img_np.shape[1],
                img_np.shape[0],
                [
                    (
                        x0 * img_np.shape[1] / 1000.0,
                        y0 * img_np.shape[0] / 1000.0,
                        x1 * img_np.shape[1] / 1000.0,
                        y1 * img_np.shape[0] / 1000.0,
                        txt,
                    )
                    for x0, y0, x1, y1, txt in fake_ocr_1000
                ],
            ),
        )
        # Simulate layout detector emitting a slightly high top edge (236, overlapping the stem line) on F2.
        fake_proposals = [
            photo_crop.VisualProposal("F1", [578, 265, 616, 332], [578, 265, 616, 332], 0.42),
            photo_crop.VisualProposal("F2", [625, 236, 752, 344], [625, 236, 752, 344], 0.93),
            photo_crop.VisualProposal("F3", [430, 420, 530, 510], [430, 420, 530, 510], 0.81),
        ]
        monkeypatch.setattr(
            photo_crop,
            "detect_visual_proposals",
            lambda full_np, roi_bounds, ocr_boxes: (fake_proposals, []),
        )

        class SoMClient:
            async def complete(self, prompt, **kwargs):
                assert "F1:[578, 265, 616, 332]" in prompt
                assert "F2:[625, 236, 752, 344]" in prompt
                return '{"boxes":[{"index":0,"figure_ids":["F1","F2"],"figure_bbox":null,"answer_bbox":[430,420,530,510]}]}'

        records = [
            {
                "number": "11",
                "question": "如图所示，四个完全相同的水球可以使子弹停止运动。",
                "options": {"A": "1", "B": "2"},
                "figure_bbox": None,
                "answer_bbox": None,
            }
        ]
        refined = photo_crop.refine_mistake_page_crops(page, records, SoMClient(), 30.0)
        fig = refined[0]["figure_bbox"]
        ans = refined[0]["answer_bbox"]
        assert fig is not None and ans == [430, 420, 530, 510]
        # Merged both F1 (left=578) and F2 (right=752), trimmed stem prose above y=246, and absorbed bottom labels 甲/丁!
        assert fig[0] <= 580 and fig[2] >= 750
        assert fig[1] >= 246
        assert 350 <= fig[3] <= 385


def test_spatial_layout_fallback_assigns_figures_without_vlm(monkeypatch):
    """Bank-mode photo/scanned pages and local-OCR fallback assign figure_crop deterministically from layout boxes."""
    from deeptutor.services.practice import photo_crop

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=1000, height=1000)
        shape = page.new_shape()
        shape.draw_rect(pymupdf.Rect(680, 120, 840, 230))
        shape.draw_circle((760, 175), 35)
        shape.finish(color=(0, 0, 0), width=3)
        shape.commit()

        fake_ocr_1000 = [
            (100.0, 100.0, 620.0, 130.0, "1. 如图所示，小球置于方形盒内。"),
            (100.0, 420.0, 620.0, 450.0, "2. 纯文字计算题：求自由落体位移。"),
        ]
        monkeypatch.setattr(
            photo_crop,
            "detect_content_roi",
            lambda img_np: (
                0,
                0,
                img_np.shape[1],
                img_np.shape[0],
                [
                    (
                        x0 * img_np.shape[1] / 1000.0,
                        y0 * img_np.shape[0] / 1000.0,
                        x1 * img_np.shape[1] / 1000.0,
                        y1 * img_np.shape[0] / 1000.0,
                        txt,
                    )
                    for x0, y0, x1, y1, txt in fake_ocr_1000
                ],
            ),
        )
        monkeypatch.setattr(
            photo_crop,
            "detect_visual_proposals",
            lambda full_np, roi_bounds, ocr_boxes: (
                [photo_crop.VisualProposal("F1", [678, 118, 842, 232], [678, 118, 842, 232], 0.94)],
                [],
            ),
        )
        questions = [
            {"number": "1", "question": "如图所示，小球置于方形盒内。", "options": {}, "figure_crop": None},
            {"number": "2", "question": "纯文字计算题：求自由落体位移。", "options": {}, "figure_crop": None},
        ]
        photo_crop.assign_page_figures_from_layout(page, questions)
        assert questions[0]["figure_crop"] is not None
        assert questions[0]["figure_crop"][0] <= 680 and questions[0]["figure_crop"][2] >= 840
        assert questions[1]["figure_crop"] is None


def test_layout_model_resolver_accepts_non_dict_mapping_config(tmp_path, monkeypatch):
    """_resolve_writable_layout_model accepts OmegaConf DictConfig / Mapping entries, not only plain dicts."""
    from collections.abc import Mapping
    from types import SimpleNamespace
    from deeptutor.services.practice import photo_crop
    from rapid_layout.model_handler.utils import ModelProcessor

    class CustomMapping(Mapping):
        def __init__(self, data):
            self._data = data

        def __getitem__(self, key):
            return self._data[key]

        def __iter__(self):
            return iter(self._data)

        def __len__(self):
            return len(self._data)

    fake_onnx = tmp_path / "fake_layout.onnx"
    fake_onnx.write_bytes(b"onnx")
    monkeypatch.setattr(ModelProcessor, "DEFAULT_MODEL_DIR", tmp_path)
    monkeypatch.setattr(
        ModelProcessor,
        "model_map",
        {
            "pp_doc_layoutv2": CustomMapping(
                {
                    "model_dir_or_path": "https://example.com/fake_layout.onnx",
                    "SHA256": "deadbeef",
                }
            )
        },
    )
    resolved = photo_crop._resolve_writable_layout_model(SimpleNamespace(value="pp_doc_layoutv2"))
    assert resolved == str(fake_onnx)
