"""Reviewable PDF intake for the scoped practice question bank."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
import hashlib
import json
import logging
from math import ceil, floor
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import time
import uuid

from .curriculum import textbook_section_ids
from .importing import MAX_CELL, MAX_ROWS, normalize_question
from .pdf_math import (
    MAX_VISION_PAGES,
    PdfTextLine,
    extract_page_math_layout,
    normalize_math_markdown,
    resolve_pdf_vision_client,
    transcribe_page_with_vision,
)
from .pdf_topics import pdf_subject, prefill_pdf_topics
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
                    "start_line": line_idx,
                    "end_line": line_idx,
                    "lines": [] if reference else [line[heading.end() :].strip()],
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
    boxes = [item["bbox"] for item in page.get_image_info()]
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


def extract_pdf_draft(
    path: Path,
    *,
    use_vision: bool = True,
    source_id: str | None = None,
    filename: str = "",
    use_topic_model: bool = False,
) -> tuple[list[dict], list[str]]:
    """Extract numbered candidates. The original page always remains the authority."""
    import pymupdf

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
    budget_end = time.monotonic() + _EXTRACTION_BUDGET
    warnings: list[str] = []
    native_has_questions = False
    native_has_answer_section = False
    with pymupdf.open(path) as document:
        for page_index, page in enumerate(document, 1):
            positioned, needs_vision = extract_page_math_layout(page)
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

    doc_title = _document_title(pages)
    subject = pdf_subject(filename or path.name)
    if not subject:
        subject = pdf_subject(doc_title)
    math_topic_hints = subject in {"", "math"}
    question_blocks, answer_pages = _extract_pages_into_blocks(
        pages, warnings, allow_answer_section=True, math_topic_hints=math_topic_hints,
        doc_title=doc_title,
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
        header = next((line for line in answer_pages[0][1] if line.strip()), "")
        if not matched and _STANDALONE_ANSWER_TITLE.fullmatch(_strip_md_line(header)):
            # A bare answer label can be the inline solution to one question.
            fallback_warnings: list[str] = []
            question_blocks, _ = _extract_pages_into_blocks(
                pages, fallback_warnings, allow_answer_section=False,
                math_topic_hints=math_topic_hints, doc_title=doc_title,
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

    if source_id and visual_page_numbers and _add_source_excerpts(
        questions, layouts, visual_page_numbers, source_id
    ):
        warnings.append("Original PDF excerpts preserve formulas and figures that need visual review.")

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
    prefill_pdf_topics(questions, subject, use_model=use_topic_model)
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

    def retry_extraction(self, source_id: str, revision: int) -> dict:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._finish_interrupted(conn)
            document = self._get(conn, source_id)
            if document["revision"] != revision or document["status"] != "draft":
                raise PdfImportConflict("PDF review changed. Reload the draft and try again.")
            if (document["result"] and document["result"]["total"]) or any(
                question["status"] != "pending" for question in document["questions"]
            ):
                raise PdfImportConflict("This PDF already has reviewed questions.")
            if not (self.source_directory / (source_id + ".pdf")).is_file():
                raise LookupError("The original PDF is unavailable")
            conn.execute(
                """UPDATE practice_pdf_imports SET status='processing', revision=revision+1,
                       extraction_started_at=? WHERE id=?""",
                (time.time(), source_id),
            )
            return self._get(conn, source_id)

    def extract(self, source_id: str, revision: int | None = None) -> None:
        document = self.get(source_id)
        if document["status"] != "processing" or (
            revision is not None and document["revision"] != revision
        ):
            return
        try:
            path, filename = self.source_path(source_id)
            questions, warnings = extract_pdf_draft(
                path, source_id=source_id, filename=filename, use_topic_model=True
            )
        except Exception:
            _logger.warning("Practice PDF candidate extraction failed", exc_info=True)
            questions, warnings = [], ["Extraction failed. Add questions from the original PDF."]
        if not questions and document["questions"]:
            questions = document["questions"]
            warnings = [
                "No new questions were recognized. Your previous review draft is still available."
            ]
        with self.connect() as conn:
            conn.execute(
                """UPDATE practice_pdf_imports SET status='draft', revision=revision+1,
                       extraction_started_at=NULL, warnings_json=?, questions_json=?
                   WHERE id=? AND status='processing' AND revision=?""",
                (
                    json.dumps(warnings, ensure_ascii=False),
                    json.dumps(questions, ensure_ascii=False),
                    source_id,
                    document["revision"],
                ),
            )

    def _finish_interrupted(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """UPDATE practice_pdf_imports SET status='draft', revision=revision+1,
                   extraction_started_at=NULL, warnings_json=?
               WHERE status='processing' AND COALESCE(extraction_started_at, created_at) < ?""",
            (
                json.dumps(["Extraction was interrupted. Recognize the PDF again to retry."]),
                time.time() - _PROCESSING_TIMEOUT,
            ),
        )

    @staticmethod
    def _serialize(row: sqlite3.Row, *, include_questions: bool) -> dict:
        data = dict(row)
        data.pop("extraction_started_at", None)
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
                """SELECT id, filename, page_count, created_at, status, category, deleted_at,
                          revision, warnings_json, result_json,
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
                raise PdfImportConflict("PDF import changed. Refresh the list and try again.")
            if document["status"] == "processing":
                raise PdfImportConflict("PDF extraction is still running")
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
                raise LookupError("PDF import not found")
        return category

    def _get(self, conn: sqlite3.Connection, source_id: str, *, include_deleted: bool = False) -> dict:
        row = conn.execute(
            "SELECT * FROM practice_pdf_imports WHERE id=? AND (deleted_at IS NULL OR ?)",
            (source_id, include_deleted),
        ).fetchone()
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
        source_id = document["id"]
        prefix = _excerpt_prefix(source_id)
        source_digest = ""
        if any(prefix in row["question"] for row in approved):
            source_path = self.source_directory / (source_id + ".pdf")
            try:
                with source_path.open("rb") as source:
                    source_digest = hashlib.file_digest(source, "sha256").hexdigest()
            except FileNotFoundError as exc:
                raise LookupError("The original PDF is unavailable") from exc
        normalized = []
        allowed_sections = textbook_section_ids(
            str(row.get("textbook_section_id") or "").strip() for row in approved
        )
        for row in approved:
            try:
                normalized.append(
                    normalize_pdf_question(row, source_id, source_digest, allowed_sections=allowed_sections)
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
