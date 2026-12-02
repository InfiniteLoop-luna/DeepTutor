"""Read reviewed exercises in place. No imports, model calls, or learner-state writes.

The built index identifies published question revisions. The current profile, source
classification, non-personal interpretation, suppression policy, raw/render evidence
and authoring batch must *still* agree on each read. Never return the underlying
records directly: they contain local filenames, reviewer details and private paths.
"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from deeptutor.services.practice.local_exercise_config import (
    LocalExerciseError,
    local_exercise_paths,
)
from deeptutor.services.practice.pdf_math import format_exercise_text

_SUBJECTS = {"数学": "math", "物理": "physics"}
_SHA = re.compile(r"[0-9a-f]{64}")
_NUMBER = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)*")
_GRADE = re.compile(r"high-[123]")
_UNSAFE = re.compile(
    r"(?:[a-z]+://|\bfile:|[A-Za-z]:[\\/]|\\\\|(?:^|\s)/(?:home|Users|mnt|tmp)/"
    r"|(?:raw|processed|profile|question-bank)/|[\w.+-]+@[\w.-]+\.\w+|1[3-9]\d{9}"
    r"|<\s*/?(?:script|img|iframe|svg|a\s)|!\[|\]\(|姓名[:：]|学号[:：]|我的作答|学生作答[:：])",
    re.IGNORECASE,
)
_FIGURE = re.compile(r"如[下右左上]?图|见[下右左上]?图|[下右左上]图|图[中示]|(?:figure|diagram) (?:above|below)", re.I)


def _inside(directory: Path, relative: str | Path) -> Path:
    # Disallow redirections (including Windows junctions) for source-controlled refs.
    path = directory / relative
    resolved = path.resolve()
    if resolved == directory or not resolved.is_relative_to(directory) or path != resolved:
        raise ValueError("Invalid reference")
    return resolved


def _text(path: Path, maximum: int = 32 * 1024 * 1024) -> str:
    if not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("Invalid local file")
    return path.read_text(encoding="utf-8-sig")


def _json(path: Path) -> dict:
    data = json.loads(_text(path))
    if not isinstance(data, dict):
        raise ValueError("Invalid catalog object")
    return data


def _records(data: dict, key: str) -> list[dict]:
    result = data[key]
    if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
        raise ValueError("Invalid catalog records")
    return result


def _metadata(text: str) -> dict[str, str]:
    # Only consume top-level scalar keys in frontmatter, never fall back to body text.
    header = re.match(r"\A---[ \t]*\n(.*?)\n---(?:\n|$)", text, re.S)
    if not header:
        raise ValueError("Missing frontmatter")
    pairs = re.findall(r"^([a-z_0-9]+):[ \t]*([^\n]*)$", header[1], re.M)
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Ambiguous frontmatter")
    return {k: v.strip() for k, v in pairs}


def _file_matches(path: Path, digest: str, size: int) -> bool:
    if not _SHA.fullmatch(digest) or type(size) is not int or not 0 < size <= 256 * 1024**2:
        return False
    if not path.is_file() or path.stat().st_size != size:
        return False
    checksum = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest() == digest


def _safe(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= 20000 and not _UNSAFE.search(value)


def _group(rows: list[dict], key: str) -> dict[str, list[dict]]:
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return groups


def _verified_pages(root: Path, sha: str, snapshots: dict) -> int:
    rows = snapshots.get(sha, [])
    if len(rows) != 1:
        return 0
    snapshot = rows[0]
    raw = _inside(root, "raw")
    stored = Path(snapshot["snapshot_path"])
    path = _inside(raw, stored if stored.is_absolute() else root / stored)
    if not _file_matches(path, sha, snapshot["bytes"]):
        return 0
    folder = _inside(root, f"processed/pdf-pages/{sha}")
    render = _json(_inside(folder, "render_manifest.json"))
    count = render["page_count"]
    if (
        type(count) is not int or not 1 <= count <= 4096 or render.get("pdf_sha256") != sha
        or render.get("target_complete") is not True or render.get("document_complete") is not True
        or render.get("dpi") != 160 or len(_records(render, "pages")) != count
    ):
        return 0
    for number, page in enumerate(render["pages"], 1):
        if type(page.get("page")) is not int or page["page"] != number or not _file_matches(
            _inside(folder, f"page-{number:04d}.png"), page["sha256"], page["bytes"]
        ):
            return 0
    return count


def _source_ok(rows: list[dict], grade: str, subject: str) -> bool:
    # If aliases with the same SHA disagree in privacy/scope, withhold that SHA.
    return bool(rows) and all(
        row.get("grade") == grade and row.get("subject") == subject and row.get("scope_status") == "current"
        and row.get("extension") == ".pdf" and row.get("material_type") in {"exam", "exercise"}
        and row.get("classification", {}).get("student_owner_status") == "none"
        and not row["classification"].get("student_owner")
        for row in rows
    )


def _checked(root: Path, question: dict, sha: str, reviews: dict) -> str | None:
    history = question.get("solutions", [])
    if not history:
        return None
    revs = [s["revision"] for s in history]
    if any(type(r) is not int or r < 1 for r in revs) or revs != sorted(set(revs)):
        return None
    sol = history[-1]  # never fall back to a revision superseded by rejection
    if sol.get("origin") != "ai_generated" or sol.get("state") != "reasoning_checked":
        return None
    steps = sol.get("steps")
    if not _safe(sol.get("answer")) or not isinstance(steps, list) or not steps or not all(map(_safe, steps)):
        return None
    ref = sol.get("review_ref", "")
    if not isinstance(ref, str) or not re.fullmatch(r"processed/solution-reviews/[A-Za-z0-9_.-]+\.json", ref):
        return None
    if ref not in reviews:
        reviews[ref] = _records(_json(_inside(root, ref)), "reviews")
    rows = [r for r in reviews[ref] if r.get("source_sha256") == sha and question["local_id"] in r.get("local_ids", [])]
    if len(rows) != 1 or rows[0].get("result") != "pass" or not rows[0].get("checks") or not sol.get("checks"):
        return None
    answer_text = format_exercise_text(sol["answer"], split_choices=False, split_subquestions=True)
    formatted_steps = [
        f"{idx}. {format_exercise_text(step, split_choices=False, split_subquestions=False)}"
        for idx, step in enumerate(steps, 1)
    ]
    return "\n\n".join([answer_text, "\n".join(formatted_steps)])


def _batch_items(root, sha, subject, grade, indexed, types, manifest, snapshots, suppressed, reviews):
    if sha in suppressed or not _SHA.fullmatch(sha) or not _source_ok(manifest.get(sha, []), grade, subject):
        return []
    batch = _json(_inside(root, f"question-bank/batches/{sha}.json"))
    source = batch["source"]
    if batch.get("schema_version") != 1 or not all(
        source.get(k) == v for k, v in (("sha256", sha), ("scope_status", "current"), ("grade", grade), ("subject", subject))
    ):
        return []
    prefix = f"knowledge/{grade}/{_SUBJECTS[subject]}/"
    ref = source["knowledge_ref"]
    if not isinstance(ref, str) or not ref.startswith(prefix) or not ref.endswith(".md"):
        return []
    note = _text(_inside(_inside(root, prefix), ref[len(prefix):]), 2 * 1024**2)
    meta = _metadata(note)
    if not all(meta.get(k) == v for k, v in (
        ("grade", grade), ("subject", subject), ("student_specific", "false"), ("status", "verified_source"),
        ("scope_status", "current"), ("extraction_status", "visual_review_complete"),
    )):
        return []
    # Multi-source reviews identify digests in the evidence table rather than in YAML.
    if meta.get("sha256") != sha and (meta.get("sha256") or f"`{sha}`" not in note):
        return []
    related = batch.get("related_answer_source")
    if related:
        paired = related["sha256"]
        if not _SHA.fullmatch(paired) or paired in suppressed or not _source_ok(manifest.get(paired, []), grade, subject):
            return []
        if not _verified_pages(root, paired, snapshots) or f"`{paired}`" not in note:
            return []
    count = _verified_pages(root, sha, snapshots)
    if not count:
        return []
    result = []
    originals = _group(_records(batch, "questions"), "local_id")
    for local, matches in originals.items():
        if not _NUMBER.fullmatch(local) or len(matches) != 1:
            continue
        item = matches[0]
        key = f"q-{sha}-{local}"
        published = indexed.get(key, [])
        if len(published) != 1 or any(published[0].get(k) != v for k, v in item.items()):
            continue
        if published[0].get("eligible_for_current") is not True or item.get("source_grade", grade) != grade:
            continue
        stem, pages = item["statement"], item["pages"]
        if not _safe(stem) or item.get("figures") or _FIGURE.search(stem) or item.get("relations"):
            continue
        if not isinstance(pages, list) or not pages or any(type(p) is not int or not 1 <= p <= count for p in pages):
            continue
        tags = item["type_ids"]
        if not tags or any(len(types.get(t, [])) != 1 or types[t][0]["subject"] != subject for t in tags):
            continue
        labels = [types[t][0]["title"] for t in tags]
        if not all(map(_safe, labels)):
            continue
        original = item.get("original_answer", {})
        source_answer = original.get("text") if original.get("status") == "present" else None
        formatted_stem = format_exercise_text(stem, split_choices=True, split_subquestions=True)
        formatted_source_answer = (
            format_exercise_text(source_answer, split_choices=False, split_subquestions=True)
            if _safe(source_answer)
            else None
        )
        result.append({
            "id": key, "subject": _SUBJECTS[subject], "stem": formatted_stem,
            "_raw_stem": stem, "source_label": f"{subject}资料 · {sha[:12]}",
            "page": pages[0], "number": local, "types": labels,
            "source_answer": formatted_source_answer,
            "checked_solution": _checked(root, item, sha, reviews),
        })
    return result


def list_local_exercises(*, subject: str = "", q: str = "", offset: int = 0, limit: int = 20) -> dict:
    """List current, text-only questions. Configuration is server-owned, never supplied by HTTP."""
    root, policy = local_exercise_paths()
    if root is None:
        return {"configured": False, "grade": "", "total": 0, "items": []}
    if subject not in {"", *_SUBJECTS.values()} or not 0 <= offset or not 1 <= limit <= 100 or len(q) > 200:
        raise ValueError("Invalid exercise filters")
    try:
        if not root.is_absolute() or not root.is_dir():
            raise ValueError
        root = root.resolve()
        if policy is None or not policy.is_absolute():
            raise ValueError
        deny = _json(policy)
        if deny.get("version") != 1 or not isinstance(deny.get("artifacts"), dict) or not all(map(_SHA.fullmatch, deny["artifacts"])):
            raise ValueError
        grade = _metadata(_text(_inside(root, "profile/student_profile.md")))["current_grade"]
        index = _json(_inside(root, "question-bank/index.json"))
        manifest = _json(_inside(root, "catalog/source_manifest.json"))
        if not _GRADE.fullmatch(grade) or index.get("schema_version") != 1:
            raise ValueError
        if index.get("current_grade") != grade or manifest.get("current_grade") != grade:
            raise ValueError
        sources = _group(_records(manifest, "records"), "sha256")
        snapshots = _group(_records(_json(_inside(root, "catalog/source_snapshots.json")), "records"), "sha256")
        indexed = _group(_records(index, "questions"), "id")
        types = _group(_records(index, "types"), "id")
        items, reviews = [], {}
        for sha, records in sorted(_group(_records(index, "sources"), "sha256").items()):
            if len(records) != 1:
                continue
            name = records[0].get("subject")
            if name in _SUBJECTS and (not subject or subject == _SUBJECTS[name]):
                items.extend(_batch_items(root, sha, name, grade, indexed, types, sources, snapshots, deny["artifacts"], reviews))
        query = q.strip().casefold()
        if query:
            items = [
                i for i in items
                if query in " ".join([i["stem"], i["_raw_stem"], i["source_label"], i["number"], *i["types"]]).casefold()
            ]
        page_items = [{k: v for k, v in item.items() if k != "_raw_stem"} for item in items[offset:offset + limit]]
        return {"configured": True, "grade": grade, "total": len(items), "items": page_items}
    except (OSError, UnicodeError, TypeError, ValueError, KeyError, AttributeError, IndexError, RuntimeError):
        raise LocalExerciseError("Local exercise catalog or access policy is unavailable.") from None
