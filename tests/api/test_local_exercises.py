"""Unit and API tests for direct read-only local exercise browsing."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import auth as auth_router
from deeptutor.api.routers import practice
from deeptutor.services.auth import TokenPayload
from deeptutor.services.practice.local_exercise_config import (
    LocalExerciseError,
    can_read_local_exercises,
    local_exercise_paths,
)
from deeptutor.services.practice.local_exercises import list_local_exercises

_ENV_KEYS = (
    "DEEPTUTOR_LOCAL_EXERCISE_ROOT",
    "DEEPTUTOR_LOCAL_EXERCISE_SUPPRESSIONS",
    "DEEPTUTOR_LOCAL_EXERCISE_OWNER_ID",
    "DEEPTUTOR_HOME",
)


def _sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _clean_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
    if overrides:
        env.update(overrides)
    return env


class _SyntheticBank:
    """Minimal self-consistent synthetic knowledge root for unit tests."""

    def __init__(self, base: Path) -> None:
        self.root = (base / "kb").resolve()
        self.suppressions = (base / "artifact-suppressions.json").resolve()
        self.manifest_records: list[dict] = []
        self.snapshot_records: list[dict] = []
        self.sources: list[dict] = []
        self.questions: list[dict] = []
        self.types: list[dict] = [
            {"id": "math.func.mono", "subject": "数学", "title": "函数单调性"},
            {"id": "phys.kin.graph", "subject": "物理", "title": "运动学图像"},
        ]
        self.reviews: list[dict] = []
        self.set_profile("high-1")
        _write_json(self.suppressions, {"version": 1, "artifacts": {}})

    def set_profile(self, grade: str) -> None:
        profile = self.root / "profile" / "student_profile.md"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text(
            f"---\ntitle: Synthetic Profile\ncurrent_grade: {grade}\n---\n\nSynthetic.\n",
            encoding="utf-8",
        )

    def add_source(
        self,
        *,
        pdf_bytes: bytes,
        subject: str,
        grade: str = "high-1",
        scope_status: str = "current",
        student_owner_status: str = "none",
        student_owner: str | None = None,
        note_overrides: dict[str, str] | None = None,
        questions: list[dict] | None = None,
        document_complete: bool = True,
        tamper_png: bool = False,
        related_answer_source: dict | None = None,
    ) -> str:
        digest = _sha(pdf_bytes)
        subject_slug = {"数学": "math", "物理": "physics"}[subject]
        raw_path = self.root / "raw" / "wechat" / grade / subject / f"{digest[:12]}.pdf"
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_bytes(pdf_bytes)

        png_bytes = b"\x89PNG\r\n\x1a\n" + digest.encode("ascii")
        png_dir = self.root / "processed" / "pdf-pages" / digest
        png_dir.mkdir(parents=True, exist_ok=True)
        png_path = png_dir / "page-0001.png"
        png_path.write_bytes(png_bytes)
        recorded_png_sha = _sha(b"tampered") if tamper_png else _sha(png_bytes)
        _write_json(
            png_dir / "render_manifest.json",
            {
                "pdf_sha256": digest,
                "page_count": 1,
                "dpi": 160,
                "target_complete": True,
                "document_complete": document_complete,
                "pages": [{"page": 1, "sha256": recorded_png_sha, "bytes": len(png_bytes)}],
            },
        )

        self.manifest_records.append(
            {
                "sha256": digest,
                "grade": grade,
                "subject": subject,
                "scope_status": scope_status,
                "extension": ".pdf",
                "material_type": "exercise",
                "classification": {
                    "student_owner_status": student_owner_status,
                    "student_owner": student_owner,
                },
            }
        )
        self.snapshot_records.append(
            {
                "sha256": digest,
                "bytes": len(pdf_bytes),
                "snapshot_path": str(raw_path),
            }
        )

        meta = {
            "grade": grade,
            "subject": subject,
            "student_specific": "false",
            "status": "verified_source",
            "scope_status": scope_status,
            "extraction_status": "visual_review_complete",
            "sha256": digest,
        }
        if note_overrides:
            meta.update(note_overrides)
        note_rel = f"knowledge/{grade}/{subject_slug}/{digest[:12]}.md"
        note_path = self.root / note_rel
        note_path.parent.mkdir(parents=True, exist_ok=True)
        header = "\n".join(f"{k}: {v}" for k, v in meta.items() if v != "")
        extra_sha = f"\n`{related_answer_source['sha256']}`\n" if related_answer_source else ""
        note_path.write_text(f"---\n{header}\n---\n\n`{digest}`{extra_sha}", encoding="utf-8")

        if questions is not None:
            batch_payload: dict = {
                "schema_version": 1,
                "source": {
                    "sha256": digest,
                    "scope_status": scope_status,
                    "grade": grade,
                    "subject": subject,
                    "knowledge_ref": note_rel,
                },
                "questions": questions,
            }
            if related_answer_source:
                batch_payload["related_answer_source"] = related_answer_source
            _write_json(self.root / "question-bank" / "batches" / f"{digest}.json", batch_payload)
            self.sources.append(
                {
                    "sha256": digest,
                    "grade": grade,
                    "subject": subject,
                    "scope_status": scope_status,
                }
            )
            for item in questions:
                indexed = dict(item)
                indexed["id"] = f"q-{digest}-{item['local_id']}"
                indexed["source_sha256"] = digest
                indexed.setdefault("eligible_for_current", item.get("source_grade", grade) == "high-1")
                self.questions.append(indexed)
        return digest

    def write_catalogs(self, current_grade: str = "high-1") -> None:
        _write_json(
            self.root / "catalog" / "source_manifest.json",
            {"current_grade": current_grade, "records": self.manifest_records},
        )
        _write_json(
            self.root / "catalog" / "source_snapshots.json",
            {"records": self.snapshot_records},
        )
        _write_json(
            self.root / "question-bank" / "index.json",
            {
                "schema_version": 1,
                "current_grade": current_grade,
                "types": self.types,
                "sources": self.sources,
                "questions": self.questions,
            },
        )
        if self.reviews:
            _write_json(
                self.root / "processed" / "solution-reviews" / "review-01.json",
                {"reviews": self.reviews},
            )


class LocalExerciseConfigTests(unittest.TestCase):
    def test_unconfigured_defaults_allow_only_admin_empty_state(self) -> None:
        with patch.dict(os.environ, _clean_env(), clear=True):
            self.assertEqual(local_exercise_paths(), (None, None))
            self.assertTrue(can_read_local_exercises(user_id="u_admin", role="admin"))
            self.assertFalse(can_read_local_exercises(user_id="u_other", role="user"))

    def test_home_json_loads_strips_and_enforces_exact_owner_id(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-cfg-") as tmp:
            home = Path(tmp) / "home"
            root = (Path(tmp) / "kb").resolve()
            ledger = (Path(tmp) / "suppressions.json").resolve()
            _write_json(
                home / "data" / "system" / "local-exercises.json",
                {
                    "root": f"  {root}  ",
                    "suppressions": f" {ledger} ",
                    "owner_id": " u_owner ",
                },
            )
            with patch.dict(os.environ, _clean_env({"DEEPTUTOR_HOME": str(home)}), clear=True):
                self.assertEqual(local_exercise_paths(), (root, ledger))
                self.assertTrue(can_read_local_exercises(user_id="u_owner", role="user"))
                self.assertFalse(can_read_local_exercises(user_id="u_other_admin", role="admin"))
                self.assertFalse(can_read_local_exercises(user_id="", role="admin"))

    def test_invalid_home_json_or_relative_path_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-bad-") as tmp:
            home = Path(tmp) / "home"
            cfg = home / "data" / "system" / "local-exercises.json"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text("{not valid json", encoding="utf-8")
            with patch.dict(os.environ, _clean_env({"DEEPTUTOR_HOME": str(home)}), clear=True):
                with self.assertRaises(LocalExerciseError):
                    local_exercise_paths()

            _write_json(cfg, {"root": "relative/kb", "suppressions": "relative.json", "owner_id": "u_1"})
            with patch.dict(os.environ, _clean_env({"DEEPTUTOR_HOME": str(home)}), clear=True):
                with self.assertRaises(LocalExerciseError):
                    local_exercise_paths()

    def test_explicit_empty_env_root_overrides_home_config(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-env-") as tmp:
            home = Path(tmp) / "home"
            _write_json(
                home / "data" / "system" / "local-exercises.json",
                {
                    "root": str((Path(tmp) / "kb").resolve()),
                    "suppressions": str((Path(tmp) / "s.json").resolve()),
                    "owner_id": "u_owner",
                },
            )
            env = _clean_env({"DEEPTUTOR_HOME": str(home), "DEEPTUTOR_LOCAL_EXERCISE_ROOT": ""})
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(local_exercise_paths(), (None, None))


class LocalExerciseReaderTests(unittest.TestCase):
    def _env_for(self, bank: _SyntheticBank, owner_id: str = "u_owner") -> dict[str, str]:
        return _clean_env(
            {
                "DEEPTUTOR_LOCAL_EXERCISE_ROOT": str(bank.root),
                "DEEPTUTOR_LOCAL_EXERCISE_SUPPRESSIONS": str(bank.suppressions),
                "DEEPTUTOR_LOCAL_EXERCISE_OWNER_ID": owner_id,
            }
        )

    def test_reads_valid_math_and_physics_filters_answers_and_paginates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-ok-") as tmp:
            bank = _SyntheticBank(Path(tmp))
            math_pdf = b"%PDF-1.4 synthetic-math"
            math_sha = _sha(math_pdf)
            bank.reviews.append(
                {
                    "source_sha256": math_sha,
                    "local_ids": ["Q1"],
                    "result": "pass",
                    "checks": ["boundary check"],
                }
            )
            bank.add_source(
                pdf_bytes=math_pdf,
                subject="数学",
                questions=[
                    {
                        "local_id": "Q1",
                        "statement": "已知 f(x)=x+1/x，证明其在 (1,+∞) 单调递增。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "present", "text": "作差法可得结论"},
                        "solutions": [
                            {
                                "revision": 1,
                                "origin": "ai_generated",
                                "state": "reasoning_checked",
                                "answer": "在 (1,+∞) 严格递增。",
                                "steps": ["任取 1<x1<x2", "计算 f(x2)-f(x1)>0"],
                                "checks": ["x1=2,x2=3"],
                                "review_ref": "processed/solution-reviews/review-01.json",
                            }
                        ],
                    },
                    {
                        "local_id": "Q2",
                        "statement": "求 g(x)=x² 在 [0,2] 上的最小值。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "partial", "text": "仅给提示"},
                        "solutions": [
                            {
                                "revision": 1,
                                "origin": "ai_generated",
                                "state": "reasoning_checked",
                                "answer": "0",
                                "steps": ["x=0 时取得最小值"],
                                "checks": ["boundary"],
                                "review_ref": "processed/solution-reviews/review-01.json",
                            },
                            {
                                "revision": 2,
                                "origin": "ai_generated",
                                "state": "rejected",
                                "answer": "错误答案",
                                "steps": ["不应回退到修订1"],
                                "checks": [],
                                "review_ref": "processed/solution-reviews/review-01.json",
                            },
                        ],
                    },
                ],
            )
            phys_pdf = b"%PDF-1.4 synthetic-physics"
            bank.add_source(
                pdf_bytes=phys_pdf,
                subject="物理",
                questions=[
                    {
                        "local_id": "P1",
                        "statement": "匀加速直线运动初速度为 0，加速度 2 m/s²，求 3 s 末速度。",
                        "pages": [1],
                        "type_ids": ["phys.kin.graph"],
                        "original_answer": {"status": "present", "text": "6 m/s"},
                        "solutions": [],
                    }
                ],
            )
            bank.write_catalogs()

            with patch.dict(os.environ, self._env_for(bank), clear=True):
                all_res = list_local_exercises()
                self.assertTrue(all_res["configured"])
                self.assertEqual(all_res["grade"], "high-1")
                self.assertEqual(all_res["total"], 3)

                math_res = list_local_exercises(subject="math", limit=1, offset=0)
                self.assertEqual(math_res["total"], 2)
                self.assertEqual(len(math_res["items"]), 1)
                q1 = math_res["items"][0]
                self.assertEqual(q1["number"], "Q1")
                self.assertIn(r"$f(x)=x+\frac{1}{x}$", q1["stem"])
                self.assertIn(r"$(1,+\infty)$", q1["stem"])
                self.assertEqual(q1["source_answer"], "作差法可得结论")
                self.assertIn(r"在 $(1,+\infty)$ 严格递增。", q1["checked_solution"])
                self.assertEqual(q1["types"], ["函数单调性"])

                page2 = list_local_exercises(subject="math", limit=1, offset=1)
                q2 = page2["items"][0]
                self.assertEqual(q2["number"], "Q2")
                self.assertIn(r"$g(x)=x^2$", q2["stem"])
                self.assertIsNone(q2["source_answer"])  # partial is withheld
                self.assertIsNone(q2["checked_solution"])  # rejected latest revision does not fall back

                # Keyword search matches both raw Unicode (x²) and formatted LaTeX (x^2)
                self.assertEqual(list_local_exercises(subject="math", q="x²")["total"], 1)
                self.assertEqual(list_local_exercises(subject="math", q="x^2")["total"], 1)

                phys_res = list_local_exercises(subject="physics", q="匀加速")
                self.assertEqual(phys_res["total"], 1)
                self.assertEqual(phys_res["items"][0]["source_answer"], "6 m/s")
                self.assertIsNone(phys_res["items"][0]["checked_solution"])

    def test_enforces_privacy_grade_integrity_figure_and_suppression_gates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-gates-") as tmp:
            bank = _SyntheticBank(Path(tmp))
            # 1. Valid source with mixed questions (only Q1 should survive)
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 mixed",
                subject="数学",
                questions=[
                    {
                        "local_id": "Q1",
                        "statement": "求函数 f(x)=2x+1 的值域。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                    {
                        "local_id": "Q2",
                        "statement": "如图所示，求图像顶点坐标。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                    {
                        "local_id": "Q3",
                        "statement": "带图字段的题目。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "figures": [{"path": "x.png"}],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                    {
                        "local_id": "Q4",
                        "statement": "高二改编题。",
                        "source_grade": "high-2",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                    {
                        "local_id": "Q5",
                        "statement": "包含路径 C:\\private\\file.pdf 不应展示。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                    {
                        "local_id": "Q6",
                        "statement": "包含关系重定向的旧题。",
                        "relations": [{"type": "superseded_by", "target": "Q1"}],
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    },
                ],
            )
            # 2. Suppressed source
            suppressed_sha = bank.add_source(
                pdf_bytes=b"%PDF-1.4 suppressed",
                subject="数学",
                questions=[
                    {
                        "local_id": "S1",
                        "statement": "已删除屏蔽来源的题。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    }
                ],
            )
            _write_json(bank.suppressions, {"version": 1, "artifacts": {suppressed_sha: {"reason": "deleted"}}})
            # 3. Student-specific source
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 personal",
                subject="数学",
                student_owner_status="confirmed",
                student_owner="student-a",
                note_overrides={"student_specific": "true"},
                questions=[
                    {
                        "local_id": "P1",
                        "statement": "个人专属资料题目。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    }
                ],
            )
            # 4. Tampered PNG render manifest
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 tampered-png",
                subject="数学",
                tamper_png=True,
                questions=[
                    {
                        "local_id": "T1",
                        "statement": "渲染图哈希不匹配的题。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    }
                ],
            )
            # 5. Incomplete render
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 incomplete-render",
                subject="数学",
                document_complete=False,
                questions=[
                    {
                        "local_id": "I1",
                        "statement": "未完整渲染的题。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    }
                ],
            )
            # 6. Review-only knowledge note
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 review-note",
                subject="数学",
                note_overrides={"scope_status": "current-review"},
                questions=[
                    {
                        "local_id": "R1",
                        "statement": "知识文档仍在待核中的题。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "absent"},
                        "solutions": [],
                    }
                ],
            )
            bank.write_catalogs()

            with patch.dict(os.environ, self._env_for(bank), clear=True):
                res = list_local_exercises(subject="math")
                self.assertEqual([item["number"] for item in res["items"]], ["Q1"])

    def test_missing_suppression_file_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-nosup-") as tmp:
            bank = _SyntheticBank(Path(tmp))
            bank.write_catalogs()
            bank.suppressions.unlink()
            with patch.dict(os.environ, self._env_for(bank), clear=True):
                with self.assertRaises(LocalExerciseError) as ctx:
                    list_local_exercises()
                self.assertNotIn(str(bank.root), str(ctx.exception))


class LocalExerciseApiTests(unittest.TestCase):
    def _client(self, user: TokenPayload | None) -> TestClient:
        app = FastAPI()
        app.include_router(practice.router, prefix="/practice")
        app.dependency_overrides[auth_router.require_auth] = lambda: user
        return TestClient(app)

    def test_api_auth_boundaries_headers_and_error_redaction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="dt-le-api-") as tmp:
            bank = _SyntheticBank(Path(tmp))
            bank.add_source(
                pdf_bytes=b"%PDF-1.4 api-test",
                subject="数学",
                questions=[
                    {
                        "local_id": "Q1",
                        "statement": "已知 x>0，求 x+4/x 的最小值。",
                        "pages": [1],
                        "type_ids": ["math.func.mono"],
                        "original_answer": {"status": "present", "text": "4"},
                        "solutions": [],
                    }
                ],
            )
            bank.write_catalogs()
            env = _clean_env(
                {
                    "DEEPTUTOR_LOCAL_EXERCISE_ROOT": str(bank.root),
                    "DEEPTUTOR_LOCAL_EXERCISE_SUPPRESSIONS": str(bank.suppressions),
                    "DEEPTUTOR_LOCAL_EXERCISE_OWNER_ID": "u_owner",
                }
            )
            owner = TokenPayload(username="owner", role="admin", user_id="u_owner")
            other_admin = TokenPayload(username="admin2", role="admin", user_id="u_other")
            regular_user = TokenPayload(username="guest", role="user", user_id="u_guest")

            with patch.dict(os.environ, env, clear=True):
                # Auth-disabled synthetic None user is rejected
                with self._client(None) as client:
                    resp = client.get("/practice/local-exercises")
                    self.assertEqual(resp.status_code, 403)

                # Non-owner (even admin) is rejected
                with self._client(other_admin) as client:
                    resp = client.get("/practice/local-exercises")
                    self.assertEqual(resp.status_code, 403)

                # Owner succeeds with private, no-store cache header
                with self._client(owner) as client:
                    resp = client.get("/practice/local-exercises", params={"subject": "math"})
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.headers.get("cache-control"), "private, no-store")
                    body = resp.json()
                    self.assertTrue(body["configured"])
                    self.assertEqual(body["total"], 1)
                    self.assertEqual(body["items"][0]["number"], "Q1")
                    self.assertEqual(body["items"][0]["source_answer"], "4")

                    # Invalid query parameters are rejected with 422
                    self.assertEqual(
                        client.get("/practice/local-exercises", params={"subject": "chemistry"}).status_code,
                        422,
                    )
                    self.assertEqual(
                        client.get("/practice/local-exercises", params={"limit": 51}).status_code,
                        422,
                    )
                    self.assertEqual(
                        client.get("/practice/local-exercises", params={"q": "x" * 101}).status_code,
                        422,
                    )

                # Corrupt suppression ledger yields 503 with no leaked path
                bank.suppressions.write_text("{corrupt", encoding="utf-8")
                with self._client(owner) as client:
                    resp = client.get("/practice/local-exercises")
                    self.assertEqual(resp.status_code, 503)
                    self.assertNotIn(str(bank.root), resp.text)
                    self.assertNotIn("artifact-suppressions", resp.text)

            # Unconfigured: admin gets configured=False, regular user gets 403
            with patch.dict(os.environ, _clean_env(), clear=True):
                with self._client(owner) as client:
                    resp = client.get("/practice/local-exercises")
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(
                        resp.json(), {"configured": False, "grade": "", "total": 0, "items": []}
                    )
                with self._client(regular_user) as client:
                    self.assertEqual(client.get("/practice/local-exercises").status_code, 403)


if __name__ == "__main__":
    unittest.main()
