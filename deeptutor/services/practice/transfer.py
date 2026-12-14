"""Require an independent variant answer for opted-in stubborn parent questions."""

from __future__ import annotations

import sqlite3

from .review_plan import ReviewPlan, load_plan

TRANSFER_LAPSES = 3
# Shared by the notebook list, direct edits, source re-grades and verification.
TRANSFER_REQUIRED_SQL = f"""n.parent_entry_id IS NULL AND n.resolved=0 AND r.is_mistake=1
    AND r.lapses>={TRANSFER_LAPSES} AND COALESCE(n.result,'')!='voided'"""


class TransferRequired(ValueError):
    """The parent still needs evidence from a linked question."""


def requires_transfer(conn: sqlite3.Connection, entry_id: int) -> bool:
    if not load_plan(conn).verify_stubborn:
        return False
    match = conn.execute(
        f"""SELECT 1 FROM notebook_entries n JOIN practice_review_state r ON r.entry_id=n.id
            WHERE n.id=? AND {TRANSFER_REQUIRED_SQL}""",  # nosec B608
        (entry_id,),
    ).fetchone()
    return match is not None


def record_transfer(
    conn: sqlite3.Connection,
    plan: ReviewPlan,
    entry: sqlite3.Row,
    next_state: dict,
    answered_correctly: bool,
    rating: str,
    hints: int,
) -> str | None:
    """Called inside the review transaction, after version and replay checks."""
    if not plan.verify_stubborn or entry["result"] == "voided":
        return None
    entry_id = entry["id"]
    parent = entry["parent_entry_id"]
    passed = answered_correctly and not hints and rating in {"good", "easy"}
    if parent is None:
        if next_state["lapses"] < TRANSFER_LAPSES or entry["resolved"]:
            return None
        if not passed:
            return "retry_parent"
        conn.execute(
            """INSERT OR REPLACE INTO practice_transfer_pending(entry_id,version,started_at)
               VALUES(?,?,?)""",
            (entry_id, next_state["version"], next_state["last_review_at"]),
        )
        return "pending"

    if (entry["lineage_relation"] or "") not in ("variant", ""):
        return None
    active = conn.execute(
        f"""SELECT 1 FROM practice_transfer_pending t
           JOIN practice_review_state r ON r.entry_id=t.entry_id AND r.version=t.version
           JOIN notebook_entries n ON n.id=t.entry_id
           LEFT JOIN sessions s ON s.id=n.session_id
           WHERE t.entry_id=? AND {TRANSFER_REQUIRED_SQL} AND s.deleted_at IS NULL
             AND t.started_at<=?""",  # nosec B608
        (parent, next_state["last_review_at"]),
    ).fetchone()
    if not active:
        return None
    if not passed:
        return "failed"
    # Never fabricate a parent review. Its FSRS state still reflects its own ratings.
    conn.execute("UPDATE notebook_entries SET resolved=1 WHERE id=?", (parent,))
    conn.execute("UPDATE practice_review_state SET version=version+1 WHERE entry_id=?", (parent,))
    conn.execute("DELETE FROM practice_transfer_pending WHERE entry_id=?", (parent,))
    return "passed"
