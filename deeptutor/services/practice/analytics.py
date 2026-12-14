"""Calendar-day practice metrics and cognitive learning insights (Analytics 2.0)."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from deeptutor.core.assessment import ERROR_CAUSE_ORDER, normalize_error_causes

from .curriculum import db_path_from_conn, get_question_bank_catalog
from .review_plan import DUE_AT_SQL, REVIEW_JOINS
from .scheduler import day_bounds, retrievability
from .similarity import strip_pdf_excerpt_images


def _visible_entries_sql(conn: sqlite3.Connection, alias: str = "n") -> str:
    has_pdf = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_pdf_sources'"
        ).fetchone()
        is not None
    )
    clause = f"({alias}.session_id IS NULL OR s.deleted_at IS NULL) AND COALESCE({alias}.result,'')!='voided'"
    if has_pdf:
        clause += (
            f" AND NOT EXISTS ("
            f"SELECT 1 FROM practice_pdf_sources ps "
            f"JOIN practice_pdf_imports pi ON pi.id = ps.document_id "
            f"WHERE ps.entry_id = {alias}.id AND pi.deleted_at IS NOT NULL)"
        )
    return clause


def _first_attempt_verdict(
    row: sqlite3.Row, first_review_by_entry: dict[int, tuple[str, str]]
) -> bool | None:
    """Return True/False when the question's first attempt is recoverable, else None.

    Historical coverage rules:
    - ``voided`` entries are excluded.
    - Entries initially saved as ``ungraded`` (bank imports, saved AI variants)
      use their earliest ``practice_review_events`` record when available;
      those with zero review events are ``unattempted`` (``None``).
    - Source-graded entries with ``attempt_count == 1`` (or ``score_trend == 'new'``)
      reflect their first attempt directly.
    - Source-graded entries with ``attempt_count == 2`` recover attempt #1 from
      ``score_trend`` (``improved`` => first was wrong; ``declined`` => first was
      right; ``unchanged`` => same as current ``is_correct``).
    - Legacy source rows overwritten ``>= 3`` times without review-event history
      cannot reconstruct attempt #1 and return ``None`` (counted separately in
      ``legacy_overwritten_questions``).
    """
    result = str(row["result"] or "").strip()
    if result == "voided":
        return None
    entry_id = int(row["id"])
    if result == "ungraded":
        first_ev = first_review_by_entry.get(entry_id)
        if first_ev is None:
            return None
        ev_verdict, ev_rating = first_ev
        if ev_verdict in {"correct", "partial", "incorrect"}:
            return ev_verdict == "correct"
        return ev_rating in {"hard", "good", "easy"}

    attempts = max(1, int(row["attempt_count"] or 1))
    trend = str(row["score_trend"] or "new").strip()
    currently_correct = bool(row["is_correct"]) and result in {"", "correct"}
    if attempts == 1 or trend == "new":
        return currently_correct
    if attempts == 2:
        if trend == "improved":
            return False
        if trend == "declined":
            return True
        return currently_correct
    return None


def _compute_curriculum_and_coverage(
    conn: sqlite3.Connection, visible_sql: str, now: float
) -> tuple[dict[str, Any], list[dict[str, Any]], int, dict[str, str], dict[str, Any]]:
    first_review_rows = conn.execute(
        """
        SELECT e.entry_id, e.verdict, e.rating
        FROM practice_review_events e
        WHERE e.rowid = (
            SELECT e2.rowid FROM practice_review_events e2
            WHERE e2.entry_id = e.entry_id
            ORDER BY e2.reviewed_at ASC, e2.rowid ASC
            LIMIT 1
        )
        """
    ).fetchall()
    first_review_by_entry = {
        int(r["entry_id"]): (str(r["verdict"] or ""), str(r["rating"] or ""))
        for r in first_review_rows
    }

    entry_rows = conn.execute(
        f"""
        SELECT n.id, n.result, n.is_correct, n.resolved, n.attempt_count, n.score_trend,
               COALESCE(n.textbook_section_id, '') AS textbook_section_id,
               COALESCE(r.is_mistake, 0) AS is_mistake,
               COALESCE(r.review_count, 0) AS review_count,
               r.stability, r.last_review_at, {DUE_AT_SQL} AS due_at
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        {REVIEW_JOINS}
        WHERE {visible_sql}
        """,  # nosec B608
        (now,),
    ).fetchall()

    total_questions = 0
    covered_questions = 0
    first_correct_total = 0
    unattempted_questions = 0
    legacy_overwritten_questions = 0
    unassigned_section_questions = 0

    def empty_counts() -> dict[str, int | float]:
        return dict.fromkeys(
            ("total", "covered", "first_correct", "mistakes", "unresolved", "due",
             "retention_sum", "retention_count"), 0
        )

    def retention(counts: dict[str, int | float]) -> dict[str, Any]:
        count = counts["retention_count"]
        return {
            "average_retention": round(counts["retention_sum"] / count, 4) if count else None,
            "retention_count": count,
        }

    overall = empty_counts()
    by_section: dict[str, dict[str, int | float]] = {}
    for row in entry_rows:
        result = str(row["result"] or "").strip()
        if result == "voided":
            continue
        total_questions += 1
        entry_id = int(row["id"])
        first_ok = _first_attempt_verdict(row, first_review_by_entry)
        if first_ok is None:
            if result == "ungraded" and entry_id not in first_review_by_entry:
                unattempted_questions += 1
            else:
                legacy_overwritten_questions += 1
        else:
            covered_questions += 1
            if first_ok:
                first_correct_total += 1

        is_mistake = bool(row["is_mistake"]) or (
            not bool(row["is_correct"]) and result not in {"", "ungraded", "voided"}
        )
        is_unresolved = is_mistake and not bool(row["resolved"])
        is_due = bool(row["is_mistake"]) and (
            row["due_at"] is not None and float(row["due_at"]) <= now
        )

        recall = retrievability(row["stability"], row["last_review_at"], now)
        if recall is not None:
            overall["retention_sum"] += recall
            overall["retention_count"] += 1
        sec_id = str(row["textbook_section_id"] or "").strip()
        if not sec_id:
            unassigned_section_questions += 1
            continue
        bucket = by_section.setdefault(sec_id, empty_counts())
        if recall is not None:
            bucket["retention_sum"] += recall
            bucket["retention_count"] += 1
        bucket["total"] += 1
        if first_ok is not None:
            bucket["covered"] += 1
            if first_ok:
                bucket["first_correct"] += 1
        if is_mistake:
            bucket["mistakes"] += 1
        if is_unresolved:
            bucket["unresolved"] += 1
        if is_due:
            bucket["due"] += 1

    coverage = {
        "total_questions": total_questions,
        "covered_questions": covered_questions,
        "first_attempt_correct": first_correct_total,
        "first_attempt_accuracy": round(first_correct_total / covered_questions, 4)
        if covered_questions > 0
        else None,
        "unattempted_questions": unattempted_questions,
        "legacy_overwritten_questions": legacy_overwritten_questions,
    }

    section_title_lookup: dict[str, str] = {}
    subjects_tree: list[dict[str, Any]] = []
    matched_sec_ids: set[str] = set()

    def _with_acc(counts: dict[str, int | float]) -> dict[str, Any]:
        cov = counts["covered"]
        return {
            **{k: v for k, v in counts.items() if k != "retention_sum"},
            **retention(counts),
            "first_attempt_accuracy": round(counts["first_correct"] / cov, 4)
            if cov > 0
            else None,
        }

    def _add_counts(target: dict[str, int | float], delta: dict[str, int | float]) -> None:
        for k in target:
            target[k] += delta[k]

    from .mastery_bridge import list_curriculum_mastery_links

    mastery_links = list_curriculum_mastery_links()
    catalog = get_question_bank_catalog(db_path=db_path_from_conn(conn))
    for subject in catalog.subjects:
        section_title_lookup[subject.id] = subject.title
        subj_counts = empty_counts()
        chapters_out: list[dict[str, Any]] = []
        for volume in subject.volumes:
            section_title_lookup[volume.id] = f"{subject.title} · {volume.title}"
            for chapter in volume.chapters:
                chap_label = f"{subject.title} · {chapter.number} {chapter.title}"
                section_title_lookup[chapter.id] = chap_label
                chap_counts = empty_counts()
                if chapter.id in by_section:
                    _add_counts(chap_counts, by_section[chapter.id])
                    matched_sec_ids.add(chapter.id)

                sections_out: list[dict[str, Any]] = []
                for sec in chapter.sections:
                    section_title_lookup[sec.id] = (
                        f"{subject.title} · {sec.number} {sec.title}"
                    )
                    # Roll up exact section ID and any finer sub-locators (e.g. b1-3.1.2 under b1-3.1)
                    # only when that sub-locator is not its own distinct sibling in chapter.sections.
                    sibling_ids = {s.id for s in chapter.sections if s.id != sec.id}
                    sec_counts = empty_counts()
                    for raw_id, counts in by_section.items():
                        if raw_id == sec.id or (
                            raw_id.startswith(sec.id + ".")
                            and raw_id not in sibling_ids
                            and not any(raw_id.startswith(sib + ".") for sib in sibling_ids)
                        ):
                            _add_counts(sec_counts, counts)
                            matched_sec_ids.add(raw_id)
                    if sec_counts["total"] > 0:
                        _add_counts(chap_counts, sec_counts)
                        sections_out.append(
                            {
                                "id": sec.id,
                                "number": sec.number,
                                "title": sec.title,
                                **_with_acc(sec_counts),
                                "mastery_topic": mastery_links.get(sec.id),
                            }
                        )
                if chap_counts["total"] > 0:
                    _add_counts(subj_counts, chap_counts)
                    chapters_out.append(
                        {
                            "id": chapter.id,
                            "number": chapter.number,
                            "title": chapter.title,
                            "volume_title": volume.title,
                            **_with_acc(chap_counts),
                            "sections": sections_out,
                            "mastery_topic": mastery_links.get(chapter.id),
                        }
                    )
        if subj_counts["total"] > 0:
            subjects_tree.append(
                {
                    "id": subject.id,
                    "title": subject.title,
                    **_with_acc(subj_counts),
                    "chapters": chapters_out,
                }
            )

    leftover_ids = sorted(set(by_section) - matched_sec_ids)
    if leftover_ids:
        other_counts = empty_counts()
        other_sections: list[dict[str, Any]] = []
        for sec_id in leftover_ids:
            counts = by_section[sec_id]
            _add_counts(other_counts, counts)
            other_sections.append(
                {
                    "id": sec_id,
                    "number": sec_id,
                    "title": sec_id,
                    **_with_acc(counts),
                }
            )
        subjects_tree.append(
            {
                "id": "other",
                "title": "Other",
                **_with_acc(other_counts),
                "chapters": [
                    {
                        "id": "other-chapters",
                        "number": "",
                        "title": "Other",
                        "volume_title": "",
                        **_with_acc(other_counts),
                        "sections": other_sections,
                    }
                ],
            }
        )

    return coverage, subjects_tree, unassigned_section_questions, section_title_lookup, retention(overall)


def _compute_error_cause_trend(
    conn: sqlite3.Connection,
    zone: ZoneInfo,
    today: datetime.date,
    now: float,
    visible_sql: str,
) -> dict[str, Any]:
    """Count 6-dimension error-cause trends over the last 30 days by event date."""
    window_days = 30
    start_30_date = today - timedelta(days=window_days - 1)
    start_60_date = today - timedelta(days=window_days * 2 - 1)
    start_30_ts = datetime.combine(start_30_date, datetime.min.time(), zone).timestamp()
    start_60_ts = datetime.combine(start_60_date, datetime.min.time(), zone).timestamp()

    daily_map: dict[str, dict[str, int]] = {
        (start_30_date + timedelta(days=i)).isoformat(): {
            cause: 0 for cause in ERROR_CAUSE_ORDER
        }
        for i in range(window_days)
    }
    daily_totals: dict[str, int] = {d: 0 for d in daily_map}
    count_30d: dict[str, int] = {cause: 0 for cause in ERROR_CAUSE_ORDER}
    prev_30d: dict[str, int] = {cause: 0 for cause in ERROR_CAUSE_ORDER}
    unannotated_30d = 0

    state_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(practice_review_state)").fetchall()
    }
    first_causes_expr = (
        "CASE WHEN COALESCE(r.first_error_causes_json, '') != '' "
        "THEN r.first_error_causes_json ELSE n.error_causes_json END"
        if "first_error_causes_json" in state_cols
        else "n.error_causes_json"
    )

    events: list[tuple[float, str]] = []

    # 1. Initial mistake capture events (excluding ones created by a review event at the same timestamp).
    initial_rows = conn.execute(
        f"""
        SELECT r.first_wrong_at AS ts, {first_causes_expr} AS causes_json
        FROM practice_review_state r
        JOIN notebook_entries n ON n.id = r.entry_id
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE {visible_sql}
          AND r.is_mistake = 1
          AND r.first_wrong_at >= ? AND r.first_wrong_at <= ?
          AND NOT EXISTS (
              SELECT 1 FROM practice_review_events e
              WHERE e.entry_id = r.entry_id AND ABS(e.reviewed_at - r.first_wrong_at) < 0.001
          )
        """,  # nosec B608
        (start_60_ts, now),
    ).fetchall()
    events.extend((float(r["ts"]), str(r["causes_json"] or "[]")) for r in initial_rows)

    # 2. Failed or partial practice review submissions, anchored on reviewed_at.
    review_rows = conn.execute(
        f"""
        SELECT e.reviewed_at AS ts,
               CASE WHEN COALESCE(e.error_causes_json, '[]') NOT IN ('', '[]')
                    THEN e.error_causes_json
                    ELSE n.error_causes_json
               END AS causes_json
        FROM practice_review_events e
        JOIN notebook_entries n ON n.id = e.entry_id
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE {visible_sql}
          AND (e.rating = 'again' OR e.verdict IN ('incorrect', 'partial'))
          AND e.reviewed_at >= ? AND e.reviewed_at <= ?
        """,  # nosec B608
        (start_60_ts, now),
    ).fetchall()
    events.extend((float(r["ts"]), str(r["causes_json"] or "[]")) for r in review_rows)

    # 3. Subsequent mistake re-imports or exam mistake additions, anchored on occurred_at.
    has_mistake_events = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_mistake_events'"
        ).fetchone()
        is not None
    )
    if has_mistake_events:
        extra_rows = conn.execute(
            f"""
            SELECT m.occurred_at AS ts, m.error_causes_json AS causes_json
            FROM practice_mistake_events m
            JOIN notebook_entries n ON n.id = m.entry_id
            LEFT JOIN sessions s ON s.id = n.session_id
            WHERE {visible_sql}
              AND m.occurred_at >= ? AND m.occurred_at <= ?
            """,  # nosec B608
            (start_60_ts, now),
        ).fetchall()
        events.extend((float(r["ts"]), str(r["causes_json"] or "[]")) for r in extra_rows)

    for ts, raw_causes in events:
        try:
            parsed = normalize_error_causes(json.loads(raw_causes))
        except ValueError:
            parsed = []
        day_iso = datetime.fromtimestamp(ts, zone).date().isoformat()
        in_current_30 = ts >= start_30_ts and day_iso in daily_map
        if in_current_30:
            if not parsed:
                unannotated_30d += 1
                continue
            daily_totals[day_iso] += len(parsed)
            for cause in parsed:
                daily_map[day_iso][cause] += 1
                count_30d[cause] += 1
        else:
            for cause in parsed:
                prev_30d[cause] += 1

    all_time_rows = conn.execute(
        f"""
        SELECT j.value AS cause, COUNT(*) AS cnt
        FROM notebook_entries n
        LEFT JOIN sessions s ON s.id = n.session_id
        JOIN json_each(n.error_causes_json) j
        WHERE {visible_sql}
        GROUP BY j.value
        """,  # nosec B608
    ).fetchall()
    all_time_by_cause = {str(r["cause"]): int(r["cnt"] or 0) for r in all_time_rows}

    total_events_30d = sum(count_30d.values())
    causes_summary = [
        {
            "cause": cause,
            "count_30d": count_30d[cause],
            "previous_30d": prev_30d[cause],
            "all_time_questions": all_time_by_cause.get(cause, 0),
            "share_30d": round(count_30d[cause] / total_events_30d, 4)
            if total_events_30d > 0
            else 0.0,
        }
        for cause in ERROR_CAUSE_ORDER
    ]
    return {
        "window_days": window_days,
        "start_date": start_30_date.isoformat(),
        "end_date": today.isoformat(),
        "total_events": total_events_30d,
        "unannotated_events": unannotated_30d,
        "causes": causes_summary,
        "daily": [
            {
                "date": day_iso,
                "total": daily_totals[day_iso],
                "counts": daily_map[day_iso],
            }
            for day_iso in sorted(daily_map)
        ],
    }


def _compute_stubborn_top10(
    conn: sqlite3.Connection,
    visible_sql: str,
    section_titles: dict[str, str],
    now: float,
) -> list[dict[str, Any]]:
    """Return Top 10 stubborn questions with at least 3 review lapses."""
    has_plans = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_variant_plans'"
        ).fetchone()
        is not None
    )
    plan_expr = (
        "EXISTS(SELECT 1 FROM question_variant_plans vp WHERE vp.entry_id = n.id)"
        if has_plans
        else "0"
    )
    rows = conn.execute(
        f"""
        SELECT n.id, n.question, COALESCE(n.question_type, '') AS question_type,
               COALESCE(n.difficulty, '') AS difficulty,
               COALESCE(n.textbook_section_id, '') AS textbook_section_id,
               n.error_causes_json, n.resolved,
               r.lapses, r.review_count, {DUE_AT_SQL} AS due_at,
               {plan_expr} AS has_variant_plan
        FROM notebook_entries n
        {REVIEW_JOINS}
        LEFT JOIN sessions s ON s.id = n.session_id
        WHERE {visible_sql}
          AND r.lapses >= 3
        ORDER BY r.lapses DESC, n.resolved ASC, due_at ASC, n.id ASC
        LIMIT 10
        """,  # nosec B608
        (now,),
    ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        raw_stem = " ".join(strip_pdf_excerpt_images(str(row["question"] or "")).split())
        preview = raw_stem if len(raw_stem) <= 160 else raw_stem[:159] + "…"
        sec_id = str(row["textbook_section_id"] or "").strip()
        try:
            causes = normalize_error_causes(json.loads(row["error_causes_json"] or "[]"))
        except ValueError:
            causes = []
        items.append(
            {
                "entry_id": int(row["id"]),
                "question_preview": preview,
                "question_type": str(row["question_type"] or ""),
                "difficulty": str(row["difficulty"] or ""),
                "textbook_section_id": sec_id,
                "textbook_section_title": section_titles.get(sec_id, sec_id),
                "lapses": int(row["lapses"] or 0),
                "review_count": int(row["review_count"] or 0),
                "resolved": bool(row["resolved"]),
                "due_at": float(row["due_at"]) if row["due_at"] is not None else None,
                "error_causes": causes,
                "has_variant_plan": bool(row["has_variant_plan"]),
            }
        )
    return items


def analytics(conn: sqlite3.Connection, timezone: str, days: int, now: float) -> dict:
    if days not in {7, 30, 90}:
        raise ValueError("Choose 7, 30 or 90 days")
    day_bounds(timezone, now)
    zone = ZoneInfo(timezone)
    today = datetime.fromtimestamp(now, zone).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, datetime.min.time(), zone).timestamp()
    daily = {
        (first + timedelta(days=i)).isoformat(): {"questions": 0, "mistakes": 0, "reviews": 0}
        for i in range(days)
    }
    sources: dict[str, dict] = {}
    conn.create_function(
        "practice_day", 1, lambda ts: datetime.fromtimestamp(ts, zone).date().isoformat()
    )
    # Membership is historical; resolving a mistake does not erase its first-wrong date.
    queries = {
        "questions": ("", "n.created_at", ""),
        "mistakes": (
            "JOIN practice_review_state r ON r.entry_id=n.id",
            "r.first_wrong_at",
            "AND r.is_mistake=1",
        ),
        "reviews": (
            "JOIN practice_review_events e ON e.entry_id=n.id",
            "e.reviewed_at",
            "",
        ),
    }
    visible_sql = _visible_entries_sql(conn, "n")
    for metric, (join, timestamp, extra) in queries.items():
        rows = conn.execute(
            f"""SELECT practice_day({timestamp}) AS day,
                COALESCE(NULLIF(n.source, ''), 'deep_question') AS source, COUNT(*) AS count
                FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id {join}
                WHERE {visible_sql} {extra} AND {timestamp}>=? AND {timestamp}<=?
                GROUP BY day, source""",  # nosec B608 - identifiers and scope are internal literals
            [start, now],
        )
        for row in rows:
            daily[row["day"]][metric] += row["count"]
            source = sources.setdefault(
                row["source"],
                {"source": row["source"], "questions": 0, "mistakes": 0, "reviews": 0},
            )
            source[metric] += row["count"]

    coverage, curriculum_mastery, unassigned_count, section_titles, memory = (
        _compute_curriculum_and_coverage(conn, visible_sql, now)
    )
    error_cause_trend = _compute_error_cause_trend(conn, zone, today, now, visible_sql)
    stubborn_questions = _compute_stubborn_top10(conn, visible_sql, section_titles, now)

    return {
        "timezone": timezone,
        "days": days,
        "start_date": first.isoformat(),
        "end_date": today.isoformat(),
        "updated_at": now,
        "daily": [{"date": date, **counts} for date, counts in daily.items()],
        "sources": sorted(sources.values(), key=lambda row: row["source"]),
        "totals": {key: sum(row[key] for row in daily.values()) for key in queries},
        **memory,
        "first_attempt_coverage": coverage,
        "unassigned_section_questions": unassigned_count,
        "curriculum_mastery": curriculum_mastery,
        "error_cause_trend": error_cause_trend,
        "stubborn_questions": stubborn_questions,
    }
