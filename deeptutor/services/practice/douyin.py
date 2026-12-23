"""Append reviewed Douyin high-school maths sources to the workspace question bank."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
import sqlite3
import time
from typing import Literal
import unicodedata
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .curriculum import get_curriculum, iter_textbook_sections
from .importing import MAX_BYTES, MAX_CELL, MAX_ROWS, normalize_question
from .sets import PracticeSetStore
from .storage import PracticeStore

NAME = "抖音收藏 · 高中数学"
STAGE = "高中数学"
SECTIONS = {s.id: s.title for s in iter_textbook_sections(get_curriculum().volumes)}
_EXCLUDED = re.compile(
    r"(?<!期)中考|初中|初[一二三123]|[七八九789]年[级級]|初高|初升高|小学|小升初|中学通用|中招|中学学业水平考试"
)
_LABELS = {
    "summary": "知识梳理",
    "method": "解题思路",
    "video_answer": "原作答案",
    "video_solution": "原作讲解",
    "derived_answer": "独立推导的答案",
    "supplement": "补充推导",
    "pitfall": "易错点",
    "check": "验算与核对",
}


def excluded(text: str) -> bool:
    # “高中考点” is high-school material. Keep the separator significant in “高、中考”.
    normalized = unicodedata.normalize("NFKC", text).replace("高中考", "高考")
    compact = re.sub(r"[\s·#_\-、/，,。]+", "", normalized)
    return bool(_EXCLUDED.search(compact))


class Clip(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_max_length=MAX_CELL)

    status: Literal["ready", "needs_review", "note"]
    location: str = Field(default="", max_length=200)
    start: int | None = Field(default=None, strict=True, ge=0, le=86400)
    end: int | None = Field(default=None, strict=True, ge=1, le=86400)
    knowledge_points: list[str] = Field(default_factory=list, max_length=18)
    question: str = ""
    question_type: Literal[
        "short_answer", "single_choice", "multi_choice", "fill_blank", "true_false"
    ] = "short_answer"
    options: dict[str, str] = Field(default_factory=dict, max_length=10)
    difficulty: str = Field(default="", max_length=32)
    textbook_section_id: str = Field(default="", max_length=80)
    summary: str = ""
    method: str = ""
    video_answer: str = ""
    video_solution: str = ""
    derived_answer: str = ""
    supplement: str = ""
    pitfall: str = ""
    check: str = ""
    review_reason: str = ""


class Work(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    video_id: str = Field(pattern=r"^[0-9]{1,24}$")
    kind: Literal["video", "note"] = "video"
    title: str = Field(min_length=1, max_length=1000)
    author: str = Field(default="", max_length=100)
    stage: str = Field(max_length=40)
    items: list[Clip] = Field(min_length=1, max_length=MAX_ROWS)

    def location(self, item: Clip) -> str:
        if item.start is None and not item.location:
            raise ValueError("请标注片段时间或题目在作品中的位置")
        if (item.start is not None and self.kind != "video") or (
            item.end is not None and (item.start is None or item.end <= item.start)
        ):
            raise ValueError("片段时间无效")
        stamp = ""
        for sec in (item.start, item.end):
            if sec is not None:
                stamp += ("–" if stamp else "") + f"{sec // 60:02d}:{sec % 60:02d}"
        return " · ".join(filter(None, (stamp, item.location)))


class SyncRequest(BaseModel):
    works: list[Work] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def bounded(self) -> SyncRequest:
        if (
            sum(len(w.items) for w in self.works) > MAX_ROWS
            or len(self.model_dump_json(exclude_defaults=True).encode()) > MAX_BYTES
        ):
            raise ValueError("请分批提交，每批不超过 500 条片段和 5 MB")
        return self


def _question(work: Work, item: Clip, location: str) -> dict:
    if bool(item.video_answer) == bool(item.derived_answer):
        raise ValueError("请提供一个答案并注明来自原作还是独立推导")
    if not item.check or not (item.supplement or item.video_solution):
        raise ValueError("请补齐解题过程和验算依据")
    if item.derived_answer and not item.supplement:
        raise ValueError("缺少独立推导过程")
    if any(not value for value in item.options.values()):
        raise ValueError("选项内容不完整")
    url = f"https://www.douyin.com/{work.kind}/{work.video_id}"
    credit = " · ".join(filter(None, (work.title, work.author, location, url)))
    details = [f"【{label}】{getattr(item, k)}" for k, label in _LABELS.items() if getattr(item, k)]
    return normalize_question(
        {
            "question": item.question,
            "question_type": item.question_type,
            "correct_answer": item.video_answer or item.derived_answer,
            "options": item.options,
            "difficulty": item.difficulty,
            "textbook_section_id": item.textbook_section_id,
            "tags": ["抖音数学", *item.knowledge_points, STAGE],
            "explanation": "\n\n".join([*details, "【出处】" + credit]),
        },
        allowed_sections=set(SECTIONS),
    )


def _stem(question: str, kind: str, options: dict) -> str:
    # Keep mathematical punctuation and case; whitespace changes alone aren't new questions.
    parts = [question, kind, *[str(pair) for pair in sorted(options.items())]]
    return hashlib.sha256(json.dumps([" ".join(p.split()) for p in parts]).encode()).hexdigest()


def _initialize(conn: sqlite3.Connection) -> None:
    PracticeSetStore._initialize(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS practice_douyin_works (
            video_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
            author TEXT NOT NULL, updated_at REAL NOT NULL
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS practice_douyin_clips (
            video_id TEXT NOT NULL REFERENCES practice_douyin_works(video_id),
            clip_key TEXT NOT NULL, location TEXT NOT NULL,
            entry_id INTEGER REFERENCES notebook_entries(id) ON DELETE SET NULL,
            note TEXT, points TEXT NOT NULL, PRIMARY KEY(video_id, clip_key)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS practice_douyin_sets (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            set_id TEXT UNIQUE NOT NULL REFERENCES practice_sets(id) ON DELETE CASCADE
        )""")


def _append_sets(conn: sqlite3.Connection, ids: list[int], now: float) -> list[str]:
    """Continue the original collection, preserving order, weights, versions and custom names."""
    if not ids:
        return []
    series = [r[0] for r in conn.execute("SELECT set_id FROM practice_douyin_sets ORDER BY seq")]
    if not series:
        # Adopt a matching legacy set only if it actually contains these imported questions.
        matches = [
            r["id"]
            for r in conn.execute(
                """SELECT DISTINCT p.id,p.name FROM practice_sets p
                   JOIN practice_set_items i ON p.id=i.set_id
                   WHERE i.entry_id IN (SELECT value FROM json_each(?))""",
                (json.dumps(ids),),
            )
            if re.fullmatch(NAME + r"(?: \d+ 题)?", r["name"])
        ]
        if len(matches) == 1:
            series = matches
            conn.execute("INSERT INTO practice_douyin_sets(set_id) VALUES(?)", (series[0],))
    attached = {
        r[0]
        for r in conn.execute(
            "SELECT entry_id FROM practice_set_items JOIN practice_douyin_sets USING(set_id)"
        )
    }
    pending = list(dict.fromkeys(i for i in ids if i not in attached))
    while pending:
        current = series[-1] if series else ""
        count, pos = conn.execute(
            "SELECT COUNT(*),COALESCE(MAX(position),-1)+1 FROM practice_set_items WHERE set_id=?",
            (current,),
        ).fetchone()
        if not current or count >= 200:
            current = uuid.uuid4().hex
            series.append(current)
            title = NAME if len(series) == 1 else f"{NAME} · 第 {len(series)} 组"
            conn.execute(
                "INSERT INTO practice_sets(id,name,created_at) VALUES(?,?,?)", (current, title, now)
            )
            conn.execute("INSERT INTO practice_douyin_sets(set_id) VALUES(?)", (current,))
            count = pos = 0
        chunk, pending = pending[: 200 - count], pending[200 - count :]
        PracticeSetStore._insert_items(
            conn, current, [(i, 1) for i in chunk], range(pos, pos + len(chunk))
        )
        conn.execute(
            """UPDATE practice_sets SET version=version+1,
               name=CASE WHEN name=? THEN ? ELSE name END WHERE id=?""",
            (f"{NAME} {count} 题", f"{NAME} {count + len(chunk)} 题", current),
        )
    return series


def _bank(conn: sqlite3.Connection, stems: set[str], question_ids: set[str]) -> dict:
    # Look up the live answer too. An edited legacy import can retain its old question_id.
    matches = defaultdict(list)
    if not stems:
        return matches
    for row in conn.execute("""
        SELECT n.id,n.question_id,n.question,n.question_type,n.options_json,
               n.correct_answer,n.textbook_section_id
        FROM notebook_entries n LEFT JOIN sessions s ON n.session_id=s.id
        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
          AND NOT EXISTS (
              SELECT 1 FROM practice_pdf_sources ps
              JOIN practice_pdf_imports pi ON pi.id=ps.document_id
              WHERE ps.entry_id=n.id AND pi.deleted_at IS NOT NULL)
        ORDER BY n.id
    """):
        try:
            options = json.loads(row["options_json"] or "{}")
        except ValueError:
            continue
        if not isinstance(options, dict):
            continue
        key = _stem(row["question"], row["question_type"], options)
        if key in stems:
            matches[key].append(row)
        if row["question_id"] in question_ids:
            matches[row["question_id"]].append((key, row))
    return matches


class DouyinStore(PracticeStore):
    def history(self) -> dict:
        with self.connect() as conn:
            _initialize(conn)
            works = {
                row["video_id"]: dict(row, questions=[], notes=[])
                for row in conn.execute(
                    "SELECT * FROM practice_douyin_works ORDER BY updated_at DESC,rowid DESC"
                )
            }
            for clip in conn.execute("""
                SELECT c.*,n.question FROM practice_douyin_clips c
                LEFT JOIN notebook_entries n ON c.entry_id=n.id
                ORDER BY c.rowid
            """):
                work = works[clip["video_id"]]
                info = {
                    "location": clip["location"],
                    "knowledge_points": json.loads(clip["points"]),
                }
                if clip["note"]:
                    work["notes"].append(dict(info, summary=clip["note"]))
                elif clip["entry_id"]:
                    work["questions"].append(
                        dict(info, id=clip["entry_id"], question=clip["question"])
                    )
            sets = [
                dict(row)
                for row in conn.execute("""
                SELECT p.id,p.name,COUNT(i.entry_id) AS size
                FROM practice_douyin_sets d JOIN practice_sets p ON p.id=d.set_id
                LEFT JOIN practice_set_items i ON i.set_id=p.id GROUP BY p.id ORDER BY d.seq
            """)
            ]
        return {"works": list(works.values()), "sets": sets, "sections": SECTIONS}

    def sync(self, payload: SyncRequest, *, commit: bool = False) -> dict:
        with self.connect() as conn:
            if commit:
                conn.execute("BEGIN IMMEDIATE")
            _initialize(conn)
            return self._sync(conn, payload, commit)

    @staticmethod
    def _sync(conn: sqlite3.Connection, payload: SyncRequest, commit: bool) -> dict:
        now = time.time()
        report = {
            "created": 0,
            "linked": 0,
            "notes": 0,
            "skipped": 0,
            "excluded": 0,
            "issues": [],
            "preview": [],
            "sets": [],
            "applied": commit,
        }
        known = {
            (r[0], r[1])
            for r in conn.execute("SELECT video_id,clip_key FROM practice_douyin_clips")
        }
        new: dict[str, list] = defaultdict(list)
        groups: dict[str, list] = defaultdict(list)
        question_ids = set()
        blocked = {
            w.video_id
            for w in payload.works
            if w.stage != STAGE
            or excluded(w.title)
            or any(excluded(c.model_dump_json(exclude_defaults=True)) for c in w.items)
        }
        report["excluded"] = len(blocked)
        seen = set()
        for work in payload.works:
            if work.video_id in blocked:
                continue
            for item in work.items:
                try:
                    if item.status == "needs_review" or item.review_reason:
                        raise ValueError(item.review_reason or "片段尚未核对")
                    location = work.location(item)
                    if not item.knowledge_points or any(
                        not p or len(p) > 100 for p in item.knowledge_points
                    ):
                        raise ValueError("请核对知识点")
                    if item.status == "note":
                        if not item.summary:
                            raise ValueError("缺少知识笔记正文")
                        key = "note:" + hashlib.sha256(item.summary.encode()).hexdigest()
                        row = None
                    else:
                        row = _question(work, item, location)
                        key = row["question_id"]
                    ref = (work.video_id, key)
                    if ref in known or ref in seen:
                        report["skipped"] += 1
                        continue
                    seen.add(ref)
                    if row is None:
                        report["notes"] += 1
                        new[key].append((work, item, location))
                        report["preview"].append(
                            {
                                "title": work.title,
                                "text": item.summary,
                                "action": "note",
                                "knowledge_points": item.knowledge_points,
                            }
                        )
                    else:
                        stem = _stem(row["question"], row["question_type"], row["options"])
                        groups[stem].append((work, item, location, row))
                        question_ids.add(key)
                except ValueError as exc:
                    report["issues"].append({"title": work.title, "reason": str(exc)})

        existing = _bank(conn, set(groups), question_ids)
        imports, resolved = [], {}
        for stem, group in groups.items():
            work, item, _, row = group[0]
            key = row["question_id"]
            answers = {r["correct_answer"] for *_, r in group}
            sections = {r["textbook_section_id"] for *_, r in group}
            for match in existing[stem]:
                answers.add(match["correct_answer"])
                sections.add(match["textbook_section_id"])
            if (
                len(answers) != 1
                or len(sections - {None, ""}) > 1
                or any(other != stem for other, _ in existing[key])
            ):
                report["issues"].append(
                    {"title": work.title, "reason": "题干、答案或教材节次与已有记录冲突，请复核"}
                )
                continue
            if existing[stem]:
                resolved[key] = existing[stem][0]["id"]
                action = "linked"
            else:
                row["textbook_section_id"] = next(iter(sections - {None, ""}), "")
                imports.append(row)
                action = "created"
            report[action] += 1
            report["preview"].append(
                {
                    "title": work.title,
                    "text": row["question"],
                    "action": action,
                    "answer": row["correct_answer"],
                    "options": row["options"],
                    "explanation": row["explanation"],
                    "knowledge_points": item.knowledge_points,
                }
            )
            new[key].extend((w, c, loc) for w, c, loc, _ in group)

        if not commit or not new:
            return report
        if imports:
            outcomes = PracticeStore._apply_import_detailed(
                conn, imports, NAME, "bank", "douyin", now
            )
            for row, (entry_id, created, _) in zip(imports, outcomes, strict=True):
                resolved[row["question_id"]] = entry_id
                if not created:
                    report["created"] -= 1
                    report["linked"] += 1
        for key, refs in new.items():
            for work, item, location in refs:
                conn.execute(
                    """INSERT INTO practice_douyin_works VALUES(?,?,?,?,?)
                       ON CONFLICT(video_id) DO UPDATE SET updated_at=excluded.updated_at""",
                    (work.video_id, work.kind, work.title, work.author, now),
                )
                conn.execute(
                    "INSERT INTO practice_douyin_clips VALUES(?,?,?,?,?,?)",
                    (
                        work.video_id,
                        key,
                        location,
                        resolved.get(key),
                        item.summary if item.status == "note" else None,
                        json.dumps(item.knowledge_points, ensure_ascii=False),
                    ),
                )
        report["sets"] = _append_sets(conn, [resolved[k] for k in new if k in resolved], now)
        return report
