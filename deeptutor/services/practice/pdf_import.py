"""Reviewable PDF and photo intake for the scoped practice question bank."""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import logging
from math import ceil, floor
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import time
from typing import Literal
import uuid

from .curriculum import textbook_section_ids
from .importing import MAX_CELL, MAX_ROWS, normalize_question
from .mistake_analyzer import solve_mistake, solve_selected
from .pdf_figures import (
    NativePdfFigure,
    _extract_2d_text_lines,
    attach_native_figures_to_questions,
    extract_native_page_figures,
)
from .pdf_math import (
    MAX_VISION_PAGES,
    PdfTextLine,
    extract_page_math_layout,
    normalize_math_markdown,
    resolve_pdf_vision_client,
    transcribe_mistake_page,
    transcribe_page_with_vision,
)
from .pdf_topics import pdf_subject, prefill_pdf_topics
from .photo_crop import assign_page_figures_from_layout, question_mentions_figure
from .storage import PracticeStore

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 250
MAX_PHOTOS = 10
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTO_BATCH_BYTES = 40 * 1024 * 1024
_MAX_PHOTO_PIXELS = 30_000_000
_MAX_PHOTO_EDGE = 2800
MAX_OCR_PAGES = 50
_PROCESSING_TIMEOUT = 35 * 60
# Background answer/diagnosis fills run after the draft is visible; a crashed
# process must not leave the import claiming analysis forever.
_ANALYSIS_TIMEOUT = 30 * 60
_EXTRACTION_BUDGET = 30 * 60
# Stage 2 runs after the draft is already on screen; it keeps its own budget so
# a slow recognition pass cannot eat the analysis allowance.
_ANALYSIS_BUDGET = 20 * 60
_PAGE_TEXT_LIMIT = 40_000
_HEADING = re.compile(
    r"^(?P<name>[【\[]?(?:例题|例|练习|变式|真题)\s*[1-9]\d{0,2}\s*[】\]]?)[.．、:：]?\s*"
    r"|^(?P<prefix>[（(\[【]\s*(?:多选|单选|不定项|判断|填空|解答|选做)\s*[）)\]】]\s*)?"
    r"(?:(?P<number>[1-9]\d{0,2})(?:\.(?=\s+|$|[^\d])|[．、)）])"
    r"|第\s*(?P<di_number>[1-9]\d{0,2})\s*题[.．、:：]?)\s*"
)
_EXAM_REFERENCE = re.compile(
    r"^(?:(?P<number>[1-9]\d{0,2})[.．、)）]\s*)?20\d{2}.*?第\s*(?P<exam_number>\d{1,3})\s*题"
)
_EXERCISE_LABEL = re.compile(r"^(?:真题|经典|强化|基础|课后)?练习$")
_THEORY_LABEL = re.compile(r"^(?:知识梳理|知识回顾|基础知识|知识精讲|对数概念及其运算)$")
_THEORY_ITEM = re.compile(r"^(?:零点定义|零点存在定理)(?:\s|$)")
_SECTION_DIVIDER = re.compile(r"^(?:PART|目录)(?:\s+\d{1,3})?$", re.IGNORECASE)
_TOPIC_SECTION_HEADER = re.compile(
    r"^(?:考点|知识点|专题|题型)\s*[一二三四五六七八九十百零〇\d]{1,4}\s*[：:]\s*\S.*$"
)
_QUESTION_SECTION_HEADER = re.compile(
    r"^(?:第[一二三四五六七八九十ⅠⅡ]+卷\s*[（(]?)?"
    r"[一二三四五六七八九十]+[、.．\s]+[^\n]{0,12}"
    r"(?:选择题|单选题|单项选择题|多选题|多项选择题|不定项选择题|判断题|是非题|填空题|解答题|计算题|证明题|简答题|综合题|应用题)"
    r"(?:\s*[:：]?\s*[（(【\[][^）)】\]]*[）)】\]])?\s*[:：]?\s*$"
)
_SECTION_TYPE_HINTS = (
    (re.compile(r"多选|多项|不定项"), "multi_choice"),
    (re.compile(r"单选|选择"), "single_choice"),
    (re.compile(r"判断|是非"), "true_false"),
    (re.compile(r"填空"), "fill_blank"),
    (re.compile(r"解答|计算|证明|综合|应用|简答"), "short_answer"),
)
_ANSWER_SECTION_HEADER = re.compile(
    r"^(?:附\s*[:：]?\s*|以下为\s*)?"
    r"(?:(?:参考|标准|试题(?:参考)?)答案(?:\s*(?:与|及|和)?\s*(?:试题)?"
    r"(?:解析|解答|详解|评分标准|提示|如下))?|"
    r"答案\s*(?:与|及|和)\s*(?:试题)?(?:解析|解答|详解|提示)|"
    r"答案解析|答案汇总|参考解答|"
    r"answer\s+key|reference\s+answers?|answers?)"
    r"(?:\s*[（(【\[][^）)】\]]{1,20}[）)】\]])?\s*[:：]?\s*$",
    re.IGNORECASE,
)
_STANDALONE_ANSWER_TITLE = re.compile(r"^(?:参考)?答案\s*$")
_TEXTBOOK_HINTS = (
    (re.compile(r"^(?:换底公式|对数的运算)\s*(?:进阶|基础|提高|综合)?$"), "b1-4.3.2"),
    (re.compile(r"^.*函数(?:的)?零点(?:与方程的解|个数问题)?$"), "b1-4.5.1"),
    (re.compile(r"^(?:指对应用大题|指数应用题|对数应用题|函数模型的应用)$"), "b1-4.5.3"),
)
_ANSWER = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?"
    r"(?:[【\[]?(?:参考)?答案[】\]]?(?:\*\*)?(?:\s*[:：]\s*|\s+(?=\S))|[【\[]答案[】\]](?:\*\*)?\s*)"
)
_EXPLANATION = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?"
    r"(?:[【\[](?:解析|解答|分析|详解|点评|点睛)[】\]](?:\*\*)?\s*"
    r"|(?:解析|解答)(?:\*\*)?(?:\s*[:：]\s*|\s+(?=\S)))"
)
_OPTIONS = re.compile(
    r"(?:(?:(?<=^)|(?<=\n))\s*[-*•]\s+|(?<![\w\u4e00-\u9fff]))"
    r"(?:\*\*)?([A-J])(?:\*\*)?[.．、](?:\*\*)?\s*"
)
_MD_HEADING_PREFIX = re.compile(r"^\s*#{1,6}\s*")
_MD_BOLD_WRAP = re.compile(r"^\*\*([^*]+)\*\*$")
_MD_LEADING_BOLD = re.compile(r"^\*\*([^*]+?)\*\*\s*")
_FOOTER = re.compile(
    r"^\s*(?:第\s*\d{1,3}\s*页(?:\s*[/／（(]?\s*共\s*\d{1,3}\s*页\s*[）)]?)?"
    r"|(?:[-—–]\s*)?\d{1,3}(?:\s*/\s*\d{1,3})?(?:\s*[-—–])?)\s*$"
)
_ANSWER_PAGE_FOOTER = re.compile(
    r"^\s*(?:第\s*\d{1,3}\s*页(?:\s*[/／（(]?\s*共\s*\d{1,3}\s*页\s*[）)]?)?"
    r"|\d{1,3}\s*/\s*\d{1,3}|[-—–]\s*\d{1,3}\s*[-—–])\s*$"
)
_DISCLAIMER = re.compile(
    r"^\s*(?:声明\s*[:：].*(?:著作权|版权|未经.*同意)|发布日期\s*[:：])"
)
_ANSWER_LINE_START = re.compile(
    r"^(?:(?P<name>[【\[]?(?:例题|例|练习|变式|真题)\s*[1-9]\d{0,2}\s*[】\]]?)[.．、:：]?"
    r"|第\s*(?P<di>[1-9]\d{0,2})\s*题[.．、:：]?"
    r"|(?:[（(\[【]\s*(?:多选|单选|不定项|判断|填空|解答|选做)\s*[）)\]】]\s*)?"
    r"(?P<num>[1-9]\d{0,2})\s*(?:\.(?=\s+|$|[^\d])|[．、)）]))\s*"
)
_ANSWER_INLINE_NEXT = re.compile(
    r"(?P<sep>[；;]\s*|\s{2,})(?:\*\*)?"
    r"(?:第\s*(?P<di>[1-9]\d{0,2})\s*题[.．、:：]?"
    r"|(?P<num>[1-9]\d{0,2})\s*(?:\.(?=\s+|$|[^\d])|[．、]))(?:\*\*)?\s*"
)
_TABULAR_CHOICE = re.compile(r"^(?:[A-J]{1,6}|[TFtf]|对|错|正确|错误|√|✓|×|✗)$")
_CHOICE_LETTERS = re.compile(r"^[A-J](?:[,;，；\s]*[A-J])*$", re.IGNORECASE)
_STRICT_ABCD_ANSWER = re.compile(r"^[A-D](?:[,;，；\s]*[A-D])*$")
_CHOICE_BLANK = re.compile(r"[（(][\s\u00a0\u3000]*[）)]\s*[。.．]?\s*$")
_FILL_BLANK_STEM = re.compile(
    r"_{3,}"
    r"|(?:定义域(?:为|是)|值域(?:为|是)|坐标(?:为|是)|恒过定点|序号(?:是|为)"
    r"|取值范围(?:是|为)|单调递增区间(?:是|为)|单调递减区间(?:是|为)"
    r"|(?<![=<>≤≥≠])=\s*$)[\s\u00a0\u3000]*[。.．]?\s*$"
)
_MEANINGFUL_STEM = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
_INLINE_SOLUTION_MARKER = re.compile(r"【(?:参考答案|答案|解析|解答|分析|详解|点评)】")
_FIGURE_OPTION = re.compile(r"^[（(]见原卷图[象像形][）)]$")
_PHOTO_QUESTION = re.compile(r"^\[QUESTION\]\s*", re.IGNORECASE)
_PHOTO_ANSWER = re.compile(
    r"^(?:(?:参考)?答案|(?:reference\s+)?answer)(?:\s*[:：]\s*|\s*$)", re.IGNORECASE
)
_PHOTO_EXPLANATION = re.compile(
    r"^(?:解析|解答|explanation|solution)(?:\s*[:：]\s*|\s*$)", re.IGNORECASE
)
ImportSourceKind = Literal["pdf", "photo"]
ImportTarget = Literal["bank", "mistakes"]
FilterMode = Literal["by_marks", "all_as_mistakes"]
Crop = tuple[int, int, int, int]
_logger = logging.getLogger(__name__)


class PdfImportConflict(ValueError):
    """The draft revision or state no longer accepts this update."""


class NeedsVision(ValueError):
    """A marked worksheet needs image input or the user's explicit OCR choice."""


class AnalysisUnavailable(RuntimeError):
    """The reasoning model could not produce a reviewed solution."""


def valid_crop(box: object) -> bool:
    if not isinstance(box, (list, tuple)) or len(box) != 4 or any(type(v) is not int for v in box):
        return False
    left, top, right, bottom = box
    return 0 <= left <= right - 10 and right <= 1000 and 0 <= top <= bottom - 10 and bottom <= 1000


def pdf_filename(filename: str) -> str:
    name = PureWindowsPath(filename).name
    if not name.lower().endswith(".pdf"):
        raise ValueError("Choose a PDF file")
    if any(ord(char) < 32 for char in name):
        raise ValueError("The PDF filename contains a control character")
    return name[:-4][:236] + ".pdf"


def pdf_page_count(data: bytes) -> int:
    import pymupdf

    if not data or len(data) > MAX_PDF_BYTES:
        raise ValueError("Choose a non-empty PDF up to 50 MiB")
    if b"%PDF-" not in data[:1024]:
        raise ValueError("The file is not a PDF")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if document.needs_pass:
                raise ValueError("Unlock the PDF before importing")
            pages = len(document)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("The PDF could not be opened") from exc
    if not 1 <= pages <= MAX_PDF_PAGES:
        raise ValueError(f"Choose a PDF with 1–{MAX_PDF_PAGES} pages")
    return pages


def _photo_pdf(photos: list[bytes]) -> bytes:
    """Store review photos as one orientation-corrected image per source page."""
    from PIL import Image, ImageOps
    import pymupdf

    with pymupdf.open() as document:
        for data in photos:
            try:
                with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
                    if image.width * image.height > _MAX_PHOTO_PIXELS:
                        raise ValueError("Choose photos up to 30 megapixels each.")
                    if getattr(image, "is_animated", False):
                        raise ValueError("Choose still photos in JPEG, PNG, or WebP format.")
                    with ImageOps.exif_transpose(image) as corrected:
                        corrected.thumbnail((_MAX_PHOTO_EDGE, _MAX_PHOTO_EDGE))
                        with (
                            corrected.convert("RGBA") as layer,
                            Image.new("RGB", layer.size, "white") as paper,
                        ):
                            paper.paste(layer, mask=layer.getchannel("A"))
                            encoded = BytesIO()
                            paper.save(encoded, format="JPEG", quality=94)
                        page = document.new_page(width=corrected.width, height=corrected.height)
                        page.insert_image(page.rect, stream=encoded.getvalue())
            except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
                raise ValueError("Choose readable JPEG, PNG, or WebP photos.") from exc
        return document.tobytes()


def _ocr_rows(page, engine) -> str:
    import pymupdf

    # Limit raster size even for PDFs with an unusually large page box.
    dimension = max(page.rect.width, page.rect.height)
    scale = min(160 / 72, 1800 / dimension) if dimension > 0 else 1
    raster = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    result, _ = engine(raster.tobytes("png"))
    return "\n".join(row[1] for row in (result or []))


def _rapidocr_reader():
    """Read one page through the bundled PP-OCR models."""
    try:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    except (ImportError, OSError, RuntimeError) as exc:
        raise NeedsVision(
            "Local OCR could not start. Check the question module's RapidOCR installation "
            "or configure an image-capable model."
        ) from exc
    return lambda page: _ocr_rows(page, engine)


def _local_ocr_reader():
    """Prefer a local vision OCR model; PP-OCR remains the offline fallback."""
    try:
        from .local_ocr import ollama_engine

        model_reader = ollama_engine()
    except RuntimeError:
        _logger.warning("Local OCR model server unavailable; using PP-OCR", exc_info=True)
        model_reader = None
    if model_reader is None:
        return _rapidocr_reader()
    fallback = None

    def read(page):
        nonlocal fallback
        try:
            return model_reader.read(page)
        except Exception:
            _logger.warning(
                "Local OCR model could not read a page; falling back to PP-OCR", exc_info=True
            )
            if fallback is None:
                fallback = _rapidocr_reader()
            return fallback(page)

    return read


def _strip_md_line(line: str) -> str:
    """Strip markdown heading/bold wrappers emitted by Vision LLMs on structural headings."""
    cleaned = _MD_HEADING_PREFIX.sub("", line).strip()
    bold = _MD_BOLD_WRAP.fullmatch(cleaned)
    if bold:
        cleaned = bold.group(1).strip()
    else:
        lead = _MD_LEADING_BOLD.match(cleaned)
        if lead:
            cleaned = f"{lead.group(1)} {cleaned[lead.end() :]}".strip()
    return cleaned


def _section_type_for(text: str) -> str:
    for pattern, kind in _SECTION_TYPE_HINTS:
        if pattern.search(text):
            return kind
    return ""


def _normalize_number(value: str) -> str:
    cleaned = re.sub(r"\s+", "", value.strip("【】[]"))
    match = re.fullmatch(r"第([1-9]\d{0,2})题", cleaned)
    return match[1] if match else cleaned


def _document_title(pages: list[tuple[int, list[str]]]) -> str:
    title = _strip_md_line(pages[0][1][0]) if pages and pages[0][1] else ""
    if (
        _HEADING.match(title)
        or _EXAM_REFERENCE.match(title)
        or _QUESTION_SECTION_HEADER.fullmatch(title)
        or _TOPIC_SECTION_HEADER.fullmatch(title)
    ):
        return ""
    return title


def _is_answer_section_start(line: str, line_index: int, question_count: int) -> bool:
    if question_count <= 0:
        return False
    plain = _strip_md_line(line)
    if _ANSWER_SECTION_HEADER.fullmatch(plain):
        return True
    return line_index < 5 and bool(_STANDALONE_ANSWER_TITLE.fullmatch(plain))


def _extract_tabular_answers(line: str, next_line: str) -> list[tuple[str, str]] | None:
    line, next_line = _strip_md_line(line), _strip_md_line(next_line)
    top_text = re.sub(r"^(?:题号|题目)\s*[:：]?\s*", "", line)
    bottom_text = re.sub(r"^(?:参考)?答案\s*[:：]?\s*", "", next_line)
    labelled = top_text != line and bottom_text != next_line
    top, bottom = top_text.split(), bottom_text.split()
    if len(top) < (1 if labelled else 2) or len(top) != len(bottom):
        return None
    if not all(token.isdigit() and 1 <= int(token) <= MAX_ROWS for token in top):
        return None
    if not all(_TABULAR_CHOICE.fullmatch(token) for token in bottom):
        return None
    return list(zip(top, bottom, strict=True))


def _clean_answer_text(text: str) -> str:
    cleaned = re.sub(r"[\s;；]+$", "", text.strip())
    if _CHOICE_LETTERS.fullmatch(cleaned.rstrip(".．")):
        cleaned = cleaned.rstrip(".．")
    return cleaned[:MAX_CELL].strip()


def _finalize_answer_lines(lines: list[str]) -> tuple[str, str]:
    answer_lines: list[str] = []
    explanation_lines: list[str] = []
    # Detailed answer blocks can begin with a copy of the stem and choices.
    target = None if any(_ANSWER.match(line) for line in lines) else answer_lines
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        ans_match = _ANSWER.match(line)
        if ans_match:
            target = answer_lines
            line = line[ans_match.end() :].strip()
        else:
            exp_match = _EXPLANATION.match(line)
            if exp_match:
                target = explanation_lines
                line = line[exp_match.end() :].strip()
        if line and target is not None:
            target.append(line)
    answer = _clean_answer_text("\n".join(answer_lines))
    explanation = re.sub(r"[\s;；]+$", "", "\n".join(explanation_lines).strip())[:MAX_CELL].strip()
    return answer, explanation


def _parse_answer_section(
    answer_pages: list[tuple[int, list[str]]],
    expected_numbers: set[str],
    doc_title: str,
) -> list[tuple[str, str, str, str]]:
    """Parse trailing answer pages into (section_type, number, answer, explanation) entries."""
    entries: list[tuple[str, str, list[str]]] = []
    section_type = ""
    seen_in_section: set[str] = set()
    last_int: int | None = None
    current: tuple[str, str, list[str]] | None = None

    def start_entry(number: str, remainder: str) -> None:
        nonlocal current, last_int
        norm = _normalize_number(number)
        current = (section_type, norm, [remainder] if remainder else [])
        entries.append(current)
        seen_in_section.add(norm)
        last_int = int(norm) if norm.isdigit() else None

    for _page_index, lines in answer_pages:
        idx = 0
        while idx < len(lines):
            line = _strip_md_line(lines[idx])
            is_last = idx == len(lines) - 1
            if _DISCLAIMER.match(line):
                idx += 1
                continue
            if _ANSWER_PAGE_FOOTER.fullmatch(line) or (is_last and _FOOTER.fullmatch(line)):
                idx += 1
                continue
            if _ANSWER_SECTION_HEADER.fullmatch(line) or _STANDALONE_ANSWER_TITLE.fullmatch(line):
                idx += 1
                continue
            if idx < 5 and doc_title and line == doc_title:
                idx += 1
                continue
            if _QUESTION_SECTION_HEADER.fullmatch(line):
                current = None
                section_type = _section_type_for(line)
                seen_in_section = set()
                last_int = None
                idx += 1
                continue
            if idx + 1 < len(lines):
                tabular = _extract_tabular_answers(line, lines[idx + 1])
                if tabular:
                    current = None
                    for num, ans in tabular:
                        start_entry(num, ans)
                    current = None
                    idx += 2
                    continue

            # Split line into an initial segment (or new answer) plus any inline subsequent answers.
            pos = 0
            start_match = _ANSWER_LINE_START.match(line)
            if start_match:
                candidate_num = _normalize_number(
                    start_match["name"] or start_match["di"] or start_match["num"]
                )
                is_expected = candidate_num in expected_numbers
                allow_start = is_expected and candidate_num not in seen_in_section
                if allow_start:
                    start_entry(candidate_num, "")
                    pos = start_match.end()

            cursor = pos
            for inline in _ANSWER_INLINE_NEXT.finditer(line, pos):
                candidate_num = _normalize_number(inline["di"] or inline["num"])
                if candidate_num not in expected_numbers or candidate_num in seen_in_section:
                    continue
                sep = inline["sep"]
                if ";" not in sep and "；" not in sep:
                    if not (
                        (
                            candidate_num.isdigit()
                            and last_int is not None
                            and int(candidate_num) == last_int + 1
                        )
                        or section_type in {"single_choice", "multi_choice", "true_false"}
                    ):
                        continue
                prefix = line[cursor : inline.start()].strip()
                if prefix and current is not None:
                    current[2].append(prefix)
                start_entry(candidate_num, "")
                cursor = inline.end()

            tail = line[cursor:].strip()
            if tail and current is not None:
                current[2].append(tail)
            idx += 1

    parsed: list[tuple[str, str, str, str]] = []
    for sec, num, raw_lines in entries:
        answer, explanation = _finalize_answer_lines(raw_lines)
        if answer or explanation:
            parsed.append((sec, num, answer, explanation))
    return parsed


def _apply_trailing_answers(
    questions: list[dict],
    question_sections: list[str],
    parsed_answers: list[tuple[str, str, str, str]],
) -> int:
    if not parsed_answers:
        return 0
    numbers = [_normalize_number(question["number"]) for question in questions]
    counts = Counter(numbers)
    section_counts = Counter(zip(question_sections, numbers, strict=True))

    by_section: dict[tuple[str, str], tuple[str, str]] = {}
    by_number: dict[str, tuple[str, str]] = {}
    for sec, num, answer, explanation in parsed_answers:
        # The short key usually precedes the worked solution for the same number.
        prior_answer, prior_explanation = by_section.get((sec, num), ("", ""))
        by_section[sec, num] = (prior_answer or answer, prior_explanation or explanation)
        prior_answer, prior_explanation = by_number.get(num, ("", ""))
        by_number[num] = (prior_answer or answer, prior_explanation or explanation)

    matched = 0
    for question, sec, key in zip(questions, question_sections, numbers, strict=True):
        if counts[key] == 1:
            found = by_number.get(key)
        elif section_counts[sec, key] == 1:
            found = by_section.get((sec, key))
        else:
            continue
        if not found:
            continue
        answer, explanation = found
        updated = False
        if answer and not question["correct_answer"]:
            if _CHOICE_LETTERS.fullmatch(answer):
                letters = sorted(
                    {
                        ch
                        for token in re.split(r"[,;，；\s]+", answer.upper())
                        for ch in token
                        if ch in "ABCDEFGHIJ"
                    }
                )
                if len(letters) > 1 and question["question_type"] == "single_choice":
                    question["question_type"] = "multi_choice"
                if question["question_type"] in {"single_choice", "multi_choice"} and letters:
                    answer = ",".join(letters)
            question["correct_answer"] = answer
            updated = True
        if explanation and not question["explanation"]:
            question["explanation"] = explanation
            updated = True
        if updated:
            matched += 1
    return matched


def _extract_pages_into_blocks(
    pages: list[tuple[int, list[str]]],
    warnings: list[str],
    *,
    allow_answer_section: bool,
    math_topic_hints: bool = True,
    doc_title: str = "",
    photo: bool = False,
) -> tuple[list[dict], list[tuple[int, list[str]]]]:
    question_blocks: list[dict] = []
    answer_pages: list[tuple[int, list[str]]] = []
    current: dict | None = None
    section_type = ""
    in_answer_section = False

    for page_index, lines in pages:
        if in_answer_section:
            answer_pages.append((page_index, lines))
            continue

        section_id = next(
            (
                section
                for line in lines[:10]
                for pattern, section in (_TEXTBOOK_HINTS if math_topic_hints else ())
                if pattern.fullmatch(line)
            ),
            "",
        )
        exercise_page = any(_EXERCISE_LABEL.fullmatch(line) for line in lines[:10])
        theory_page = not exercise_page and any(
            _THEORY_LABEL.fullmatch(line) for line in lines[:10]
        )
        if (
            exercise_page
            or theory_page
            or section_id
            or any(_SECTION_DIVIDER.fullmatch(line) for line in lines[:10])
        ):
            current = None

        for line_idx, raw_line in enumerate(lines):
            line = _strip_md_line(raw_line)
            if allow_answer_section and _is_answer_section_start(
                line, line_idx, len(question_blocks)
            ):
                current = None
                in_answer_section = True
                # Keep original line indexes for the source excerpt boundaries.
                answer_pages.append((page_index, [""] * line_idx + lines[line_idx:]))
                break
            if (
                not line
                or _FOOTER.fullmatch(line)
                or _DISCLAIMER.match(line)
                or _ANSWER_SECTION_HEADER.fullmatch(line)
                or _STANDALONE_ANSWER_TITLE.fullmatch(line)
                or (line_idx < 5 and doc_title and doc_title == line)
            ):
                continue
            if _QUESTION_SECTION_HEADER.fullmatch(line):
                current = None
                section_type = _section_type_for(line)
                continue
            if _TOPIC_SECTION_HEADER.fullmatch(line):
                current = None
                continue
            heading = _HEADING.match(line)
            reference = _EXAM_REFERENCE.match(line)
            unnumbered = _PHOTO_QUESTION.match(line) if photo else None
            if heading and not exercise_page and _THEORY_ITEM.match(line[heading.end() :]):
                current = None
                continue
            if (
                reference
                and not reference["number"]
                and current
                and current["page"] == page_index
                and not any(current["lines"])
            ):
                # Scans may put the printed number and exam attribution on separate lines.
                continue
            if heading and theory_page and not heading["name"]:
                heading = None
            if reference or heading or unnumbered:
                if len(question_blocks) >= MAX_ROWS:
                    warnings.append("Only the first 500 numbered candidates were extracted.")
                    return question_blocks, answer_pages
                number = ""
                if reference:
                    number = reference["number"] or reference["exam_number"]
                elif heading:
                    number = (heading["name"] or heading["di_number"] or heading["number"]).strip("【】[]")
                start = heading or unnumbered
                prefix_type = (
                    _section_type_for(heading["prefix"])
                    if heading and heading["prefix"]
                    else ""
                )
                current = {
                    "number": number,
                    "page": page_index,
                    "end_page": page_index,
                    "start_line": line_idx,
                    "end_line": line_idx,
                    "lines": [line[start.end() :].strip()] if start and not reference else [],
                    "textbook_section_id": section_id,
                    "section_type": prefix_type or section_type,
                }
                question_blocks.append(current)
            elif current is not None and page_index - current["end_page"] <= 1:
                current["lines"].append(raw_line)
                current["end_page"] = page_index
                current["end_line"] = line_idx
    return question_blocks, answer_pages


def _format_question_math(question: dict) -> dict:
    """Normalize math formulas in question stem, options, answer, and explanation to KaTeX LaTeX."""
    question["question"] = normalize_math_markdown(question["question"])[:MAX_CELL].strip()
    question["options"] = {
        key: (normalize_math_markdown(val)[:MAX_CELL].strip() if val else "")
        for key, val in question["options"].items()
    }
    if question["explanation"]:
        question["explanation"] = normalize_math_markdown(question["explanation"])[:MAX_CELL].strip()
    if (
        question["correct_answer"]
        and question["question_type"] not in {"single_choice", "multi_choice", "true_false"}
    ):
        question["correct_answer"] = normalize_math_markdown(question["correct_answer"])[
            :MAX_CELL
        ].strip()
    return question


def _excerpt_prefix(source_id: str) -> str:
    return f"/api/question-notebook/practice/pdf-imports/{source_id}/excerpt/"


def _append_excerpts(text: str, excerpts: list[str]) -> str:
    if not excerpts:
        return text
    preview = "\n\n".join(excerpts)
    if len(preview) > MAX_CELL:
        return text
    if len(preview) >= MAX_CELL - 2 or not _MEANINGFUL_STEM.search(text):
        return preview
    return f"{text[: MAX_CELL - len(preview) - 2].rstrip()}\n\n{preview}"


def _source_layout(page, lines: list[PdfTextLine], needs_vision: bool) -> tuple[list[PdfTextLine], bool]:
    """Include graphical ink in each source row without changing its extracted text."""
    boxes = [
        item["bbox"]
        for item in page.get_image_info()
        if needs_vision
        or (item["bbox"][2] - item["bbox"][0] < 48 or item["bbox"][3] - item["bbox"][1] < 42)
    ]
    if needs_vision:
        boxes.extend(
            item["rect"]
            for item in page.get_drawings()
            if any(segment[0] == "c" for segment in item["items"])
        )
    rect = page.rect
    bounds = [[line.top, line.bottom] for line in lines]
    centers = sorted(((line.top + line.bottom) / 2, i) for i, line in enumerate(lines))
    positions = [center for center, _ in centers]
    has_graphics = False
    for x0, y0, x1, y1 in boxes:
        if not 2 <= y1 - y0 < rect.height * 0.85 or x1 - x0 < 2:
            continue
        has_graphics = True
        center = (y0 + y1) / 2
        index = bisect_left(positions, center)
        _, nearest = min(
            centers[max(index - 1, 0) : index + 1], key=lambda row: abs(row[0] - center)
        )
        bounds[nearest][0] = min(bounds[nearest][0], y0)
        bounds[nearest][1] = max(bounds[nearest][1], y1)
    return (
        [PdfTextLine(line.text, *extent) for line, extent in zip(lines, bounds, strict=True)],
        has_graphics,
    )


def _add_source_excerpts(
    questions: list[dict],
    layouts: dict[int, tuple[float, list[PdfTextLine]]],
    visual_pages: set[int],
    source_id: str,
) -> int:
    native_pages = [(page, [row.text for row in lines]) for page, (_, lines) in layouts.items()]
    title = _document_title(native_pages)
    blocks, answer_pages = _extract_pages_into_blocks(
        native_pages, [], allow_answer_section=True, doc_title=title
    )
    indexed: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for block in blocks:
        indexed[block["page"], _normalize_number(block["number"])].append(block)

    answer_blocks, _ = _extract_pages_into_blocks(
        answer_pages, [], allow_answer_section=False, doc_title=title
    )
    worked_solutions: dict[str, list[dict]] = defaultdict(list)
    for block in answer_blocks:
        if any(_ANSWER.match(line) or _EXPLANATION.match(line) for line in block["lines"]):
            worked_solutions[_normalize_number(block["number"])].append(block)
    question_counts = Counter(_normalize_number(question["number"]) for question in questions)
    section_counts = Counter(
        (block["section_type"], _normalize_number(block["number"])) for block in blocks
    )
    prefix = _excerpt_prefix(source_id)
    restored = 0
    for question in questions:
        number = _normalize_number(question["number"])
        matches = indexed[question["page"], number]
        if len(matches) != 1:
            if _block_on_visual_page(question, visual_pages):
                question["approved"] = False
            continue
        (block,) = matches
        figure_options = [
            key for key, option in question["options"].items() if _FIGURE_OPTION.fullmatch(option)
        ]
        solution = []
        if _block_on_visual_page(block, visual_pages) or figure_options:
            stem, solution = _question_excerpts(block, layouts, prefix, title)
            content = _append_excerpts(question["question"], stem)
            if content != question["question"]:
                question["end_page"] = block["end_page"]
                question["question"] = content
                for letter in figure_options:
                    question["options"][letter] = ""
                restored += 1
            else:
                question["approved"] = False
        answers = worked_solutions[number]
        if question_counts[number] > 1:
            section = block["section_type"]
            answers = (
                [entry for entry in answers if entry["section_type"] == section]
                if section_counts[section, number] == 1
                else []
            )
        if len(answers) == 1 and _block_on_visual_page(answers[0], visual_pages):
            _, worked = _question_excerpts(answers[0], layouts, prefix, title)
            solution = solution or worked
        content = _append_excerpts(question["explanation"], solution)
        if content != question["explanation"]:
            question["explanation"] = content
            restored += 1
    return restored


def _block_on_visual_page(block: dict, visual_pages: set[int]) -> bool:
    return any(page in visual_pages for page in range(block["page"], block["end_page"] + 1))


def _source_slice(
    page: int, height: float, lines: list[PdfTextLine], first: int, last: int, prefix: str, kind: str,
) -> str | None:
    if first >= last:
        return None
    content_top = min(line.top for line in lines[first:last])
    content_bottom = max(line.bottom for line in lines[first:last])
    top = max(0, floor(content_top) - 2)
    bottom = min(ceil(height), ceil(content_bottom) + 2)
    # Never show the neighboring question or reveal a solution in the stem.
    if first:
        top = max(top, ceil(lines[first - 1].bottom))
    if last < len(lines):
        bottom = min(bottom, floor(lines[last].top))
    if top >= bottom or top > ceil(content_top) or bottom < floor(content_bottom):
        return None
    return f"![Original PDF {kind}]({prefix}{page}/{top}/{bottom})"


def _question_excerpts(
    block: dict, layouts: dict[int, tuple[float, list[PdfTextLine]]], prefix: str, doc_title: str,
) -> tuple[list[str], list[str]]:
    stem: list[str] = []
    solution: list[str] = []
    in_solution = False
    stem_complete = True
    solution_complete = True
    for page in range(block["page"], block["end_page"] + 1):
        if page not in layouts:
            return [], []
        height, lines = layouts[page]
        first = block["start_line"] if page == block["page"] else 0
        last = block["end_line"] + 1 if page == block["end_page"] else len(lines)
        while first < last and (_FOOTER.fullmatch(lines[first].text) or lines[first].text == doc_title):
            first += 1
        while last > first and (_FOOTER.fullmatch(lines[last - 1].text) or _DISCLAIMER.match(lines[last - 1].text)):
            last -= 1
        if not in_solution:
            boundary = next(
                (
                    i for i in range(first, last)
                    if _ANSWER.match(lines[i].text) or _EXPLANATION.match(lines[i].text)
                    or _INLINE_SOLUTION_MARKER.search(lines[i].text)
                ),
                last,
            )
            if boundary > first:
                excerpt = _source_slice(page, height, lines, first, boundary, prefix, "question")
                if excerpt:
                    stem.append(excerpt)
                else:
                    stem_complete = False
            if boundary < last:
                if not (_ANSWER.match(lines[boundary].text) or _EXPLANATION.match(lines[boundary].text)):
                    # A crop cannot separate a stem from an answer on the same line.
                    stem_complete = False
                first, in_solution = boundary, True
        if in_solution and first < last:
            excerpt = _source_slice(page, height, lines, first, last, prefix, "solution")
            if excerpt:
                solution.append(excerpt)
            else:
                solution_complete = False
    return stem if stem_complete else [], solution if solution_complete else []


def normalize_pdf_question(
    row: dict, source_id: str, source_digest: str = "", *, allowed_sections: set[str] | None = None
) -> dict:
    options = dict(allow_empty_answer=True, allow_empty_options=True, allowed_sections=allowed_sections)
    normalized = normalize_question(row, **options)
    prefix = _excerpt_prefix(source_id)
    if source_digest and prefix in normalized["question"]:
        regions = re.findall(
            rf"^!\[Original PDF question\]\({re.escape(prefix)}(\d+/\d+/\d+)\)$",
            normalized["question"],
            re.MULTILINE,
        )
        if regions:
            # The same printed question survives a new import and OCR corrections.
            identity = f"pdf:{source_digest}:" + ",".join(regions)
            normalized["question_id"] = "import:" + hashlib.sha256(identity.encode()).hexdigest()
        else:
            identity = {**row, "question": row["question"].replace(prefix, f"pdf:{source_digest}/")}
            normalized["question_id"] = normalize_question(identity, **options)["question_id"]
    return normalized


def _questions_from_pages(
    pages: list[tuple[int, list[str]]],
    warnings: list[str],
    *,
    doc_title: str = "",
    math_topic_hints: bool = True,
    photo: bool = False,
) -> list[dict]:
    blocks, answer_pages = _extract_pages_into_blocks(
        pages, warnings, allow_answer_section=True, math_topic_hints=math_topic_hints,
        doc_title=doc_title, photo=photo,
    )
    candidates = [
        (question, block["section_type"])
        for block in blocks
        if (question := _candidate(block, photo=photo))
    ]
    questions = [question for question, _ in candidates]
    if answer_pages and questions:
        expected_numbers = {_normalize_number(q["number"]) for q in questions if q["number"]}
        parsed_answers = _parse_answer_section(answer_pages, expected_numbers, doc_title)
        sections = [section for _, section in candidates]
        matched = _apply_trailing_answers(questions, sections, parsed_answers)
        header = next((line for line in answer_pages[0][1] if line.strip()), "")
        if not matched and _STANDALONE_ANSWER_TITLE.fullmatch(_strip_md_line(header)):
            # A bare answer label can be the inline solution to one question.
            blocks, _ = _extract_pages_into_blocks(
                pages, [], allow_answer_section=False, math_topic_hints=math_topic_hints,
                doc_title=doc_title, photo=photo,
            )
            questions = [question for block in blocks if (question := _candidate(block, photo=photo))]
    return questions


def _questions_from_photos(pages: list[tuple[int, list[str]]], warnings: list[str]) -> list[dict]:
    # Each photo can be an unrelated exercise, so extract and match answers within each photo.
    ignored_headers = (_FOOTER, _EXERCISE_LABEL, _SECTION_DIVIDER, _QUESTION_SECTION_HEADER)
    answer_headers = (_ANSWER_SECTION_HEADER, _ANSWER, _EXPLANATION, _PHOTO_ANSWER, _PHOTO_EXPLANATION)
    questions: list[dict] = []
    for page, lines in pages:
        for start, line in enumerate(lines):
            first = _strip_md_line(line)
            if first and not any(pattern.fullmatch(first) for pattern in ignored_headers):
                break
        else:
            continue
        if any(pattern.match(first) for pattern in answer_headers):
            continue
        found = _questions_from_pages([(page, lines)], warnings, math_topic_hints=False, photo=True)
        if not found and not (_HEADING.match(first) or _PHOTO_QUESTION.match(first)):
            # OCR can return an isolated question without a printed number.
            candidate = _candidate(
                {
                    "number": "",
                    "page": page,
                    "end_page": page,
                    "lines": lines[start:],
                    "textbook_section_id": "",
                    "section_type": _section_type_for(lines[start - 1]) if start else "",
                },
                photo=True,
            )
            if candidate and any(char.isalnum() for char in candidate["question"]):
                found = [candidate]
        remaining = MAX_ROWS - len(questions)
        questions.extend(found[:remaining])
        if len(found) > remaining:
            warnings.append("Only the first 500 candidates were extracted.")
            break
    for question in questions:
        question["approved"] = False
    return questions


def _mistake_question(raw: dict, page: int) -> dict | None:
    def cell(key: str) -> str:
        value = raw.get(key)
        return str(value).strip()[:MAX_CELL] if isinstance(value, (str, int, float)) else ""

    stem = cell("question")
    if not stem:
        return None
    options = raw.get("options")
    options = (
        {
            key.upper(): value.strip()[:MAX_CELL]
            for key, value in options.items()
            if isinstance(key, str)
            and key.upper() in tuple("ABCDEFGHIJ")
            and isinstance(value, str)
        }
        if isinstance(options, dict)
        else {}
    )
    kind = cell("question_type")
    if kind not in {"single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"}:
        kind = "single_choice" if options else "short_answer"
    mark = cell("mark_status")
    answer, explanation = cell("printed_or_corrected_answer"), cell("printed_explanation")
    return _format_question_math(
        {
            "id": uuid.uuid4().hex,
            "number": cell("number")[:80],
            "page": page,
            "end_page": page,
            "question": stem,
            "options": options,
            "question_type": kind,
            "correct_answer": answer,
            "explanation": explanation,
            "answer_source": "photo" if answer else "",
            "explanation_source": "photo" if explanation else "",
            "mark_status": mark if mark in {"wrong", "partial", "correct"} else "unmarked",
            "user_answer": normalize_math_markdown(cell("user_answer"))[:MAX_CELL],
            "figure_crop": raw.get("figure_bbox") if valid_crop(raw.get("figure_bbox")) else None,
            "answer_crop": raw.get("answer_bbox") if valid_crop(raw.get("answer_bbox")) else None,
            "ai_judgment": "",
            "error_causes": [],
            "difficulty": "",
            "textbook_section_id": "",
            "tags": [],
            "approved": False,
            "status": "pending",
            "entry_id": None,
        }
    )


def _select_mistakes(questions: list[dict], mode: FilterMode) -> None:
    unmarked = len(questions) <= 2 and all(q["mark_status"] == "unmarked" for q in questions)
    for q in questions:
        q["approved"] = (
            mode == "all_as_mistakes" or unmarked or q["mark_status"] in {"wrong", "partial"}
        )


def extract_mistakes(
    path: Path, document: dict, use_ocr_fallback: bool, *, analyze: bool = True
) -> tuple[list[dict], list[str]]:
    import pymupdf

    client = None if use_ocr_fallback else resolve_pdf_vision_client()
    if not use_ocr_fallback and client is None:
        raise NeedsVision(
            "Configure an image-capable model or choose local OCR and review its transcription."
        )
    questions: list[dict] = []
    warnings: list[str] = []
    read_page = None
    skipped = []
    if use_ocr_fallback:
        read_page = _local_ocr_reader()
        warnings.append(
            "Local OCR was used. Check the questions, handwriting and grading marks manually."
        )
    deadline = time.monotonic() + _EXTRACTION_BUDGET
    with pymupdf.open(path) as pdf:
        for index, page in enumerate(pdf, 1):
            remaining = deadline - time.monotonic()
            page_limit = MAX_OCR_PAGES if use_ocr_fallback else MAX_VISION_PAGES
            if remaining <= 0 or index > page_limit or len(questions) >= MAX_ROWS:
                warnings.append(
                    f"Recognition stopped before page {index}. Review the remaining pages manually."
                )
                break
            try:
                if use_ocr_fallback:
                    lines = read_page(page)[:_PAGE_TEXT_LIMIT].splitlines()
                    found = _questions_from_photos([(index, lines)], warnings)
                    for row in found:
                        row.update(
                            mark_status="unmarked",
                            answer_source="photo" if row["correct_answer"] else "",
                            explanation_source="photo" if row["explanation"] else "",
                        )
                        _format_question_math(row)
                    assign_page_figures_from_layout(page, found)
                else:
                    records = transcribe_mistake_page(page, client, min(180, remaining))
                    found = [q for item in records if (q := _mistake_question(item, index))]
            except Exception:
                _logger.warning(
                    "Could not recognize marked worksheet page %d", index, exc_info=True
                )
                skipped.append(index)
                continue
            _select_mistakes(found, document["filter_mode"])
            limit = MAX_ROWS - len(questions)
            questions.extend(found[:limit])
            if len(found) > limit:
                warnings.append(f"Only the first {MAX_ROWS} questions were extracted.")
                break
    if skipped:
        if not questions and not use_ocr_fallback:
            raise NeedsVision(
                "The vision model could not read the worksheet. Check model settings or choose local OCR."
            )
        warnings.append("Recognition failed on pages " + ", ".join(map(str, skipped)) + ".")
    if not questions:
        warnings.append("No questions were recognized. Add questions from the source manually.")
    if analyze:
        analyze_mistakes(questions, warnings, path, document)
    return questions, warnings


def analyze_mistakes(
    questions: list[dict], warnings: list[str], path: Path, document: dict
) -> None:
    """Fill answers, diagnoses and textbook sections for an already published draft."""
    approved = [q for q in questions if q["approved"]]
    if document["auto_solve"] and approved:
        failed = asyncio.run(solve_selected(approved, path, _ANALYSIS_BUDGET))
        if failed:
            warnings.append(
                f"AI analysis was unavailable for {failed} question(s). Review or retry them individually."
            )
    prefill_pdf_topics(
        approved, pdf_subject(document["filename"]), use_model=document["auto_solve"]
    )


def extract_pdf_draft(
    path: Path,
    *,
    use_vision: bool = True,
    source_id: str | None = None,
    filename: str = "",
    use_topic_model: bool = False,
    source_kind: ImportSourceKind = "pdf",
) -> tuple[list[dict], list[str]]:
    """Extract review candidates from PDF pages or a batch of photo pages."""
    import pymupdf

    photo = source_kind == "photo"
    pages: list[tuple[int, list[str]]] = []
    layouts: dict[int, tuple[float, list[PdfTextLine]]] = {}
    pages_without_text = 0
    engine = None
    ocr_enabled = True
    ocr_pages = 0
    vision_checked = False
    vision_client = None
    vision_enabled = use_vision
    vision_pages = 0
    consecutive_vision_failures = 0
    formula_fallback_pages = 0
    fallback_page_numbers: set[int] = set()
    visual_page_numbers: set[int] = set()
    native_page_figures: dict[int, list[NativePdfFigure]] = {}
    native_text_2d: dict[int, tuple[float, float, list[tuple[float, float, float, float, str]]]] = {}
    scanned_page_numbers: set[int] = set()
    budget_end = time.monotonic() + _EXTRACTION_BUDGET
    warnings: list[str] = []
    native_has_questions = False
    native_has_answer_section = False
    with pymupdf.open(path) as document:
        for page_index, page in enumerate(document, 1):
            positioned, needs_vision = extract_page_math_layout(page)
            if not photo and positioned and not page.rotation:
                page_figs = extract_native_page_figures(page)
                if page_figs:
                    native_page_figures[page_index] = page_figs
                    native_text_2d[page_index] = (
                        float(page.rect.width),
                        float(page.rect.height),
                        _extract_2d_text_lines(page),
                    )
            if photo or not positioned:
                scanned_page_numbers.add(page_index)
            if source_id and positioned and not page.rotation:
                source_lines, has_graphics = _source_layout(page, positioned, needs_vision)
                layouts[page_index] = (page.rect.height, source_lines)
                if needs_vision or has_graphics:
                    visual_page_numbers.add(page_index)
            span_lines = [row.text for row in positioned]
            lines = span_lines
            page_used_vision = False
            for line in span_lines:
                if native_has_questions and _ANSWER_SECTION_HEADER.fullmatch(line):
                    if not _STANDALONE_ANSWER_TITLE.fullmatch(line):
                        native_has_answer_section = True
                        break
                native_has_questions |= bool(_HEADING.match(line) or _EXAM_REFERENCE.match(line))

            if (
                needs_vision
                and vision_enabled
                and not (native_has_answer_section and span_lines)
                and vision_pages < MAX_VISION_PAGES
                and time.monotonic() < budget_end
            ):
                if not vision_checked:
                    vision_client = resolve_pdf_vision_client()
                    vision_checked = True
                    if vision_client is None:
                        vision_enabled = False
                if vision_client is not None:
                    try:
                        remaining = max(15.0, min(180.0, budget_end - time.monotonic()))
                        transcribed = transcribe_page_with_vision(
                            page, client=vision_client, timeout=remaining, photo=photo,
                        )
                        if transcribed:
                            lines = transcribed
                            vision_pages += 1
                            page_used_vision = True
                            consecutive_vision_failures = 0
                        else:
                            consecutive_vision_failures += 1
                    except Exception:
                        _logger.warning(
                            "Vision LLM could not transcribe practice PDF page %s; falling back",
                            page_index,
                            exc_info=True,
                        )
                        consecutive_vision_failures += 1
                    if consecutive_vision_failures >= 2:
                        vision_enabled = False

            if not lines and ocr_enabled and ocr_pages < MAX_OCR_PAGES:
                if time.monotonic() >= budget_end:
                    ocr_enabled = False
                else:
                    try:
                        if engine is None:
                            from rapidocr_onnxruntime import RapidOCR

                            engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
                        page_text = _ocr_rows(page, engine)[:_PAGE_TEXT_LIMIT]
                        lines = [line.strip() for line in page_text.splitlines() if line.strip()]
                        ocr_pages += 1
                    except Exception:
                        _logger.warning(
                            "Local OCR could not read a practice PDF page", exc_info=True
                        )
                        ocr_enabled = False

            if needs_vision and span_lines and not page_used_vision:
                formula_fallback_pages += 1
                fallback_page_numbers.add(page_index)

            if not lines:
                pages_without_text += 1
                continue
            # Bound total text per page.
            bounded: list[str] = []
            total_chars = 0
            for ln in lines:
                if total_chars + len(ln) > _PAGE_TEXT_LIMIT:
                    break
                bounded.append(ln)
                total_chars += len(ln) + 1
            if bounded:
                pages.append((page_index, bounded))

    doc_title = "" if photo else _document_title(pages)
    subject = pdf_subject(filename or path.name) or pdf_subject(doc_title)
    questions = (
        _questions_from_photos(pages, warnings) if photo else _questions_from_pages(
            pages, warnings, doc_title=doc_title, math_topic_hints=subject in {"", "math"},
        )
    )
    questions = [_format_question_math(question) for question in questions]
    if fallback_page_numbers:
        for question in questions:
            q_pages = range(question["page"], question["end_page"] + 1)
            if any(p in fallback_page_numbers for p in q_pages):
                question["approved"] = False

    if source_id and visual_page_numbers and _add_source_excerpts(
        questions, layouts, visual_page_numbers, source_id
    ):
        warnings.append("Original PDF excerpts preserve formulas and figures that need visual review.")

    if native_page_figures:
        attach_native_figures_to_questions(questions, native_page_figures, native_text_2d)
        for question in questions:
            if question.get("figure_crop") is not None:
                for key, option in list(question["options"].items()):
                    if _FIGURE_OPTION.fullmatch(option):
                        question["options"][key] = ""

    if scanned_page_numbers and any(
        q["page"] in scanned_page_numbers and q.get("figure_crop") is None and question_mentions_figure(q)
        for q in questions
    ):
        with pymupdf.open(path) as document:
            for pno in sorted(scanned_page_numbers):
                if not 1 <= pno <= len(document):
                    continue
                p_qs = [q for q in questions if q["page"] == pno]
                if p_qs:
                    assign_page_figures_from_layout(document[pno - 1], p_qs)
                    for q in p_qs:
                        if q.get("figure_crop") is not None:
                            for key, option in list(q["options"].items()):
                                if _FIGURE_OPTION.fullmatch(option):
                                    q["options"][key] = ""

    if ocr_pages:
        warnings.append(
            "Local OCR was used. Check text, formulas, and diagrams against the photos."
            if photo else "Local OCR was used. Check symbols, diagrams, and page ranges against the PDF."
        )
    if formula_fallback_pages:
        warnings.append(
            f"{formula_fallback_pages} page(s) contain embedded formula images or vector math that could not be transcribed automatically; check against the original PDF."
        )
    if pages_without_text:
        warnings.append(
            "Some photos yielded no text. Add missing questions from the original photos."
            if photo else f"{pages_without_text} page(s) yielded no text. Add missing questions from the source."
        )
    if photo and not vision_pages and not ocr_pages and not ocr_enabled:
        warnings.append("Photo recognition needs an image-capable model or local OCR.")
    elif not photo and not questions:
        warnings.append(
            "No numbered questions were detected. Add questions from the source manually."
        )
    prefill_pdf_topics(questions, subject, use_model=use_topic_model and not photo)
    return questions, warnings


def _candidate(block: dict, *, photo: bool = False) -> dict | None:
    fields: dict[str, list[str]] = {"question": [], "correct_answer": [], "explanation": []}
    field = "question"
    for line in block["lines"]:
        plain = _strip_md_line(line) if photo else line
        field_match = _ANSWER.match(plain) or (photo and _PHOTO_ANSWER.match(plain))
        if field_match:
            field = "correct_answer"
            line = plain[field_match.end() :]
        else:
            field_match = _EXPLANATION.match(plain) or (photo and _PHOTO_EXPLANATION.match(plain))
            if field_match:
                field = "explanation"
                line = plain[field_match.end() :]
        fields[field].append(line)
    stem, answer, explanation = ("\n".join(lines)[:MAX_CELL].strip() for lines in fields.values())
    if not stem:
        return None
    bold_ans = _MD_BOLD_WRAP.fullmatch(answer)
    if bold_ans:
        answer = bold_ans.group(1).strip()
    choices = list(_OPTIONS.finditer(stem))
    options = {}
    letters = [item[1] for item in choices]
    if (
        2 <= len(letters) <= 10
        and len(letters) == len(set(letters))
        and sorted(letters) == list("ABCDEFGHIJ"[: len(letters)])
    ):
        options = {
            item[1]: stem[item.end() : next_item.start() if next_item else len(stem)].strip()
            for item, next_item in zip(choices, [*choices[1:], None], strict=True)
        }
        stem = stem[: choices[0].start()].strip()
    if not stem:
        return None
    section_type = block.get("section_type", "")
    cleaned_choice_ans = answer.rstrip(".．;； ")
    if options:
        question_type = "multi_choice" if section_type == "multi_choice" else "single_choice"
    elif _CHOICE_BLANK.search(stem) and (
        section_type in {"single_choice", "multi_choice"}
        or bool(cleaned_choice_ans and _STRICT_ABCD_ANSWER.fullmatch(cleaned_choice_ans))
    ):
        ans_letters = sorted({ch for ch in cleaned_choice_ans if ch in "ABCD"})
        question_type = (
            "multi_choice"
            if section_type == "multi_choice" or len(ans_letters) > 1
            else "single_choice"
        )
        options = {"A": "", "B": "", "C": "", "D": ""}
    elif section_type in {"single_choice", "multi_choice", "true_false", "fill_blank", "short_answer"}:
        question_type = section_type
    elif not _CHOICE_BLANK.search(stem) and _FILL_BLANK_STEM.search(stem):
        question_type = "fill_blank"
    else:
        question_type = "short_answer"

    if question_type in {"single_choice", "multi_choice"} and cleaned_choice_ans and _CHOICE_LETTERS.fullmatch(
        cleaned_choice_ans
    ):
        parsed_letters = sorted(
            {
                ch
                for token in re.split(r"[,;，；\s]+", cleaned_choice_ans.upper())
                for ch in token
                if ch in "ABCDEFGHIJ"
            }
        )
        if len(parsed_letters) > 1 and question_type == "single_choice":
            question_type = "multi_choice"
        if parsed_letters:
            answer = ",".join(parsed_letters)

    approved = bool(_MEANINGFUL_STEM.search(stem))
    return {
        "id": uuid.uuid4().hex,
        "number": block["number"],
        "page": block["page"],
        "end_page": block["end_page"],
        "question": stem,
        "question_type": question_type,
        "correct_answer": answer,
        "options": options,
        "explanation": explanation,
        "difficulty": "",
        "tags": [],
        "textbook_section_id": block["textbook_section_id"],
        "figure_crop": None,
        "approved": approved,
        "status": "pending",
        "entry_id": None,
    }


def pdf_sources_for_entries(
    conn: sqlite3.Connection, entry_ids: list[int]
) -> dict[int, list[dict]]:
    if (
        not entry_ids
        or not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='practice_pdf_sources'"
        ).fetchone()
    ):
        return {}
    placeholders = ",".join("?" for _ in entry_ids)
    rows = conn.execute(
        f"""SELECT s.entry_id, s.document_id,
                   COALESCE(json_extract(d.photo_filenames_json, '$[' || (s.page - 1) || ']'), d.filename),
                   s.page, s.end_page, s.number, d.source_kind
            FROM practice_pdf_sources s JOIN practice_pdf_imports d ON d.id=s.document_id
            WHERE s.entry_id IN ({placeholders})
            ORDER BY s.document_id, s.page, s.end_page, s.number""",  # nosec B608 - placeholders only
        entry_ids,
    )
    result: dict[int, list[dict]] = {}
    for row in rows:
        entry_id, document_id, filename, page, end_page, number, source_kind = row
        result.setdefault(entry_id, []).append(
            dict(
                document_id=document_id,
                filename=filename,
                page=page,
                end_page=end_page,
                number=number,
                source_kind=source_kind,
            )
        )
    return result


def initialize_pdf_imports(conn: sqlite3.Connection) -> None:
    conn.executescript("""
                CREATE TABLE IF NOT EXISTS practice_pdf_imports (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    source_kind TEXT NOT NULL DEFAULT 'pdf',
                    photo_filenames_json TEXT NOT NULL DEFAULT '[]',
                    page_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL,
                    category TEXT,
                    extraction_started_at REAL,
                    deleted_at REAL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    warnings_json TEXT NOT NULL DEFAULT '[]',
                    questions_json TEXT NOT NULL DEFAULT '[]',
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS practice_pdf_sources (
                    entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
                    document_id TEXT NOT NULL REFERENCES practice_pdf_imports(id) ON DELETE CASCADE,
                    page INTEGER NOT NULL,
                    end_page INTEGER NOT NULL,
                    number TEXT NOT NULL,
                    PRIMARY KEY (entry_id, document_id, page, end_page, number)
                );
                CREATE INDEX IF NOT EXISTS idx_practice_pdf_document
                    ON practice_pdf_sources(document_id, entry_id);
            """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(practice_pdf_imports)")}
    if "category" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN category TEXT")
    if "extraction_started_at" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN extraction_started_at REAL")
    if "deleted_at" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN deleted_at REAL")
    if "source_kind" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'pdf'")
    if "photo_filenames_json" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN photo_filenames_json TEXT NOT NULL DEFAULT '[]'")
    if "target" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN target TEXT NOT NULL DEFAULT 'bank'")
    if "filter_mode" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN filter_mode TEXT NOT NULL DEFAULT 'by_marks'")
    if "auto_solve" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN auto_solve INTEGER NOT NULL DEFAULT 1")
    if "analysis_pending" not in columns:
        conn.execute(
            "ALTER TABLE practice_pdf_imports ADD COLUMN analysis_pending INTEGER NOT NULL DEFAULT 0"
        )
    if "analysis_revision" not in columns:
        conn.execute("ALTER TABLE practice_pdf_imports ADD COLUMN analysis_revision INTEGER")


def _can_merge_analysis(current: dict, original: dict) -> bool:
    if current.get("status") != "pending" or not current.get("approved"):
        return False
    # A different answer, stem or source region requires a new diagnosis. Normalize
    # empty values since saving an OCR draft through the API fills missing fields.
    inputs = (
        "page",
        "end_page",
        "number",
        "question_type",
        "question",
        "options",
        "user_answer",
        "mark_status",
        "correct_answer",
        "explanation",
        "figure_crop",
        "answer_crop",
    )
    return all((current.get(key) or None) == (original.get(key) or None) for key in inputs)


def _merge_analysis_question(current: dict, fresh: dict) -> None:
    """Fill a stored draft question with background analysis, never overwriting edits."""
    for key, source in (("correct_answer", "answer_source"), ("explanation", "explanation_source")):
        value = str(fresh.get(key) or "").strip()
        if not value or str(current.get(key) or "").strip():
            continue
        current[key] = value
        if fresh.get(source):
            current[source] = fresh[source]
    for key in ("ai_judgment", "difficulty", "textbook_section_id"):
        value = str(fresh.get(key) or "").strip()
        if value and not str(current.get(key) or "").strip():
            current[key] = value
    if fresh.get("error_causes") and not current.get("error_causes"):
        current["error_causes"] = fresh["error_causes"]


class PdfImportStore(PracticeStore):
    @property
    def source_directory(self) -> Path:
        return self.db_path.with_name(self.db_path.name + "-pdf-imports")

    def create(
        self,
        filename: str,
        data: bytes,
        target: ImportTarget = "bank",
        filter_mode: FilterMode = "by_marks",
        auto_solve: bool = True,
    ) -> dict:
        return self._create(
            pdf_filename(filename), data, pdf_page_count(data), target, filter_mode, auto_solve
        )

    def create_photos(
        self,
        photos: list[tuple[str, bytes]],
        target: ImportTarget = "bank",
        filter_mode: FilterMode = "by_marks",
        auto_solve: bool = True,
    ) -> dict:
        filenames = []
        for filename, _ in photos:
            name = PureWindowsPath(filename).name
            filenames.append("".join(char for char in name if ord(char) >= 32)[:240] or "photo")
        data = _photo_pdf([content for _, content in photos])
        return self._create(
            filenames[0],
            data,
            len(photos),
            target,
            filter_mode,
            auto_solve,
            photo_filenames=filenames,
        )

    def _create(
        self,
        filename: str,
        data: bytes,
        page_count: int,
        target: ImportTarget,
        filter_mode: FilterMode,
        auto_solve: bool,
        *,
        photo_filenames: list[str] | None = None,
    ) -> dict:
        source_id = uuid.uuid4().hex
        self.source_directory.mkdir(parents=True, exist_ok=True)
        source = self.source_directory / (source_id + ".pdf")
        try:
            with source.open("xb") as file:
                file.write(data)
            with self.connect() as conn:
                conn.execute(
                    """INSERT INTO practice_pdf_imports(
                        id, filename, source_kind, photo_filenames_json, page_count, created_at, status,
                        target, filter_mode, auto_solve
                    ) VALUES (?, ?, ?, ?, ?, ?, 'processing', ?, ?, ?)""",
                    (
                        source_id, filename, "photo" if photo_filenames else "pdf",
                        json.dumps(photo_filenames or [], ensure_ascii=False), page_count, time.time(),
                        target, filter_mode, auto_solve,
                    ),
                )
        except Exception:
            source.unlink(missing_ok=True)
            raise
        return self.get(source_id)

    def retry_extraction(
        self, source_id: str, revision: int, filter_mode: FilterMode | None = None,
        auto_solve: bool | None = None,
    ) -> dict:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finish_interrupted(conn)
            document = self._get(conn, source_id)
            if document["revision"] != revision or document["status"] not in {"draft", "needs_vision"}:
                raise PdfImportConflict("The review draft changed. Reload it and try again.")
            if (document["result"] and document["result"]["total"]) or any(
                question["status"] != "pending" for question in document["questions"]
            ):
                raise PdfImportConflict("This import already has reviewed questions.")
            if not (self.source_directory / (source_id + ".pdf")).is_file():
                raise LookupError("The original source is unavailable.")
            conn.execute(
                """UPDATE practice_pdf_imports SET status='processing', revision=revision+1,
                       analysis_pending=0, extraction_started_at=?,
                       filter_mode=COALESCE(?, filter_mode),
                       auto_solve=COALESCE(?, auto_solve) WHERE id=?""",
                (time.time(), filter_mode, auto_solve, source_id),
            )
            return self._get(conn, source_id)

    def extract(self, source_id: str, revision: int | None = None, use_ocr_fallback: bool = False) -> None:
        document = self.get(source_id)
        if document["status"] != "processing" or (
            revision is not None and document["revision"] != revision
        ):
            return
        status = "draft"
        pending = False
        path = None
        try:
            path, _ = self.source_path(source_id)
            if document["target"] == "mistakes":
                questions, warnings = extract_mistakes(
                    path, document, use_ocr_fallback, analyze=False
                )
                pending = bool(
                    status == "draft"
                    and document["auto_solve"]
                    and any(question["approved"] for question in questions)
                )
            else:
                questions, warnings = extract_pdf_draft(
                    path, source_id=source_id, filename=document["filename"], use_topic_model=True,
                    source_kind=document["source_kind"],
                )
        except NeedsVision as exc:
            questions, warnings, status = [], [str(exc)], "needs_vision"
        except Exception:
            _logger.warning("Practice question extraction failed", exc_info=True)
            questions, warnings = [], ["Extraction failed. Add questions from the original source."]
        if not questions and document["questions"]:
            questions = document["questions"]
            warnings.insert(0, "No new questions were recognized. Your previous review draft is still available.")
        # Publish the transcription first: the review UI opens while the slower
        # answer/diagnosis pass keeps running in this same background task.
        published = self._publish_draft(
            source_id,
            document["revision"],
            status,
            warnings,
            questions,
            analysis_pending=pending,
        )
        if not published or not pending or path is None:
            return
        self._merge_analysis(source_id, questions, warnings, path, document)

    def _publish_draft(
        self,
        source_id: str,
        revision: int,
        status: str,
        warnings: list[str],
        questions: list[dict],
        *,
        analysis_pending: bool,
    ) -> bool:
        with self.connect() as conn:
            published = conn.execute(
                """UPDATE practice_pdf_imports SET status=?, revision=revision+1,
                       extraction_started_at=?, warnings_json=?, questions_json=?,
                       analysis_pending=?, analysis_revision=?
                   WHERE id=? AND status='processing' AND revision=?""",
                (
                    status,
                    time.time() if analysis_pending else None,
                    json.dumps(warnings, ensure_ascii=False),
                    json.dumps(questions, ensure_ascii=False),
                    analysis_pending,
                    # Editing advances revision, while this publication still owns the analysis.
                    revision + 1 if analysis_pending else None,
                    source_id,
                    revision,
                ),
            )
            return published.rowcount == 1

    def _merge_analysis(
        self,
        source_id: str,
        questions: list[dict],
        warnings: list[str],
        path: Path,
        document: dict,
    ) -> None:
        analyzed = deepcopy(questions)
        try:
            analyze_mistakes(analyzed, warnings, path, document)
        except Exception:
            _logger.warning("Mistake analysis failed", exc_info=True)
            warnings.append(
                "AI analysis was unavailable. Review or retry the questions individually."
            )
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT status, questions_json, warnings_json FROM practice_pdf_imports
                   WHERE id=? AND analysis_pending=1 AND analysis_revision=?""",
                (source_id, document["revision"] + 1),
            ).fetchone()
            if row is None:
                return
            stored = json.loads(row["questions_json"] or "[]")
            by_id = {question.get("id"): question for question in stored}
            originals = {question["id"]: question for question in questions}
            for fresh in analyzed:
                current = by_id.get(fresh.get("id"))
                original = originals.get(fresh.get("id"))
                if current is not None and original is not None and _can_merge_analysis(current, original):
                    _merge_analysis_question(current, fresh)
            merged_warnings = json.loads(row["warnings_json"] or "[]")
            for warning in warnings:
                if warning not in merged_warnings:
                    merged_warnings.append(warning)
            if row["status"] == "draft":
                conn.execute(
                    """UPDATE practice_pdf_imports SET revision=revision+1, analysis_pending=0,
                           extraction_started_at=NULL, warnings_json=?, questions_json=?
                       WHERE id=? AND status='draft'""",
                    (
                        json.dumps(merged_warnings, ensure_ascii=False),
                        json.dumps(stored, ensure_ascii=False),
                        source_id,
                    ),
                )
            elif row["status"] != "processing":
                # The learner committed or the source changed meanwhile; keep
                # their copy and only stop advertising pending analysis. A
                # newer recognition owns the row while it is processing.
                conn.execute(
                    "UPDATE practice_pdf_imports SET analysis_pending=0, extraction_started_at=NULL WHERE id=?",
                    (source_id,),
                )

    def _finish_interrupted(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """UPDATE practice_pdf_imports SET status='draft', revision=revision+1,
                   extraction_started_at=NULL, warnings_json=?
               WHERE status='processing' AND COALESCE(extraction_started_at, created_at) < ?""",
            (
                json.dumps(["Extraction was interrupted. Run recognition again to retry."]),
                time.time() - _PROCESSING_TIMEOUT,
            ),
        )
        conn.execute(
            """UPDATE practice_pdf_imports SET analysis_pending=0, revision=revision+1,
                   extraction_started_at=NULL
               WHERE analysis_pending=1 AND COALESCE(extraction_started_at, created_at) < ?""",
            (time.time() - _ANALYSIS_TIMEOUT,),
        )

    @staticmethod
    def _serialize(row: sqlite3.Row, *, include_questions: bool) -> dict:
        data = dict(row)
        data.pop("extraction_started_at", None)
        data.pop("analysis_revision", None)
        data["photo_filenames"] = json.loads(data.pop("photo_filenames_json", None) or "[]")
        data["auto_solve"] = bool(data["auto_solve"])
        data["analysis_pending"] = bool(data.get("analysis_pending") or 0)
        data["warnings"] = json.loads(data.pop("warnings_json"))
        data["result"] = json.loads(data.pop("result_json") or "null")
        if include_questions:
            data["questions"] = json.loads(data.pop("questions_json"))
            data["pending_count"] = sum(
                question["status"] == "pending" for question in data["questions"]
            )
        return data

    def list_imports(self, *, include_deleted: bool = False) -> list[dict]:
        with self.connect() as conn:
            self._finish_interrupted(conn)
            rows = conn.execute(
                """SELECT id, filename, source_kind, page_count, created_at, status, category, deleted_at,
                          revision, warnings_json, result_json, target, filter_mode, auto_solve,
                          analysis_pending, photo_filenames_json,
                          MAX(0, json_array_length(questions_json)
                              - COALESCE(json_extract(result_json, '$.total'), 0)) AS pending_count
                   FROM practice_pdf_imports
                   WHERE deleted_at IS NULL OR ? ORDER BY created_at DESC""",
                (include_deleted,),
            ).fetchall()
        return [self._serialize(row, include_questions=False) for row in rows]

    def set_deleted(self, source_id: str, revision: int, *, deleted: bool) -> dict:
        # Committed questions can embed excerpts served from this document's PDF.
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finish_interrupted(conn)
            document = self._get(conn, source_id, include_deleted=True)
            if (document["deleted_at"] is not None) == deleted:
                return document
            if document["revision"] != revision:
                raise PdfImportConflict("The import changed. Refresh the list and try again.")
            if document["status"] == "processing":
                raise PdfImportConflict("Question recognition is still running.")
            conn.execute(
                "UPDATE practice_pdf_imports SET deleted_at=?, revision=revision+1 WHERE id=?",
                (time.time() if deleted else None, source_id),
            )
            return self._get(conn, source_id, include_deleted=True)

    def set_category(self, source_id: str, category: str | None) -> str | None:
        category = (category or "").strip() or None
        with self.connect() as conn:
            updated = conn.execute(
                "UPDATE practice_pdf_imports SET category=? WHERE id=? AND deleted_at IS NULL",
                (category, source_id),
            )
            if not updated.rowcount:
                raise LookupError("Source import not found.")
        return category

    def _get(self, conn: sqlite3.Connection, source_id: str, *, include_deleted: bool = False) -> dict:
        from .similarity import find_import_dedup_matches

        row = conn.execute(
            "SELECT * FROM practice_pdf_imports WHERE id=? AND (deleted_at IS NULL OR ?)",
            (source_id, include_deleted),
        ).fetchone()
        if not row:
            raise LookupError("Source import not found.")
        document = self._serialize(row, include_questions=True)
        target_mode: ImportTarget = "mistakes" if document.get("target") == "mistakes" else "bank"
        pending_rows = [q for q in document["questions"] if q.get("status") == "pending"]
        matches = (
            find_import_dedup_matches(conn, pending_rows, target=target_mode)
            if pending_rows
            else []
        )
        match_iter = iter(matches)
        for question in document["questions"]:
            question.setdefault("dedup_action", "auto")
            question.setdefault("dedup_target_id", None)
            question["dedup_match"] = (
                next(match_iter, None) if question.get("status") == "pending" else None
            )
        return document

    def get(self, source_id: str) -> dict:
        with self.connect() as conn:
            self._finish_interrupted(conn)
            return self._get(conn, source_id)

    def source_path(
        self, source_id: str, *, source_kind: ImportSourceKind | None = None
    ) -> tuple[Path, str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT filename, source_kind FROM practice_pdf_imports WHERE id=?", (source_id,)
            ).fetchone()
        if not row or (source_kind is not None and row["source_kind"] != source_kind):
            raise LookupError("Source import not found.")
        source = self.source_directory / (source_id + ".pdf")
        if not source.is_file():
            raise LookupError("The original source is unavailable.")
        filename = row["filename"]
        if row["source_kind"] == "photo":
            filename = PureWindowsPath(filename).stem + ".pdf"
        return source, filename

    def read_photo(self, source_id: str, page: int) -> bytes:
        import pymupdf

        source, _ = self.source_path(source_id, source_kind="photo")
        with pymupdf.open(source) as document:
            if not 1 <= page <= len(document):
                raise LookupError("Source photo not found.")
            [(xref, *_)] = document[page - 1].get_images()
            return document.extract_image(xref)["image"]

    def render_excerpt(self, source_id: str, page_number: int, top: int, bottom: int) -> bytes:
        import pymupdf

        source, _ = self.source_path(source_id)
        with pymupdf.open(source) as pdf:
            if not 1 <= page_number <= len(pdf) or not 0 <= top < bottom:
                raise ValueError("Invalid PDF excerpt range")
            page = pdf[page_number - 1]
            if bottom > ceil(page.rect.height) or page.rotation:
                raise ValueError("Invalid PDF excerpt range")
            clip = pymupdf.Rect(0, top, page.rect.width, min(bottom, page.rect.height))
            if clip.is_empty:
                raise ValueError("Invalid PDF excerpt range")
            scale = min(2, 1600 / max(clip.width, clip.height))
            return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip).tobytes("png")

    def render_crop(self, source_id: str, page_number: int, box: Crop) -> bytes:
        import pymupdf

        if not valid_crop(box):
            raise ValueError(
                "Crop coordinates must be within 0–1000 with width and height of at least 10."
            )
        source, _ = self.source_path(source_id)
        with pymupdf.open(source) as pdf:
            if not 1 <= page_number <= len(pdf):
                raise ValueError("The crop page is outside this document.")
            page = pdf[page_number - 1]
            left, top, right, bottom = box
            w, h = page.rect.width / 1000, page.rect.height / 1000
            clip = pymupdf.Rect(left * w, top * h, right * w, bottom * h)
            scale = min(3, 1800 / max(clip.width, clip.height))
            return page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False
            ).tobytes("png")

    def solve_question(self, source_id: str, question_id: str, question: dict) -> dict:
        document = self.get(source_id)
        if document["target"] != "mistakes" or document["status"] in {"processing", "imported"}:
            raise PdfImportConflict("This import is not open for mistake review.")
        if question["id"] != question_id or not question["question"].strip():
            raise ValueError("Provide the current question ID and a non-empty question.")
        if any(q["id"] == question_id and q["status"] != "pending" for q in document["questions"]):
            raise PdfImportConflict("This question was already imported.")
        self._validate_pages([question], document["page_count"])
        path, _ = self.source_path(source_id)
        try:
            # The edited stem may now test a different concept or level.
            updated = asyncio.run(solve_mistake({**question, "difficulty": ""}, path))
        except Exception as exc:
            _logger.warning("Single-question mistake analysis failed", exc_info=True)
            raise AnalysisUnavailable(
                "AI analysis is unavailable. Check the reasoning model and try again."
            ) from exc
        updated["textbook_section_id"] = ""
        prefill_pdf_topics([updated], pdf_subject(document["filename"]), use_model=True)
        for key in ("textbook_section_id", "difficulty"):
            updated[key] = updated.get(key) or question.get(key, "")
        return updated

    def save(
        self, source_id: str, questions: list[dict], revision: int | None, *, commit: bool
    ) -> dict:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finish_interrupted(conn)
            document = self._get(conn, source_id)
            if document["status"] == "processing":
                raise PdfImportConflict("Question recognition is still running.")
            recorded = {
                row["id"]: row for row in document["questions"] if row["status"] != "pending"
            }
            pending = [row for row in questions if row["id"] not in recorded]
            if (
                commit
                and not any(row["approved"] for row in pending)
                and any(row["id"] in recorded and row["approved"] for row in questions)
            ):
                # A repeat of a commit already processed does not re-import the same rows.
                return document
            if revision is not None and revision != document["revision"]:
                raise PdfImportConflict("The review draft changed. Reload it and try again.")
            if document["status"] == "imported":
                raise PdfImportConflict("This import is complete.")
            if len(pending) + len(recorded) > MAX_ROWS:
                raise ValueError(f"Review at most {MAX_ROWS} questions per import")
            self._validate_pages(pending, document["page_count"])
            if commit:
                self._commit_pdf_rows(conn, document, pending)
            updated = [*recorded.values(), *pending]
            imported = sum(item["status"] == "imported" for item in updated)
            duplicates = sum(item["status"] == "duplicate" for item in updated)
            upgraded = sum(item["status"] == "updated_mistake" for item in updated)
            result = {
                "imported": imported,
                "duplicates": duplicates,
                "total": imported + duplicates + upgraded,
            }
            if document["target"] == "mistakes" or upgraded > 0:
                result["updated_mistakes"] = upgraded
            status = (
                "imported"
                if result["total"] and all(item["status"] != "pending" for item in updated)
                else "draft"
            )
            conn.execute(
                """UPDATE practice_pdf_imports SET status=?, revision=revision+1,
                       questions_json=?, result_json=? WHERE id=?""",
                (
                    status,
                    json.dumps(updated, ensure_ascii=False),
                    json.dumps(result) if result["total"] else None,
                    source_id,
                ),
            )
            return self._get(conn, source_id)

    @staticmethod
    def _validate_pages(questions: list[dict], page_count: int) -> None:
        ids = {row["id"] for row in questions}
        if len(ids) != len(questions):
            raise ValueError("Draft question IDs must be unique")
        for row in questions:
            if not 1 <= row["page"] <= row["end_page"] <= page_count:
                raise ValueError(
                    f"Question {row['number'] or row['id']} has an invalid source page range"
                )
            for key in ("figure_crop", "answer_crop"):
                if row.get(key) is not None and not valid_crop(row[key]):
                    raise ValueError("Invalid crop. Use coordinates 0–1000 and at least 10 units per side.")
            row.update(status="pending", entry_id=None)

    def _commit_pdf_rows(
        self, conn: sqlite3.Connection, document: dict, pending: list[dict]
    ) -> None:
        approved = [row for row in pending if row["approved"]]
        if not approved:
            raise ValueError("Approve at least one question to import")
        source_id = document["id"]
        prefix = _excerpt_prefix(source_id)
        source_digest = ""
        if any(prefix in row["question"] for row in approved):
            source_path = self.source_directory / (source_id + ".pdf")
            try:
                with source_path.open("rb") as source:
                    source_digest = hashlib.file_digest(source, "sha256").hexdigest()
            except FileNotFoundError as exc:
                raise LookupError("The original source is unavailable.") from exc
        normalized = []
        allowed_sections = textbook_section_ids(
            str(row.get("textbook_section_id") or "").strip() for row in approved
        )
        for row in approved:
            try:
                normalized.append(
                    normalize_pdf_question(
                        row, source_id, source_digest, allowed_sections=allowed_sections
                    )
                )
            except ValueError as exc:
                raise ValueError(
                    f"Page {row['page']}, question {row['number'] or row['id']}: {exc}"
                ) from exc
        mistakes = document["target"] == "mistakes"
        for row, item in zip(approved, normalized, strict=True):
            item["dedup_action"] = row.get("dedup_action") or "auto"
            item["dedup_target_id"] = row.get("dedup_target_id")
            if mistakes or item["dedup_action"] == "merge_mistake":
                item.update(
                    user_answer=row.get("user_answer", ""),
                    mark_status=row.get("mark_status", "unmarked"),
                    ai_judgment=row.get("ai_judgment", ""),
                    error_causes=row.get("error_causes", []),
                )
            if box := row.get("figure_crop"):
                coordinates = "/".join(map(str, box))
                link = f"/api/question-notebook/practice/pdf-imports/{source_id}/crop/{row['page']}/{coordinates}"
                item["question"] += f"\n\n![Question figure]({link})"
            if mistakes:
                if box := row.get("answer_crop"):
                    from .answer_images import store_answer_image

                    png = self.render_crop(source_id, row["page"], box)
                    identity = f"{source_id}/{row['id']}/{row['page']}/" + "/".join(map(str, box))
                    image_id = hashlib.sha256(identity.encode()).hexdigest()[:32]
                    image = asyncio.run(
                        store_answer_image(
                            png,
                            filename="handwritten-answer.png",
                            mime_type="image/png",
                            attachment_id=image_id,
                        )
                    )
                    item["user_answer_images"] = [image]
        outcomes = self._apply_import_detailed(
            conn,
            normalized,
            document["filename"],
            document["target"],
            "pdf:" + document["id"],
            time.time(),
        )
        for row, (entry_id, created, outcome_kind) in zip(approved, outcomes, strict=True):
            conn.execute(
                """INSERT OR IGNORE INTO practice_pdf_sources(entry_id, document_id, page, end_page, number)
                   VALUES(?, ?, ?, ?, ?)""",
                (entry_id, document["id"], row["page"], row["end_page"], row["number"]),
            )
            status = (
                "imported"
                if created
                else ("updated_mistake" if outcome_kind == "updated_mistake" else "duplicate")
            )
            row.update(status=status, entry_id=entry_id)
