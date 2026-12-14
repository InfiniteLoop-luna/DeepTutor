"""Build a practice set from the current workspace's question bank."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import hashlib
from itertools import islice
import json
import sqlite3
import time
from typing import Annotated, Any, Literal, Self
import uuid
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from deeptutor.core.assessment import ErrorCause, normalize_error_causes

from .curriculum import db_path_from_conn, is_textbook_node_id, textbook_descendant_prefixes
from .importing import TYPES
from .parts import default_points
from .review_plan import DUE_AT_SQL, REVIEW_JOINS
from .scheduler import day_bounds
from .sets import PracticeSetConflict, PracticeSetStore

QuestionType = Literal["single_choice", "multi_choice", "fill_blank", "short_answer", "true_false", "multipart"]
Difficulty = Literal["easy", "medium", "hard"]
_CHAPTER_COUNTS = {"single_choice": 8, "multi_choice": 3, "fill_blank": 3, "short_answer": 3}
_TYPES = {**TYPES, "multiple_select": "multi_choice", "fill_in_blank": "fill_blank",
          "concept": "true_false", "qualitative": "short_answer", "解答题": "short_answer"}
_LEVELS = {"简单": "easy", "容易": "easy", "中等": "medium", "困难": "hard", "难": "hard"}


def canonical_question_type(raw: str) -> str:
    kind = (raw or "").strip().lower()
    return _TYPES.get(kind, kind)


class PracticeBlueprint(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    preset: Literal["weekly", "weakness", "chapter", "custom"] = "custom"
    section_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=200
    )
    error_causes: list[ErrorCause] = Field(default_factory=list, max_length=6)
    count: int | None = Field(default=None, strict=True, ge=1, le=200)
    type_counts: dict[QuestionType, Annotated[int, Field(strict=True, ge=0, le=200)]] = Field(
        default_factory=dict
    )
    difficulty_weights: dict[Difficulty, Annotated[int, Field(strict=True, ge=0, le=1000)]] = Field(
        default_factory=dict
    )
    duration_minutes: int | None = Field(default=None, strict=True, ge=1, le=2**53 - 1)
    use_variants: bool = Field(default=False, strict=True)
    generate_variants: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_constraints(self) -> Self:
        if self.preset == "chapter" and not self.section_ids:
            raise ValueError("Choose a chapter or section for a chapter assessment")
        if self.preset == "weakness" and not self.error_causes:
            raise ValueError("Choose at least one error cause for a weakness assessment")
        if self.type_counts and self.count is not None:
            raise ValueError("Use either count or type_counts")
        if not self.type_counts and self.count is None:
            if self.preset == "chapter":
                self.type_counts = _CHAPTER_COUNTS.copy()
                if "difficulty_weights" not in self.model_fields_set:
                    self.difficulty_weights = {"easy": 3, "medium": 5, "hard": 2}
            else:
                self.count = 10
        if not 1 <= self.total <= 200:
            raise ValueError("A blueprint must request 1 to 200 questions")
        if self.difficulty_weights and not sum(self.difficulty_weights.values()):
            raise ValueError("Supply at least one positive difficulty weight")
        return self

    @property
    def total(self) -> int:
        return self.count or sum(self.type_counts.values())


def _difficulty_targets(plan: PracticeBlueprint) -> dict[str, int]:
    """Allocate integer slots by largest remainder; break ties in textbook order."""
    if not plan.difficulty_weights:
        return {"*": plan.total}
    denominator = sum(plan.difficulty_weights.values())
    remainders = {}
    targets = {}
    for level in ("easy", "medium", "hard"):
        slots = plan.total * plan.difficulty_weights.get(level, 0)
        targets[level], remainders[level] = divmod(slots, denominator)
    extra = plan.total - sum(targets.values())
    for level in sorted(targets, key=remainders.get, reverse=True)[:extra]:
        targets[level] += 1
    return targets


def _candidates(conn: sqlite3.Connection, plan: PracticeBlueprint, timezone: str) -> list[dict]:
    now = time.time()
    day_bounds(timezone, now)
    local = datetime.fromtimestamp(now, ZoneInfo(timezone))
    monday = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    sections = set(plan.section_ids)
    week_start = monday.timestamp()
    db_path = db_path_from_conn(conn)
    prefixes = tuple(
        prefix
        for node in sections
        for prefix in textbook_descendant_prefixes(node, db_path=db_path)
    )
    for section in sections:
        if not is_textbook_node_id(section, db_path=db_path):
            raise ValueError(f"Unknown textbook section: {section}")
    causes = set(plan.error_causes)
    rows = conn.execute(
        f"""SELECT n.id AS entry_id, n.question_type, n.difficulty, n.parent_entry_id, n.parts_json,
                   COALESCE(n.textbook_section_id, '') AS textbook_section_id,
                   n.error_causes_json, r.first_wrong_at, r.is_mistake, COALESCE(r.lapses, 0) AS lapses,
                   {DUE_AT_SQL} AS due_at
            FROM notebook_entries n LEFT JOIN sessions s ON s.id=n.session_id
            {REVIEW_JOINS}
            WHERE (n.session_id IS NULL OR s.deleted_at IS NULL) AND COALESCE(n.result,'')!='voided'
            AND TRIM(n.question)!=''
            ORDER BY n.id""",  # nosec B608 - fixed review scheduling expression
        (now,),
    )
    originals = {}
    variants = []
    for row in rows:
        item = dict(row)
        item["question_type"] = canonical_question_type(item["question_type"])
        item["points"] = default_points(item.pop("parts_json"))
        level = (item["difficulty"] or "").strip().lower()
        item["difficulty"] = _LEVELS.get(level, level)
        section = item["textbook_section_id"]
        if sections and section not in sections and not section.startswith(prefixes):
            continue
        item["is_variant"] = bool(item["parent_entry_id"])
        item["due"] = bool(item["is_mistake"] and item["due_at"] <= now)
        if item["is_variant"]:
            if plan.use_variants or plan.generate_variants:
                variants.append(item)
            continue
        if causes and not causes.intersection(normalize_error_causes(json.loads(item["error_causes_json"] or "[]"))):
            continue
        if plan.preset == "weekly":
            recent = week_start <= (item["first_wrong_at"] or 0) <= now
            if not item["is_mistake"] or not (recent or item["lapses"] >= 2):
                continue
        originals[item["entry_id"]] = item

    # A fresh variant has no review history of its own. Its visible parent
    # supplies eligibility, while its own format and difficulty consume slots.
    pool = [*originals.values(), *(v for v in variants if v["parent_entry_id"] in originals)]
    pool.sort(key=lambda q: (q["is_variant"], not q["due"], -q["lapses"], q["due_at"], q["entry_id"]))
    coverage = Counter()
    targets = _difficulty_targets(plan)
    for item in pool:
        key = (item["is_variant"], item["textbook_section_id"])
        item["round"] = coverage[key]
        # An out-of-quota source may seed a new variant, but cannot count as
        # coverage of its section until a question from there can be selected.
        if plan.type_counts and not plan.type_counts.get(item["question_type"]):
            continue
        if plan.difficulty_weights and not targets.get(item["difficulty"]):
            continue
        coverage[key] += 1
    if plan.preset == "chapter":
        pool.sort(key=lambda q: (q["is_variant"], q["round"]))
    else:
        pool.sort(key=lambda q: (q["is_variant"], not q["due"], q["round"]))
    return pool


def _allocate(pool: list[dict], plan: PracticeBlueprint) -> tuple[list[dict], dict, dict]:
    """Match type and difficulty quotas by augmenting paths in a small bipartite graph.

    Each type/level edge has one unit of capacity per eligible question.
    Reversing an assignment lets a scarce slot use a question previously
    taken by a type that also has alternatives. Only the cheapest prefix of
    each bucket is needed, even for a very large bank.
    """
    types = dict(plan.type_counts) or {"*": plan.total}
    levels = _difficulty_targets(plan)
    buckets = defaultdict(list)
    for rank, item in enumerate(pool):
        kind = item["question_type"] if plan.type_counts else "*"
        level = item["difficulty"] if plan.difficulty_weights else "*"
        if types.get(kind) and levels.get(level) and len(buckets[kind, level]) < plan.total:
            # One variant costs more than rearranging every original question.
            cost = rank + (plan.total * len(pool) if item["is_variant"] else 0)
            buckets[kind, level].append((cost, item))
    taken = Counter()
    while sum(types.values()):
        # Shortest path from any unfilled type to any unfilled difficulty.
        # Negative reverse edges refund the cost of the displaced question.
        costs = {("type", kind): 0 for kind, slots in types.items() if slots}
        previous = {}
        edges = []
        for (kind, level), bucket in buckets.items():
            size = taken[kind, level]
            left, right = ("type", kind), ("level", level)
            if size < len(bucket):
                edges.append((left, right, bucket[size][0]))
            if size:
                edges.append((right, left, -bucket[size - 1][0]))
        for _ in range(len(types) + len(levels) - 1):
            changed = False
            for source, dest, cost in edges:
                if source in costs and costs[source] + cost < costs.get(dest, float("inf")):
                    costs[dest] = costs[source] + cost
                    previous[dest] = source
                    changed = True
            if not changed:
                break
        ends = [("level", k) for k, n in levels.items() if n and ("level", k) in costs]
        if not ends:
            break
        node = min(ends, key=costs.get)
        levels[node[1]] -= 1
        while node in previous:
            parent = previous[node]
            if node[0] == "level":
                taken[parent[1], node[1]] += 1
            else:
                taken[node[1], parent[1]] -= 1
            node = parent
        types[node[1]] -= 1
    selected = [pair for key, bucket in buckets.items() for pair in bucket[:taken[key]]]
    selected.sort(key=lambda pair: pair[0])
    if plan.type_counts:
        sequence = list(plan.type_counts)
        selected.sort(key=lambda pair: sequence.index(pair[1]["question_type"]))
    return (
        [item for _, item in selected],
        {k: n for k, n in types.items() if k != "*" and n},
        {k: n for k, n in levels.items() if k != "*" and n},
    )


def _with_stems(conn: sqlite3.Connection, result: dict) -> dict:
    # Store only the allocation in the retry record. Read at most 200 public
    # stems, including on a replay, so the record never copies solution data.
    ids = [item["entry_id"] for item in result["items"]]
    if ids:
        rows = conn.execute(
            """SELECT n.id, n.question, n.question_type, n.difficulty, n.parent_entry_id
               FROM notebook_entries n
               LEFT JOIN sessions s ON s.id=n.session_id WHERE s.deleted_at IS NULL
               AND n.id IN (SELECT value FROM json_each(?))""",
            (json.dumps(ids),),
        )
        stems = {row["id"]: row for row in rows}
        if len(stems) != len(ids):
            raise PracticeSetConflict("The saved questions have changed. Refresh the set.")
        for item in result["items"]:
            row = stems[item["entry_id"]]
            level = (row["difficulty"] or "").strip().lower()
            if (canonical_question_type(row["question_type"]) != item["question_type"]
                    or _LEVELS.get(level, level) != item["difficulty"]
                    or bool(row["parent_entry_id"]) != item["is_variant"]):
                raise PracticeSetConflict("The saved questions have changed. Refresh the set.")
            item["question"] = row["question"]
    return result


class _AssemblyStore(PracticeSetStore):
    def _claim(self, conn: sqlite3.Connection, request_id: str, signature: str, owner: str) -> dict | None:
        self._initialize(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS practice_assemblies (
                request_id TEXT PRIMARY KEY,
                signature TEXT NOT NULL,
                owner TEXT NOT NULL,
                started_at REAL NOT NULL,
                set_id TEXT REFERENCES practice_sets(id) ON DELETE CASCADE,
                result_json TEXT
            )
        """)
        row = conn.execute(
            """SELECT a.*, p.version FROM practice_assemblies a
               LEFT JOIN practice_sets p ON a.set_id=p.id WHERE request_id=?""",
            (request_id,),
        ).fetchone()
        if row:
            if row["signature"] != signature:
                raise PracticeSetConflict("The request ID was used with another blueprint")
            if row["result_json"]:
                if row["version"] != 0:
                    raise PracticeSetConflict("This set was already saved and has since been edited")
                return _with_stems(conn, json.loads(row["result_json"]))
            if row["owner"] == owner:
                return None
            if time.time() - row["started_at"] < 1800:
                raise PracticeSetConflict("This assembly is still in progress")
        conn.execute(
            """INSERT INTO practice_assemblies (request_id, signature, owner, started_at)
               VALUES (?, ?, ?, ?) ON CONFLICT(request_id) DO UPDATE SET
               owner=excluded.owner, started_at=excluded.started_at""",
            (request_id, signature, owner, time.time()),
        )
        return None

    def release(self, request_id: str, owner: str) -> None:
        with self.connect() as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='practice_assemblies'"
            ).fetchone():
                return  # the initial request rolled back the schema change
            conn.execute(
                "DELETE FROM practice_assemblies WHERE request_id=? AND owner=? AND set_id IS NULL",
                (request_id, owner),
            )

    def select(
        self,
        plan: PracticeBlueprint,
        timezone: str,
        request_id: str | None,
        owner: str,
        generated: tuple[list[int], list[str]] | None = None,
    ) -> tuple[dict, list[dict] | None]:
        """Return a complete response or the missing slots and their eligible seeds."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE" if request_id else "BEGIN")
            if request_id:
                signature = hashlib.sha256(
                    json.dumps([plan.model_dump(), timezone], sort_keys=True).encode()
                ).hexdigest()
                previous = self._claim(conn, request_id, signature, owner)
                if previous:
                    return previous, None
            pool = _candidates(conn, plan, timezone)
            chosen, missing_types, missing_difficulties = _allocate(pool, plan)
            missing = plan.total - len(chosen)
            gaps = {
                "missing": missing,
                "missing_types": missing_types,
                "missing_difficulties": missing_difficulties,
            }
            if request_id and plan.generate_variants and missing and generated is None:
                parents = (item for item in pool if not item["is_variant"])
                return gaps, list(islice(parents, 50))
            new_ids, warnings = generated or ([], [])
            result = {
                "id": None,
                "name": plan.name,
                "requested": plan.total,
                "items": [
                    {key: item[key] for key in ("entry_id", "question_type", "difficulty", "is_variant", "points")}
                    for item in chosen
                ],
                **gaps,
                "generated_count": len(new_ids),
                "warnings": warnings,
            }
            if request_id and chosen:
                set_id = uuid.uuid4().hex
                result["id"] = set_id
                conn.execute(
                    """INSERT INTO practice_sets (id, name, created_at, duration_minutes, blueprint_json)
                       VALUES (?, ?, ?, ?, ?)""",
                    (set_id, plan.name, time.time(), plan.duration_minutes, plan.model_dump_json()),
                )
                self._insert_items(conn, set_id, [(q["entry_id"], q["points"]) for q in chosen])
                conn.execute(
                    """UPDATE practice_assemblies SET set_id=?, result_json=?
                       WHERE request_id=? AND owner=?""",
                    (set_id, json.dumps(result), request_id, owner),
                )
            elif request_id:
                conn.execute("DELETE FROM practice_assemblies WHERE request_id=?", (request_id,))
            return _with_stems(conn, result), None


async def assemble_set(
    store: Any,
    blueprint: dict,
    *,
    timezone: str,
    save: bool,
    request_id: str | None = None,
    language: str = "zh",
) -> dict:
    """Shared entry point for the practice API and question_bank tool."""
    plan = PracticeBlueprint.model_validate(blueprint)
    repo = _AssemblyStore(store.db_path)
    key = (request_id or uuid.uuid4().hex) if save else None
    owner = uuid.uuid4().hex
    if not key or not plan.generate_variants:
        result, _ = await asyncio.to_thread(repo.select, plan, timezone, key, owner)
        return result

    # A cancelled coroutine cannot stop the worker thread. Let its transaction
    # finish before releasing a pending claim, including on the first read.
    async def select(generated: tuple[list[int], list[str]] | None = None):
        task = asyncio.create_task(asyncio.to_thread(repo.select, plan, timezone, key, owner, generated))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    # Do not keep a SQLite writer lock while the model is generating.
    try:
        from .assembly_variants import fill_variant_gaps

        result, seeds = await select()
        if seeds is None:
            return result
        generated = await fill_variant_gaps(store, seeds=seeds, language=language, **result)
        result, _ = await select(generated)
        return result
    finally:
        await asyncio.to_thread(repo.release, key, owner)
