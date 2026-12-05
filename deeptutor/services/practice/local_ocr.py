"""Local OCR fallback for worksheet photos: an Ollama vision model, else PP-OCR.

A PP-OCR engine transcribes one page in about two seconds but cannot read
handwritten math, so the local fallback prefers a small installed vision OCR
model when the user runs Ollama. Behaviour is controlled by environment:

* ``DEEPTUTOR_LOCAL_OCR_ENGINE`` — ``auto`` (default), ``ollama`` or ``rapidocr``;
* ``DEEPTUTOR_LOCAL_OCR_MODEL`` — exact Ollama model name to use;
* ``DEEPTUTOR_OLLAMA_BASE_URL`` — Ollama base URL (defaults to localhost:11434).
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any
import urllib.request

_logger = logging.getLogger(__name__)

ENGINE_ENV = "DEEPTUTOR_LOCAL_OCR_ENGINE"
MODEL_ENV = "DEEPTUTOR_LOCAL_OCR_MODEL"
BASE_URL_ENV = "DEEPTUTOR_OLLAMA_BASE_URL"
DEFAULT_BASE_URL = "http://127.0.0.1:11434"

_OCR_PROMPT = (
    "Transcribe every printed and handwritten line of this worksheet page in reading order. "
    "Keep formulas as LaTeX inside $...$. Do not solve, explain, or add commentary. "
    "Output only the transcription."
)
_GENERATE_TIMEOUT = 180
_THINK = re.compile(r"<think\b[^>]*>.*?</think>", re.IGNORECASE | re.DOTALL)


class OllamaOcr:
    """One page -> plain text through a local vision OCR model."""

    def __init__(self, model: str, base_url: str):
        self.model = model
        self.base_url = base_url.rstrip("/")

    def read(self, page: Any) -> str:
        from .pdf_math import page_image_payload

        image, _ = page_image_payload(page)
        text = _clean(_generate(self.base_url, self.model, _OCR_PROMPT, image))
        if not text:
            raise RuntimeError("The local OCR model returned no text.")
        return text


def ollama_engine() -> OllamaOcr | None:
    """Return the local vision OCR engine, or None when PP-OCR should be used."""
    mode = os.getenv(ENGINE_ENV, "auto").strip().lower()
    if mode in {"rapidocr", "off", "disabled"}:
        return None
    base_url = os.getenv(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
    requested = os.getenv(MODEL_ENV, "").strip()
    try:
        models = _list_models(base_url)
    except Exception:
        if mode == "ollama":
            raise RuntimeError("The local OCR model server is unavailable.") from None
        _logger.debug("No local OCR model server answered at %s", base_url)
        return None
    model = _pick_model(models, requested)
    if model is None:
        if mode == "ollama":
            raise RuntimeError(
                "No local OCR model is installed. Pull one with `ollama pull glm-ocr`."
            )
        return None
    _logger.info("Using local OCR model %s at %s", model, base_url)
    return OllamaOcr(model, base_url)


def _pick_model(models: list[str], requested: str) -> str | None:
    if requested:
        return requested if requested in models else None
    candidates = [name for name in models if "ocr" in name.lower()]
    if not candidates:
        return None
    # Prefer dedicated OCR models, then short names, so glm-ocr beats a bigger
    # general model that merely carries "ocr" in its tag.
    candidates.sort(key=lambda name: (not name.lower().startswith("glm-ocr"), len(name), name))
    return candidates[0]


def _list_models(base_url: str, timeout: float = 2.0) -> list[str]:
    request = urllib.request.Request(f"{base_url.rstrip('/')}/api/tags")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return [
        str(row.get("name") or "")
        for row in payload.get("models") or []
        if isinstance(row, dict) and row.get("name")
    ]


def _generate(
    base_url: str, model: str, prompt: str, image: str, timeout: int = _GENERATE_TIMEOUT
) -> str:
    body = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "images": [image],
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 4096},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return str(payload.get("response") or "")


def _clean(text: str) -> str:
    cleaned = _THINK.sub("", text or "")
    cleaned = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*\n?", "", cleaned)
    if cleaned.rstrip().endswith("```"):
        cleaned = cleaned.rstrip()[:-3]
    return cleaned.strip()
