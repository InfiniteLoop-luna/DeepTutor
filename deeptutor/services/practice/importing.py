"""Bounded, non-executing question imports and shared authoring validation."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

from .curriculum import is_textbook_section_id, textbook_section_from_legacy_tags
from .exam_import import EXAM_EXTENSIONS, parse_exam
from .parts import decode_answers, normalize_parts, part_suffix, part_text

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 500
MAX_CELL = 20000
MAX_COLUMNS = 64
ALIASES = {
    "question": ("question", "题目", "题干"),
    "question_type": ("question_type", "type", "题型"),
    "correct_answer": ("correct_answer", "answer", "答案", "正确答案"),
    "explanation": ("explanation", "解析"),
    "difficulty": ("difficulty", "难度"),
    "tags": ("tags", "标签", "分类"),
    "textbook_section_id": ("textbook_section_id", "教材节次ID"),
    "user_answer": ("user_answer", "我的答案", "作答"),
    "options": ("options", "选项"),
    "parts": ("parts", "小问"),
}
TYPES = {
    "multipart": "multipart",
    "多小问": "multipart",
    "single_choice": "single_choice",
    "multiple_choice": "single_choice",
    "mcq": "single_choice",
    "单选": "single_choice",
    "单选题": "single_choice",
    "multi_choice": "multi_choice",
    "multiple_select": "multi_choice",
    "多选": "multi_choice",
    "多选题": "multi_choice",
    "true_false": "true_false",
    "tf": "true_false",
    "judgement": "true_false",
    "判断": "true_false",
    "判断题": "true_false",
    "fill_blank": "fill_blank",
    "fill_in_blank": "fill_blank",
    "fill_in_the_blank": "fill_blank",
    "cloze": "fill_blank",
    "填空": "fill_blank",
    "填空题": "fill_blank",
    "short_answer": "short_answer",
    "short": "short_answer",
    "简答": "short_answer",
    "简答题": "short_answer",
    "essay": "short_answer",
    "free_response": "short_answer",
    "written": "short_answer",
    "coding": "short_answer",
    "code": "short_answer",
    "programming": "short_answer",
    "qualitative": "short_answer",
    "open": "short_answer",
    "open_ended": "short_answer",
    "open_response": "short_answer",
    "concept": "true_false",
}


def _cell(value: object) -> str:
    text = "" if value is None else str(value).strip()
    if len(text) > MAX_CELL:
        raise ValueError("A cell exceeds 20,000 characters")
    return text


def parse_rows(
    data: bytes, filename: str, *, skip_invalid: bool = False
) -> list[tuple[int, dict | ValueError]]:
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Choose a non-empty file up to 5 MB")
    suffix = Path(filename).suffix.lower()
    if suffix in EXAM_EXTENSIONS:
        return parse_exam(data, filename)
    row_errors: dict[int, ValueError] = {}
    if suffix == ".json":
        rows = json.loads(data.decode("utf-8-sig"))
        if not isinstance(rows, list) or (
            not skip_invalid and any(not isinstance(row, dict) for row in rows)
        ):
            raise ValueError("JSON must contain an array of question objects")
        if len(rows) > MAX_ROWS:
            raise ValueError("Import at most 500 questions at a time")
        return [
            (n, row if isinstance(row, dict) else ValueError("Expected a question object"))
            for n, row in enumerate(rows, 1)
        ]
    if suffix in {".csv", ".tsv"}:
        try:
            content = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = data.decode("gb18030")
        # Only the delimiter and leading-space handling come from the sniffer.
        # Its quoting guesses only see the sample: it turns off doubled-quote
        # escapes when the sample has none and can take an apostrophe in the
        # text for the quote character, which splits later rows mid-cell.
        delimiter, skip_space = ("\t" if suffix == ".tsv" else ","), False
        try:
            sniffed = csv.Sniffer().sniff(content[:8192], delimiters=",;\t")
            delimiter, skip_space = sniffed.delimiter, sniffed.skipinitialspace
        except csv.Error:
            pass
        rows = []
        try:
            for row in csv.reader(
                io.StringIO(content, newline=""),
                csv.excel,
                delimiter=delimiter,
                skipinitialspace=skip_space,
            ):
                if len(row) > MAX_COLUMNS:
                    raise ValueError("Import at most 64 columns at a time")
                rows.append(row)
                if len(rows) > MAX_ROWS + 1:
                    raise ValueError("Import at most 500 questions at a time")
        except csv.Error as exc:
            raise ValueError("Invalid CSV data or a cell exceeds the supported size") from exc
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024:
                raise ValueError("The expanded workbook exceeds 30 MB")
            if len(archive.infolist()) > 2000:
                raise ValueError("The workbook contains too many parts")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = book.active
            if sheet is None or not any(ws is sheet for ws in book.worksheets):
                sheet = book.worksheets[0] if book.worksheets else None
            if sheet is None:
                raise ValueError("The workbook has no active worksheet")
            if (sheet.max_column or 0) > MAX_COLUMNS:
                raise ValueError("Import at most 64 columns at a time")
            rows = []
            for cells in sheet.iter_rows():
                if len(cells) > MAX_COLUMNS:
                    raise ValueError("Import at most 64 columns at a time")
                if any(cell.data_type == "f" for cell in cells):
                    error = ValueError("Replace spreadsheet formulas with values before importing")
                    if not rows or not skip_invalid:
                        raise error
                    row_errors[len(rows) + 1] = error
                rows.append([cell.value for cell in cells])
                if len(rows) > MAX_ROWS + 1:
                    raise ValueError("Import at most 500 questions at a time")
        finally:
            book.close()
    else:
        raise ValueError("Supported formats: XLSX, CSV, TSV, JSON, PDF, DOCX and Markdown")
    if not rows:
        raise ValueError("The file is empty")
    headers = [_cell(value).lower() for value in rows[0]]
    nonempty = [header for header in headers if header]
    if len(nonempty) != len(set(nonempty)):
        raise ValueError("Column names must be unique")
    if len(rows) > MAX_ROWS + 1:
        raise ValueError("Import at most 500 questions at a time")
    result: list[tuple[int, dict | ValueError]] = []
    for n, values in enumerate(rows[1:], 2):
        if n in row_errors:
            result.append((n, row_errors[n]))
            continue
        try:
            if not any(_cell(value) for value in values):
                continue
            if any(_cell(value) for value in values[len(headers) :]):
                raise ValueError("Row has more values than column names")
            record = dict(zip(headers, values, strict=False))
            # Only undo spreadsheet guards explicitly marked by our CSV writer.
            for key in str(record.get("escaped_fields", "")).split():
                value = record.get(key)
                if isinstance(value, str) and value.startswith("'"):
                    record[key] = value[1:]
            result.append((n, record))
        except ValueError as exc:
            if not skip_invalid:
                raise
            result.append((n, exc))
    return result


def normalize_question(
    raw: dict,
    *,
    allow_empty_answer: bool = False,
    allow_missing_answer: bool = False,
    allow_empty_options: bool = False,
    allowed_sections: set[str] | None = None,
    db_path: Path | None = None,
) -> dict:
    missing_answer_ok = allow_empty_answer or allow_missing_answer
    row = {str(key).strip().lower(): value for key, value in raw.items()}
    fields = {key: next((row[a] for a in names if a in row), "") for key, names in ALIASES.items()}
    question, answer = _cell(fields["question"]), _cell(fields["correct_answer"])
    if not question:
        raise ValueError(
            "Question is required"
            if missing_answer_ok
            else "Question and correct answer are required"
        )
    parts = []
    if fields["parts"] not in ("", None):
        parts = normalize_parts(fields["parts"], allowed_sections, db_path)
        question = _cell(question + part_suffix(parts))
        answer = _cell(part_text(parts, "correct_answer"))
        fields["explanation"] = part_text(parts, "explanation")
        if isinstance(fields["user_answer"], list):
            fields["user_answer"] = json.dumps(fields["user_answer"], ensure_ascii=False)
        decode_answers(_cell(fields["user_answer"]), len(parts))
    if not answer and not missing_answer_ok:
        raise ValueError("Question and correct answer are required")
    options = fields["options"] or {}
    if isinstance(options, str):
        options = json.loads(options)
    if isinstance(options, list) and len(options) <= 10:
        options = {chr(65 + i): value for i, value in enumerate(options)}
    if not isinstance(options, dict) or len(options) > 10:
        raise ValueError("Options must contain at most 10 named choices")
    options = {
        str(key).strip().upper(): _cell(value)
        for key, value in options.items()
        if str(key).strip() and (allow_empty_options or _cell(value))
    }
    for letter in "ABCDEFGHIJ":
        value = row.get(letter.lower(), row.get(f"选项{letter.lower()}", ""))
        if _cell(value):
            options[letter] = _cell(value)
    if len(options) > 10 or any(not key or len(key) > 100 for key in options):
        raise ValueError("Options must contain at most 10 named choices")
    raw_type = re.sub(r"[-\s]+", "_", _cell(fields["question_type"]).lower())
    if parts and (options or (raw_type and TYPES.get(raw_type) != "multipart")):
        raise ValueError("Put question types and choices inside each part")
    if not parts and (
        raw_type == "choice"
        or (raw_type == "concept" and options and not options.keys() <= {"T", "F"})
    ):
        raw_type = (
            "multi_choice"
            if answer
            and answer.upper() not in options
            and answer not in options.values()
            and re.fullmatch(r"[A-Ja-j](?:[,;，；\s]*[A-Ja-j])+", answer)
            else "single_choice"
        )
    kind = (
        "multipart"
        if parts
        else TYPES.get(raw_type)
        if raw_type
        else ("single_choice" if options else "short_answer")
    )
    if kind == "multipart" and not parts:
        raise ValueError("A multipart question needs parts")
    if kind is None:
        raise ValueError("Unknown question type")
    if kind == "true_false":
        truths = {"true", "正确", "对", "是", "t", "yes", "1", "√", "✓"}
        falses = {"false", "错误", "错", "否", "f", "no", "0", "×", "✗"}
        options = {"T": "True", "F": "False"}
        if answer:
            if answer.lower() in truths:
                answer = "T"
            elif answer.lower() in falses:
                answer = "F"
            elif not missing_answer_ok:
                raise ValueError("A true/false answer must be true or false")
    if kind in {"single_choice", "multi_choice"}:
        if len(options) < 2 and not allow_empty_options:
            raise ValueError("Choice questions need at least two options")
        if answer:
            if options and answer.upper() not in options:
                matches = [key for key, text in options.items() if text and text == answer] or [
                    key for key, text in options.items() if text and text.casefold() == answer.casefold()
                ]
                labelled = re.fullmatch(r"(?:\(([a-z])\)|([a-z])[).:\-])\s*(.*)", answer, re.I | re.S)
                if labelled:
                    key = (labelled[1] or labelled[2]).upper()
                    text = labelled[3].strip()
                    if key in options and (not text or text.casefold() == options[key].casefold()):
                        matches = list(dict.fromkeys([*matches, key]))
                if len(matches) == 1:
                    answer = matches[0]
            keys = [
                key.strip().upper() for key in re.split(r"[,;，；\s]+", answer) if key.strip()
            ]
            allowed_keys = set(options.keys()) if options else set("ABCDEFGHIJ")
            if kind == "multi_choice" and len(keys) == 1 and keys[0] not in allowed_keys:
                keys = list(keys[0])
            valid_choice_keys = (
                bool(keys)
                and all(key in allowed_keys for key in keys)
                and (kind != "single_choice" or len(keys) == 1)
            )
            if valid_choice_keys:
                answer = ",".join(sorted(set(keys)))
            elif not allow_empty_options:
                raise ValueError("The answer must name existing option keys (multi-choice: A,C)")
    tags_value = fields["tags"]
    if isinstance(tags_value, str) and tags_value.startswith('["') and tags_value.endswith('"]'):
        tags_value = json.loads(tags_value)
    tags = tags_value if isinstance(tags_value, list) else re.split(r"[,;，；]", _cell(tags_value))
    tags = list(dict.fromkeys(_cell(tag) for tag in tags if _cell(tag)))
    if len(tags) > 20 or any(len(tag) > 100 for tag in tags):
        raise ValueError("Use at most 20 tags, each up to 100 characters")
    section_id = _cell(fields["textbook_section_id"])
    if section_id:
        valid_section = (
            is_textbook_section_id(section_id, db_path=db_path)
            if allowed_sections is None else section_id in allowed_sections
        )
        if not valid_section:
            raise ValueError("Unknown textbook section ID")
    result = dict(
        question=question,
        question_type=kind,
        options=options,
        correct_answer=answer,
        explanation=_cell(fields["explanation"]),
        difficulty=_cell(fields["difficulty"]),
        user_answer=_cell(fields["user_answer"]),
        tags=tags,
        textbook_section_id=section_id or textbook_section_from_legacy_tags(tags),
    )
    identity = {
        key: result[key] for key in ("question", "question_type", "options", "correct_answer")
    }
    if parts:
        result["parts"] = parts
        identity["parts"] = parts
    result["question_id"] = (
        "import:"
        + hashlib.sha256(
            json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
    )
    return result


def preview(
    data: bytes,
    filename: str,
    *,
    db_path: Path | None = None,
    skip_invalid: bool = False,
) -> dict:
    questions, errors = [], []
    exam = Path(filename).suffix.lower() in EXAM_EXTENSIONS
    for number, row in parse_rows(data, filename, skip_invalid=skip_invalid):
        try:
            if isinstance(row, ValueError):
                raise row
            pending = str(row.get("answer_pending", "")).lower() == "true"
            questions.append(
                normalize_question(
                    row, allow_missing_answer=exam or pending, db_path=db_path
                )
            )
        except (ValueError, TypeError) as exc:
            errors.append({"row": number, "message": str(exc)})
    if not questions and not errors:
        raise ValueError("The file contains no questions")
    return {"questions": questions, "errors": errors, "exam": exam}
