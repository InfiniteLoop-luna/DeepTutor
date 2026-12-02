"""Reviewable PDF intake for the scoped practice question bank."""

from __future__ import annotations

import json
import logging
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import time
import uuid

from .importing import MAX_CELL, MAX_ROWS, normalize_question
from .pdf_math import (
    MAX_VISION_PAGES,
    extract_page_math_lines,
    normalize_math_markdown,
    resolve_pdf_vision_client,
    transcribe_page_with_vision,
)
from .storage import PracticeStore

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 250
MAX_OCR_PAGES = 50
_PROCESSING_TIMEOUT = 35 * 60
_EXTRACTION_BUDGET = 30 * 60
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
    r"(?:参考答案(?:与|及)?(?:解析|解答|评分标准|提示|如下)?|"
    r"标准答案(?:与|及)?(?:解析|解答)?|"
    r"试题(?:参考)?答案(?:与|及)?(?:解析|解答)?|"
    r"答案(?:与|及)(?:解析|解答|提示)|"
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
    r"(?:[【\[]?(?:解析|解答)[】\]]?(?:\*\*)?(?:\s*[:：]\s*|\s+(?=\S))|[【\[](?:解析|解答)[】\]](?:\*\*)?\s*)"
)
_EXPLANATION_SUBHEADING = re.compile(r"^\s*(?:\*\*)?[【\[](?:分析|详解|点睛)[】\]]")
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
    r"|(?P<num>[1-9]\d{0,2})\s*(?:\.(?=\s+|$|[^\d])|[．、)）]))\s*"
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
_logger = logging.getLogger(__name__)


class PdfImportConflict(ValueError):
    """The draft revision or state no longer accepts this update."""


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


def _ocr_rows(page, engine) -> str:
    import pymupdf

    # Limit raster size even for PDFs with an unusually large page box.
    dimension = max(page.rect.width, page.rect.height)
    scale = min(160 / 72, 1800 / dimension) if dimension > 0 else 1
    raster = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    result, _ = engine(raster.tobytes("png"))
    return "\n".join(row[1] for row in (result or []))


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


def _is_answer_section_start(line: str, line_index: int, question_count: int) -> bool:
    if question_count <= 0:
        return False
    plain = _strip_md_line(line)
    if _ANSWER_SECTION_HEADER.fullmatch(plain):
        return True
    return line_index < 5 and bool(_STANDALONE_ANSWER_TITLE.fullmatch(plain))


def _extract_tabular_answers(line: str, next_line: str) -> list[tuple[str, str]] | None:
    top = re.sub(r"^(?:题号|题目)\s*[:：]?\s*", "", line).split()
    bottom = re.sub(r"^(?:参考)?答案\s*[:：]?\s*", "", next_line).split()
    if len(top) < 2 or len(top) != len(bottom):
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
    target = answer_lines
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
        if line:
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
            if idx == 0 and doc_title and line == doc_title:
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
    counts: dict[str, int] = {}
    for question in questions:
        key = _normalize_number(question["number"])
        counts[key] = counts.get(key, 0) + 1

    by_section: dict[tuple[str, str], tuple[str, str]] = {}
    by_number: dict[str, tuple[str, str]] = {}
    for sec, num, answer, explanation in parsed_answers:
        by_section.setdefault((sec, num), (answer, explanation))
        by_number.setdefault(num, (answer, explanation))

    matched = 0
    for question, sec in zip(questions, question_sections, strict=True):
        key = _normalize_number(question["number"])
        found = by_section.get((sec, key)) if counts.get(key, 0) > 1 else None
        if found is None and counts.get(key, 0) == 1:
            found = by_number.get(key)
        elif found is None:
            found = by_section.get(("", key))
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

        top_answer_idx = next(
            (
                idx
                for idx, line in enumerate(lines[:5])
                if allow_answer_section
                and _is_answer_section_start(line, idx, len(question_blocks))
            ),
            None,
        )
        if top_answer_idx is not None:
            current = None
            in_answer_section = True
            answer_pages.append((page_index, lines[top_answer_idx + 1 :]))
            continue

        section_id = next(
            (
                section
                for line in lines[:10]
                for pattern, section in _TEXTBOOK_HINTS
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
                remaining = lines[line_idx + 1 :]
                if remaining:
                    answer_pages.append((page_index, remaining))
                break
            if _FOOTER.fullmatch(line) or _DISCLAIMER.match(line):
                continue
            if _QUESTION_SECTION_HEADER.fullmatch(line):
                current = None
                section_type = _section_type_for(line)
                continue
            heading = _HEADING.match(line)
            reference = _EXAM_REFERENCE.match(line)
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
            if reference or heading:
                if len(question_blocks) >= MAX_ROWS:
                    warnings.append("Only the first 500 numbered candidates were extracted.")
                    return question_blocks, answer_pages
                number = (
                    (reference["number"] or reference["exam_number"])
                    if reference
                    else (heading["name"] or heading["di_number"] or heading["number"]).strip(
                        "【】[]"
                    )
                )
                prefix_type = (
                    _section_type_for(heading["prefix"])
                    if heading and heading["prefix"]
                    else ""
                )
                current = {
                    "number": number,
                    "page": page_index,
                    "end_page": page_index,
                    "lines": [] if reference else [line[heading.end() :].strip()],
                    "textbook_section_id": section_id,
                    "section_type": prefix_type or section_type,
                }
                question_blocks.append(current)
            elif current is not None and page_index - current["page"] <= 1:
                current["lines"].append(raw_line)
                current["end_page"] = page_index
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


def extract_pdf_draft(path: Path, *, use_vision: bool = True) -> tuple[list[dict], list[str]]:
    """Extract numbered candidates. The original page always remains the authority."""
    import pymupdf

    pages: list[tuple[int, list[str]]] = []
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
    budget_end = time.monotonic() + _EXTRACTION_BUDGET
    warnings: list[str] = []
    with pymupdf.open(path) as document:
        for page_index, page in enumerate(document, 1):
            span_lines, needs_vision = extract_page_math_lines(page)
            lines = span_lines
            page_used_vision = False

            if (
                needs_vision
                and vision_enabled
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
                            page, client=vision_client, timeout=remaining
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

    doc_title = _strip_md_line(pages[0][1][0]) if pages and pages[0][1] else ""
    question_blocks, answer_pages = _extract_pages_into_blocks(
        pages, warnings, allow_answer_section=True
    )
    candidates: list[tuple[dict, str]] = [
        (candidate, block.get("section_type", ""))
        for block in question_blocks
        if (candidate := _candidate(block))
    ]
    questions = [item for item, _ in candidates]
    question_sections = [sec for _, sec in candidates]

    if answer_pages and questions:
        expected_numbers = {_normalize_number(q["number"]) for q in questions}
        parsed_answers = _parse_answer_section(answer_pages, expected_numbers, doc_title)
        matched = _apply_trailing_answers(questions, question_sections, parsed_answers)
        if not matched:
            # If the detected heading yielded no matching answers, keep normal extraction.
            fallback_warnings: list[str] = []
            question_blocks, _ = _extract_pages_into_blocks(
                pages, fallback_warnings, allow_answer_section=False
            )
            questions = [
                candidate for block in question_blocks if (candidate := _candidate(block))
            ]

    questions = [_format_question_math(question) for question in questions]
    if fallback_page_numbers:
        for question in questions:
            q_pages = range(question["page"], question["end_page"] + 1)
            if any(p in fallback_page_numbers for p in q_pages):
                question["approved"] = False

    if ocr_pages:
        warnings.append(
            "Local OCR was used. Check symbols, diagrams, and page ranges against the PDF."
        )
    if formula_fallback_pages:
        warnings.append(
            f"{formula_fallback_pages} page(s) contain embedded formula images or vector math that could not be transcribed automatically; check against the original PDF."
        )
    if pages_without_text:
        warnings.append(
            f"{pages_without_text} page(s) yielded no text. Add missing questions from the source."
        )
    if not questions:
        warnings.append(
            "No numbered questions were detected. Add questions from the source manually."
        )
    return questions, warnings


def _candidate(block: dict) -> dict | None:
    fields: dict[str, list[str]] = {"question": [], "correct_answer": [], "explanation": []}
    field = "question"
    for line in block["lines"]:
        field_match = _ANSWER.match(line)
        if field_match:
            field = "correct_answer"
            line = line[field_match.end() :]
        else:
            field_match = _EXPLANATION.match(line)
            if field_match:
                field = "explanation"
                line = line[field_match.end() :]
            elif field == "correct_answer" and _EXPLANATION_SUBHEADING.match(line):
                field = "explanation"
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
        f"""SELECT s.entry_id, s.document_id, d.filename, s.page, s.end_page, s.number
            FROM practice_pdf_sources s JOIN practice_pdf_imports d ON d.id=s.document_id
            WHERE s.entry_id IN ({placeholders})
            ORDER BY s.document_id, s.page, s.end_page, s.number""",  # nosec B608 - placeholders only
        entry_ids,
    )
    result: dict[int, list[dict]] = {}
    for row in rows:
        entry_id, document_id, filename, page, end_page, number = row
        result.setdefault(entry_id, []).append(
            dict(
                document_id=document_id,
                filename=filename,
                page=page,
                end_page=end_page,
                number=number,
            )
        )
    return result


def initialize_pdf_imports(conn: sqlite3.Connection) -> None:
    conn.executescript("""
                CREATE TABLE IF NOT EXISTS practice_pdf_imports (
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


class PdfImportStore(PracticeStore):
    @property
    def source_directory(self) -> Path:
        return self.db_path.with_name(self.db_path.name + "-pdf-imports")

    def create(self, filename: str, data: bytes) -> dict:
        filename = pdf_filename(filename)
        page_count = pdf_page_count(data)
        source_id = uuid.uuid4().hex
        self.source_directory.mkdir(parents=True, exist_ok=True)
        source = self.source_directory / (source_id + ".pdf")
        try:
            with source.open("xb") as file:
                file.write(data)
            with self.connect() as conn:
                conn.execute(
                    """INSERT INTO practice_pdf_imports(id, filename, page_count, created_at, status)
                    VALUES (?, ?, ?, ?, 'processing')""",
                    (source_id, filename, page_count, time.time()),
                )
        except Exception:
            source.unlink(missing_ok=True)
            raise
        return self.get(source_id)

    def extract(self, source_id: str) -> None:
        if self.get(source_id)["status"] != "processing":
            return
        try:
            questions, warnings = extract_pdf_draft(self.source_path(source_id)[0])
        except Exception:
            _logger.warning("Practice PDF candidate extraction failed", exc_info=True)
            questions, warnings = [], ["Extraction failed. Add questions from the original PDF."]
        with self.connect() as conn:
            conn.execute(
                """UPDATE practice_pdf_imports SET status='draft', revision=revision+1,
                       warnings_json=?, questions_json=? WHERE id=? AND status='processing'""",
                (
                    json.dumps(warnings, ensure_ascii=False),
                    json.dumps(questions, ensure_ascii=False),
                    source_id,
                ),
            )

    def _finish_interrupted(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """UPDATE practice_pdf_imports SET status='draft', revision=revision+1,
                   warnings_json=? WHERE status='processing' AND created_at < ?""",
            (
                json.dumps(["Extraction was interrupted. Add questions from the original PDF."]),
                time.time() - _PROCESSING_TIMEOUT,
            ),
        )

    @staticmethod
    def _serialize(row: sqlite3.Row, *, include_questions: bool) -> dict:
        data = dict(row)
        data["warnings"] = json.loads(data.pop("warnings_json"))
        data["result"] = json.loads(data.pop("result_json") or "null")
        if include_questions:
            data["questions"] = json.loads(data.pop("questions_json"))
        return data

    def list_imports(self) -> list[dict]:
        with self.connect() as conn:
            self._finish_interrupted(conn)
            rows = conn.execute(
                """SELECT id, filename, page_count, created_at, status, revision, warnings_json, result_json
                   FROM practice_pdf_imports ORDER BY created_at DESC"""
            ).fetchall()
        return [self._serialize(row, include_questions=False) for row in rows]

    def _get(self, conn: sqlite3.Connection, source_id: str) -> dict:
        row = conn.execute("SELECT * FROM practice_pdf_imports WHERE id=?", (source_id,)).fetchone()
        if not row:
            raise LookupError("PDF import not found")
        return self._serialize(row, include_questions=True)

    def get(self, source_id: str) -> dict:
        with self.connect() as conn:
            self._finish_interrupted(conn)
            return self._get(conn, source_id)

    def source_path(self, source_id: str) -> tuple[Path, str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT filename FROM practice_pdf_imports WHERE id=?", (source_id,)
            ).fetchone()
        if not row:
            raise LookupError("PDF import not found")
        source = self.source_directory / (source_id + ".pdf")
        if not source.is_file():
            raise LookupError("The original PDF is unavailable")
        return source, row["filename"]

    def save(
        self, source_id: str, questions: list[dict], revision: int | None, *, commit: bool
    ) -> dict:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finish_interrupted(conn)
            document = self._get(conn, source_id)
            if document["status"] == "processing":
                raise PdfImportConflict("PDF extraction is still running")
            recorded = {
                row["id"]: row for row in document["questions"] if row["status"] != "pending"
            }
            pending = [row for row in questions if row["id"] not in recorded]
            if (
                commit
                and not pending
                and any(row["id"] in recorded and row["approved"] for row in questions)
            ):
                # A repeat of a commit already processed does not re-import the same rows.
                return document
            if revision is not None and revision != document["revision"]:
                raise PdfImportConflict("PDF review changed. Reload the draft and try again.")
            if document["status"] == "imported":
                raise PdfImportConflict("This PDF review is complete")
            if len(pending) + len(recorded) > MAX_ROWS:
                raise ValueError(f"Review at most {MAX_ROWS} questions per PDF")
            self._validate_pages(pending, document["page_count"])
            if commit:
                self._commit_pdf_rows(conn, document, pending)
            updated = [*recorded.values(), *pending]
            imported = sum(item["status"] == "imported" for item in updated)
            duplicates = sum(item["status"] == "duplicate" for item in updated)
            result = {
                "imported": imported,
                "duplicates": duplicates,
                "total": imported + duplicates,
            }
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
            row.update(status="pending", entry_id=None)

    def _commit_pdf_rows(
        self, conn: sqlite3.Connection, document: dict, pending: list[dict]
    ) -> None:
        approved = [row for row in pending if row["approved"]]
        if not approved:
            raise ValueError("Approve at least one question to import")
        normalized = []
        for row in approved:
            try:
                normalized.append(
                    normalize_question(row, allow_empty_answer=True, allow_empty_options=True)
                )
            except ValueError as exc:
                raise ValueError(
                    f"Page {row['page']}, question {row['number'] or row['id']}: {exc}"
                ) from exc
        outcomes = self._apply_import(
            conn,
            normalized,
            document["filename"],
            "bank",
            "pdf:" + document["id"],
            time.time(),
        )
        for row, (entry_id, created) in zip(approved, outcomes, strict=True):
            conn.execute(
                """INSERT OR IGNORE INTO practice_pdf_sources(entry_id, document_id, page, end_page, number)
                   VALUES(?, ?, ?, ?, ?)""",
                (entry_id, document["id"], row["page"], row["end_page"], row["number"]),
            )
            row.update(status="imported" if created else "duplicate", entry_id=entry_id)
