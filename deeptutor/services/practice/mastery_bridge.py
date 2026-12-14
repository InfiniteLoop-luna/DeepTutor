"""Bidirectional synchronization between Question Bank curriculum and MasteryPath.

Direction 1 (Question Bank -> MasteryPath):
* Weak curriculum chapters/sections launch or update a MasteryPath topic carrying
  unresolved mistakes as ``question_bank`` sources and mapping each section to a
  deterministic ``KnowledgePoint`` (``kp.curriculum_section_id``).
* Subsequent Question Bank practice reviews and lapses append ``LearningEvidence``
  onto the linked ``KnowledgePoint`` in ``LearningStore``.

Direction 2 (MasteryPath -> Question Bank):
* MasteryPath quiz/qualitative attempts carry ``kp.curriculum_section_id`` back to
  ``notebook_entries.textbook_section_id``.
* Clearing a ``KnowledgePoint`` gate or completing the full MasteryPath topic
  ("专题通关") stretches the FSRS-5 review interval (lowers repetitive review
  frequency) of linked Question Bank entries while respecting ``desired_retention``,
  load balancing, and stubborn-question variant verification gates.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

from .curriculum import (
    Chapter,
    CurriculumNodeMatch,
    QuestionBankCatalog,
    Section,
    find_curriculum_node,
    get_question_bank_catalog,
    textbook_descendant_prefixes,
)
from .custom_curriculum import initialize_custom_curricula
from .review_plan import balance_interval, initialize_plan, load_plan
from .scheduler import DAY, MAX_DAYS, interval_for

_LOG = logging.getLogger(__name__)

_MAX_CARRIED_MISTAKES = 14
_MAX_OBJECTIVES_PER_MODULE = 7


def _notebook_db_path(db_path: Path | None = None) -> Path | None:
    if db_path is not None:
        return Path(db_path)
    try:
        from deeptutor.services.session import get_sqlite_session_store

        return Path(get_sqlite_session_store().db_path)
    except Exception:
        return None


def _mastery_available() -> bool:
    from deeptutor.modules.catalog import module_enabled

    return bool(module_enabled("mastery"))


def _connect_practice_db(target: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(target, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _escape_like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _accessible_kb_source(kb_ref: str, label: str) -> dict[str, Any] | None:
    from deeptutor.modules.catalog import module_enabled

    if not kb_ref or not module_enabled("knowledge"):
        return None
    try:
        from deeptutor.multi_user.knowledge_access import resolve_kb
        from deeptutor.services.workspace.knowledge import library_request

        token = library_request.set(True)
        try:
            resource = resolve_kb(kb_ref, require_write=False)
            return {
                "id": f"src_kb_{uuid.uuid4().hex[:10]}",
                "kind": "knowledge_base",
                "source_id": resource.id,
                "label": label or resource.name,
            }
        finally:
            library_request.reset(token)
    except Exception:
        return None


def _build_curriculum_outline_plan(
    match: CurriculumNodeMatch,
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build module & objective blueprints aligned with the curriculum node."""
    entry_sections = {str(row.get("textbook_section_id") or "") for row in entries}
    mistake_sections = {
        str(row.get("textbook_section_id") or "")
        for row in entries
        if row.get("is_mistake") or row.get("result") in {"incorrect", "partial"}
    }

    def section_kp(sec: Section | Chapter) -> dict[str, str]:
        title = f"{sec.number} {sec.title}".strip()
        return {
            "name": title[:200],
            "type": "procedure",
            "curriculum_section_id": sec.id,
        }

    def chunk_chapter_modules(chap: Chapter, kps: list[dict[str, str]]) -> list[dict[str, Any]]:
        base_name = f"{chap.number} {chap.title}".strip()[:180]
        if len(kps) <= _MAX_OBJECTIVES_PER_MODULE:
            return [
                {
                    "name": base_name,
                    "objective": f"掌握 {base_name} 的核心方法并攻克关联错题",
                    "knowledge_points": kps,
                }
            ]
        chunks: list[dict[str, Any]] = []
        for idx in range(0, len(kps), _MAX_OBJECTIVES_PER_MODULE):
            part = idx // _MAX_OBJECTIVES_PER_MODULE + 1
            chunks.append(
                {
                    "name": f"{base_name} ({part})",
                    "objective": f"掌握 {base_name} 第 {part} 组知识点并完成错题迁移",
                    "knowledge_points": kps[idx : idx + _MAX_OBJECTIVES_PER_MODULE],
                }
            )
        return chunks

    if match.section is not None:
        parent_title = (
            f"{match.chapter.number} {match.chapter.title}".strip()
            if match.chapter is not None
            else match.subject.title
        )
        return [
            {
                "name": parent_title[:180],
                "objective": f"攻克 {match.section.number} {match.section.title} 的薄弱考点与错题",
                "knowledge_points": [section_kp(match.section)],
            }
        ]

    if match.chapter is not None:
        chap = match.chapter
        if not chap.sections:
            return chunk_chapter_modules(chap, [section_kp(chap)])
        kps = [section_kp(sec) for sec in chap.sections]
        if chap.id in entry_sections:
            kps.append(
                {
                    "name": f"{chap.number} {chap.title} · 综合应用"[:200],
                    "type": "procedure",
                    "curriculum_section_id": chap.id,
                }
            )
        return chunk_chapter_modules(chap, kps)

    volumes = (match.volume,) if match.volume is not None else match.subject.volumes
    all_chapters = [chap for vol in volumes for chap in vol.chapters]
    # Prioritize chapters with mistakes or questions when a whole volume/subject is selected.
    scored_chapters: list[tuple[int, int, Chapter]] = []
    for idx, chap in enumerate(all_chapters):
        has_mistake = any(
            sec_id == chap.id or sec_id.startswith(f"{chap.id}.") for sec_id in mistake_sections
        )
        has_entry = any(
            sec_id == chap.id or sec_id.startswith(f"{chap.id}.") for sec_id in entry_sections
        )
        priority = 0 if has_mistake else (1 if has_entry else 2)
        scored_chapters.append((priority, idx, chap))
    scored_chapters.sort()
    chosen_chapters = [chap for _, _, chap in scored_chapters[:8]]
    chosen_chapters.sort(key=lambda c: all_chapters.index(c))

    modules_out: list[dict[str, Any]] = []
    for chap in chosen_chapters:
        if not chap.sections:
            modules_out.extend(chunk_chapter_modules(chap, [section_kp(chap)]))
            continue
        active_secs = [
            sec
            for sec in chap.sections
            if any(
                sid == sec.id or sid.startswith(f"{sec.id}.")
                for sid in (mistake_sections or entry_sections)
            )
        ]
        chosen_secs = active_secs or list(chap.sections[:_MAX_OBJECTIVES_PER_MODULE])
        kps = [section_kp(sec) for sec in chosen_secs[:_MAX_OBJECTIVES_PER_MODULE]]
        modules_out.extend(chunk_chapter_modules(chap, kps))
    return modules_out[:12]


def _resolve_kp_for_entry_section(
    entry_section_id: str,
    kp_by_section: dict[str, str],
    fallback_kp_id: str,
) -> str:
    clean = str(entry_section_id or "").strip()
    if not clean:
        return fallback_kp_id
    if clean in kp_by_section:
        return kp_by_section[clean]
    # Match longest prefix section (e.g. b1-4.2.1 -> b1-4.2 -> b1-4).
    best_sec = ""
    best_kp = ""
    for sec_id, kp_id in kp_by_section.items():
        if sec_id and (clean.startswith(f"{sec_id}.") or clean.startswith(f"{sec_id}-")):
            if len(sec_id) > len(best_sec):
                best_sec = sec_id
                best_kp = kp_id
    return best_kp or fallback_kp_id


def _mistake_excerpt(entry: dict[str, Any]) -> str:
    parts = [str(entry.get("question") or "").strip()]
    options = entry.get("options") or {}
    if isinstance(options, dict) and options:
        opt_lines = [f"{k}. {v}" for k, v in options.items()]
        parts.append("\n".join(opt_lines))
    user_ans = str(entry.get("user_answer") or "").strip()
    if user_ans:
        parts.append(f"Learner wrong answer: {user_ans}")
    ref_ans = str(entry.get("correct_answer") or "").strip()
    if ref_ans:
        parts.append(f"Reference answer: {ref_ans}")
    causes = entry.get("error_causes") or []
    if causes:
        parts.append(f"Error causes: {', '.join(str(c) for c in causes)}")
    judgment = str(entry.get("ai_judgment") or "").strip()
    if judgment:
        parts.append(f"Diagnosis: {judgment[:400]}")
    return "\n\n".join(p for p in parts if p)[:3500]


def launch_mastery_for_curriculum_node(
    node_id: str,
    *,
    entry_ids: list[int] | None = None,
    include_kb: bool = True,
    now: float | None = None,
    db_path: Path | None = None,
    catalog: QuestionBankCatalog | None = None,
) -> dict[str, Any]:
    """Create or update a MasteryPath topic for a weak curriculum node and link mistakes."""
    from deeptutor.modules.catalog import require_module

    require_module("mastery")
    from deeptutor.learning import policy as learning_policy
    from deeptutor.learning.models import (
        ErrorRecord,
        ErrorType,
        KnowledgePoint,
        KnowledgeType,
        LearningEvidence,
        LearningModule,
        TopicMetadata,
        TopicSource,
        TopicSourceKind,
    )
    from deeptutor.learning.review_strategy import scheduler_for_progress
    from deeptutor.learning.service import LearningService
    from deeptutor.learning.storage import LearningStore
    from deeptutor.learning.topic_generation import materialize_modules

    moment = time.time() if now is None else now
    target_db = _notebook_db_path(db_path)
    if target_db is None:
        raise RuntimeError("Question notebook database path is unavailable")

    active_catalog = catalog or get_question_bank_catalog(db_path=target_db)
    match = find_curriculum_node(node_id, active_catalog, db_path=target_db)
    if match is None:
        raise LookupError(f"Unknown curriculum node: {node_id}")

    prefixes = textbook_descendant_prefixes(match.node_id, db_path=target_db)
    like_clauses = ["n.textbook_section_id = ?"] + [
        "n.textbook_section_id LIKE ? ESCAPE '\\'" for _ in prefixes
    ]
    where_params: list[Any] = [match.node_id, *(_escape_like_prefix(p) for p in prefixes)]

    requested_ids = [int(eid) for eid in (entry_ids or []) if int(eid) > 0]
    entries: list[dict[str, Any]] = []
    if target_db.is_file():
        conn = _connect_practice_db(target_db)
        try:
            extra_clause = ""
            if requested_ids:
                placeholders = ",".join("?" for _ in requested_ids)
                extra_clause = f" OR n.id IN ({placeholders})"
                where_params.extend(requested_ids)
            rows = conn.execute(
                f"""
                SELECT n.id, n.question, n.options_json, n.user_answer, n.correct_answer,
                       n.explanation, n.error_causes_json, n.ai_judgment, n.is_correct,
                       n.result, n.resolved, COALESCE(n.textbook_section_id, '') AS textbook_section_id,
                       COALESCE(n.mastery_path_id, '') AS mastery_path_id,
                       COALESCE(n.knowledge_point_id, '') AS knowledge_point_id,
                       COALESCE(r.is_mistake, 0) AS is_mistake,
                       COALESCE(r.lapses, 0) AS lapses,
                       n.updated_at
                FROM notebook_entries n
                LEFT JOIN sessions s ON s.id = n.session_id
                LEFT JOIN practice_review_state r ON r.entry_id = n.id
                WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
                  AND COALESCE(n.result, '') != 'voided'
                  AND (({' OR '.join(like_clauses)}){extra_clause})
                ORDER BY
                    (CASE WHEN COALESCE(n.resolved, 1) = 0 THEN 0 ELSE 1 END) ASC,
                    COALESCE(r.lapses, 0) DESC,
                    n.updated_at DESC,
                    n.id DESC
                """,  # nosec B608
                where_params,
            ).fetchall()
            for r in rows:
                try:
                    opts = json.loads(r["options_json"] or "{}")
                except ValueError:
                    opts = {}
                try:
                    causes = json.loads(r["error_causes_json"] or "[]")
                except ValueError:
                    causes = []
                entries.append(
                    {
                        "id": int(r["id"]),
                        "question": str(r["question"] or ""),
                        "options": opts if isinstance(opts, dict) else {},
                        "user_answer": str(r["user_answer"] or ""),
                        "correct_answer": str(r["correct_answer"] or ""),
                        "explanation": str(r["explanation"] or ""),
                        "error_causes": causes if isinstance(causes, list) else [],
                        "ai_judgment": str(r["ai_judgment"] or ""),
                        "is_correct": bool(r["is_correct"]),
                        "result": str(r["result"] or ""),
                        "resolved": bool(r["resolved"]),
                        "textbook_section_id": str(r["textbook_section_id"] or ""),
                        "is_mistake": bool(r["is_mistake"])
                        or str(r["result"] or "") in {"incorrect", "partial"}
                        or (not bool(r["is_correct"]) and str(r["result"] or "") != "ungraded"),
                        "lapses": int(r["lapses"] or 0),
                    }
                )
        finally:
            conn.close()

    requested_set = set(requested_ids)
    if requested_set:
        carried_mistakes = [row for row in entries if row["id"] in requested_set][
            :_MAX_CARRIED_MISTAKES
        ]
    else:
        unresolved = [row for row in entries if row["is_mistake"] and not row["resolved"]]
        any_mistakes = [row for row in entries if row["is_mistake"]]
        carried_mistakes = (unresolved or any_mistakes)[:_MAX_CARRIED_MISTAKES]

    topic_label = f"{match.subject.title} · {match.title}"
    goal_text = (
        f"系统攻克「{topic_label}」薄弱知识点，结合错题完成原理理解、变式诊断与通关验证。"
        if carried_mistakes
        else f"系统学习并掌握「{topic_label}」核心知识点。"
    )

    kb_source_info = (
        _accessible_kb_source(match.subject.kb_ref, match.subject.edition or match.subject.title)
        if include_kb
        else None
    )

    learning_store = LearningStore()
    learning_service = LearningService(learning_store)

    # Check if an active MasteryTopic already owns this exact curriculum node.
    existing_path_id = ""
    for progress_snap, topic_snap, _sess_cnt, _inter in learning_store.list_topic_snapshots(
        status="active"
    ):
        if topic_snap.metadata.curriculum_node_id == match.node_id:
            existing_path_id = progress_snap.book_id
            break

    outline_plan = _build_curriculum_outline_plan(match, entries)
    created_new = not bool(existing_path_id)

    if created_new:
        path_id = f"topic_{uuid.uuid4().hex}"
        sources: list[TopicSource] = [
            TopicSource(
                id=f"src_goal_{uuid.uuid4().hex[:8]}",
                kind=TopicSourceKind.GOAL,
                label="Learning goal",
                excerpt=goal_text,
                position=0,
            )
        ]
        kb_source_id = ""
        if kb_source_info is not None:
            kb_source_id = kb_source_info["id"]
            sources.append(
                TopicSource(
                    id=kb_source_id,
                    kind=TopicSourceKind.KNOWLEDGE_BASE,
                    source_id=kb_source_info["source_id"],
                    label=kb_source_info["label"],
                    position=len(sources),
                )
            )
        for m_row in carried_mistakes:
            src_id = f"src_qb_{path_id}_{m_row['id']}"
            preview = " ".join(m_row["question"].split())[:80] or f"Question #{m_row['id']}"
            sources.append(
                TopicSource(
                    id=src_id,
                    kind=TopicSourceKind.QUESTION_BANK,
                    source_id=str(m_row["id"]),
                    label=f"#{m_row['id']} {preview}",
                    excerpt=_mistake_excerpt(m_row),
                    position=len(sources),
                    metadata={
                        "entry_id": m_row["id"],
                        "textbook_section_id": m_row["textbook_section_id"],
                        "error_causes": m_row["error_causes"],
                    },
                )
            )

        modules = materialize_modules(path_id, outline_plan, strict=True)
        kp_sec_lookup = {kp.curriculum_section_id: kp.id for m in modules for kp in m.knowledge_points if kp.curriculum_section_id}
        fallback_kp = modules[0].knowledge_points[0].id
        sources_for_kp: dict[str, list[str]] = {}
        for m_row in carried_mistakes:
            target_kp_id = _resolve_kp_for_entry_section(
                m_row["textbook_section_id"], kp_sec_lookup, fallback_kp
            )
            sources_for_kp.setdefault(target_kp_id, []).append(f"src_qb_{path_id}_{m_row['id']}")

        for mod in modules:
            for kp in mod.knowledge_points:
                refs: list[str] = []
                if kb_source_id:
                    refs.append(kb_source_id)
                refs.extend(sources_for_kp.get(kp.id, ()))
                kp.topic_source_ids = list(dict.fromkeys(refs))

        metadata = TopicMetadata(
            path_id=path_id,
            goal=goal_text,
            description=f"{match.subject.edition} · {match.title}",
            emoji="🎯",
            map_seed=learning_store._default_map_seed(path_id),
            curriculum_subject_id=match.subject.id,
            curriculum_node_id=match.node_id,
        )
        learning_service.create_topic(
            path_id,
            name=match.title[:120],
            modules=modules,
            metadata=metadata,
            sources=sources,
        )
    else:
        path_id = existing_path_id

        def merge_existing(tx) -> None:
            topic = learning_store.get_topic(path_id, progress=tx.progress)
            existing_sources = tx.topic_sources()
            seen_qb_ids = {
                str(s.source_id)
                for s in existing_sources
                if s.kind == TopicSourceKind.QUESTION_BANK
            }
            new_sources_by_sec: dict[str, list[str]] = {}
            for m_row in carried_mistakes:
                if str(m_row["id"]) in seen_qb_ids:
                    continue
                if len(existing_sources) >= 24:
                    break
                src_id = f"src_qb_{path_id}_{m_row['id']}"
                preview = " ".join(m_row["question"].split())[:80] or f"Question #{m_row['id']}"
                existing_sources.append(
                    TopicSource(
                        id=src_id,
                        kind=TopicSourceKind.QUESTION_BANK,
                        source_id=str(m_row["id"]),
                        label=f"#{m_row['id']} {preview}",
                        excerpt=_mistake_excerpt(m_row),
                        position=len(existing_sources),
                        metadata={
                            "entry_id": m_row["id"],
                            "textbook_section_id": m_row["textbook_section_id"],
                            "error_causes": m_row["error_causes"],
                        },
                    )
                )
                seen_qb_ids.add(str(m_row["id"]))
                new_sources_by_sec.setdefault(m_row["textbook_section_id"], []).append(src_id)

            # Ensure curriculum_section_id is populated on matching objectives or add missing ones.
            existing_kps = [kp for mod in tx.progress.modules for kp in mod.knowledge_points]
            by_sec = {kp.curriculum_section_id: kp for kp in existing_kps if kp.curriculum_section_id}
            by_name = {kp.name.strip().casefold(): kp for kp in existing_kps}
            for mod_spec in outline_plan:
                target_mod = tx.progress.modules[0] if tx.progress.modules else None
                if target_mod is None:
                    mod_id = f"{path_id}_m0"
                    target_mod = LearningModule(
                        id=mod_id,
                        name=mod_spec["name"],
                        order=0,
                        objective=mod_spec["objective"],
                        knowledge_points=[],
                    )
                    tx.progress.modules.append(target_mod)
                for kp_spec in mod_spec["knowledge_points"]:
                    c_sec = kp_spec["curriculum_section_id"]
                    if c_sec in by_sec:
                        continue
                    named = by_name.get(kp_spec["name"].strip().casefold())
                    if named is not None and not named.curriculum_section_id:
                        named.curriculum_section_id = c_sec
                        by_sec[c_sec] = named
                        continue
                    if len(target_mod.knowledge_points) < _MAX_OBJECTIVES_PER_MODULE:
                        new_kp = KnowledgePoint(
                            id=f"{target_mod.id}_kp_{uuid.uuid4().hex[:8]}",
                            name=kp_spec["name"],
                            type=KnowledgeType(kp_spec["type"]),
                            module_id=target_mod.id,
                            curriculum_section_id=c_sec,
                        )
                        target_mod.knowledge_points.append(new_kp)
                        tx.progress.knowledge_types[new_kp.id] = new_kp.type
                        tx.progress.mastery_levels.setdefault(new_kp.id, 0.0)
                        by_sec[c_sec] = new_kp

            kp_sec_map = {
                kp.curriculum_section_id: kp
                for mod in tx.progress.modules
                for kp in mod.knowledge_points
                if kp.curriculum_section_id
            }
            fallback = (
                tx.progress.modules[0].knowledge_points[0]
                if tx.progress.modules and tx.progress.modules[0].knowledge_points
                else None
            )
            for sec_key, s_ids in new_sources_by_sec.items():
                kp_id = _resolve_kp_for_entry_section(
                    sec_key,
                    {k: v.id for k, v in kp_sec_map.items()},
                    fallback.id if fallback else "",
                )
                target_kp = next(
                    (
                        kp
                        for mod in tx.progress.modules
                        for kp in mod.knowledge_points
                        if kp.id == kp_id
                    ),
                    None,
                )
                if target_kp is not None:
                    target_kp.topic_source_ids = list(
                        dict.fromkeys([*target_kp.topic_source_ids, *s_ids])
                    )

            if topic is not None:
                topic.metadata.curriculum_subject_id = match.subject.id
                topic.metadata.curriculum_node_id = match.node_id
                topic.metadata.updated_at = moment
                tx.put_topic(topic.metadata, existing_sources)
            tx.touch()

        learning_store.mutate(path_id, merge_existing)

    # Seed initial mistake evidence on the mapped KnowledgePoints and persist notebook_entries links.
    progress = learning_store.load(path_id)
    assert progress is not None
    kp_by_section = {
        kp.curriculum_section_id: kp.id
        for mod in progress.modules
        for kp in mod.knowledge_points
        if kp.curriculum_section_id
    }
    all_kps = [kp for mod in progress.modules for kp in mod.knowledge_points]
    fallback_kp_id = all_kps[0].id if all_kps else ""

    linked_entry_ids: list[int] = []
    entry_kp_pairs: list[tuple[dict[str, Any], str]] = []
    for row in entries:
        target_kp_id = _resolve_kp_for_entry_section(
            row["textbook_section_id"], kp_by_section, fallback_kp_id
        )
        if not target_kp_id:
            continue
        entry_kp_pairs.append((row, target_kp_id))
        linked_entry_ids.append(row["id"])

    if entry_kp_pairs and target_db.is_file():
        conn = _connect_practice_db(target_db)
        try:
            with conn:
                initialize_custom_curricula(conn)
                for row, target_kp_id in entry_kp_pairs:
                    conn.execute(
                        """
                        UPDATE notebook_entries
                        SET mastery_path_id = ?, knowledge_point_id = ?
                        WHERE id = ?
                        """,
                        (path_id, target_kp_id, row["id"]),
                    )
        finally:
            conn.close()

    carried_ids = {m["id"] for m in carried_mistakes}
    carried_pairs = [
        (row, kp_id) for row, kp_id in entry_kp_pairs if row["id"] in carried_ids and row["is_mistake"]
    ]
    if carried_pairs:
        def seed_mistake_evidence(tx) -> None:
            scheduler = scheduler_for_progress(tx.progress)
            existing_ev_ids = {ev.evidence_id for ev in tx.progress.learning_evidence}
            existing_err_ids = {er.id for er in tx.progress.error_records}
            changed = False
            for row, kp_id in carried_pairs:
                kp_obj, mod_id, _ = learning_policy.find_knowledge_point(tx.progress, kp_id)
                if kp_obj is None:
                    continue
                ev_id = f"qb-handoff:{row['id']}"
                if ev_id not in existing_ev_ids:
                    ev = LearningEvidence(
                        evidence_id=ev_id,
                        question_id=f"qb:{row['id']}",
                        knowledge_point_id=kp_id,
                        timestamp=moment,
                        source="question_bank",
                        assessment_type="quiz",
                        result="partial" if row["result"] == "partial" else "incorrect",
                        quality=0.3 if row["result"] == "partial" else 0.0,
                        learner_answer=row["user_answer"][:500],
                        reference_answer=row["correct_answer"][:500],
                        feedback=row["ai_judgment"][:500],
                    )
                    tx.progress.learning_evidence.append(ev)
                    existing_ev_ids.add(ev_id)
                    state = tx.progress.repetition_states.get(kp_id) or scheduler.get_initial_state(
                        kp_obj.type,
                        now=moment,
                        desired_retention=tx.progress.desired_retention,
                    )
                    tx.progress.repetition_states[kp_id] = state
                    scheduler.schedule_review(state, kp_obj.type, ev, now=moment)
                    changed = True

                err_id = f"qb_err_{row['id']}"
                if err_id not in existing_err_ids and not row["resolved"]:
                    tx.progress.error_records.append(
                        ErrorRecord(
                            id=err_id,
                            question_id=f"qb:{row['id']}",
                            knowledge_point_id=kp_id,
                            module_id=mod_id,
                            error_type=ErrorType.APPLICATION_ERROR,
                            ai_confirmation=row["ai_judgment"][:300],
                            status="active",
                            created_at=moment,
                        )
                    )
                    existing_err_ids.add(err_id)
                    changed = True

            if changed:
                tx.progress.review_queue = scheduler.build_review_queue(tx.progress, now=moment)
                tx.touch()

        learning_store.mutate(path_id, seed_mistake_evidence)

    final_progress = learning_store.load(path_id)
    assert final_progress is not None
    summary = learning_policy.map_summary(final_progress, now=moment)
    opening_message = (
        f"我从题库「{topic_label}」带了 {len(carried_mistakes)} 道错题进入专题学习，请先结合这些错题帮我诊断薄弱点并开始针对性讲解与训练。"
        if carried_mistakes
        else f"我想开始系统学习「{topic_label}」专题，请按章节知识点带我逐步掌握。"
    )

    return {
        "path_id": path_id,
        "name": learning_policy.path_display_name(final_progress),
        "created": created_new,
        "curriculum_subject_id": match.subject.id,
        "curriculum_node_id": match.node_id,
        "curriculum_title": topic_label,
        "carried_mistake_ids": [m["id"] for m in carried_mistakes],
        "linked_entry_ids": linked_entry_ids,
        "knowledge_points": [
            {
                "id": kp.id,
                "name": kp.name,
                "curriculum_section_id": kp.curriculum_section_id,
                "status": learning_policy.objective_status(final_progress, kp),
            }
            for mod in final_progress.modules
            for kp in mod.knowledge_points
        ],
        "complete": bool(summary.get("complete")),
        "opening_message": opening_message,
    }


def _find_curriculum_linked_kp(
    textbook_section_id: str,
) -> tuple[str, str] | None:
    """Locate an active MasteryPath ``(path_id, kp_id)`` matching ``textbook_section_id``."""
    clean = str(textbook_section_id or "").strip()
    if not clean or not _mastery_available():
        return None
    try:
        from deeptutor.learning.storage import LearningStore

        store = LearningStore()
        best_match: tuple[int, float, str, str] | None = None
        for progress, _topic, _sc, _inter in store.list_topic_snapshots(status="active"):
            for mod in progress.modules:
                for kp in mod.knowledge_points:
                    c_sec = str(kp.curriculum_section_id or "").strip()
                    if not c_sec:
                        continue
                    if clean == c_sec:
                        rank = (1000 + len(c_sec), progress.updated_at, progress.book_id, kp.id)
                    elif clean.startswith(f"{c_sec}.") or clean.startswith(f"{c_sec}-"):
                        rank = (len(c_sec), progress.updated_at, progress.book_id, kp.id)
                    else:
                        continue
                    if best_match is None or rank > best_match:
                        best_match = rank
        if best_match is not None:
            return best_match[2], best_match[3]
    except Exception:
        _LOG.debug("Could not search MasteryPath topics for section %s", clean, exc_info=True)
    return None


def sync_practice_review_to_mastery(
    *,
    entry_id: int,
    request_id: str,
    rating: str,
    verdict: str | None,
    answer: str,
    hints_used: int = 0,
    now: float | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Reflect a Question Bank review submission onto its linked MasteryPath KnowledgePoint."""
    if not _mastery_available():
        return None
    target_db = _notebook_db_path(db_path)
    if target_db is None or not target_db.is_file():
        return None

    conn = _connect_practice_db(target_db)
    try:
        row = conn.execute(
            """
            SELECT id, COALESCE(mastery_path_id, '') AS mastery_path_id,
                   COALESCE(knowledge_point_id, '') AS knowledge_point_id,
                   COALESCE(textbook_section_id, '') AS textbook_section_id,
                   COALESCE(correct_answer, '') AS correct_answer
            FROM notebook_entries WHERE id = ?
            """,
            (entry_id,),
        ).fetchone()
        if row is None:
            return None
        path_id = str(row["mastery_path_id"] or "").strip()
        kp_id = str(row["knowledge_point_id"] or "").strip()
        sec_id = str(row["textbook_section_id"] or "").strip()
        ref_answer = str(row["correct_answer"] or "")

        if not (path_id and kp_id) and sec_id:
            inferred = _find_curriculum_linked_kp(sec_id)
            if inferred is not None:
                path_id, kp_id = inferred
                with conn:
                    conn.execute(
                        "UPDATE notebook_entries SET mastery_path_id=?, knowledge_point_id=? WHERE id=?",
                        (path_id, kp_id, entry_id),
                    )
    finally:
        conn.close()

    if not (path_id and kp_id):
        return None

    try:
        from deeptutor.learning import policy as learning_policy
        from deeptutor.learning.models import ErrorRecord, ErrorType, LearningEvidence
        from deeptutor.learning.review_strategy import scheduler_for_progress
        from deeptutor.learning.storage import LearningStore

        store = LearningStore()
        if not store.exists(path_id):
            return None

        moment = time.time() if now is None else now
        if rating == "again" or verdict == "incorrect":
            ev_result = "incorrect"
            quality = 0.0
        elif verdict == "partial" or (rating == "hard" and hints_used > 0):
            ev_result = "partial"
            quality = 0.5
        elif rating == "hard":
            ev_result = "correct"
            quality = 0.7
        elif rating == "easy":
            ev_result = "correct"
            quality = 1.0
        else:
            ev_result = "correct"
            quality = 0.9

        evidence_id = f"practice:{request_id}"

        def apply(tx) -> dict[str, Any] | None:
            kp_obj, mod_id, _ = learning_policy.find_knowledge_point(tx.progress, kp_id)
            if kp_obj is None:
                return None
            if any(ev.evidence_id == evidence_id for ev in tx.progress.learning_evidence):
                state = tx.progress.repetition_states.get(kp_id)
                return {
                    "path_id": path_id,
                    "knowledge_point_id": kp_id,
                    "applied": False,
                    "lapse_count": state.lapse_count if state else 0,
                }

            ev = LearningEvidence(
                evidence_id=evidence_id,
                question_id=f"qb:{entry_id}",
                knowledge_point_id=kp_id,
                timestamp=moment,
                source="practice",
                assessment_type="review",
                result=ev_result,  # type: ignore[arg-type]
                quality=quality,
                hints_used=max(0, int(hints_used or 0)),
                learner_answer=str(answer or "")[:500],
                reference_answer=ref_answer[:500],
            )
            tx.progress.learning_evidence.append(ev)
            scheduler = scheduler_for_progress(tx.progress)
            state = tx.progress.repetition_states.get(kp_id) or scheduler.get_initial_state(
                kp_obj.type,
                now=moment,
                desired_retention=tx.progress.desired_retention,
            )
            tx.progress.repetition_states[kp_id] = state
            scheduler.schedule_review(state, kp_obj.type, ev, now=moment)

            err_id = f"qb_err_{entry_id}"
            existing_err = next(
                (er for er in tx.progress.error_records if er.id == err_id), None
            )
            if ev_result == "incorrect":
                if existing_err is None:
                    tx.progress.error_records.append(
                        ErrorRecord(
                            id=err_id,
                            question_id=f"qb:{entry_id}",
                            knowledge_point_id=kp_id,
                            module_id=mod_id,
                            error_type=ErrorType.APPLICATION_ERROR,
                            status="active",
                            created_at=moment,
                        )
                    )
                else:
                    existing_err.status = "active"
            elif ev_result == "correct" and rating in {"good", "easy"} and existing_err is not None:
                existing_err.status = "graduated"

            tx.progress.review_queue = scheduler.build_review_queue(tx.progress, now=moment)
            tx.touch()
            tx.emit(
                "evidence.recorded",
                {
                    "evidence_id": evidence_id,
                    "knowledge_point_id": kp_id,
                    "source": "practice",
                    "result": ev_result,
                },
            )
            return {
                "path_id": path_id,
                "knowledge_point_id": kp_id,
                "applied": True,
                "result": ev_result,
                "lapse_count": state.lapse_count,
                "next_review_at": state.next_review_at,
            }

        _, outcome = store.mutate(path_id, apply)
        return outcome
    except Exception:
        _LOG.warning(
            "Could not sync practice review %s (entry %s) to MasteryPath %s/%s",
            request_id,
            entry_id,
            path_id,
            kp_id,
            exc_info=True,
        )
        return None


def sync_mastery_progress_to_practice(
    progress: Any,
    *,
    now: float | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Adjust FSRS-5 review frequency of linked Question Bank entries when MasteryPath gates clear."""
    from deeptutor.learning import policy as learning_policy

    all_kps = [kp for mod in progress.modules for kp in mod.knowledge_points]
    if not all_kps:
        return {"adjusted_entry_ids": [], "topic_completed": False}

    mastered_kps = [kp for kp in all_kps if learning_policy.is_mastered(progress, kp)]
    if not mastered_kps:
        return {"adjusted_entry_ids": [], "topic_completed": False}

    topic_completed = len(mastered_kps) == len(all_kps)
    sync_kind = "topic_pass" if topic_completed else "objective_pass"
    due_reason = "mastery_pass" if topic_completed else "mastery_objective"
    min_stability = 7.5 if topic_completed else 3.5
    stability_multiplier = 1.8 if topic_completed else 1.35
    min_extra_days = 3 if topic_completed else 1

    target_db = _notebook_db_path(db_path)
    if target_db is None or not target_db.is_file():
        return {"adjusted_entry_ids": [], "topic_completed": topic_completed}

    moment = time.time() if now is None else now
    all_kp_sections = {
        str(kp.curriculum_section_id or "").strip()
        for kp in all_kps
        if str(kp.curriculum_section_id or "").strip()
    }

    adjusted_ids: list[int] = []
    conn = _connect_practice_db(target_db)
    try:
        has_entries = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notebook_entries'"
        ).fetchone()
        if not has_entries:
            return {"adjusted_entry_ids": [], "topic_completed": topic_completed}

        conn.execute("BEGIN IMMEDIATE")
        try:
            initialize_custom_curricula(conn)
            initialize_plan(conn)
            plan = load_plan(conn)

            for kp in mastered_kps:
                c_sec = str(kp.curriculum_section_id or "").strip()
                sibling_secs = {
                    s for s in all_kp_sections if s != c_sec and s.startswith(f"{c_sec}.")
                }
                if c_sec:
                    rows = conn.execute(
                        """
                        SELECT n.id, n.is_correct, n.result, n.resolved, n.unreviewed_version,
                               COALESCE(n.textbook_section_id, '') AS textbook_section_id,
                               COALESCE(n.mastery_path_id, '') AS mastery_path_id,
                               COALESCE(n.knowledge_point_id, '') AS knowledge_point_id,
                               r.entry_id AS has_review_state,
                               r.is_mistake, r.first_wrong_at, r.due_at, r.interval_days,
                               r.ease, r.streak, r.lapses, r.review_count, r.last_review_at,
                               r.version, r.stability, r.memory_difficulty
                        FROM notebook_entries n
                        LEFT JOIN sessions s ON s.id = n.session_id
                        LEFT JOIN practice_review_state r ON r.entry_id = n.id
                        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
                          AND COALESCE(n.result, '') != 'voided'
                          AND (
                              (n.mastery_path_id = ? AND n.knowledge_point_id = ?)
                              OR n.textbook_section_id = ?
                              OR n.textbook_section_id LIKE ? ESCAPE '\\'
                          )
                        ORDER BY n.id ASC
                        """,
                        (progress.book_id, kp.id, c_sec, _escape_like_prefix(f"{c_sec}.")),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT n.id, n.is_correct, n.result, n.resolved, n.unreviewed_version,
                               COALESCE(n.textbook_section_id, '') AS textbook_section_id,
                               COALESCE(n.mastery_path_id, '') AS mastery_path_id,
                               COALESCE(n.knowledge_point_id, '') AS knowledge_point_id,
                               r.entry_id AS has_review_state,
                               r.is_mistake, r.first_wrong_at, r.due_at, r.interval_days,
                               r.ease, r.streak, r.lapses, r.review_count, r.last_review_at,
                               r.version, r.stability, r.memory_difficulty
                        FROM notebook_entries n
                        LEFT JOIN sessions s ON s.id = n.session_id
                        LEFT JOIN practice_review_state r ON r.entry_id = n.id
                        WHERE (n.session_id IS NULL OR s.deleted_at IS NULL)
                          AND COALESCE(n.result, '') != 'voided'
                          AND n.mastery_path_id = ? AND n.knowledge_point_id = ?
                        ORDER BY n.id ASC
                        """,
                        (progress.book_id, kp.id),
                    ).fetchall()

                kp_rep = progress.repetition_states.get(kp.id)
                kp_lapses = kp_rep.lapse_count if kp_rep is not None else 0

                for row in rows:
                    entry_sec = str(row["textbook_section_id"] or "")
                    # Skip sub-sections owned by a more specific sibling KnowledgePoint on this path.
                    if (
                        c_sec
                        and entry_sec != c_sec
                        and not (
                            row["mastery_path_id"] == progress.book_id
                            and row["knowledge_point_id"] == kp.id
                        )
                        and any(
                            entry_sec == sib or entry_sec.startswith(f"{sib}.")
                            for sib in sibling_secs
                        )
                    ):
                        continue

                    entry_id = int(row["id"])
                    if (
                        row["mastery_path_id"] != progress.book_id
                        or row["knowledge_point_id"] != kp.id
                    ):
                        conn.execute(
                            "UPDATE notebook_entries SET mastery_path_id=?, knowledge_point_id=? WHERE id=?",
                            (progress.book_id, kp.id, entry_id),
                        )

                    entry_lapses = int(row["lapses"] or 0)
                    gate_token = f"{sync_kind}:{entry_lapses}:{kp_lapses}"
                    already = conn.execute(
                        """
                        SELECT gate_token FROM practice_mastery_sync
                        WHERE entry_id=? AND path_id=? AND knowledge_point_id=? AND sync_kind=?
                        """,
                        (entry_id, progress.book_id, kp.id, sync_kind),
                    ).fetchone()
                    if already and already["gate_token"] == gate_token:
                        continue

                    old_stability = float(row["stability"] or 0.0)
                    old_interval = float(row["interval_days"] or 1.0)
                    old_due_at = float(row["due_at"] or moment)
                    boosted_stability = round(
                        max(old_stability * stability_multiplier, min_stability), 6
                    )
                    computed_days = interval_for(boosted_stability, plan.desired_retention)
                    min_days = 7 if topic_completed else 3
                    new_interval = min(
                        MAX_DAYS,
                        max(min_days, int(round(old_interval)) + min_extra_days, computed_days),
                    )
                    candidate_state: dict[str, Any] = {
                        "interval_days": new_interval,
                        "due_at": max(old_due_at, moment + new_interval * DAY),
                        "stability": boosted_stability,
                        "memory_difficulty": (
                            float(row["memory_difficulty"])
                            if row["memory_difficulty"] is not None
                            else 5.0
                        ),
                        "due_reason": due_reason,
                    }
                    if plan.balance:
                        balance_interval(conn, candidate_state, entry_id, plan.timezone)
                        if candidate_state["due_at"] < old_due_at:
                            candidate_state["due_at"] = old_due_at

                    was_mistake = (
                        int(row["is_mistake"])
                        if row["has_review_state"] is not None
                        else int(
                            str(row["result"] or "") in {"incorrect", "partial"}
                            or (not bool(row["is_correct"]) and str(row["result"] or "") != "ungraded")
                        )
                    )
                    next_version = (
                        int(row["version"] or 0) + 1
                        if row["has_review_state"] is not None
                        else int(row["unreviewed_version"] or 0) + 1
                    )
                    first_wrong = (
                        float(row["first_wrong_at"])
                        if row["first_wrong_at"] is not None
                        else moment
                    )

                    conn.execute(
                        """
                        INSERT INTO practice_review_state(
                            entry_id, is_mistake, first_wrong_at, due_at, interval_days,
                            ease, streak, lapses, review_count, last_review_at, version,
                            stability, memory_difficulty, due_reason
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(entry_id) DO UPDATE SET
                            due_at = excluded.due_at,
                            interval_days = excluded.interval_days,
                            stability = excluded.stability,
                            memory_difficulty = COALESCE(practice_review_state.memory_difficulty, excluded.memory_difficulty),
                            due_reason = excluded.due_reason,
                            version = excluded.version
                        """,
                        (
                            entry_id,
                            was_mistake,
                            first_wrong,
                            candidate_state["due_at"],
                            candidate_state["interval_days"],
                            float(row["ease"] or 2.5),
                            int(row["streak"] or 0),
                            entry_lapses,
                            int(row["review_count"] or 0),
                            row["last_review_at"] if row["last_review_at"] is not None else moment,
                            next_version,
                            candidate_state["stability"],
                            candidate_state["memory_difficulty"],
                            due_reason,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO practice_mastery_sync(
                            entry_id, path_id, knowledge_point_id, sync_kind, gate_token, applied_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(entry_id, path_id, knowledge_point_id, sync_kind) DO UPDATE SET
                            gate_token = excluded.gate_token,
                            applied_at = excluded.applied_at
                        """,
                        (entry_id, progress.book_id, kp.id, sync_kind, gate_token, moment),
                    )
                    adjusted_ids.append(entry_id)

            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()

    return {
        "adjusted_entry_ids": sorted(set(adjusted_ids)),
        "topic_completed": topic_completed,
        "due_reason": due_reason,
    }


def list_curriculum_mastery_links() -> dict[str, dict[str, Any]]:
    """Return active MasteryPath status indexed by curriculum node/section ID for analytics."""
    if not _mastery_available():
        return {}
    try:
        from deeptutor.learning import policy as learning_policy
        from deeptutor.learning.storage import LearningStore

        store = LearningStore()
        by_node: dict[str, dict[str, Any]] = {}
        for progress, topic, _sc, _inter in store.list_topic_snapshots(status="active"):
            summary = learning_policy.map_summary(progress)
            counts = summary.get("counts") or {}
            info = {
                "path_id": progress.book_id,
                "name": learning_policy.path_display_name(progress),
                "mastered": int(counts.get("mastered") or 0),
                "total": int(counts.get("total") or 0),
                "complete": bool(summary.get("complete")),
            }
            node_id = str(topic.metadata.curriculum_node_id or "").strip()
            if node_id:
                by_node[node_id] = info
            for mod in progress.modules:
                for kp in mod.knowledge_points:
                    c_sec = str(kp.curriculum_section_id or "").strip()
                    if c_sec and c_sec not in by_node:
                        kp_mastered = learning_policy.is_mastered(progress, kp)
                        by_node[c_sec] = {
                            "path_id": progress.book_id,
                            "name": learning_policy.path_display_name(progress),
                            "mastered": 1 if kp_mastered else 0,
                            "total": 1,
                            "complete": kp_mastered,
                        }
        return by_node
    except Exception:
        _LOG.debug("Could not load curriculum MasteryPath links", exc_info=True)
        return {}
