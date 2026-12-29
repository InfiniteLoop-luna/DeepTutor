"""Read an ordered selection from one notebook, then export a paper, deck, or portable bank stream."""

from __future__ import annotations

import base64
from collections.abc import Iterable
from contextlib import closing
import csv
from dataclasses import dataclass
import hashlib
from html import escape
import io
from io import BytesIO
import itertools
import json
from pathlib import Path
import re
import sqlite3
from tempfile import SpooledTemporaryFile
import time
from typing import Any, Literal
from zipfile import ZIP_DEFLATED, ZipFile

from deeptutor.services.anki import ANKI_HEADERS, anki_row

from .parts import default_points, rescale_parts, shared_stem
from .pdf_math import repair_split_inequalities
from .storage import PracticeStore

ExportFormat = Literal["csv", "json", "anki"]
EXPORT_TYPES = {
    "csv": ("text/csv", "csv"),
    "json": ("application/json", "json"),
    "anki": ("text/plain", "txt"),
}
_LETTERS = "ABCDEFGHIJ"
_COLUMNS = (
    "question",
    "question_type",
    *_LETTERS,
    "correct_answer",
    "explanation",
    "difficulty",
    "tags",
    "user_answer",
    "options",
    "source",
    "material_title",
    "is_correct",
    "result",
    "resolved",
    "created_at",
    "answer_pending",
    "escaped_fields",
)


class ExportUnavailable(RuntimeError):
    """A format's optional runtime dependency is missing."""


@dataclass(frozen=True)
class Block:
    kind: str
    text: str


def _rows(db_path: Path, items: list[tuple[int, float | None]]) -> list[dict]:
    ids = [entry_id for entry_id, _ in items]
    if len(ids) != len(set(ids)):
        raise ValueError("Select each question only once")
    with PracticeStore(db_path).connect() as conn:
        rows = {
            row["id"]: dict(row)
            for row in conn.execute(
                """SELECT n.id, n.question, n.options_json, n.correct_answer, n.explanation, n.parts_json
                   FROM notebook_entries n LEFT JOIN sessions s ON n.session_id=s.id
                   WHERE s.deleted_at IS NULL AND COALESCE(n.result,'')!='voided'
                   AND n.id IN (SELECT value FROM json_each(?))""",
                (json.dumps(ids),),
            )
        }
    if len(rows) != len(ids):
        raise LookupError("Some questions are no longer available. Refresh the selection.")
    result = []
    for entry_id, points in items:
        row = rows[entry_id]
        raw = row.pop("parts_json")
        row["points"] = points if points is not None else default_points(raw)
        row["parts"] = rescale_parts(json.loads(raw), row["points"])
        row["question"] = shared_stem(row["question"], row["parts"])
        row["options"] = json.loads(row.pop("options_json") or "{}")
        result.append(row)
    return result


_TOKEN = re.compile(
    r"!\[[^\]\n]*\]\((?P<image>[^)\n]+)\)"
    r"|\$\$(?P<display>.+?)\$\$|\\\[(?P<bracket>.+?)\\\]"
    r"|\\\((?P<paren>.+?)\\\)|(?<!\\)\$(?P<inline>[^$\n]+?)\$",
    re.DOTALL,
)
_PDF = re.compile(
    r"/api/question-notebook/practice/pdf-imports/([a-zA-Z0-9_-]+)/"
    r"(crop|excerpt)/(\d{1,6})/(\d{1,6}/\d{1,6}(?:/\d{1,6}/\d{1,6})?)(?:\?[^#]*)?"
)
_MATH_COMMANDS = frozenset(
    """
    frac dfrac tfrac binom sqrt sum prod int iint iiint oint lim limits infty partial nabla
    sin cos tan cot sec csc arcsin arccos arctan log ln exp min max gcd det mod pmod
    alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu
    nu xi pi varpi rho sigma tau upsilon phi varphi chi psi omega
    Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    left right lvert rvert vert lVert rVert Vert langle rangle lceil rceil lfloor rfloor
    le leq ge geq lt gt ne neq equiv approx sim simeq cong propto cdot cdots ldots dots
    pm mp times div circ bullet cap cup subset subseteq supset supseteq in notin emptyset
    forall exists neg land lor wedge vee implies iff to mapsto rightarrow leftarrow
    Rightarrow Leftarrow Leftrightarrow leftrightarrow perp parallel angle triangle degree
    vec overrightarrow overline underline bar hat widehat dot ddot tilde text mathrm mathit
    mathbf mathbb mathcal operatorname displaystyle quad qquad
""".split()
)


def _safe_math(value: str) -> bool:
    # A small, bounded math grammar shared by TeX, MathJax and Office conversion.
    if len(value) > 2048 or "^^" in value or re.search(r"[$%&#~\x00-\x1f]", value):
        return False
    depth = 0
    for token in re.findall(r"\\[a-zA-Z]+|\\.|.", value):
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        elif (
            token.startswith("\\")
            and token[1:] not in _MATH_COMMANDS
            and token[1:] not in {",", "!", ";", ":", " ", "{", "}", "|", "%", "_"}
        ):
            return False
        if not 0 <= depth <= 32:
            return False
    return depth == 0


class Figures:
    """Only resolve authenticated notebook imports or self-contained PNG/JPEG data."""

    def __init__(self, db_path: Path):
        self.path = db_path
        self.assets: dict[str, bytes] = {}
        self.cache: dict[str, str] = {}

    def resolve(self, url: str) -> str:
        if url in self.cache:
            return self.cache[url]
        if len(self.cache) >= 200:
            raise ValueError("Export at most 200 figures at once")
        if match := _PDF.fullmatch(url):
            from .pdf_import import PdfImportStore

            source, kind, page, coords = match.groups()
            box = tuple(int(n) for n in coords.split("/"))
            store = PdfImportStore(self.path)
            if kind == "crop" and len(box) == 4:
                data = store.render_crop(source, int(page), box)
            elif kind == "excerpt" and len(box) == 2:
                data = store.render_excerpt(source, int(page), *box)
            else:
                raise ValueError("Invalid question figure coordinates")
            ext = "png"
        elif url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
            from PIL import Image

            data = base64.b64decode(url.split(",", 1)[1], validate=True)
            try:
                with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
                    if image.width * image.height > 16_000_000:
                        raise ValueError("Question figure is too large")
                    ext = "png" if image.format == "PNG" else "jpg"
                    image.verify()
            except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
                raise ValueError("Invalid embedded question image") from exc
        else:
            raise ValueError(
                "Export supports local PDF figures and embedded PNG or JPEG images only"
            )
        name = "dt_" + hashlib.sha256(data).hexdigest()[:24] + "." + ext
        self.assets[name] = data
        if sum(map(len, self.assets.values())) > 32 * 1024 * 1024:
            raise ValueError("Export fewer figures per file (32 MiB maximum)")
        self.cache[url] = name
        return name

    def tokens(self, text: str):
        text = repair_split_inequalities(text)
        text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text.replace("\r\n", "\n"))
        cursor = 0
        for match in _TOKEN.finditer(text):
            if match.start() > cursor:
                yield "text", text[cursor : match.start()]
            if url := match["image"]:
                yield "image", self.resolve(url)
            else:
                math = match[match.lastgroup].strip()
                if math and _safe_math(math):
                    yield "math", math
                else:
                    yield "text", match[0]
            cursor = match.end()
        if cursor < len(text):
            yield "text", text[cursor:]


def _prompt(row: dict) -> list[Block]:
    return [Block("text", row["question"])] + [
        Block("option", f"{key}.  {value}") for key, value in row["options"].items()
    ]


def _solution(row: dict, zh: bool) -> list[Block]:
    key = row["correct_answer"] or ("未提供" if zh else "No reference provided")
    result = [Block("answer", ("答案  " if zh else "Answer  ") + key)]
    if row["explanation"]:
        result.append(Block("text", row["explanation"]))
    if row.get("knowledge_points"):
        result.append(Block("topic", " · ".join(row["knowledge_points"])))
    return result


def _paper(rows: list[dict], name: str, zh: bool, solutions: bool):
    title = ("解析册" if zh else "Solutions") if solutions else ("练习卷" if zh else "Worksheet")
    yield Block("title", f"{name} · {title}" if name else title)
    total = sum(row["points"] for row in rows)
    yield Block(
        "topic",
        f"共 {len(rows)} 题    满分 {total:g} 分"
        if zh
        else f"{len(rows)} questions    {total:g} pts",
    )
    unit = "分" if zh else "pts"
    for i, row in enumerate(rows, 1):
        number = f"第 {i} 题" if zh else f"Question {i}"
        yield Block("heading", f"{number}   ·   {row['points']:.5g} {unit}")
        yield from _prompt(row)
        if row["parts"]:
            for j, part in enumerate(row["parts"], 1):
                yield Block("sub", f"({j})   {part['points']:.5g} {unit}")
                yield from _prompt(part)
                if solutions:
                    yield from _solution(part, zh)
                else:
                    yield Block("space", "")
        elif solutions:
            yield from _solution(row, zh)
        else:
            yield Block("space", "")


def _word(blocks, figures: Figures) -> bytes:
    from docx import Document
    from docx.image.image import Image
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor
    from latex2mathml.converter import convert as to_mathml
    from mathml2omml import convert as to_omml

    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(22)
    page.top_margin = page.bottom_margin = Mm(20)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.paragraph_format.line_spacing = 1.16
    normal.paragraph_format.space_after = Pt(4)
    for block in blocks:
        p = doc.add_paragraph()
        style = p.paragraph_format
        style.widow_control = True
        if block.kind == "space":
            style.space_after = Pt(20)
            continue
        if block.kind == "answer":
            style.keep_with_next = True
        if block.kind == "option":
            style.left_indent = Mm(6)
        if block.kind in ("title", "heading", "sub"):
            style.keep_with_next = True
            style.space_before = Pt(9)
        for kind, value in figures.tokens(block.text):
            if kind == "image":
                stream = BytesIO(figures.assets[value])
                image = Image.from_file(stream)
                width = min(140, image.px_width * 0.23, 135 * image.px_width / image.px_height)
                p.add_run().add_picture(
                    stream, width=Mm(width), height=Mm(width * image.px_height / image.px_width)
                )
                continue
            if kind == "math":
                try:
                    xml = to_omml(to_mathml(value)).replace(
                        "<m:oMath>",
                        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">',
                        1,
                    )
                    p._p.append(parse_xml(xml))
                    continue
                except Exception:
                    # Converters implement different math subsets. Keep unsupported source editable.
                    value = "$" + value + "$"
            run = p.add_run(value)
            if block.kind in ("title", "heading", "sub", "answer"):
                run.bold = True
                run.font.size = Pt({"title": 21, "heading": 14}.get(block.kind, 11))
                run.font.color.rgb = RGBColor.from_string("183751")
            if block.kind == "topic":
                run.font.color.rgb = RGBColor.from_string("4C6376")
                run.font.size = Pt(10)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def _tex_escape(text: str) -> str:
    escapes = {
        "\\": r"\textbackslash{}",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
        "\n": "\\par\n",
        **{c: "\\" + c for c in "&%$#_{}"},
    }
    return "".join(escapes.get(c, c) for c in text)


def _latex(blocks, figures: Figures) -> bytes:
    lines = [
        r"""% Compile with XeLaTeX.
\IfFileExists{ctexart.cls}{
  \documentclass[UTF8,a4paper,11pt]{ctexart}
}{
  \documentclass[a4paper,11pt]{article}
  \usepackage{fontspec}
  \IfFontExistsTF{Microsoft YaHei}{\setmainfont{Microsoft YaHei}}{
    \IfFontExistsTF{PingFang SC}{\setmainfont{PingFang SC}}{
      \IfFontExistsTF{Noto Sans CJK SC}{\setmainfont{Noto Sans CJK SC}}{
        \IfFontExistsTF{FandolSong-Regular.otf}{\setmainfont{FandolSong-Regular.otf}}{}
      }
    }
  }
  \XeTeXlinebreaklocale "zh"
  \XeTeXlinebreakskip=0pt plus 1pt
}
\setlength{\textwidth}{166mm}
\setlength{\oddsidemargin}{-3.4mm}
\setlength{\textheight}{247mm}
\setlength{\topmargin}{-13mm}
\usepackage{amsmath,amssymb,graphicx}
\setlength{\parindent}{0pt}
\setlength{\parskip}{5pt}
\begin{document}"""
    ]
    for block in blocks:
        if block.kind == "space":
            lines.append(r"\vspace{10mm}")
            continue
        content = []
        for kind, value in figures.tokens(block.text):
            if kind == "image":
                content.append(
                    r"\par\includegraphics[width=.82\linewidth,height=110mm,keepaspectratio]{figures/"
                    + value
                    + r"}\par "
                )
            elif kind == "math":
                content.append(r"\(" + value + r"\)")
            else:
                content.append(_tex_escape(value))
        prefix = {
            "title": r"\LARGE\bfseries ",
            "heading": r"\large\bfseries ",
            "sub": r"\bfseries ",
            "topic": r"\small ",
            "option": r"\hspace*{6mm} ",
        }.get(block.kind, "")
        lines.append("{" + prefix + "".join(content) + r"\par}")
    lines.append(r"\end{document}")
    return "\n".join(lines).encode("utf-8")


def _anki(rows: list[dict], name: str, zh: bool, figures: Figures, out: ZipFile) -> None:
    import genanki

    def html(blocks):
        parts = []
        for block in blocks:
            parts.append("<p>")
            for kind, value in figures.tokens(block.text):
                if kind == "image":
                    parts.append(f'<br><img src="{value}"><br>')
                elif kind == "math":
                    parts.append(r"\(" + escape(value) + r"\)")
                else:
                    parts.append(escape(value).replace("\n", "<br>"))
            parts.append("</p>")
        return "".join(parts)

    model = genanki.Model(
        1856107323,
        "DeepTutor Question",
        fields=[{"name": "Prompt"}, {"name": "Solution"}],
        templates=[
            {
                "name": "Question",
                "qfmt": "{{Prompt}}",
                "afmt": '{{FrontSide}}<hr id="answer">{{Solution}}',
            }
        ],
        css=".card{font:18px/1.5 sans-serif;text-align:left;}img{max-width:100%;height:auto;}",
    )
    title = "DeepTutor" + ("::" + name if name else "")
    deck = genanki.Deck(
        1_000_000_000 + int(hashlib.sha256(title.encode()).hexdigest()[:7], 16), title
    )
    for row in rows:
        stem = html(_prompt(row))
        for i, part in enumerate(row["parts"] or [row], 1):
            front = stem + (f"<b>({i})</b>" + html(_prompt(part)) if row["parts"] else "")
            deck.add_note(
                genanki.Note(
                    model=model,
                    fields=[front, html(_solution(part, zh))],
                    guid=genanki.guid_for("DeepTutor", str(row["id"]), str(i), front),
                )
            )
    # Keep the question database and all embedded media in memory.
    now = time.time()
    with closing(sqlite3.connect(":memory:")) as db:
        genanki.Package(deck).write_to_db(db.cursor(), now, itertools.count(int(now * 1000)))
        db.commit()
        out.writestr("collection.anki2", db.serialize())
    out.writestr("media", json.dumps(dict(enumerate(figures.assets))))
    for i, data in enumerate(figures.assets.values()):
        out.writestr(str(i), data)


def export_selected_package(
    db_path: Path, items: list[tuple[int, float | None]], format: str, name: str = "", language: str = "en"
) -> bytes:
    rows = _rows(db_path, items)
    figures = Figures(db_path)
    data = BytesIO()
    zh = language == "zh"
    try:
        with ZipFile(data, "w", compression=ZIP_DEFLATED) as out:
            if format == "anki":
                _anki(rows, name, zh, figures, out)
            else:
                render, ext = {"word": (_word, "docx"), "latex": (_latex, "tex")}[format]
                for label in ("worksheet", "solutions"):
                    blocks = _paper(rows, name, zh, label == "solutions")
                    out.writestr(f"{label}.{ext}", render(blocks, figures))
                if format == "latex":
                    for key, image in figures.assets.items():
                        out.writestr("figures/" + key, image)
    except ImportError as exc:
        raise ExportUnavailable(
            "Install the updated questions module dependencies to enable this export"
        ) from exc
    return data.getvalue()


def _csv_row(item: dict) -> dict:
    # Keep ordinary A-J choices editable in the existing spreadsheet template.
    row = dict(item)
    options = row.pop("options")
    if options.keys() <= set(_LETTERS):
        row.update(options)
    else:
        row["options"] = json.dumps(options, ensure_ascii=False)
    tags = row["tags"]
    row["tags"] = (
        json.dumps(tags, ensure_ascii=False)
        if any(re.search(r"[,;，；]", tag) for tag in tags)
        else ",".join(tags)
    )
    guarded = []
    for key, value in row.items():
        if isinstance(value, str) and (
            value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))
        ):
            row[key] = "'" + value
            guarded.append(key.lower())
    row["escaped_fields"] = " ".join(guarded)
    return row


def _card(entry_id: int, item: dict) -> dict:
    options = [f"{key}. {value}" for key, value in item["options"].items()]
    answer = item["correct_answer"]
    keys = [key.strip() for key in answer.split(",")]
    if all(key in item["options"] for key in keys):
        answer = "\n".join(f"{key}. {item['options'][key]}" for key in keys)
    identity = f"question:{item['created_at']}:{entry_id}"
    return {
        "front": "\n".join([item["question"], *options]),
        "back": "\n\n".join(filter(None, [answer, item["explanation"]])),
        "page_title": "Question Bank",
        "card_id": hashlib.sha256(identity.encode()).hexdigest()[:20],
        "tags": item["tags"],
    }


def export_bank_stream(rows: Iterable[dict], format: ExportFormat) -> SpooledTemporaryFile[bytes]:
    """Finish the database read before waiting on a slow client, spilling large banks to disk."""
    stream = SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b")
    try:
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=_COLUMNS)
        if format == "csv":
            writer.writeheader()
            stream.write(buffer.getvalue().encode("utf-8-sig"))
        elif format == "json":
            stream.write(b"[")
        else:
            stream.write(("\n".join(ANKI_HEADERS) + "\n").encode())
        count = 0
        for entry in rows:
            item = dict(entry)
            entry_id = item.pop("id")
            item["answer_pending"] = not bool(item["correct_answer"])
            if format == "csv":
                buffer.seek(0)
                buffer.truncate()
                writer.writerow(_csv_row(item))
                stream.write(buffer.getvalue().encode())
            elif format == "json":
                if count:
                    stream.write(b",")
                stream.write(json.dumps(item, ensure_ascii=False).encode())
            else:
                stream.write((anki_row(_card(entry_id, item)) + "\n").encode())
            count += 1
        if not count:
            raise LookupError("No matching questions to export")
        if format == "json":
            stream.write(b"]\n")
        stream.seek(0)
        return stream
    except Exception:
        stream.close()
        raise


def export_questions(first: Any, *args: Any, **kwargs: Any) -> Any:
    if isinstance(first, Path):
        return export_selected_package(first, *args, **kwargs)
    return export_bank_stream(first, *args, **kwargs)
