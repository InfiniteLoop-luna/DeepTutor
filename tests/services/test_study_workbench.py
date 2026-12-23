"""Unit and API tests for Subject-Classified HTML Study Workbenches."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers.workbenches import router as workbenches_router
from deeptutor.services.workbench import (
    StudyWorkbenchService,
    WorkbenchValidationError,
    auto_capture_from_markdown_response,
    infer_workbench_metadata,
    is_study_workbench_html,
)
import deeptutor.services.workbench.service as wb_service_mod
import deeptutor.services.workbench.textbooks as textbooks
import deeptutor.tools.study_workbench as wb_tool_mod
from deeptutor.tools.study_workbench import StudyWorkbenchTool

SAMPLE_MATH_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>高中数学：指数、对数与幂函数复习工作台</title>
  <style>
    .history { color: #333; }
    .flip-card { perspective: 1000px; }
    @media print { .no-print { display: none; } }
  </style>
</head>
<body>
  <h1>三大基本初等函数交互图像实验室</h1>
  <section>1. 交互图像实验室：定义域、值域、单调性、定点 (0,1) 与 (1,0)</section>
  <section>2. 核心记忆卡片（25张）</section>
  <section>3. A4打印复习清单</section>
</body>
</html>
"""

SAMPLE_PHYSICS_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>高中物理：牛顿运动定律与受力分析复习台</title>
  <style>@media print { body { margin: 0; } }</style>
</head>
<body>
  <h1>牛顿第二定律 F = ma 与斜面受力分析图像实验室</h1>
  <div>核心记忆卡片 20 张 · A4打印清单 · 知识点梳理 · 加速度与摩擦力易错点</div>
</body>
</html>
"""


@pytest.fixture
def isolated_workbench_svc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> StudyWorkbenchService:
    svc = StudyWorkbenchService(root=tmp_path / "workbenches")
    monkeypatch.setattr(wb_service_mod, "get_study_workbench_service", lambda: svc)
    monkeypatch.setattr("deeptutor.services.workbench.get_study_workbench_service", lambda: svc)
    monkeypatch.setattr(
        "deeptutor.services.workbench.auto_capture.get_study_workbench_service", lambda: svc
    )
    monkeypatch.setattr("deeptutor.tools.study_workbench.get_study_workbench_service", lambda: svc)
    monkeypatch.setattr(
        "deeptutor.api.routers.workbenches.get_study_workbench_service", lambda: svc
    )
    return svc


def test_subject_and_stage_auto_inference_ignores_css_noise() -> None:
    inferred = infer_workbench_metadata(html_text=SAMPLE_MATH_HTML)
    assert inferred["subject"] == "math"
    assert inferred["stage"] == "senior-high"
    assert inferred["category"] == "函数与基本初等函数"
    assert "指数、对数与幂函数" in inferred["title"]

    phys = infer_workbench_metadata(html_text=SAMPLE_PHYSICS_HTML)
    assert phys["subject"] == "physics"
    assert phys["stage"] == "senior-high"
    assert phys["category"] == "牛顿运动定律"


def test_textbook_catalog_reads_and_files_the_same_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    import pymupdf

    kb_name = "Physics textbook"
    kb_ref = f"account:kb:{kb_name}"
    kb_path = tmp_path / kb_name
    kb_path.mkdir()
    filename = "physics.pdf"
    pdf_path = kb_path / filename
    with pymupdf.open() as document:
        for page in range(1, 10):
            document.new_page().insert_text((72, 72), f"Textbook material {page}")
        document.save(pdf_path)
    section_id = "physics-b1-4.3"
    (kb_path / textbooks.CATALOG_FILENAME).write_text(
        json.dumps(
            {
                "subject": "physics",
                "edition": "PEP",
                "volumes": [
                    {
                        "id": "physics-b1",
                        "title": "Compulsory 1",
                        "filename": filename,
                        "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                        "page_count": 9,
                        "chapters": [
                            {
                                "number": 4,
                                "title": "运动和力的关系",
                                "sections": [
                                    {
                                        "id": section_id,
                                        "title": "牛顿第二定律",
                                        "number": "3",
                                        "page": 3,
                                        "end_page": 9,
                                        "printed_page": 1,
                                        "printed_end_page": 7,
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(textbooks, "knowledge_catalog", lambda: [{"id": kb_ref}])
    monkeypatch.setattr(
        textbooks,
        "resolve_kb",
        lambda _ref: SimpleNamespace(name=kb_name, base_dir=tmp_path),
    )
    monkeypatch.setattr(
        textbooks,
        "resolve_kb_document_path",
        lambda ref, file: pdf_path if (ref, file) == (kb_ref, filename) else None,
    )

    app = FastAPI()
    app.include_router(workbenches_router, prefix="/api/workbenches")
    client = TestClient(app)
    response = client.get("/api/workbenches/textbooks")
    assert response.status_code == 200
    volume = response.json()[0]["volumes"][0]
    assert volume["chapters"][0]["sections"][0]["id"] == section_id
    assert "sha256" not in volume

    tool = StudyWorkbenchTool()
    search = asyncio.run(tool.execute(action="textbook", subject="physics", query="牛顿第二定律"))
    assert json.loads(search.content)["sections"][0]["id"] == section_id
    first = asyncio.run(tool.execute(action="textbook", textbook_section_id=section_id))
    excerpt = json.loads(first.content)
    assert first.success and excerpt["pages"][0] == {
        "pdf_page": 3,
        "printed_page": 1,
        "text": "Textbook material 3",
    }
    end = asyncio.run(
        tool.execute(action="textbook", textbook_section_id=section_id, page=excerpt["next_page"])
    )
    assert json.loads(end.content)["next_page"] is None
    assert not asyncio.run(
        tool.execute(action="textbook", textbook_section_id=section_id, page=2)
    ).success

    saved = asyncio.run(
        tool.execute(
            action="save",
            textbook_section_id=section_id,
            html=SAMPLE_PHYSICS_HTML,
            subject="math",
            category="unrelated",
        )
    )
    entry = saved.metadata["workbench"]
    assert entry["subject"] == "physics"
    assert entry["category"] == "运动和力的关系"
    patched = isolated_workbench_svc.update_workbench(entry["id"], starred=True)
    assert patched["textbook_section_id"] == section_id

    isolated_workbench_svc.save_workbench(
        html=SAMPLE_PHYSICS_HTML.replace("复习台", "其他工作台"),
        subject="physics",
        category="运动和力的关系",
    )
    filtered = client.get("/api/workbenches", params={"textbook_section_id": section_id})
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["id"] == entry["id"]


def test_deduplication_preserves_explicit_agent_metadata_over_auto_capture(
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    # 1. Auto-capture arrives first -> explicit agent save upgrades metadata without duplicating
    auto_entry = isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        source="auto_capture",
    )
    explicit_entry = isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        title="基本初等函数满分工作台",
        subject="math",
        category="函数与基本初等函数",
        stage="senior-high",
        tags=["指数函数", "对数函数", "幂函数"],
        summary="含图像滑块、25张翻转卡片与A4双栏打印清单",
        source="agent",
        source_session_id="sess_123",
    )
    assert explicit_entry["id"] == auto_entry["id"]
    assert explicit_entry["title"] == "基本初等函数满分工作台"
    assert explicit_entry["source"] == "agent"
    assert explicit_entry["tags"] == ["指数函数", "对数函数", "幂函数"]

    # 2. Subsequent auto-capture of identical HTML does NOT clobber explicit metadata
    second_auto = isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        title="被覆盖标题",
        source="auto_capture",
    )
    assert second_auto["id"] == explicit_entry["id"]
    assert second_auto["title"] == "基本初等函数满分工作台"
    assert isolated_workbench_svc.list_workbenches()["total"] == 1


def test_duplicate_textbook_catalogs_across_kbs_are_listed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb_names = ["Math textbook", "Math textbook - GraphRAG"]
    filename = "math.pdf"
    sha256 = hashlib.sha256(b"same textbook").hexdigest()
    catalog = {
        "subject": "math",
        "edition": "PEP",
        "volumes": [
            {
                "id": "math-b1",
                "title": "Compulsory 1",
                "filename": filename,
                "sha256": sha256,
                "page_count": 9,
                "chapters": [
                    {
                        "number": 1,
                        "title": "Functions",
                        "sections": [
                            {
                                "id": "math-b1-1.1",
                                "title": "Functions",
                                "number": "1",
                                "page": 1,
                                "end_page": 2,
                                "printed_page": 1,
                                "printed_end_page": 2,
                            }
                        ],
                    }
                ],
            }
        ],
    }
    roots = {}
    for name in kb_names:
        kb_dir = tmp_path / name
        kb_dir.mkdir()
        (kb_dir / filename).write_bytes(b"same textbook")
        (kb_dir / textbooks.CATALOG_FILENAME).write_text(
            json.dumps(catalog), encoding="utf-8"
        )
        roots[f"account:kb:{name}"] = SimpleNamespace(name=name, base_dir=tmp_path)

    monkeypatch.setattr(
        textbooks,
        "knowledge_catalog",
        lambda: [{"id": ref} for ref in roots],
    )
    monkeypatch.setattr(textbooks, "resolve_kb", lambda ref: roots[ref])
    monkeypatch.setattr(
        textbooks,
        "resolve_kb_document_path",
        lambda ref, file: (
            tmp_path / roots[ref].name / file if (tmp_path / roots[ref].name / file).is_file() else None
        ),
    )

    catalogs = textbooks.list_textbook_catalogs()
    assert len(catalogs) == 1
    assert catalogs[0].kb_ref == f"account:kb:{kb_names[0]}"
    assert [entry.section.id for entry in textbooks._locations("math")] == ["math-b1-1.1"]


def test_taxonomy_groups_bound_workbenches_under_textbook_section(
    monkeypatch: pytest.MonkeyPatch,
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    location = SimpleNamespace(
        catalog=SimpleNamespace(subject="math"),
        chapter=SimpleNamespace(title="三角函数"),
    )
    monkeypatch.setattr(
        wb_service_mod,
        "get_textbook_location",
        lambda section_id: location if section_id == "math-b1-5.4" else None,
    )
    bound = isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        title="三角函数复习工作台",
        textbook_section_id="math-b1-5.4",
    )
    isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML.replace("图像实验室", "导数实验室"),
        title="导数复习工作台",
        subject="math",
        category="函数与基本初等函数",
        stage="senior-high",
    )

    taxonomy = isolated_workbench_svc.get_taxonomy_summary()
    math_node = next(subject for subject in taxonomy["subjects"] if subject["id"] == "math")
    assert math_node["count"] == 2
    category_names = [category["name"] for category in math_node["categories"]]
    assert "函数与基本初等函数" in category_names
    assert "三角函数" not in category_names
    assert taxonomy["textbook_workbenches"] == [
        {
            "id": bound["id"],
            "title": "三角函数复习工作台",
            "subject": "math",
            "section_id": "math-b1-5.4",
            "starred": False,
        }
    ]


def test_textbook_read_auto_binds_save_without_explicit_section(
    monkeypatch: pytest.MonkeyPatch,
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    location = SimpleNamespace(
        catalog=SimpleNamespace(subject="math"),
        chapter=SimpleNamespace(title="三角函数"),
    )
    monkeypatch.setattr(
        wb_service_mod,
        "get_textbook_location",
        lambda section_id: location if section_id == "b1-5.4" else None,
    )
    monkeypatch.setattr(
        wb_tool_mod,
        "get_textbook_location",
        lambda section_id: location if section_id == "b1-5.4" else None,
    )
    monkeypatch.setattr(
        wb_tool_mod,
        "read_textbook_location",
        lambda _location, _page: {"section": {}, "pages": [], "next_page": None},
    )
    tool = StudyWorkbenchTool()
    read = asyncio.run(
        tool.execute(
            action="textbook",
            textbook_section_id="b1-5.4",
            _source_turn_id="turn-read-save",
        )
    )
    assert read.success

    saved = asyncio.run(
        tool.execute(
            action="save",
            html=SAMPLE_MATH_HTML,
            title="三角函数复习工作台",
            subject="math",
            category="unrelated",
            _source_turn_id="turn-read-save",
        )
    )
    assert saved.success
    entry = saved.metadata["workbench"]
    assert entry["textbook_section_id"] == "b1-5.4"
    assert entry["category"] == "三角函数"

    # A new turn must not inherit the previous turn's textbook section.
    other = asyncio.run(
        tool.execute(
            action="save",
            html=SAMPLE_MATH_HTML.replace("图像实验室", "导数实验室"),
            title="导数复习工作台",
            subject="math",
            category="函数与基本初等函数",
            _source_turn_id="turn-other",
        )
    )
    assert other.success
    assert other.metadata["workbench"]["textbook_section_id"] == ""


def test_update_workbench_can_assign_and_clear_textbook_section(
    monkeypatch: pytest.MonkeyPatch,
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    location = SimpleNamespace(
        catalog=SimpleNamespace(subject="math"),
        chapter=SimpleNamespace(title="三角函数"),
    )
    monkeypatch.setattr(
        wb_service_mod,
        "get_textbook_location",
        lambda section_id: location if section_id == "b1-5.4" else None,
    )
    entry = isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        subject="math",
        category="函数与基本初等函数",
        stage="senior-high",
    )
    assert entry["textbook_section_id"] == ""

    bound = isolated_workbench_svc.update_workbench(
        entry["id"], textbook_section_id="b1-5.4"
    )
    assert bound["textbook_section_id"] == "b1-5.4"
    assert bound["subject"] == "math"
    assert bound["category"] == "三角函数"
    assert bound["stage"] == "senior-high"

    cleared = isolated_workbench_svc.update_workbench(
        entry["id"], textbook_section_id=""
    )
    assert cleared["textbook_section_id"] == ""

    isolated_workbench_svc.update_workbench(entry["id"], textbook_section_id="b1-5.4")
    detached = isolated_workbench_svc.update_workbench(entry["id"], subject="physics")
    assert detached["textbook_section_id"] == ""

    with pytest.raises(WorkbenchValidationError):
        isolated_workbench_svc.update_workbench(
            entry["id"], textbook_section_id="missing-section"
        )


def test_workbenches_api_patch_can_bind_old_workbench_to_textbook_section(
    monkeypatch: pytest.MonkeyPatch,
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    location = SimpleNamespace(
        catalog=SimpleNamespace(subject="math"),
        chapter=SimpleNamespace(title="三角函数"),
    )
    monkeypatch.setattr(
        wb_service_mod,
        "get_textbook_location",
        lambda section_id: location if section_id == "b1-5.4" else None,
    )
    app = FastAPI()
    app.include_router(workbenches_router, prefix="/api/workbenches")
    client = TestClient(app)

    created = client.post("/api/workbenches", json={"html": SAMPLE_MATH_HTML}).json()
    assert created["textbook_section_id"] == ""

    bound = client.patch(
        f"/api/workbenches/{created['id']}",
        json={"textbook_section_id": "b1-5.4"},
    )
    assert bound.status_code == 200
    assert bound.json()["textbook_section_id"] == "b1-5.4"
    assert bound.json()["category"] == "三角函数"

    cleared = client.patch(
        f"/api/workbenches/{created['id']}",
        json={"textbook_section_id": ""},
    )
    assert cleared.status_code == 200
    assert cleared.json()["textbook_section_id"] == ""


def test_custom_categories_and_filtering(
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    isolated_workbench_svc.save_workbench(
        html=SAMPLE_MATH_HTML,
        subject="math",
        category="函数压轴专题",
        stage="senior-high",
        tags=["比大小"],
    )
    isolated_workbench_svc.save_workbench(
        html=SAMPLE_PHYSICS_HTML,
        subject="physics",
        category="牛顿运动定律",
        stage="senior-high",
    )

    tax = isolated_workbench_svc.get_taxonomy_summary()
    assert tax["total"] == 2
    math_node = next(s for s in tax["subjects"] if s["id"] == "math")
    assert math_node["count"] == 1
    custom_cat = next(c for c in math_node["categories"] if c["name"] == "函数压轴专题")
    assert custom_cat["custom"] is True
    assert custom_cat["count"] == 1

    # Rename custom category -> updates item's category
    isolated_workbench_svc.rename_category("math", "函数压轴专题", "高考函数比大小")
    math_items = isolated_workbench_svc.list_workbenches(subject="math", category="高考函数比大小")
    assert math_items["total"] == 1

    # Delete custom category -> unfiles item without deleting the workbench
    isolated_workbench_svc.delete_category("math", "高考函数比大小")
    after_del = isolated_workbench_svc.list_workbenches(subject="math")
    assert after_del["total"] == 1
    assert after_del["items"][0]["category"] == ""


def test_markdown_fenced_html_auto_capture(
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    assert is_study_workbench_html(SAMPLE_PHYSICS_HTML) is True
    assert is_study_workbench_html("<html><body><p>tiny</p></body></html>") is False

    reply = f"这是为你生成的复习工作台：\n\n```html\n{SAMPLE_PHYSICS_HTML}\n```\n"
    captured = auto_capture_from_markdown_response(
        response_text=reply,
        user_prompt="生成牛顿运动定律的复习工作台",
        source_session_id="s_phys",
    )
    assert len(captured) == 1
    assert captured[0]["subject"] == "physics"
    assert isolated_workbench_svc.list_workbenches(subject="physics")["total"] == 1


def test_study_workbench_tool_save_list_get_and_exec_path(
    isolated_workbench_svc: StudyWorkbenchService, tmp_path: Path
) -> None:
    exec_dir = tmp_path / "exec_out"
    exec_dir.mkdir()
    (exec_dir / "math_cards.html").write_text(SAMPLE_MATH_HTML, encoding="utf-8")

    tool = StudyWorkbenchTool()
    save_res = asyncio.run(
        tool.execute(
            action="save",
            path="math_cards.html",
            title="高中基本初等函数复习台",
            subject="math",
            category="函数与基本初等函数",
            stage="senior-high",
            tags=["指数", "对数"],
            summary="三栏单文件复习工作台",
            _exec_workdir=str(exec_dir),
            _source_session_id="sess_tool",
        )
    )
    assert save_res.success is True
    wb_id = save_res.metadata["workbench"]["id"]

    list_res = asyncio.run(tool.execute(action="list", subject="math"))
    assert list_res.success is True
    assert json.loads(list_res.content)["total"] == 1

    get_res = asyncio.run(tool.execute(action="get", workbench_id=wb_id))
    assert get_res.success is True
    loaded = json.loads(get_res.content)
    assert loaded["id"] == wb_id
    assert "三大基本初等函数交互图像实验室" in loaded["html"]


def test_workbenches_api_router_end_to_end(
    isolated_workbench_svc: StudyWorkbenchService,
) -> None:
    app = FastAPI()
    app.include_router(workbenches_router, prefix="/api/workbenches")
    client = TestClient(app)

    create_resp = client.post(
        "/api/workbenches",
        json={
            "html": SAMPLE_MATH_HTML,
            "tags": ["指数函数", "对数函数"],
            "summary": "25张记忆卡片与图像实验室",
        },
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    wb_id = created["id"]
    assert created["subject"] == "math"
    assert created["stage"] == "senior-high"

    tax_resp = client.get("/api/workbenches/taxonomy")
    assert tax_resp.status_code == 200
    assert tax_resp.json()["total"] == 1

    patch_resp = client.patch(
        f"/api/workbenches/{wb_id}",
        json={"starred": True, "category": "基本初等函数"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["starred"] is True
    assert patch_resp.json()["category"] == "基本初等函数"

    preview_resp = client.get(f"/api/workbenches/{wb_id}/preview")
    assert preview_resp.status_code == 200
    assert "sandbox allow-scripts allow-modals" in preview_resp.headers["content-security-policy"]
    assert "allow-same-origin" not in preview_resp.headers["content-security-policy"]

    dl_resp = client.get(f"/api/workbenches/{wb_id}/download")
    assert dl_resp.status_code == 200
    assert "attachment" in dl_resp.headers["content-disposition"]

    del_resp = client.delete(f"/api/workbenches/{wb_id}")
    assert del_resp.status_code == 200
    assert client.get(f"/api/workbenches/{wb_id}").status_code == 404
