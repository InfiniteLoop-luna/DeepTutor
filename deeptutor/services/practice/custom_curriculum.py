"""Custom curriculum trees: declarative specs, file uploads, and KB TOC extraction.

Preserves stable hierarchical IDs (``{subject_id}-{vol}``, ``{vol_id}-{chap}``,
``{chap_id}.{sec}``) across edits, reorderings, uploads, and KB regenerations so
assigned ``notebook_entries.textbook_section_id`` references and MasteryPath
links stay intact.
"""

from __future__ import annotations

from contextlib import contextmanager
import csv
from hashlib import sha1
import io
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal
from unicodedata import normalize

from .curriculum import Chapter, CurriculumSubject, Section, Volume

_LOG = logging.getLogger(__name__)

CurriculumSourceKind = Literal["declarative", "upload", "knowledge_base"]

_SUBJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
_RESERVED_SUBJECT_IDS = frozenset({"math", "unassigned", "all"})
_EXPLICIT_ID_SUFFIX_RE = re.compile(
    r"\s*(?:\{#([A-Za-z0-9_.-]{1,80})\}|\[id:([A-Za-z0-9_.-]{1,80})\])\s*$"
)
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_NUMBERED_LINE_RE = re.compile(
    r"^(?:§\s*)?(?P<num>\d+(?:\.\d+)*)(?:[.)、．:：]|\s+)\s*(?P<title>.+?)\s*$"
)
_CN_CHAPTER_RE = re.compile(
    r"^第\s*(?P<cn>[一二三四五六七八九十百零〇\d]+)\s*(?P<unit>[章篇单元讲部分])\s*[:：、.．\s]*\s*(?P<title>.*)\s*$"
)
_EN_CHAPTER_RE = re.compile(
    r"^(?:chapter|unit|part|module|lesson)\s+(?P<num>\d+)\s*[:：.\-–—\s]*\s*(?P<title>.*)\s*$",
    re.IGNORECASE,
)
_CN_SECTION_RE = re.compile(
    r"^第\s*(?P<cn>[一二三四五六七八九十百零〇\d]+)\s*[节课]\s*[:：、.．\s]*\s*(?P<title>.*)\s*$"
)
_CN_VOLUME_RE = re.compile(
    r"^第\s*(?P<cn>[一二三四五六七八九十百零〇\d]+)\s*[册卷]\s*[:：、.．\s]*\s*(?P<title>.*)\s*$"
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def initialize_custom_curricula(conn: sqlite3.Connection) -> None:
    """Ensure custom curriculum and MasteryPath sync tables exist."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS practice_custom_curricula (
            subject_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            edition TEXT NOT NULL DEFAULT '',
            kb_ref TEXT NOT NULL DEFAULT '',
            source_kind TEXT NOT NULL DEFAULT 'declarative',
            spec_text TEXT NOT NULL DEFAULT '',
            volumes_json TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS practice_mastery_sync (
            entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
            path_id TEXT NOT NULL,
            knowledge_point_id TEXT NOT NULL,
            sync_kind TEXT NOT NULL,
            gate_token TEXT NOT NULL,
            applied_at REAL NOT NULL,
            PRIMARY KEY (entry_id, path_id, knowledge_point_id, sync_kind)
        );
        """
    )


def _current_notebook_db_path() -> Path | None:
    """Resolve the active account/workspace notebook SQLite path without side effects."""
    try:
        from deeptutor.services.session import get_sqlite_session_store

        return Path(get_sqlite_session_store().db_path)
    except Exception:
        return None


@contextmanager
def _connect_db(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            initialize_custom_curricula(conn)
            yield conn
    finally:
        conn.close()


def _parse_cn_int(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total = 0
    current = 0
    for ch in text:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    total += current
    return total if total > 0 else None


def _norm_title(value: str) -> str:
    return re.sub(r"[\W_]+", "", normalize("NFKC", str(value or "")).casefold())


def _short_hash(seed: str, length: int = 6) -> str:
    return sha1(seed.encode("utf-8"), usedforsecurity=False).hexdigest()[:length]


def _ascii_token(value: str, fallback_seed: str, *, allow_dot: bool = False) -> str:
    pattern = r"[^a-z0-9_.]+" if allow_dot else r"[^a-z0-9_]+"
    cleaned = re.sub(pattern, "_", normalize("NFKC", value).casefold()).strip("_.")
    cleaned = re.sub(r"_+", "_", cleaned)
    if allow_dot:
        cleaned = re.sub(r"\.+", ".", cleaned)
    if cleaned and re.match(r"^[a-z0-9]", cleaned):
        return cleaned[:28].rstrip("_.")
    return f"n{_short_hash(fallback_seed)}"


def derive_subject_id(title: str, explicit_id: str = "") -> str:
    """Validate an explicit ``subject_id`` or derive a deterministic slug from ``title``."""
    raw = str(explicit_id or "").strip().lower()
    if raw:
        if raw in _RESERVED_SUBJECT_IDS:
            raise ValueError(f"Subject ID {raw!r} is reserved; choose a distinct ID")
        if not _SUBJECT_ID_RE.match(raw):
            raise ValueError(
                "Subject ID must start with a lowercase letter and use only a-z, 0-9, or '-'"
            )
        return raw

    ascii_slug = re.sub(r"[^a-z0-9]+", "-", normalize("NFKC", title).casefold()).strip("-")
    if ascii_slug and ascii_slug[0].isalpha() and len(ascii_slug) >= 2:
        candidate = ascii_slug[:40].rstrip("-")
        if candidate not in _RESERVED_SUBJECT_IDS:
            return candidate
    if ascii_slug and ascii_slug[0].isdigit():
        candidate = f"course-{ascii_slug[:32]}".rstrip("-")
        if candidate not in _RESERVED_SUBJECT_IDS:
            return candidate
    return f"course-{_short_hash(title or 'curriculum', 8)}"


def _extract_explicit_id(text: str) -> tuple[str, str]:
    match = _EXPLICIT_ID_SUFFIX_RE.search(text)
    if not match:
        return text.strip(), ""
    explicit = (match.group(1) or match.group(2) or "").strip().lower()
    return text[: match.start()].strip(), explicit


def _split_heading_number(text: str) -> tuple[str, str, int | None]:
    """Return ``(number, clean_title, inferred_level)``.

    ``inferred_level`` is ``0`` for volume, ``1`` for chapter, ``2`` for section,
    or ``None`` when unnumbered.
    """
    clean = text.strip()
    m_vol = _CN_VOLUME_RE.match(clean)
    if m_vol:
        num = _parse_cn_int(m_vol["cn"])
        title = m_vol["title"].strip() or clean
        return (str(num or m_vol["cn"]), title, 0)

    m_num = _NUMBERED_LINE_RE.match(clean)
    if m_num:
        number = m_num["num"]
        title = m_num["title"].strip()
        return (number, title, 2 if "." in number else 1)

    m_cn_chap = _CN_CHAPTER_RE.match(clean)
    if m_cn_chap:
        num = _parse_cn_int(m_cn_chap["cn"])
        num_str = str(num) if num is not None else m_cn_chap["cn"]
        title = m_cn_chap["title"].strip() or f"第{m_cn_chap['cn']}{m_cn_chap['unit']}"
        return (num_str, title, 1)

    m_en_chap = _EN_CHAPTER_RE.match(clean)
    if m_en_chap:
        num_str = m_en_chap["num"]
        title = m_en_chap["title"].strip() or f"Chapter {num_str}"
        return (num_str, title, 1)

    m_cn_sec = _CN_SECTION_RE.match(clean)
    if m_cn_sec:
        num = _parse_cn_int(m_cn_sec["cn"])
        num_str = str(num) if num is not None else m_cn_sec["cn"]
        title = m_cn_sec["title"].strip() or f"第{m_cn_sec['cn']}节"
        return (num_str, title, 2)

    return ("", clean, None)


def parse_declarative_outline(
    spec_text: str,
    *,
    default_volume_title: str = "默认分册",
) -> list[dict[str, Any]]:
    """Parse declarative text (JSON, Markdown headings, or numbered outline) into raw volume dicts."""
    stripped = str(spec_text or "").strip()
    if not stripped:
        raise ValueError("Curriculum specification cannot be empty")

    if stripped[0] in ("{", "["):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid curriculum JSON: {exc.msg}") from exc
        return _normalize_raw_json_volumes(parsed, default_volume_title=default_volume_title)

    lines = stripped.splitlines()
    has_atx_h1 = False
    has_atx_h2 = False
    in_fence = False
    for raw_line in lines:
        if _FENCE_RE.match(raw_line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m_atx = _ATX_HEADING_RE.match(raw_line.strip())
        if m_atx:
            depth = len(m_atx.group(1))
            if depth == 1:
                has_atx_h1 = True
            elif depth == 2:
                has_atx_h2 = True

    volumes: list[dict[str, Any]] = []
    current_volume: dict[str, Any] | None = None
    current_chapter: dict[str, Any] | None = None
    in_fence = False

    def ensure_volume() -> dict[str, Any]:
        nonlocal current_volume
        if current_volume is None:
            current_volume = {
                "id": "",
                "title": default_volume_title,
                "chapters": [],
            }
            volumes.append(current_volume)
        return current_volume

    def add_chapter(number: str, title: str, explicit_id: str = "") -> dict[str, Any]:
        nonlocal current_chapter
        vol = ensure_volume()
        chap_num = number or str(len(vol["chapters"]) + 1)
        current_chapter = {
            "id": explicit_id,
            "number": chap_num,
            "title": title,
            "sections": [],
        }
        vol["chapters"].append(current_chapter)
        return current_chapter

    def add_section(number: str, title: str, explicit_id: str = "") -> None:
        nonlocal current_chapter
        if current_chapter is None:
            chap_prefix = number.partition(".")[0] if "." in number else "1"
            add_chapter(chap_prefix, default_volume_title)
        assert current_chapter is not None
        if not number:
            sec_idx = len(current_chapter["sections"]) + 1
            sec_num = f"{current_chapter['number']}.{sec_idx}"
        elif "." not in number:
            sec_num = f"{current_chapter['number']}.{number}"
        else:
            sec_num = number
        current_chapter["sections"].append(
            {
                "id": explicit_id,
                "number": sec_num,
                "title": title,
            }
        )

    for raw_line in lines:
        if _FENCE_RE.match(raw_line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = raw_line.strip()
        if not line or line.startswith("//"):
            continue
        # Strip leading markdown list bullet if present.
        if line.startswith(("- ", "* ", "+ ")):
            line = line[2:].strip()
        if not line:
            continue

        m_atx = _ATX_HEADING_RE.match(line)
        if m_atx:
            depth = len(m_atx.group(1))
            body, explicit_id = _extract_explicit_id(m_atx.group(2))
            number, clean_title, inferred = _split_heading_number(body)
            if not clean_title:
                continue
            if depth == 1 and (has_atx_h2 or inferred == 0):
                current_volume = {
                    "id": explicit_id,
                    "title": clean_title if inferred != 0 else body,
                    "chapters": [],
                }
                volumes.append(current_volume)
                current_chapter = None
            elif (depth == 1 and not has_atx_h2) or (depth == 2 and has_atx_h1):
                if inferred == 2 and current_chapter is not None:
                    add_section(number, clean_title, explicit_id)
                else:
                    add_chapter(number, clean_title, explicit_id)
            elif depth == 2 and not has_atx_h1:
                if inferred == 2 and current_chapter is not None:
                    add_section(number, clean_title, explicit_id)
                else:
                    add_chapter(number, clean_title, explicit_id)
            else:
                add_section(number, clean_title, explicit_id)
            continue

        if line.startswith("[") and line.endswith("]") and len(line) > 2:
            vol_body, explicit_id = _extract_explicit_id(line[1:-1].strip())
            if vol_body:
                current_volume = {
                    "id": explicit_id,
                    "title": vol_body,
                    "chapters": [],
                }
                volumes.append(current_volume)
                current_chapter = None
                continue

        body, explicit_id = _extract_explicit_id(line)
        number, clean_title, inferred = _split_heading_number(body)
        if not clean_title:
            continue
        if inferred == 0:
            current_volume = {
                "id": explicit_id,
                "title": body,
                "chapters": [],
            }
            volumes.append(current_volume)
            current_chapter = None
        elif inferred == 2:
            if "." in number:
                chap_prefix = number.partition(".")[0]
                vol = ensure_volume()
                matching_chap = next(
                    (c for c in vol["chapters"] if str(c["number"]) == chap_prefix),
                    None,
                )
                if matching_chap is not None:
                    current_chapter = matching_chap
            add_section(number, clean_title, explicit_id)
        elif inferred == 1:
            add_chapter(number, clean_title, explicit_id)
        else:
            # Indented unnumbered line under a chapter becomes a section; top-level becomes a chapter.
            if raw_line[:1].isspace() and current_chapter is not None:
                add_section("", clean_title, explicit_id)
            else:
                add_chapter("", clean_title, explicit_id)

    volumes = [vol for vol in volumes if vol.get("chapters")]
    if not volumes:
        raise ValueError("No valid chapters found in curriculum specification")
    return volumes


def _normalize_raw_json_volumes(
    payload: Any,
    *,
    default_volume_title: str,
) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        if "volumes" in payload and isinstance(payload["volumes"], list):
            raw_volumes = payload["volumes"]
        elif "chapters" in payload and isinstance(payload["chapters"], list):
            raw_volumes = [
                {
                    "id": str(payload.get("volume_id") or ""),
                    "title": str(
                        payload.get("volume_title")
                        or payload.get("edition")
                        or payload.get("title")
                        or default_volume_title
                    ),
                    "chapters": payload["chapters"],
                }
            ]
        else:
            raise ValueError("JSON curriculum object must contain 'volumes' or 'chapters'")
    elif isinstance(payload, list):
        if payload and isinstance(payload[0], dict) and "chapters" in payload[0]:
            raw_volumes = payload
        else:
            raw_volumes = [{"id": "", "title": default_volume_title, "chapters": payload}]
    else:
        raise ValueError("Curriculum JSON must be an object or array")

    volumes: list[dict[str, Any]] = []
    for v_idx, raw_vol in enumerate(raw_volumes, 1):
        if not isinstance(raw_vol, dict):
            continue
        vol_title = str(raw_vol.get("title") or default_volume_title).strip() or f"Volume {v_idx}"
        raw_chapters = raw_vol.get("chapters")
        if not isinstance(raw_chapters, list) or not raw_chapters:
            continue
        chapters: list[dict[str, Any]] = []
        for c_idx, raw_chap in enumerate(raw_chapters, 1):
            if not isinstance(raw_chap, dict):
                continue
            chap_title = str(raw_chap.get("title") or raw_chap.get("name") or "").strip()
            if not chap_title:
                continue
            chap_num = str(raw_chap.get("number") or c_idx).strip() or str(c_idx)
            raw_sections = raw_chap.get("sections") or []
            sections: list[dict[str, Any]] = []
            if isinstance(raw_sections, list):
                for s_idx, raw_sec in enumerate(raw_sections, 1):
                    if isinstance(raw_sec, str):
                        num, clean_t, _ = _split_heading_number(raw_sec)
                        sec_title = clean_t
                        sec_num = num or f"{chap_num}.{s_idx}"
                        sec_id = ""
                    elif isinstance(raw_sec, dict):
                        sec_title = str(raw_sec.get("title") or raw_sec.get("name") or "").strip()
                        sec_num = str(raw_sec.get("number") or f"{chap_num}.{s_idx}").strip()
                        sec_id = str(raw_sec.get("id") or "").strip().lower()
                    else:
                        continue
                    if not sec_title:
                        continue
                    if "." not in sec_num:
                        sec_num = f"{chap_num}.{sec_num}"
                    sections.append({"id": sec_id, "number": sec_num, "title": sec_title})
            chapters.append(
                {
                    "id": str(raw_chap.get("id") or "").strip().lower(),
                    "number": chap_num,
                    "title": chap_title,
                    "sections": sections,
                }
            )
        if chapters:
            volumes.append(
                {
                    "id": str(raw_vol.get("id") or "").strip().lower(),
                    "title": vol_title,
                    "chapters": chapters,
                }
            )
    if not volumes:
        raise ValueError("No valid chapters found in JSON curriculum")
    return volumes


def parse_uploaded_curriculum_bytes(
    filename: str,
    raw_bytes: bytes,
    *,
    default_volume_title: str = "默认分册",
) -> tuple[dict[str, str], list[dict[str, Any]], str]:
    """Parse an uploaded ``.json``, ``.md``, ``.txt``, ``.csv``, or ``.tsv`` curriculum file.

    Returns ``(inferred_meta, raw_volumes, spec_text)``.
    """
    if len(raw_bytes) > 2 * 1024 * 1024:
        raise ValueError("Uploaded curriculum file exceeds 2 MB limit")
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode curriculum file as UTF-8 or GB18030")

    lower_name = (filename or "curriculum.txt").strip().lower()
    stem = Path(filename or "curriculum").stem.strip() or "Custom Course"
    meta: dict[str, str] = {"title": stem}

    if lower_name.endswith(".json"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid curriculum JSON: {exc.msg}") from exc
        if isinstance(parsed, dict):
            if parsed.get("id"):
                meta["subject_id"] = str(parsed["id"]).strip()
            if parsed.get("subject_id"):
                meta["subject_id"] = str(parsed["subject_id"]).strip()
            if parsed.get("title"):
                meta["title"] = str(parsed["title"]).strip()
            if parsed.get("edition"):
                meta["edition"] = str(parsed["edition"]).strip()
            if parsed.get("kb_ref"):
                meta["kb_ref"] = str(parsed["kb_ref"]).strip()
        raw_vols = _normalize_raw_json_volumes(
            parsed, default_volume_title=meta.get("edition") or meta["title"] or default_volume_title
        )
        return meta, raw_vols, render_volumes_as_outline(raw_vols)

    if lower_name.endswith((".csv", ".tsv")):
        delimiter = "\t" if lower_name.endswith(".tsv") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        if not reader.fieldnames:
            raise ValueError("CSV/TSV curriculum file has no header row")
        vol_map: dict[str, dict[str, Any]] = {}
        chap_map: dict[tuple[str, str], dict[str, Any]] = {}
        for row in reader:
            norm_row = {
                str(k or "").strip().lower(): str(v or "").strip()
                for k, v in row.items()
                if k is not None
            }
            vol_title = (
                norm_row.get("volume")
                or norm_row.get("分册")
                or norm_row.get("册")
                or default_volume_title
            )
            chap_title = (
                norm_row.get("chapter")
                or norm_row.get("chapter_title")
                or norm_row.get("章")
                or norm_row.get("章标题")
            )
            if not chap_title:
                continue
            chap_num = (
                norm_row.get("chapter_number")
                or norm_row.get("章号")
                or ""
            )
            vol = vol_map.get(vol_title)
            if vol is None:
                vol = {
                    "id": norm_row.get("volume_id", "").lower(),
                    "title": vol_title,
                    "chapters": [],
                }
                vol_map[vol_title] = vol
            chap_key = (vol_title, chap_num or chap_title)
            chap = chap_map.get(chap_key)
            if chap is None:
                chap = {
                    "id": norm_row.get("chapter_id", "").lower(),
                    "number": chap_num or str(len(vol["chapters"]) + 1),
                    "title": chap_title,
                    "sections": [],
                }
                vol["chapters"].append(chap)
                chap_map[chap_key] = chap
            sec_title = (
                norm_row.get("section")
                or norm_row.get("section_title")
                or norm_row.get("节")
                or norm_row.get("节标题")
            )
            if sec_title:
                sec_num = (
                    norm_row.get("section_number")
                    or norm_row.get("节号")
                    or f"{chap['number']}.{len(chap['sections']) + 1}"
                )
                if "." not in sec_num:
                    sec_num = f"{chap['number']}.{sec_num}"
                chap["sections"].append(
                    {
                        "id": norm_row.get("section_id", "").lower(),
                        "number": sec_num,
                        "title": sec_title,
                    }
                )
        raw_vols = [v for v in vol_map.values() if v["chapters"]]
        if not raw_vols:
            raise ValueError("No valid chapters found in CSV/TSV curriculum file")
        return meta, raw_vols, render_volumes_as_outline(raw_vols)

    raw_vols = parse_declarative_outline(text, default_volume_title=meta["title"] or default_volume_title)
    return meta, raw_vols, text.strip()


def render_volumes_as_outline(volumes: list[dict[str, Any]] | tuple[Volume, ...]) -> str:
    """Render volumes/chapters/sections into human-editable declarative Markdown."""
    blocks: list[str] = []
    multi_vol = len(volumes) > 1
    for vol in volumes:
        vol_title = vol.title if isinstance(vol, Volume) else str(vol.get("title") or "")
        chapters = vol.chapters if isinstance(vol, Volume) else vol.get("chapters") or []
        lines: list[str] = []
        if multi_vol and vol_title:
            lines.append(f"# {vol_title}")
        for chap in chapters:
            c_num = chap.number if isinstance(chap, Chapter) else str(chap.get("number") or "")
            c_title = chap.title if isinstance(chap, Chapter) else str(chap.get("title") or "")
            lines.append(f"{c_num} {c_title}".strip())
            sections = chap.sections if isinstance(chap, Chapter) else chap.get("sections") or []
            for sec in sections:
                s_num = sec.number if isinstance(sec, Section) else str(sec.get("number") or "")
                s_title = sec.title if isinstance(sec, Section) else str(sec.get("title") or "")
                lines.append(f"{s_num} {s_title}".strip())
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def stabilize_volumes(
    subject_id: str,
    raw_volumes: list[dict[str, Any]],
    *,
    previous_volumes: tuple[Volume, ...] = (),
    historical_section_ids: set[str] | None = None,
) -> tuple[Volume, ...]:
    """Assign hierarchical, prefix-safe IDs while preserving existing IDs across edits.

    Hierarchy guarantee:
    * Volume ID: ``{subject_id}-{vol_token}`` (no dots; single ``-`` after ``subject_id``)
    * Chapter ID: ``{volume_id}-{chap_token}`` (no dots)
    * Section ID: ``{chapter_id}.{sec_token}`` (always begins with ``{chapter_id}.``)
    """
    historical = set(historical_section_ids or ())
    used_vol_ids: set[str] = set()
    used_node_ids: set[str] = set()

    prev_vols = list(previous_volumes)
    prev_vol_by_id = {v.id: v for v in prev_vols}
    prev_vol_by_title: dict[str, list[Volume]] = {}
    for pv in prev_vols:
        prev_vol_by_title.setdefault(_norm_title(pv.title), []).append(pv)

    # First match volumes to previous volumes so existing volume prefixes stay intact.
    matched_prev_vols: list[Volume | None] = [None] * len(raw_volumes)
    claimed_prev_vol_ids: set[str] = set()

    for idx, rvol in enumerate(raw_volumes):
        explicit_vid = str(rvol.get("id") or "").strip().lower()
        if explicit_vid:
            candidate = (
                explicit_vid
                if explicit_vid.startswith(f"{subject_id}-")
                else f"{subject_id}-{_ascii_token(explicit_vid, explicit_vid)}"
            )
            if candidate in prev_vol_by_id and candidate not in claimed_prev_vol_ids:
                matched_prev_vols[idx] = prev_vol_by_id[candidate]
                claimed_prev_vol_ids.add(candidate)

    for idx, rvol in enumerate(raw_volumes):
        if matched_prev_vols[idx] is not None:
            continue
        key = _norm_title(rvol.get("title") or "")
        candidates = [
            pv for pv in prev_vol_by_title.get(key, ()) if pv.id not in claimed_prev_vol_ids
        ]
        if len(candidates) == 1:
            matched_prev_vols[idx] = candidates[0]
            claimed_prev_vol_ids.add(candidates[0].id)

    if len(raw_volumes) == 1 and len(prev_vols) == 1 and matched_prev_vols[0] is None:
        matched_prev_vols[0] = prev_vols[0]
        claimed_prev_vol_ids.add(prev_vols[0].id)

    built_volumes: list[Volume] = []
    for v_idx, rvol in enumerate(raw_volumes, 1):
        prev_vol = matched_prev_vols[v_idx - 1]
        vol_title = str(rvol.get("title") or f"Volume {v_idx}").strip()[:120]
        explicit_vid = str(rvol.get("id") or "").strip().lower()

        if prev_vol is not None:
            vol_id = prev_vol.id
        elif explicit_vid:
            tail = (
                explicit_vid[len(subject_id) + 1 :]
                if explicit_vid.startswith(f"{subject_id}-")
                else explicit_vid
            )
            token = _ascii_token(tail, f"{subject_id}:vol:{vol_title}:{v_idx}")
            vol_id = f"{subject_id}-{token}"
        else:
            vol_id = f"{subject_id}-v{v_idx}"

        if vol_id in used_vol_ids:
            vol_id = f"{subject_id}-v{v_idx}_{_short_hash(f'{vol_title}:{v_idx}', 4)}"
        used_vol_ids.add(vol_id)
        used_node_ids.add(vol_id)

        raw_chapters = rvol.get("chapters") or []
        built_chapters = _stabilize_chapters(
            vol_id=vol_id,
            raw_chapters=raw_chapters,
            prev_chapters=prev_vol.chapters if prev_vol is not None else (),
            historical_ids=historical,
            used_node_ids=used_node_ids,
        )
        built_volumes.append(Volume(vol_id, vol_title, built_chapters))

    return tuple(built_volumes)


def _valid_chapter_id(vol_id: str, candidate: str) -> str:
    if not candidate:
        return ""
    prefix = f"{vol_id}-"
    tail = candidate[len(prefix) :] if candidate.startswith(prefix) else candidate
    tail = tail.replace(".", "_").replace("-", "_")
    token = _ascii_token(tail, candidate)
    return f"{vol_id}-{token}"


def _valid_section_id(chap_id: str, candidate: str) -> str:
    if not candidate:
        return ""
    prefix = f"{chap_id}."
    if candidate.startswith(prefix):
        tail = candidate[len(prefix) :]
    elif "-" in candidate and "." in candidate:
        tail = candidate.partition(".")[2]
    else:
        tail = candidate
    token = _ascii_token(tail, candidate, allow_dot=True)
    return f"{chap_id}.{token}"


def _stabilize_chapters(
    *,
    vol_id: str,
    raw_chapters: list[dict[str, Any]],
    prev_chapters: tuple[Chapter, ...],
    historical_ids: set[str],
    used_node_ids: set[str],
) -> tuple[Chapter, ...]:
    prev_by_id = {c.id: c for c in prev_chapters}
    prev_by_title: dict[str, list[Chapter]] = {}
    prev_by_num: dict[str, Chapter] = {}
    for pc in prev_chapters:
        prev_by_title.setdefault(_norm_title(pc.title), []).append(pc)
        prev_by_num.setdefault(str(pc.number).strip(), pc)

    matched_prev: list[Chapter | None] = [None] * len(raw_chapters)
    claimed_prev_ids: set[str] = set()

    # Pass 1: explicit ID match.
    for idx, rchap in enumerate(raw_chapters):
        explicit_cid = _valid_chapter_id(vol_id, str(rchap.get("id") or "").strip().lower())
        if explicit_cid and explicit_cid in prev_by_id and explicit_cid not in claimed_prev_ids:
            matched_prev[idx] = prev_by_id[explicit_cid]
            claimed_prev_ids.add(explicit_cid)

    # Pass 2: exact normalized title match (survives chapter insertions and renumbering).
    for idx, rchap in enumerate(raw_chapters):
        if matched_prev[idx] is not None:
            continue
        tkey = _norm_title(rchap.get("title") or "")
        if not tkey:
            continue
        candidates = [c for c in prev_by_title.get(tkey, ()) if c.id not in claimed_prev_ids]
        if len(candidates) == 1:
            matched_prev[idx] = candidates[0]
            claimed_prev_ids.add(candidates[0].id)

    # Pass 3: same chapter number match (survives title typo edits).
    for idx, rchap in enumerate(raw_chapters):
        if matched_prev[idx] is not None:
            continue
        cnum = str(rchap.get("number") or "").strip()
        pc = prev_by_num.get(cnum)
        if pc is not None and pc.id not in claimed_prev_ids:
            matched_prev[idx] = pc
            claimed_prev_ids.add(pc.id)

    # Reserve all IDs belonging to matched previous chapters so new chapters never steal them.
    reserved_chap_ids = {pc.id for pc in matched_prev if pc is not None} | {
        hid for hid in historical_ids if hid.startswith(f"{vol_id}-") and "." not in hid
    }

    chapters_out: list[Chapter] = []
    for idx, rchap in enumerate(raw_chapters, 1):
        prev_chap = matched_prev[idx - 1]
        chap_num = str(rchap.get("number") or idx).strip()[:24] or str(idx)
        chap_title = str(rchap.get("title") or f"Chapter {chap_num}").strip()[:160]
        explicit_cid = _valid_chapter_id(vol_id, str(rchap.get("id") or "").strip().lower())

        if prev_chap is not None:
            chap_id = prev_chap.id
        elif explicit_cid and explicit_cid not in used_node_ids and explicit_cid not in reserved_chap_ids:
            chap_id = explicit_cid
        else:
            num_token = _ascii_token(chap_num.replace(".", "_"), f"{vol_id}:{chap_title}:{idx}")
            candidate = f"{vol_id}-{num_token}"
            if candidate in used_node_ids or candidate in reserved_chap_ids:
                candidate = f"{vol_id}-c{_short_hash(f'{chap_title}:{chap_num}:{idx}', 6)}"
            while candidate in used_node_ids:
                candidate = f"{candidate}_{idx}"
            chap_id = candidate

        used_node_ids.add(chap_id)
        sections_out = _stabilize_sections(
            chap_id=chap_id,
            chap_num=chap_num,
            raw_sections=rchap.get("sections") or [],
            prev_sections=prev_chap.sections if prev_chap is not None else (),
            historical_ids=historical_ids,
            used_node_ids=used_node_ids,
        )
        chapters_out.append(Chapter(chap_id, chap_num, chap_title, sections_out))

    return tuple(chapters_out)


def _local_section_suffix(chap_num: str, sec_num: str, fallback_index: int) -> str:
    clean = sec_num.strip()
    prefix = f"{chap_num}."
    if clean.startswith(prefix) and clean[len(prefix) :]:
        return clean[len(prefix) :]
    if "." in clean:
        return clean.partition(".")[2]
    return clean or str(fallback_index)


def _stabilize_sections(
    *,
    chap_id: str,
    chap_num: str,
    raw_sections: list[dict[str, Any]],
    prev_sections: tuple[Section, ...],
    historical_ids: set[str],
    used_node_ids: set[str],
) -> tuple[Section, ...]:
    prev_by_id = {s.id: s for s in prev_sections}
    prev_by_title: dict[str, list[Section]] = {}
    prev_by_suffix: dict[str, Section] = {}
    for idx_p, ps in enumerate(prev_sections, 1):
        prev_by_title.setdefault(_norm_title(ps.title), []).append(ps)
        suffix = ps.id[len(chap_id) + 1 :] if ps.id.startswith(f"{chap_id}.") else str(idx_p)
        prev_by_suffix.setdefault(suffix, ps)

    matched_prev: list[Section | None] = [None] * len(raw_sections)
    claimed_prev_ids: set[str] = set()

    for idx, rsec in enumerate(raw_sections):
        explicit_sid = _valid_section_id(chap_id, str(rsec.get("id") or "").strip().lower())
        if explicit_sid and explicit_sid in prev_by_id and explicit_sid not in claimed_prev_ids:
            matched_prev[idx] = prev_by_id[explicit_sid]
            claimed_prev_ids.add(explicit_sid)

    for idx, rsec in enumerate(raw_sections):
        if matched_prev[idx] is not None:
            continue
        tkey = _norm_title(rsec.get("title") or "")
        if not tkey:
            continue
        candidates = [s for s in prev_by_title.get(tkey, ()) if s.id not in claimed_prev_ids]
        if len(candidates) == 1:
            matched_prev[idx] = candidates[0]
            claimed_prev_ids.add(candidates[0].id)

    for idx, rsec in enumerate(raw_sections, 1):
        if matched_prev[idx - 1] is not None:
            continue
        raw_num = str(rsec.get("number") or f"{chap_num}.{idx}").strip()
        suffix = _ascii_token(
            _local_section_suffix(chap_num, raw_num, idx),
            f"{chap_id}:{idx}",
            allow_dot=True,
        )
        ps = prev_by_suffix.get(suffix)
        if ps is not None and ps.id not in claimed_prev_ids:
            matched_prev[idx - 1] = ps
            claimed_prev_ids.add(ps.id)

    reserved_sec_ids = {ps.id for ps in matched_prev if ps is not None} | {
        hid for hid in historical_ids if hid.startswith(f"{chap_id}.")
    }

    sections_out: list[Section] = []
    for idx, rsec in enumerate(raw_sections, 1):
        prev_sec = matched_prev[idx - 1]
        sec_num = str(rsec.get("number") or f"{chap_num}.{idx}").strip()[:24] or f"{chap_num}.{idx}"
        sec_title = str(rsec.get("title") or f"Section {sec_num}").strip()[:160]
        explicit_sid = _valid_section_id(chap_id, str(rsec.get("id") or "").strip().lower())

        if prev_sec is not None:
            sec_id = prev_sec.id
        elif explicit_sid and explicit_sid not in used_node_ids and explicit_sid not in reserved_sec_ids:
            sec_id = explicit_sid
        else:
            suffix = _ascii_token(
                _local_section_suffix(chap_num, sec_num, idx),
                f"{chap_id}:{sec_title}:{idx}",
                allow_dot=True,
            )
            candidate = f"{chap_id}.{suffix}"
            if candidate in used_node_ids or candidate in reserved_sec_ids:
                candidate = f"{chap_id}.s{_short_hash(f'{sec_title}:{sec_num}:{idx}', 6)}"
            while candidate in used_node_ids:
                candidate = f"{candidate}_{idx}"
            sec_id = candidate

        used_node_ids.add(sec_id)
        sections_out.append(Section(sec_id, sec_num, sec_title))

    return tuple(sections_out)


def _serialize_volumes(volumes: tuple[Volume, ...]) -> str:
    return json.dumps(
        [
            {
                "id": vol.id,
                "title": vol.title,
                "chapters": [
                    {
                        "id": chap.id,
                        "number": chap.number,
                        "title": chap.title,
                        "sections": [
                            {"id": sec.id, "number": sec.number, "title": sec.title}
                            for sec in chap.sections
                        ],
                    }
                    for chap in vol.chapters
                ],
            }
            for vol in volumes
        ],
        ensure_ascii=False,
    )


def _deserialize_volumes(volumes_json: str) -> tuple[Volume, ...]:
    raw = json.loads(volumes_json or "[]")
    if not isinstance(raw, list):
        return ()
    out: list[Volume] = []
    for vol in raw:
        if not isinstance(vol, dict):
            continue
        chapters = tuple(
            Chapter(
                str(chap["id"]),
                str(chap.get("number") or ""),
                str(chap.get("title") or ""),
                tuple(
                    Section(
                        str(sec["id"]),
                        str(sec.get("number") or ""),
                        str(sec.get("title") or ""),
                    )
                    for sec in (chap.get("sections") or [])
                    if isinstance(sec, dict) and sec.get("id")
                ),
            )
            for chap in (vol.get("chapters") or [])
            if isinstance(chap, dict) and chap.get("id")
        )
        if chapters and vol.get("id"):
            out.append(Volume(str(vol["id"]), str(vol.get("title") or ""), chapters))
    return tuple(out)


def load_custom_curricula(db_path: Path | None = None) -> tuple[CurriculumSubject, ...]:
    """Load custom curriculum subjects stored in the current workspace DB."""
    target = db_path or _current_notebook_db_path()
    if target is None or not target.is_file():
        return ()
    conn = sqlite3.connect(target, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_custom_curricula'"
        ).fetchone()
        if not exists:
            return ()
        rows = conn.execute(
            """
            SELECT subject_id, title, edition, kb_ref, source_kind, spec_text, volumes_json, version
            FROM practice_custom_curricula
            ORDER BY created_at ASC, subject_id ASC
            """
        ).fetchall()
    except sqlite3.Error:
        _LOG.debug("Could not read practice_custom_curricula from %s", target, exc_info=True)
        return ()
    finally:
        conn.close()

    subjects: list[CurriculumSubject] = []
    for row in rows:
        try:
            volumes = _deserialize_volumes(row["volumes_json"])
        except (ValueError, TypeError):
            continue
        if not volumes:
            continue
        subjects.append(
            CurriculumSubject(
                row["edition"] or row["title"],
                volumes,
                row["subject_id"],
                row["title"],
                row["kb_ref"] or "",
                custom=True,
                source_kind=row["source_kind"] or "declarative",
                spec_text=row["spec_text"] or "",
                version=int(row["version"] or 1),
            )
        )
    return tuple(subjects)


def save_custom_curriculum(
    *,
    title: str,
    subject_id: str = "",
    edition: str = "",
    kb_ref: str = "",
    source_kind: CurriculumSourceKind = "declarative",
    spec_text: str = "",
    raw_volumes: list[dict[str, Any]] | None = None,
    db_path: Path | None = None,
) -> CurriculumSubject:
    """Create or update a custom curriculum tree while preserving stable chapter/section IDs."""
    clean_title = str(title or "").strip()[:120]
    if not clean_title:
        raise ValueError("Curriculum title is required")
    resolved_id = derive_subject_id(clean_title, subject_id)
    clean_edition = str(edition or "").strip()[:120] or clean_title
    clean_kb_ref = str(kb_ref or "").strip()[:300]

    parsed_volumes = (
        raw_volumes
        if raw_volumes is not None
        else parse_declarative_outline(spec_text, default_volume_title=clean_edition)
    )

    target = db_path or _current_notebook_db_path()
    if target is None:
        raise RuntimeError("Question notebook database path is unavailable")

    now = time.time()
    with _connect_db(target) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT volumes_json, version, created_at FROM practice_custom_curricula WHERE subject_id=?",
            (resolved_id,),
        ).fetchone()
        prev_volumes = _deserialize_volumes(existing["volumes_json"]) if existing else ()

        hist_rows = ()
        has_entries = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notebook_entries'"
        ).fetchone()
        if has_entries:
            hist_rows = conn.execute(
                "SELECT DISTINCT textbook_section_id FROM notebook_entries WHERE textbook_section_id LIKE ?",
                (f"{resolved_id}-%",),
            ).fetchall()
        historical_ids = {
            str(r[0]) for r in hist_rows if r[0] and isinstance(r[0], str)
        }

        stabilized = stabilize_volumes(
            resolved_id,
            parsed_volumes,
            previous_volumes=prev_volumes,
            historical_section_ids=historical_ids,
        )
        canonical_spec = (
            spec_text.strip()
            if spec_text.strip() and not spec_text.lstrip().startswith(("{", "["))
            else render_volumes_as_outline(stabilized)
        )
        next_version = (int(existing["version"]) + 1) if existing else 1
        created_at = float(existing["created_at"]) if existing else now

        conn.execute(
            """
            INSERT INTO practice_custom_curricula(
                subject_id, title, edition, kb_ref, source_kind, spec_text,
                volumes_json, version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(subject_id) DO UPDATE SET
                title = excluded.title,
                edition = excluded.edition,
                kb_ref = excluded.kb_ref,
                source_kind = excluded.source_kind,
                spec_text = excluded.spec_text,
                volumes_json = excluded.volumes_json,
                version = excluded.version,
                updated_at = excluded.updated_at
            """,
            (
                resolved_id,
                clean_title,
                clean_edition,
                clean_kb_ref,
                source_kind,
                canonical_spec,
                _serialize_volumes(stabilized),
                next_version,
                created_at,
                now,
            ),
        )

    return CurriculumSubject(
        clean_edition,
        stabilized,
        resolved_id,
        clean_title,
        clean_kb_ref,
        custom=True,
        source_kind=source_kind,
        spec_text=canonical_spec,
        version=next_version,
    )


def delete_custom_curriculum(subject_id: str, *, db_path: Path | None = None) -> bool:
    """Delete a custom curriculum tree. Assigned ``textbook_section_id`` strings remain untouched."""
    clean_id = str(subject_id or "").strip().lower()
    if clean_id in _RESERVED_SUBJECT_IDS:
        raise ValueError("Built-in curriculum cannot be deleted")
    target = db_path or _current_notebook_db_path()
    if target is None or not target.is_file():
        return False
    with _connect_db(target) as conn:
        cur = conn.execute(
            "DELETE FROM practice_custom_curricula WHERE subject_id=?",
            (clean_id,),
        )
        return cur.rowcount > 0


def _extract_markdown_chapters(doc_title: str, text: str) -> list[dict[str, Any]]:
    """Extract chapter/section headings from a Markdown or plain-text document."""
    headings: list[tuple[int, str]] = []
    in_fence = False
    for raw_line in text.splitlines():
        if _FENCE_RE.match(raw_line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = raw_line.strip()
        if not stripped:
            continue
        m_atx = _ATX_HEADING_RE.match(stripped)
        if m_atx:
            headings.append((len(m_atx.group(1)), m_atx.group(2).strip()))
            continue
        num, clean_t, inferred = _split_heading_number(stripped)
        if inferred in (1, 2) and len(stripped) <= 100 and clean_t:
            headings.append((2 if inferred == 1 else 3, f"{num} {clean_t}".strip()))

    if not headings:
        return []

    min_level = min(level for level, _ in headings)
    # Only skip a book heading. A single numbered chapter may have many sections.
    top = [title for level, title in headings if level == min_level]
    if (len(top) == 1 and _split_heading_number(top[0])[2] != 1
            and any(level == min_level + 1 and _split_heading_number(title)[2] != 2
                    for level, title in headings)):
        chap_level = min_level + 1
    else:
        chap_level = min_level

    chapters: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for level, raw_heading in headings:
        body, explicit_id = _extract_explicit_id(raw_heading)
        num, clean_title, inferred = _split_heading_number(body)
        if not clean_title:
            continue
        if level < chap_level:
            continue
        if level == chap_level and inferred != 2:
            c_num = num or str(len(chapters) + 1)
            current = {
                "id": explicit_id,
                "number": c_num,
                "title": clean_title,
                "sections": [],
            }
            chapters.append(current)
        else:
            if current is None:
                c_num = num.partition(".")[0] if "." in num else "1"
                current = {
                    "id": "",
                    "number": c_num,
                    "title": doc_title,
                    "sections": [],
                }
                chapters.append(current)
            s_num = (
                num
                if "." in num
                else f"{current['number']}.{num or (len(current['sections']) + 1)}"
            )
            current["sections"].append(
                {
                    "id": explicit_id,
                    "number": s_num,
                    "title": clean_title,
                }
            )
    return chapters


def _extract_pdf_chapters(doc_title: str, pdf_path: Path) -> list[dict[str, Any]]:
    """Extract chapter/section hierarchy from PDF bookmarks or TOC/heading text."""
    try:
        import pymupdf
    except ImportError:
        return []

    try:
        with pymupdf.open(pdf_path) as doc:
            toc = doc.get_toc(simple=True) or []
            if toc:
                min_lvl = min(int(item[0]) for item in toc if len(item) >= 2 and str(item[1]).strip())
                top_items = [item for item in toc if int(item[0]) == min_lvl and str(item[1]).strip()]
                chap_lvl = (
                    min_lvl + 1
                    if len(top_items) == 1 and _split_heading_number(str(top_items[0][1]))[2] != 1
                    and any(int(item[0]) == min_lvl + 1 and _split_heading_number(str(item[1]))[2] != 2 for item in toc)
                    else min_lvl
                )
                chapters: list[dict[str, Any]] = []
                current: dict[str, Any] | None = None
                for entry in toc:
                    if len(entry) < 2:
                        continue
                    lvl = int(entry[0])
                    raw_title = " ".join(str(entry[1] or "").split()).strip()
                    if not raw_title or lvl < chap_lvl:
                        continue
                    num, clean_title, inferred = _split_heading_number(raw_title)
                    if not clean_title:
                        continue
                    if lvl == chap_lvl and inferred != 2:
                        c_num = num or str(len(chapters) + 1)
                        current = {
                            "id": "",
                            "number": c_num,
                            "title": clean_title[:120],
                            "sections": [],
                        }
                        chapters.append(current)
                    elif lvl == chap_lvl + 1 or (lvl == chap_lvl and inferred == 2):
                        if current is None:
                            current = {
                                "id": "",
                                "number": "1",
                                "title": doc_title,
                                "sections": [],
                            }
                            chapters.append(current)
                        s_num = (
                            num
                            if "." in num
                            else f"{current['number']}.{num or (len(current['sections']) + 1)}"
                        )
                        current["sections"].append(
                            {
                                "id": "",
                                "number": s_num,
                                "title": clean_title[:120],
                            }
                        )
                if chapters:
                    return chapters

            # Fallback: scan early pages for TOC lines or chapter/section headings.
            scan_limit = min(len(doc), 24)
            chapters = []
            current = None
            seen_headings: set[str] = set()
            toc_dots = re.compile(r"\s*(?:\.{2,}|…+|·{3,})\s*\d+\s*$")
            for page_idx in range(scan_limit):
                page_text = doc[page_idx].get_text("text") or ""
                for raw_line in page_text.splitlines():
                    cleaned = toc_dots.sub("", " ".join(raw_line.split())).strip()
                    if not cleaned or len(cleaned) > 80:
                        continue
                    num, clean_title, inferred = _split_heading_number(cleaned)
                    if inferred not in (1, 2) or not clean_title or len(clean_title) < 2:
                        continue
                    dedup_key = f"{inferred}:{num}:{_norm_title(clean_title)}"
                    if dedup_key in seen_headings:
                        continue
                    seen_headings.add(dedup_key)
                    if inferred == 1:
                        c_num = num or str(len(chapters) + 1)
                        current = {
                            "id": "",
                            "number": c_num,
                            "title": clean_title[:120],
                            "sections": [],
                        }
                        chapters.append(current)
                    elif inferred == 2:
                        if current is None:
                            c_prefix = num.partition(".")[0] if "." in num else "1"
                            current = {
                                "id": "",
                                "number": c_prefix,
                                "title": doc_title,
                                "sections": [],
                            }
                            chapters.append(current)
                        s_num = (
                            num
                            if "." in num
                            else f"{current['number']}.{num or (len(current['sections']) + 1)}"
                        )
                        current["sections"].append(
                            {
                                "id": "",
                                "number": s_num,
                                "title": clean_title[:120],
                            }
                        )
            return chapters
    except Exception:
        _LOG.debug("Could not extract PDF outline from %s", pdf_path, exc_info=True)
        return []


def build_raw_volumes_from_kb(
    kb_ref: str,
    *,
    default_title: str = "",
) -> tuple[str, str, list[dict[str, Any]]]:
    """Inspect any accessible Knowledge Base and build ``(resolved_kb_id, title, raw_volumes)``."""
    from deeptutor.modules.catalog import require_module

    require_module("knowledge")
    from deeptutor.knowledge.manifest import KB_FILES_MAX_LIMIT
    from deeptutor.multi_user.knowledge_access import (
        resolve_kb,
        resolve_kb_document_path,
        resolve_kb_manifest,
    )
    from deeptutor.services.workbench.textbooks import CATALOG_FILENAME
    from deeptutor.services.workspace.knowledge import library_request

    clean_ref = str(kb_ref or "").strip()
    if not clean_ref:
        raise ValueError("Knowledge base reference is required")

    token = library_request.set(True)
    try:
        resource = resolve_kb(clean_ref, require_write=False)
        kb_title = default_title.strip() or resource.name
        workbench_manifest = resource.base_dir / resource.name / CATALOG_FILENAME
        if workbench_manifest.is_file() and not workbench_manifest.is_symlink():
            try:
                raw_catalog = json.loads(workbench_manifest.read_text(encoding="utf-8"))
                raw_vols = _normalize_raw_json_volumes(
                    raw_catalog, default_volume_title=kb_title
                )
                edition = str(raw_catalog.get("edition") or kb_title).strip()
                return resource.id, edition, raw_vols
            except (OSError, ValueError):
                pass

        manifest = resolve_kb_manifest(resource.id, limit=KB_FILES_MAX_LIMIT)
        if manifest is None or not manifest.enumerable:
            raise ValueError(
                f"Knowledge base {resource.name!r} has no enumerable local documents"
            )
        docs = [
            doc
            for doc in manifest.documents
            if Path(doc.name).name != CATALOG_FILENAME
            and not Path(doc.name).name.startswith(".")
        ]
        if not docs:
            raise ValueError(f"Knowledge base {resource.name!r} contains no documents")

        # Group documents by top-level folder (or single default volume when flat).
        multi_book_vols: list[dict[str, Any]] = []
        folder_docs: dict[str, list[tuple[str, Path | None]]] = {}
        for doc in docs:
            doc_path = resolve_kb_document_path(resource.id, doc.name)
            parts = Path(doc.name).parts
            folder = parts[0] if len(parts) > 1 else ""
            folder_docs.setdefault(folder, []).append((doc.name, doc_path))

        # Check whether each top-level document/folder forms its own multi-chapter volume
        # or chapters within one unified volume.
        unified_chapters: list[dict[str, Any]] = []
        for folder, entries in folder_docs.items():
            folder_chapters: list[dict[str, Any]] = []
            leaf_sections: list[str] = []
            for rel_name, disk_path in entries:
                doc_stem = Path(rel_name).stem.strip() or Path(rel_name).name
                _, clean_stem, _ = _split_heading_number(doc_stem)
                display_stem = clean_stem or doc_stem
                extracted: list[dict[str, Any]] = []
                if disk_path is not None and disk_path.is_file():
                    suffix = disk_path.suffix.lower()
                    if suffix in {".md", ".markdown", ".txt"}:
                        try:
                            with disk_path.open("rb") as stream:
                                content = stream.read(512_000).decode("utf-8", errors="ignore")
                            extracted = _extract_markdown_chapters(display_stem, content)
                        except OSError:
                            extracted = []
                    elif suffix == ".pdf":
                        extracted = _extract_pdf_chapters(display_stem, disk_path)

                if len(extracted) > 1:
                    if len(docs) > 1:
                        multi_book_vols.append(
                            {
                                "id": "",
                                "title": f"{folder} · {display_stem}" if folder else display_stem,
                                "chapters": extracted,
                            }
                        )
                    else:
                        folder_chapters.extend(extracted)
                elif len(extracted) == 1:
                    folder_chapters.append(extracted[0])
                else:
                    leaf_sections.append(display_stem)

            if folder:
                _, clean_folder, _ = _split_heading_number(folder)
                folder_label = clean_folder or folder
                if folder_chapters and not leaf_sections:
                    multi_book_vols.append(
                        {"id": "", "title": folder_label, "chapters": folder_chapters}
                    )
                elif leaf_sections and not folder_chapters:
                    c_num = str(len(unified_chapters) + 1)
                    unified_chapters.append(
                        {
                            "id": "",
                            "number": c_num,
                            "title": folder_label,
                            "sections": [
                                {
                                    "id": "",
                                    "number": f"{c_num}.{idx}",
                                    "title": sec_title,
                                }
                                for idx, sec_title in enumerate(leaf_sections, 1)
                            ],
                        }
                    )
                elif folder_chapters or leaf_sections:
                    combined = list(folder_chapters)
                    for sec_title in leaf_sections:
                        combined.append(
                            {
                                "id": "",
                                "number": str(len(combined) + 1),
                                "title": sec_title,
                                "sections": [],
                            }
                        )
                    multi_book_vols.append(
                        {"id": "", "title": folder_label, "chapters": combined}
                    )
            else:
                unified_chapters.extend(folder_chapters)
                for sec_title in leaf_sections:
                    c_num = str(len(unified_chapters) + 1)
                    unified_chapters.append(
                        {
                            "id": "",
                            "number": c_num,
                            "title": sec_title,
                            "sections": [],
                        }
                    )

        raw_volumes: list[dict[str, Any]] = []
        if unified_chapters:
            for idx, chap in enumerate(unified_chapters, 1):
                chap["number"] = str(chap.get("number") or idx)
                for s_idx, sec in enumerate(chap.get("sections") or [], 1):
                    if not str(sec.get("number") or "").strip():
                        sec["number"] = f"{chap['number']}.{s_idx}"
            raw_volumes.append(
                {
                    "id": "",
                    "title": kb_title,
                    "chapters": unified_chapters,
                }
            )
        raw_volumes.extend(multi_book_vols)
        if not raw_volumes:
            raise ValueError(
                f"Could not extract any curriculum chapters from knowledge base {resource.name!r}"
            )
        return resource.id, kb_title, raw_volumes
    finally:
        library_request.reset(token)


def generate_curriculum_from_kb(
    *,
    kb_ref: str,
    subject_id: str = "",
    title: str = "",
    edition: str = "",
    save: bool = True,
    db_path: Path | None = None,
) -> CurriculumSubject:
    """Build (and optionally persist) a custom curriculum tree from any accessible Knowledge Base."""
    resolved_kb_id, inferred_title, raw_volumes = build_raw_volumes_from_kb(
        kb_ref, default_title=title
    )
    final_title = title.strip() or inferred_title
    final_edition = edition.strip() or inferred_title
    spec_text = render_volumes_as_outline(raw_volumes)
    if not save:
        resolved_subject_id = derive_subject_id(final_title, subject_id)
        existing_subjects = {s.id: s for s in load_custom_curricula(db_path)}
        prev = existing_subjects[resolved_subject_id].volumes if resolved_subject_id in existing_subjects else ()
        stabilized = stabilize_volumes(resolved_subject_id, raw_volumes, previous_volumes=prev)
        return CurriculumSubject(
            final_edition,
            stabilized,
            resolved_subject_id,
            final_title,
            resolved_kb_id,
            custom=True,
            source_kind="knowledge_base",
            spec_text=render_volumes_as_outline(stabilized),
            version=1,
        )
    return save_custom_curriculum(
        title=final_title,
        subject_id=subject_id,
        edition=final_edition,
        kb_ref=resolved_kb_id,
        source_kind="knowledge_base",
        spec_text=spec_text,
        raw_volumes=raw_volumes,
        db_path=db_path,
    )
