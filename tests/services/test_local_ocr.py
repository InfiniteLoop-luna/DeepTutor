"""Local OCR fallback prefers an installed vision OCR model over PP-OCR."""

import sys
from types import SimpleNamespace

import pytest

from deeptutor.services.practice import local_ocr


def _installed(monkeypatch, names):
    monkeypatch.setattr(local_ocr, "_list_models", lambda base_url, timeout=2.0: names)


def test_auto_mode_prefers_an_installed_ocr_model(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_ENGINE", "auto")
    monkeypatch.delenv("DEEPTUTOR_LOCAL_OCR_MODEL", raising=False)
    _installed(monkeypatch, ["qwen-ocr:big", "bge-m3:latest", "glm-ocr:q8_0"])

    engine = local_ocr.ollama_engine()

    assert engine is not None
    assert engine.model == "glm-ocr:q8_0"


def test_auto_mode_without_an_ocr_model_uses_ppocr(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_ENGINE", "auto")
    _installed(monkeypatch, ["bge-m3:latest"])

    assert local_ocr.ollama_engine() is None


def test_rapidocr_mode_never_probes_the_server(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_ENGINE", "rapidocr")
    monkeypatch.setattr(
        local_ocr, "_list_models", lambda *args, **kwargs: pytest.fail("probed the server")
    )

    assert local_ocr.ollama_engine() is None


def test_explicit_mode_reports_a_missing_model(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_ENGINE", "ollama")
    _installed(monkeypatch, [])

    with pytest.raises(RuntimeError, match="No local OCR model"):
        local_ocr.ollama_engine()


def test_requested_model_must_be_installed(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_ENGINE", "ollama")
    monkeypatch.setenv("DEEPTUTOR_LOCAL_OCR_MODEL", "glm-ocr:q4")
    _installed(monkeypatch, ["glm-ocr:q8_0"])

    with pytest.raises(RuntimeError):
        local_ocr.ollama_engine()


class _Page:
    number = 0


def _patch_render(monkeypatch):
    from deeptutor.services.practice import pdf_math

    monkeypatch.setattr(pdf_math, "page_image_payload", lambda page: ("cGFnZQ==", "image/jpeg"))


def test_a_page_goes_through_the_model_and_is_cleaned(monkeypatch):
    calls: list[tuple] = []

    def fake_generate(base_url, model, prompt, image, timeout=0):
        calls.append((base_url, model, prompt, image))
        return "```text\n3. 下列说法错误的是 (A)\n```"

    _patch_render(monkeypatch)
    monkeypatch.setattr(local_ocr, "_generate", fake_generate)

    text = local_ocr.OllamaOcr("glm-ocr:q8_0", "http://127.0.0.1:11434/").read(_Page())

    assert text == "3. 下列说法错误的是 (A)"
    (base_url, model, prompt, image) = calls[0]
    assert base_url == "http://127.0.0.1:11434"
    assert model == "glm-ocr:q8_0"
    assert "Transcribe" in prompt and image == "cGFnZQ=="


def test_an_empty_model_answer_raises(monkeypatch):
    _patch_render(monkeypatch)
    monkeypatch.setattr(local_ocr, "_generate", lambda *args, **kwargs: "   ")

    with pytest.raises(RuntimeError, match="returned no text"):
        local_ocr.OllamaOcr("glm-ocr:q8_0", "http://127.0.0.1:11434").read(_Page())


def test_a_failing_model_falls_back_to_ppocr(monkeypatch):
    from deeptutor.services.practice import pdf_import

    class Broken:
        def read(self, page):
            raise RuntimeError("model crashed")

    monkeypatch.setattr(local_ocr, "ollama_engine", lambda: Broken())
    monkeypatch.setitem(
        sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=lambda **kwargs: object())
    )
    monkeypatch.setattr(pdf_import, "_ocr_rows", lambda page, engine: "1. 题目")

    assert pdf_import._local_ocr_reader()(object()) == "1. 题目"
