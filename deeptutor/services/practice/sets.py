"""Saved, ordered practice sets referencing existing question bank entries."""

from __future__ import annotations

from collections.abc import Sequence
import json
import math
import sqlite3
import time
import uuid

from .parts import default_points, rescale_parts
from .storage import PracticeStore


class PracticeSetConflict(ValueError):
    """The editor opened an earlier version of this set."""


class PracticeSetStore(PracticeStore):
    @staticmethod
    def _initialize(conn: sqlite3.Connection) -> None:
        def columns(table: str) -> set[str]:
            return {
                row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))
            }

        set_fields = {
            "version": "INTEGER NOT NULL DEFAULT 0",
            "duration_minutes": "INTEGER",
            "blueprint_json": "TEXT NOT NULL DEFAULT '{}'",
        }
        triggers_ready = conn.execute(
            """SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name IN
               ('practice_sets_session_visibility', 'practice_sets_purged_session', 'practice_sets_deleted_entry')"""
        ).fetchone()[0] == 3
        if triggers_ready and set_fields.keys() <= columns("practice_sets") and "points" in columns("practice_set_items"):
            return
        # Reinspect the schema after acquiring the writer lock. Concurrent opens
        # and snapshots share this migration, including on the first request.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_sets (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_set_items (
                set_id TEXT NOT NULL REFERENCES practice_sets(id) ON DELETE CASCADE,
                entry_id INTEGER NOT NULL REFERENCES notebook_entries(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                PRIMARY KEY (set_id, entry_id)
            )
        """)
        existing_fields = columns("practice_sets")
        for field, definition in set_fields.items():
            if field not in existing_fields:
                conn.execute(f"ALTER TABLE practice_sets ADD COLUMN {field} {definition}")  # nosec B608
        if "points" not in columns("practice_set_items"):
            conn.execute("ALTER TABLE practice_set_items ADD COLUMN points REAL NOT NULL DEFAULT 1")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_practice_set_items_entry ON practice_set_items(entry_id)"
        )
        # Purging an archived session sets its notebook entries' session_id to
        # NULL; those questions become visible again just as they do on restore.
        for trigger, event, condition in (
            ("practice_sets_session_visibility", "AFTER UPDATE OF deleted_at",
             "(OLD.deleted_at IS NULL) != (NEW.deleted_at IS NULL)"),
            ("practice_sets_purged_session", "BEFORE DELETE", "OLD.deleted_at IS NOT NULL"),
        ):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {trigger} {event} ON sessions WHEN {condition}
                BEGIN
                    UPDATE practice_sets SET version=version+1 WHERE id IN (
                        SELECT i.set_id FROM notebook_entries n JOIN practice_set_items i ON i.entry_id=n.id
                        WHERE n.session_id=OLD.id
                    );
                END
            """)  # nosec B608 - fixed trigger definitions only
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS practice_sets_deleted_entry BEFORE DELETE ON notebook_entries
            BEGIN
                UPDATE practice_sets SET version=version+1 WHERE id IN (
                    SELECT set_id FROM practice_set_items WHERE entry_id=OLD.id
                );
            END
        """)

    def list_sets(self) -> list[dict]:
        with self.connect() as conn:
            self._initialize(conn)
            rows = conn.execute("""
                SELECT p.id, p.name,
                       CASE WHEN n.session_id IS NULL OR s.deleted_at IS NULL
                           THEN n.id END AS entry_id
                FROM practice_sets p
                LEFT JOIN practice_set_items i ON p.id = i.set_id
                LEFT JOIN notebook_entries n ON n.id = i.entry_id
                LEFT JOIN sessions s ON s.id = n.session_id
                ORDER BY p.created_at DESC, p.id, i.position
            """).fetchall()
        sets: dict[str, dict] = {}
        for row in rows:
            item = sets.setdefault(
                row["id"], {"id": row["id"], "name": row["name"], "entry_ids": []}
            )
            if row["entry_id"] is not None:
                item["entry_ids"].append(row["entry_id"])
        return list(sets.values())

    def create_set(self, name: str, entry_ids: list[int]) -> dict:
        set_id = uuid.uuid4().hex
        unique_ids = list(dict.fromkeys(entry_ids))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._initialize(conn)
            conn.execute(
                "INSERT INTO practice_sets (id, name, created_at) VALUES (?, ?, ?)",
                (set_id, name, time.time()),
            )
            weights = {
                row["id"]: default_points(row["parts_json"])
                for row in conn.execute(
                    "SELECT id, parts_json FROM notebook_entries WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(unique_ids),),
                )
            }
            self._insert_items(conn, set_id, [(key, weights.get(key, 1)) for key in unique_ids])
        return {"id": set_id, "name": name, "entry_ids": unique_ids}

    @staticmethod
    def _insert_items(
        conn: sqlite3.Connection,
        set_id: str,
        items: list[tuple[int, float]],
        positions: Sequence[int] | None = None,
    ) -> None:
        if not 1 <= len(items) <= 200:
            raise ValueError("A practice set must contain between 1 and 200 questions")
        if len({entry_id for entry_id, _ in items}) != len(items):
            raise ValueError("A question can appear only once in a practice set")
        if any(not math.isfinite(points) or points <= 0 for _, points in items):
            raise ValueError("Points must be positive and finite")
        result = conn.executemany(
            """
            INSERT INTO practice_set_items (set_id, entry_id, position, points)
            SELECT ?, n.id, ?, ? FROM notebook_entries n
            LEFT JOIN sessions s ON s.id = n.session_id
            WHERE n.id = ? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
            """,
            [
                (set_id, position, points, entry_id)
                for position, (entry_id, points) in zip(
                    range(len(items)) if positions is None else positions, items, strict=True
                )
            ],
        )
        if result.rowcount != len(items):
            raise LookupError("One or more questions are no longer available")

    @classmethod
    def _replace_visible_items(
        cls, conn: sqlite3.Connection, set_id: str, items: list[tuple[int, float]]
    ) -> None:
        current = conn.execute(
            """SELECT i.entry_id, s.deleted_at FROM practice_set_items i
               JOIN notebook_entries n ON n.id=i.entry_id LEFT JOIN sessions s ON s.id=n.session_id
               WHERE i.set_id=? ORDER BY i.position""",
            (set_id,),
        ).fetchall()
        new_order = {entry_id: position for position, (entry_id, _) in enumerate(items)}
        # Keep each archived question before its next surviving visible neighbour,
        # or at the end. A reorder must preserve the order of archived questions.
        next_visible = len(items)
        archived = []
        for row in reversed(current):
            entry_id = row["entry_id"]
            if row["deleted_at"] is not None:
                archived.append((entry_id, next_visible))
            elif entry_id in new_order:
                next_visible = new_order[entry_id]
        if not archived:
            conn.execute("DELETE FROM practice_set_items WHERE set_id=?", (set_id,))
            cls._insert_items(conn, set_id, items)
            return
        if len(items) + len(archived) > 200:
            raise ValueError(
                f"This set includes {len(archived)} questions from archived sessions. "
                f"Keep at most {200 - len(archived)} visible questions, or restore those "
                "sessions and remove their questions from the set."
            )
        conn.executemany(
            "DELETE FROM practice_set_items WHERE set_id=? AND entry_id=?",
            [(set_id, row["entry_id"]) for row in current if row["deleted_at"] is None],
        )
        reserved = set()
        visible_before = 0
        for archived_before, (entry_id, next_visible) in enumerate(reversed(archived)):
            visible_before = max(visible_before, next_visible)
            position = visible_before + archived_before
            reserved.add(position)
            conn.execute(
                "UPDATE practice_set_items SET position=? WHERE set_id=? AND entry_id=?",
                (position, set_id, entry_id),
            )
        positions = [p for p in range(len(items) + len(archived)) if p not in reserved]
        cls._insert_items(conn, set_id, items, positions)

    @staticmethod
    def _detail(conn: sqlite3.Connection, set_id: str) -> dict:
        header = conn.execute(
            "SELECT id, name, version, duration_minutes, blueprint_json FROM practice_sets WHERE id=?",
            (set_id,),
        ).fetchone()
        if not header:
            raise LookupError("Practice set not found")
        items = [
            dict(row)
            for row in conn.execute(
                """SELECT i.entry_id, i.points, n.question
                   FROM practice_set_items i JOIN notebook_entries n ON n.id=i.entry_id
                   LEFT JOIN sessions s ON s.id=n.session_id
                   WHERE i.set_id=? AND (n.session_id IS NULL OR s.deleted_at IS NULL)
                   ORDER BY i.position""",
                (set_id,),
            )
        ]
        return {
            "id": header["id"],
            "name": header["name"],
            "version": header["version"],
            "duration_minutes": header["duration_minutes"],
            "blueprint": json.loads(header["blueprint_json"]),
            "items": items,
            "entry_ids": [item["entry_id"] for item in items],
        }

    def get_set(self, set_id: str) -> dict:
        with self.connect() as conn:
            self._initialize(conn)
            if not conn.in_transaction:
                conn.execute("BEGIN")
            return self._detail(conn, set_id)

    def printable_set(self, set_id: str) -> dict:
        """Load one consistent, ordered worksheet and optional solution key."""
        with self.connect() as conn:
            self._initialize(conn)
            if not conn.in_transaction:
                conn.execute("BEGIN")
            header = conn.execute(
                "SELECT name, duration_minutes FROM practice_sets WHERE id=?", (set_id,)
            ).fetchone()
            if header is None:
                raise LookupError("Practice set not found")
            items = []
            for row in conn.execute(
                """SELECT n.id, i.points, n.question, n.options_json, n.correct_answer, n.explanation, n.parts_json
                   FROM practice_set_items i JOIN notebook_entries n ON n.id=i.entry_id
                   LEFT JOIN sessions s ON s.id=n.session_id
                   WHERE i.set_id=? AND s.deleted_at IS NULL ORDER BY i.position""",
                (set_id,),
            ):
                item = dict(row)
                item["options"] = json.loads(item.pop("options_json") or "{}")
                if parts := json.loads(item.pop("parts_json")):
                    item["parts"] = rescale_parts(parts, item["points"])
                items.append(item)
            if not items:
                raise LookupError("Practice set has no available questions")
            return {**dict(header), "items": items}

    def update_set(
        self,
        set_id: str,
        *,
        version: int,
        name: str,
        duration_minutes: int | None,
        blueprint: dict,
        items: list[tuple[int, float]],
    ) -> dict:
        blueprint_json = json.dumps(blueprint, allow_nan=False, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._initialize(conn)
            updated = conn.execute(
                """UPDATE practice_sets
                   SET name=?, duration_minutes=?, blueprint_json=?, version=version+1
                   WHERE id=? AND version=?""",
                (name, duration_minutes, blueprint_json, set_id, version),
            )
            if not updated.rowcount:
                if conn.execute("SELECT 1 FROM practice_sets WHERE id=?", (set_id,)).fetchone():
                    raise PracticeSetConflict(
                        "This practice set changed. Reload it before editing."
                    )
                raise LookupError("Practice set not found")
            self._replace_visible_items(conn, set_id, items)
            return self._detail(conn, set_id)

    def rename_set(self, set_id: str, name: str) -> bool:
        with self.connect() as conn:
            self._initialize(conn)
            result = conn.execute(
                "UPDATE practice_sets SET name=?, version=version+(name != ?) WHERE id=?",
                (name, name, set_id),
            )
            return bool(result.rowcount)

    def delete_set(self, set_id: str) -> bool:
        with self.connect() as conn:
            self._initialize(conn)
            return bool(conn.execute("DELETE FROM practice_sets WHERE id = ?", (set_id,)).rowcount)
