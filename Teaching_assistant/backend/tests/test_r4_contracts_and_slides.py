"""验证 Milestone A 的课件元数据、SQLite 迁移、惰性回填及统一画布笔迹契约。"""

import sqlite3
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.database import init_db
from app.main import create_app
from app.schemas.actions import CanvasBox, CanvasPoint, CanvasStroke, WhiteboardDrawPayload
from app.schemas.catalog import SlidePageRead
from app.schemas.teaching import InterruptInput


def _make_pdf(width: float, height: float, text: str | None = "极限与积分") -> bytes:
    """生成指定页面尺寸的测试 PDF。"""
    with pymupdf.open() as document:
        page = document.new_page(width=width, height=height)
        if text is not None:
            page.insert_text((48, 72), text)
        return document.tobytes()


def _make_pptx(title: str = "C语言示例课：指针基础", notes: str = "示例讲义备注") -> bytes:
    """生成测试 PPTX 课件。"""
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[0])
    slide.shapes.title.text = title
    slide.notes_slide.notes_text_frame.text = notes
    output = BytesIO()
    deck.save(output)
    return output.getvalue()


def test_pdf_and_pptx_slide_metadata(classroom: tuple[TestClient, str]) -> None:
    """竖版 PDF（含扫描件与原生页）与 PPTX 均应写入准确的宽高与格式元数据。"""
    client, url = classroom

    native_pdf = _make_pdf(595.0, 842.0, "limits and improper integrals")
    scanned_pdf = _make_pdf(600.0, 900.0, text=None)
    pptx_bytes = _make_pptx()

    res_pdf = client.post(
        f"{url}/upload/slides",
        files=[
            ("files", ("native.pdf", native_pdf, "application/pdf")),
            ("files", ("scanned.pdf", scanned_pdf, "application/pdf")),
        ],
    )
    assert res_pdf.status_code == 200, res_pdf.text
    pdf_pages = res_pdf.json()
    assert len(pdf_pages) == 2

    for page in pdf_pages:
        assert page["source_format"] == "pdf"
        assert page["width_px"] > 0
        assert page["height_px"] > page["width_px"]
        assert page["orientation"] == "portrait"
        assert page["recommended_view_mode"] == "scroll"
        assert page["aspect_ratio"] == round(page["width_px"] / page["height_px"], 4)
        img = Image.open(BytesIO(client.get(page["image_url"]).content))
        assert img.size == (page["width_px"], page["height_px"])

    res_pptx = client.post(
        f"{url}/upload/slides",
        files={"file": ("deck.pptx", pptx_bytes)},
    )
    assert res_pptx.status_code == 200, res_pptx.text
    pptx_page = res_pptx.json()[0]
    assert pptx_page["source_format"] == "pptx"
    assert pptx_page["width_px"] == 1280
    assert pptx_page["height_px"] == 800
    assert pptx_page["aspect_ratio"] == 1.6
    assert pptx_page["orientation"] == "landscape"
    assert pptx_page["recommended_view_mode"] == "paged"
    assert Image.open(BytesIO(client.get(pptx_page["image_url"]).content)).size == (1280, 800)

    detail = client.get(url)
    assert detail.status_code == 200
    assert len(detail.json()["slides"]) == 3
    assert detail.json()["slides"][0]["recommended_view_mode"] == "scroll"
    assert detail.json()["slides"][2]["recommended_view_mode"] == "paged"


async def test_legacy_sqlite_migration_and_lazy_backfill(tmp_path: Path) -> None:
    """旧库缺列应幂等迁移，且 GET 课堂详情时可安全惰性回填而不崩溃或落库写入。"""
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    db_path = storage_dir / "tutor.db"

    lesson_id = "11111111-1111-4111-8111-111111111111"
    course_id = "22222222-2222-4222-8222-222222222222"

    # 构造不带 source_format / width_px / height_px 列的旧版 SQLite 数据库。
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE courses (
                id VARCHAR(36) PRIMARY KEY,
                created_at DATETIME NOT NULL,
                title TEXT NOT NULL,
                subject_type TEXT NOT NULL,
                syllabus_text TEXT
            );
            CREATE TABLE lessons (
                id VARCHAR(36) PRIMARY KEY,
                created_at DATETIME NOT NULL,
                course_id VARCHAR(36) NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                audio_path TEXT,
                audio_duration_ms INTEGER,
                standard_answers_json JSON
            );
            CREATE TABLE slide_pages (
                id VARCHAR(36) PRIMARY KEY,
                created_at DATETIME NOT NULL,
                lesson_id VARCHAR(36) NOT NULL,
                page_index INTEGER NOT NULL,
                image_path TEXT NOT NULL,
                extracted_text TEXT NOT NULL,
                blocks_json JSON NOT NULL,
                speaker_notes TEXT
            );
            """
        )
        now = "2026-12-01 00:00:00"
        conn.execute(
            "INSERT INTO courses (id, created_at, title, subject_type) VALUES (?, ?, ?, ?)",
            (course_id, now, "高等数学示例课", "math"),
        )
        conn.execute(
            "INSERT INTO lessons (id, created_at, course_id, title, status) VALUES (?, ?, ?, ?, ?)",
            (lesson_id, now, course_id, "授课教师A示例课堂", "ready"),
        )
        rows = [
            ("33333333-3333-4333-8333-333333333301", 1, f"slides/{lesson_id}/page_001.png", None),
            ("33333333-3333-4333-8333-333333333302", 2, f"slides/{lesson_id}/page_002.png", None),
            ("33333333-3333-4333-8333-333333333303", 3, f"slides/{lesson_id}/missing.png", None),
            ("33333333-3333-4333-8333-333333333304", 4, f"slides/{lesson_id}/corrupt.png", None),
            ("33333333-3333-4333-8333-333333333305", 5, "../outside.png", "讲义备注"),
        ]
        for slide_id, idx, rel_path, notes in rows:
            conn.execute(
                """
                INSERT INTO slide_pages
                (id, created_at, lesson_id, page_index, image_path,
                 extracted_text, blocks_json, speaker_notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (slide_id, now, lesson_id, idx, rel_path, f"第{idx}页", "[]", notes),
            )
        conn.commit()

    slide_dir = storage_dir / "slides" / lesson_id
    slide_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 900), "white").save(slide_dir / "page_001.png", format="PNG")
    Image.new("RGB", (1280, 800), "white").save(slide_dir / "page_002.png", format="PNG")
    (slide_dir / "corrupt.png").write_bytes(b"not-a-valid-png")

    # 幂等迁移验证：重复调用 init_db 不报错且补齐全部新增列。
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        await init_db(engine)
        await init_db(engine)
    finally:
        await engine.dispose()

    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(slide_pages)").fetchall()}
        assert {"source_format", "width_px", "height_px"} <= cols

    settings = Settings(_env_file=None, storage_dir=storage_dir)
    with TestClient(create_app(settings)) as client:
        response = client.get(f"/api/v1/lessons/{lesson_id}")
        assert response.status_code == 200, response.text
        slides = response.json()["slides"]
        assert len(slides) == 5

        p1, p2, p3, p4, p5 = slides
        assert (p1["width_px"], p1["height_px"]) == (600, 900)
        assert p1["source_format"] == "pdf"
        assert p1["orientation"] == "portrait"
        assert p1["recommended_view_mode"] == "scroll"

        assert (p2["width_px"], p2["height_px"]) == (1280, 800)
        assert p2["source_format"] == "pptx"
        assert p2["orientation"] == "landscape"
        assert p2["recommended_view_mode"] == "paged"

        # 文件缺失 / 损坏 / 路径越界均不得触发 500
        for broken in (p3, p4, p5):
            assert broken["width_px"] is None
            assert broken["height_px"] is None
            assert broken["aspect_ratio"] is None
            assert broken["orientation"] is None
        assert p3["source_format"] == "unknown"
        assert p3["recommended_view_mode"] == "paged"
        assert p5["source_format"] == "pptx"

    # 确认 GET 请求未直接修改数据库中的原始行。
    with sqlite3.connect(db_path) as conn:
        raw_row = conn.execute(
            "SELECT source_format, width_px, height_px FROM slide_pages WHERE page_index = 1"
        ).fetchone()
        assert raw_row == ("unknown", None, None)


def test_slide_page_read_computed_fields() -> None:
    """验证 SlidePageRead 的宽高比、方向和默认浏览模式推断边界。"""
    base = {
        "id": "s1",
        "lesson_id": "l1",
        "page_index": 1,
        "image_path": "slides/l1/page_001.png",
        "extracted_text": "示例",
        "blocks_json": [],
        "speaker_notes": None,
    }
    missing = SlidePageRead.model_validate(base)
    assert missing.aspect_ratio is None
    assert missing.orientation is None
    assert missing.recommended_view_mode == "paged"

    zero_dim = SlidePageRead.model_validate({**base, "width_px": 0, "height_px": 800})
    assert zero_dim.aspect_ratio is None
    assert zero_dim.orientation is None

    square = SlidePageRead.model_validate({**base, "width_px": 800, "height_px": 800})
    assert square.aspect_ratio == 1.0
    assert square.orientation == "square"
    assert square.recommended_view_mode == "paged"

    unknown_portrait = SlidePageRead.model_validate({
        **base, "source_format": "unknown", "width_px": 700, "height_px": 1000,
    })
    assert unknown_portrait.orientation == "portrait"
    assert unknown_portrait.recommended_view_mode == "scroll"


def test_canvas_stroke_and_whiteboard_backward_compatibility() -> None:
    """验证统一笔迹严格校验、旧载荷兼容及 InterruptInput 新字段。"""
    # 旧版无 strokes 字段的 WhiteboardDrawPayload 必须保持兼容。
    legacy = WhiteboardDrawPayload.model_validate({
        "op": "append_latex",
        "group_id": "g1",
        "latex": r"\int_0^1 x^2\,dx",
    })
    assert legacy.strokes == []

    with pytest.raises(ValidationError):
        WhiteboardDrawPayload.model_validate({
            "op": "append_latex",
            "group_id": "g1",
            "extra_field": 123,
        })

    stroke = CanvasStroke.model_validate({
        "stroke_id": "st_001",
        "author": "student",
        "tool": "pen",
        "color": "#f6b94c",
        "width": 3,
        "points": [{"x": 0, "y": 1}, {"x": 0.5, "y": 0.25}],
        "box": {"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.2},
        "duration_ms": 500,
        "group_id": "grp_1",
        "locked": False,
    })
    assert stroke.points[0] == CanvasPoint(x=0.0, y=1.0)
    assert stroke.box == CanvasBox(x=0.1, y=0.1, w=0.4, h=0.2)

    payload_with_strokes = WhiteboardDrawPayload.model_validate({
        "op": "draw_callout",
        "group_id": "g2",
        "strokes": [stroke.model_dump()],
    })
    assert len(payload_with_strokes.strokes) == 1

    # 非法笔迹字段应被严格拒绝。
    invalid_cases = [
        {"stroke_id": "", "author": "student", "tool": "pen", "color": "#f6b94c"},
        {"stroke_id": "s1", "author": "robot", "tool": "pen", "color": "#f6b94c"},
        {"stroke_id": "s1", "author": "ai_teacher", "tool": "brush", "color": "#f4f6f0"},
        {"stroke_id": "s1", "author": "student", "tool": "pen", "color": "red"},
        {"stroke_id": "s1", "author": "student", "tool": "pen", "color": "#f6b94c", "width": 0},
        {"stroke_id": "s1", "author": "student", "tool": "pen", "color": "#f6b94c", "width": 25},
        {
            "stroke_id": "s1",
            "author": "student",
            "tool": "pen",
            "color": "#f6b94c",
            "points": [{"x": 1.2, "y": 0.5}],
        },
        {
            "stroke_id": "s1",
            "author": "student",
            "tool": "rect",
            "color": "#f6b94c",
            "box": {"x": 0.1, "y": 0.1, "w": 0.0, "h": 0.2},
        },
        {
            "stroke_id": "s1",
            "author": "student",
            "tool": "pen",
            "color": "#f6b94c",
            "extra": True,
        },
    ]
    for case in invalid_cases:
        with pytest.raises(ValidationError):
            CanvasStroke.model_validate(case)

    # InterruptInput 向后兼容并支持 allow_board_draw 与 student_strokes。
    plain_interrupt = InterruptInput.model_validate({"question": "这里为什么可以拆成两个积分？"})
    assert plain_interrupt.allow_board_draw is False
    assert plain_interrupt.student_strokes == []

    rich_interrupt = InterruptInput.model_validate({
        "question": "请看我画的区间分段对吗？",
        "allow_board_draw": True,
        "student_strokes": [stroke.model_dump()],
    })
    assert rich_interrupt.allow_board_draw is True
    assert len(rich_interrupt.student_strokes) == 1

    with pytest.raises(ValidationError):
        InterruptInput.model_validate({
            "question": "超长笔迹列表",
            "student_strokes": [stroke.model_dump() for _ in range(257)],
        })
