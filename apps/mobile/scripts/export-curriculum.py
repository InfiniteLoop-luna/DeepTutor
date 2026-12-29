"""Refresh the offline textbook index from a full DeepTutor checkout."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

TARGET = Path(__file__).resolve().parents[1] / "src" / "textbooks.json"
SUBJECTS = ("math", "physics", "chemistry")


def catalog_rows(home: Path, database: Path | None = None) -> list[dict[str, str]]:
    os.environ["DEEPTUTOR_HOME"] = str(home)
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from deeptutor.services.practice.curriculum import get_question_bank_catalog
    from deeptutor.services.workbench.taxonomy import SUBJECT_BY_ID

    catalog = get_question_bank_catalog(database or home / "data/user/chat_history.db")
    subjects = {s.id: s for s in catalog.subjects if database or not s.custom}
    rows = []
    # Keep custom headings local to the authorized workspace. Never bundle them in a build.
    for key in (subjects if database else SUBJECTS):
        if key not in subjects or not subjects[key].volumes:
            raise ValueError(f"Missing standard textbook catalog for {key}. Check DEEPTUTOR_HOME.")
        subject = subjects[key]
        title = SUBJECT_BY_ID[key].zh if key in SUBJECT_BY_ID and not subject.custom else subject.title
        rows.append(dict(id=key, parent="", title=title, edition=subject.edition))
        for volume in subject.volumes:
            rows.append(dict(id=volume.id, parent=key, title=volume.title))
            for chapter in volume.chapters:
                rows.append(dict(id=chapter.id, parent=volume.id, title=f"第{chapter.number}章 {chapter.title}"))
                # On the server, 4.2 and 4.2.1 are siblings. Preserve its dot-prefix filtering.
                sections = {section.id for section in chapter.sections}
                for section in chapter.sections:
                    parent = section.id.rpartition(".")[0]
                    number = section.id.removeprefix(volume.id + "-")
                    if not section.number.replace(".", "").isdigit():
                        number = section.number  # e.g. 实验活动1
                    rows.append(dict(
                        id=section.id, parent=parent if parent in sections else chapter.id,
                        title=f"{number} {section.title}",
                    ))
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate textbook IDs")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path, help="DeepTutor workspace containing data/")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--sync-db", type=Path, help="Print the selected workspace catalog to stdout only")
    args = parser.parse_args()
    rows = catalog_rows(args.home.resolve(strict=True), args.sync_db)
    if args.sync_db:
        print(json.dumps(rows))
        return
    text = "[\n  " + ",\n  ".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n]\n"
    if args.check:
        if TARGET.read_text(encoding="utf-8") != text:
            raise SystemExit("Offline textbook index differs from the server catalog")
    else:
        TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(rows)} textbook nodes in {TARGET.name}")


if __name__ == "__main__":
    main()
