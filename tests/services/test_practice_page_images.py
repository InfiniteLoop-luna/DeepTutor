"""Page images stay readable by the vision model instead of silently failing."""

import io
import json

from PIL import Image
import pymupdf
import pytest

from deeptutor.services.practice import pdf_math


@pytest.fixture
def photo_page():
    """A photographed page: incompressible pixels, like a camera capture."""
    image = Image.effect_noise((1200, 1600), 48).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=92)
    pdf = pymupdf.open()
    page = pdf.new_page(width=1200, height=1600)
    page.insert_image(page.rect, stream=buffer.getvalue())
    try:
        yield page
    finally:
        pdf.close()


@pytest.fixture
def text_page():
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_text((60, 80), "1. What is 2 + 3?", fontsize=18)
    try:
        yield page
    finally:
        pdf.close()


def test_photographed_pages_are_sent_as_bounded_jpeg(photo_page):
    payload, mime = pdf_math.page_image_payload(photo_page)
    assert mime == "image/jpeg"
    assert len(payload) * 3 // 4 <= pdf_math._MAX_VISION_IMAGE_BYTES


def test_line_art_pages_stay_png(text_page):
    payload, mime = pdf_math.page_image_payload(text_page)
    assert mime == "image/png"
    assert payload


class _CapturingClient:
    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def complete(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def test_transcription_sends_a_matching_mime_and_filename(photo_page):
    client = _CapturingClient(json.dumps({"questions": [{"number": "1", "question": "2 + 3"}]}))
    records = pdf_math.transcribe_mistake_page(photo_page, client, 30)
    assert records == [{"number": "1", "question": "2 + 3"}]
    (call,) = client.calls
    assert call["image_mime_type"] == "image/jpeg"
    assert call["image_filename"].endswith(".jpg")
    assert call["allow_image_fallback"] is False


def test_an_empty_answer_retries_with_a_smaller_budget(photo_page):
    client = _CapturingClient("", json.dumps({"questions": [{"number": "1", "question": "2 + 3"}]}))
    records = pdf_math.transcribe_mistake_page(photo_page, client, 30)
    assert records == [{"number": "1", "question": "2 + 3"}]
    assert len(client.calls) == 2
    assert [call.get("max_tokens") for call in client.calls] == [
        pdf_math._VISION_MAX_TOKENS,
        pdf_math._VISION_RETRY_MAX_TOKENS,
    ]


def test_an_unparseable_answer_is_retried(photo_page):
    client = _CapturingClient("I could not read this page.", json.dumps({"questions": []}))
    records = pdf_math.transcribe_mistake_page(photo_page, client, 30)
    assert records == []
    assert len(client.calls) == 2


class _RejectingClient(_CapturingClient):
    def __init__(self, rejected: int, reply: str):
        super().__init__(reply)
        self.rejected = rejected

    async def complete(self, prompt, **kwargs):
        if kwargs.get("max_tokens") == self.rejected:
            self.calls.append({"prompt": prompt, **kwargs})
            raise ValueError("max_tokens is too large for this model")
        return await super().complete(prompt, **kwargs)


def test_a_rejected_output_ceiling_falls_back_to_a_smaller_budget(photo_page):
    client = _RejectingClient(
        pdf_math._VISION_MAX_TOKENS, json.dumps({"questions": [{"number": "2", "question": "x"}]})
    )
    records = pdf_math.transcribe_mistake_page(photo_page, client, 30)
    assert records == [{"number": "2", "question": "x"}]
    assert [call.get("max_tokens") for call in client.calls] == [
        pdf_math._VISION_MAX_TOKENS,
        pdf_math._VISION_RETRY_MAX_TOKENS,
    ]


def test_an_empty_model_response_is_reported(text_page):
    client = _CapturingClient("")
    with pytest.raises(ValueError, match="did not return a worksheet transcription"):
        pdf_math.transcribe_mistake_page(text_page, client, 30)
    assert len(client.calls) == 3
