"""Workspace-local review preferences, FSRS backfill and exam scheduling."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from itertools import groupby
import sqlite3
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .curriculum import db_path_from_conn, is_textbook_node_id, textbook_descendant_prefixes
from .scheduler import DAY, DEFAULT_RETENTION, MAX_DAYS, RATINGS, day_bounds, schedule

# The first placeholder is always the projection time. Keep the same effective
# deadline for practice, calendar, analytics and assembly.
REVIEW_JOINS = """LEFT JOIN practice_review_state r ON r.entry_id=n.id
    LEFT JOIN practice_sprint p ON p.entry_id=n.id AND p.expires_at>?
        AND p.section_id=COALESCE(n.textbook_section_id,'')"""
IS_NEW_SQL = """(COALESCE(n.result,'')='ungraded' AND COALESCE(r.review_count,0)=0
                 AND COALESCE(r.is_mistake,0)=0)"""
_BASE_DUE = """(CASE WHEN n.result='voided' AND COALESCE(r.review_count, 0)=0 THEN NULL
    WHEN (n.resolved=1 OR (n.is_correct=1 AND COALESCE(r.is_mistake, 0)=0))
    AND COALESCE(r.review_count, 0)=0 THEN n.updated_at + 259200
    ELSE COALESCE(r.due_at, n.created_at) END)"""
DUE_AT_SQL = f"""CASE WHEN n.result='voided' AND COALESCE(r.review_count, 0)=0 THEN NULL
    WHEN p.entry_id IS NULL THEN {_BASE_DUE}
    WHEN {IS_NEW_SQL} THEN p.due_at ELSE MIN(p.due_at, {_BASE_DUE}) END"""


class ReviewPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(default=0, ge=0)
    desired_retention: float = Field(default=DEFAULT_RETENTION, ge=0.7, le=0.99)
    daily_new_limit: int | None = Field(default=None, ge=0, le=500, strict=True)
    balance: bool = True
    verify_stubborn: bool = False
    exam_date: date | None = None
    section_ids: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=100
    )
    timezone: str = Field(default="UTC", min_length=1, max_length=100)


def initialize_plan(conn: sqlite3.Connection) -> None:
    """Upgrade the state projection atomically. Never rewrite review receipts."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS practice_review_plan (
            id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS practice_transfer_pending (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            version INTEGER NOT NULL, started_at REAL NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS practice_sprint (
            entry_id INTEGER PRIMARY KEY REFERENCES notebook_entries(id) ON DELETE CASCADE,
            section_id TEXT NOT NULL, due_at REAL NOT NULL, expires_at REAL NOT NULL)""")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(practice_review_state)")}
        if "stability" not in columns:
            conn.execute("ALTER TABLE practice_review_state ADD COLUMN stability REAL")
            conn.execute("ALTER TABLE practice_review_state ADD COLUMN memory_difficulty REAL")
            conn.execute(
                "ALTER TABLE practice_review_state ADD COLUMN due_reason TEXT NOT NULL DEFAULT 'initial'"
            )
            _backfill_memory(conn)
        event_cols = {row[1] for row in conn.execute("PRAGMA table_info(practice_review_events)")}
        if "introduced" not in event_cols:
            conn.execute(
                "ALTER TABLE practice_review_events ADD COLUMN introduced INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute("""
                UPDATE practice_review_events SET introduced=1 WHERE rowid IN (
                    SELECT (SELECT e.rowid FROM practice_review_events e WHERE e.entry_id=n.id
                            ORDER BY e.reviewed_at, e.rowid LIMIT 1)
                    FROM notebook_entries n WHERE n.result='ungraded'
                )
            """)
        conn.execute("""CREATE INDEX IF NOT EXISTS idx_practice_introduced
                        ON practice_review_events(reviewed_at) WHERE introduced=1""")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _backfill_memory(conn: sqlite3.Connection) -> None:
    # Chronological order and rowid settle ties the same way as the answer history.
    # Older imports used to bump lapses as well. Count only documented Again events.
    rows = conn.execute("""
        SELECT r.entry_id, r.review_count, r.lapses, e.reviewed_at, e.rating
        FROM practice_review_state r LEFT JOIN practice_review_events e ON e.entry_id=r.entry_id
        WHERE r.review_count>0 OR r.lapses>0 OR e.entry_id IS NOT NULL
        ORDER BY r.entry_id, e.reviewed_at, e.rowid
    """)
    for entry_id, history in groupby(rows, lambda row: row[0]):
        state: dict = {}
        for _, count, old_lapses, timestamp, rating in history:
            if rating in RATINGS and timestamp is not None:
                state = schedule(state, rating, timestamp)
        # Incomplete logs cannot reconstruct a full learning history. Leave their
        # memory fields empty and start the model on the next actual rating.
        complete = state.get("review_count", 0) == count
        conn.execute(
            """UPDATE practice_review_state SET stability=?, memory_difficulty=?,
                   lapses=?, due_reason='legacy' WHERE entry_id=?""",
            (
                state.get("stability") if complete else None,
                state.get("memory_difficulty") if complete else None,
                state.get("lapses", 0)
                if complete
                else max(state.get("lapses", 0), min(count, old_lapses)),
                entry_id,
            ),
        )


def load_plan(conn: sqlite3.Connection) -> ReviewPlan:
    row = conn.execute("SELECT settings FROM practice_review_plan WHERE id=1").fetchone()
    return ReviewPlan.model_validate_json(row[0]) if row else ReviewPlan()


def save_plan(
    conn: sqlite3.Connection, plan: ReviewPlan, previous: ReviewPlan, now: float
) -> ReviewPlan:
    day_bounds(plan.timezone, now)
    today = datetime.fromtimestamp(now, ZoneInfo(plan.timezone)).date()
    if plan.exam_date is not None and not 1 <= (plan.exam_date - today).days <= 365:
        raise ValueError("Choose an exam within the next 365 days")
    if plan.section_ids and not plan.exam_date:
        raise ValueError("Choose an exam date before selecting chapters")
    db_path = db_path_from_conn(conn)
    if any(not is_textbook_node_id(section, db_path=db_path) for section in plan.section_ids):
        raise ValueError("Unknown textbook chapter")
    plan = plan.model_copy(
        update={
            "section_ids": sorted(set(plan.section_ids)),
            "version": plan.version + 1,
        }
    )
    conn.execute(
        "INSERT OR REPLACE INTO practice_review_plan(id,settings) VALUES (1,?)",
        (plan.model_dump_json(),),
    )
    if previous.verify_stubborn != plan.verify_stubborn:
        conn.execute("DELETE FROM practice_transfer_pending")
    if (plan.exam_date, plan.section_ids, plan.timezone) != (
        previous.exam_date,
        previous.section_ids,
        previous.timezone,
    ):
        conn.execute("DELETE FROM practice_sprint")
        if plan.exam_date:
            _build_sprint(conn, plan, today, now)
    return plan


def _build_sprint(conn: sqlite3.Connection, plan: ReviewPlan, today: date, now: float) -> None:
    """One pass over a snapshot of the syllabus. Keep regular deadlines intact."""
    assert plan.exam_date is not None
    zone = ZoneInfo(plan.timezone)
    days = (plan.exam_date - today).days
    expires = datetime.combine(plan.exam_date, time.min, zone).timestamp()
    sections = set(plan.section_ids)
    db_path = db_path_from_conn(conn)
    prefixes = tuple(
        prefix
        for node in sections
        for prefix in textbook_descendant_prefixes(node, db_path=db_path)
    )
    rows = conn.execute("""
        SELECT n.id, COALESCE(n.textbook_section_id,'') AS section_id
        FROM notebook_entries n LEFT JOIN sessions s ON n.session_id=s.id
        LEFT JOIN practice_review_state r ON r.entry_id=n.id
        WHERE s.deleted_at IS NULL AND COALESCE(n.result,'')!='voided'
        ORDER BY COALESCE(r.lapses,0) DESC, COALESCE(r.due_at,n.created_at), n.id
    """)
    matched = (
        (entry_id, section)
        for entry_id, section in rows
        if not sections or section in sections or section.startswith(prefixes)
    )
    # Distribute evenly across local dates, front-loading high-lapse questions.
    dates = [
        max(now, datetime.combine(today + timedelta(days=offset), time.min, zone).timestamp())
        for offset in range(days)
    ]
    conn.executemany(
        "INSERT INTO practice_sprint(entry_id,section_id,due_at,expires_at) VALUES(?,?,?,?)",
        ((key, section, dates[i % days], expires) for i, (key, section) in enumerate(matched)),
    )


def remaining_new(conn: sqlite3.Connection, plan: ReviewPlan, now: float) -> int | None:
    if plan.daily_new_limit is None:
        return None
    bounds = day_bounds(plan.timezone, now)
    introduced = conn.execute(
        """SELECT COUNT(*) FROM practice_review_events
           WHERE introduced=1 AND reviewed_at>=? AND reviewed_at<?""",
        bounds,
    ).fetchone()[0]
    return max(0, plan.daily_new_limit - introduced)


def balance_interval(conn: sqlite3.Connection, state: dict, entry_id: int, timezone: str) -> None:
    """Choose the least loaded nearby date. Ties favor the model's interval."""
    target = int(state["interval_days"])
    if target < 3:
        return
    now = state["last_review_at"]
    radius = min(3, max(1, target // 10))
    candidates = range(target - radius, min(MAX_DAYS, target + radius) + 1)

    def cost(interval: int) -> tuple[int, int, int]:
        lo, hi = day_bounds(timezone, now + interval * DAY)
        due = conn.execute(
            """SELECT COUNT(*) FROM practice_review_state r
               JOIN notebook_entries n ON n.id=r.entry_id LEFT JOIN sessions s ON s.id=n.session_id
               WHERE r.due_at>=? AND r.due_at<? AND r.entry_id!=? AND s.deleted_at IS NULL
                   AND COALESCE(n.result,'')!='voided'""",
            (lo, hi, entry_id),
        ).fetchone()[0]
        return due, abs(interval - target), interval

    chosen = min(candidates, key=cost)
    if chosen != target:
        state.update(
            due_reason="balanced",
            model_interval_days=target,
            interval_days=chosen,
            due_at=now + chosen * DAY,
        )
