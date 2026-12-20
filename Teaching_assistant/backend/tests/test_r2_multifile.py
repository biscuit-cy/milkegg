"""验证 R2 多文件批量/追加上传、防覆盖机制及 SQLite 增量迁移。"""

import sqlite3
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from wave import open as open_wave

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pptx import Presentation

from app.core.config import Settings
from app.main import create_app


def _make_wav(duration_sec: float = 2.0) -> bytes:
    """生成指定时长的单声道 WAV 音频字节流。"""
    buf = BytesIO()
    frames = int(8000 * duration_sec)
    with open_wave(buf, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(frames * 2))
    return buf.getvalue()


def _make_pdf(*texts: str) -> bytes:
    """生成多页原生文本 PDF。"""
    with pymupdf.open() as doc:
        for text in texts:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        return doc.tobytes()


def _make_pptx(title: str) -> bytes:
    """生成单页测试 PPTX 字节流。"""
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[0])
    slide.shapes.title.text = title
    buf = BytesIO()
    deck.save(buf)
    return buf.getvalue()


def _make_board_png(label_color: tuple[int, int, int]) -> bytes:
    """生成带不同颜色线条的测试板书 PNG。"""
    img = Image.new("RGB", (320, 240), (242, 242, 238))
    draw = ImageDraw.Draw(img)
    draw.line([(30, 80), (290, 80)], fill=label_color, width=8)
    draw.rectangle([(60, 120), (240, 190)], outline=label_color, width=6)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_sequential_and_batch_multi_audio_preserves_tracks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多次追加与单次批量上传多段录音，均保留全部分轨并按时间轴顺序合并转写。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    storage_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, storage_dir=storage_dir)

    with TestClient(create_app(settings)) as client:
        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": "示例课堂"},
        ).json()
        url = f"/api/v1/lessons/{lesson['id']}"

        # 顺序追加上传 2 段录音
        r1 = client.post(
            f"{url}/upload/audio",
            files={"file": ("part1.wav", _make_wav(2.0))},
        )
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert len(b1["audio_tracks"]) == 1
        assert b1["audio_tracks"][0]["track_index"] == 0
        assert b1["audio_tracks"][0]["offset_ms"] == 0
        first_audio_path = b1["audio_path"]

        r2 = client.post(
            f"{url}/upload/audio",
            files={"file": ("part2.wav", _make_wav(3.0))},
        )
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["audio_path"] == first_audio_path
        assert len(b2["audio_tracks"]) == 2
        assert [t["track_index"] for t in b2["audio_tracks"]] == [0, 1]
        assert b2["audio_tracks"][1]["offset_ms"] >= b2["audio_tracks"][0]["duration_ms"]
        assert b2["audio_duration_ms"] >= 4000
        assert len(b2["segments"]) == 2
        assert b2["segments"][1]["start_ms"] >= b2["segments"][0]["end_ms"]

        # 两条路径都在磁盘保留且可访问
        for track in b2["audio_tracks"]:
            assert (storage_dir / track["audio_path"]).is_file()
            assert client.get(f"/api/v1/files/{track['audio_path']}").status_code == 200

        # 单次批量追加上传第 3、4 段录音
        r_batch = client.post(
            f"{url}/upload/audio",
            files=[
                ("files", ("part3.wav", _make_wav(2.0))),
                ("files", ("part4.wav", _make_wav(2.0))),
            ],
        )
        assert r_batch.status_code == 200, r_batch.text
        b3 = r_batch.json()
        assert b3["audio_path"] == first_audio_path
        assert [t["track_index"] for t in b3["audio_tracks"]] == [0, 1, 2, 3]
        assert len(b3["segments"]) == 4

        tracks = client.get(f"{url}/audios").raise_for_status().json()
        assert [t["track_index"] for t in tracks] == [0, 1, 2, 3]
        transcript = client.get(f"{url}/transcript").raise_for_status().json()
        assert [s["segment_index"] for s in transcript] == [0, 1, 2, 3]
        for prev, curr in zip(transcript, transcript[1:], strict=False):
            assert curr["start_ms"] >= prev["end_ms"]


def test_transcript_json_append_and_replace_resets_tracks(
    classroom: tuple[TestClient, str],
) -> None:
    """JSON 调试导入支持 append 追加与 replace 覆盖清空历史分轨。"""
    client, url = classroom
    up = client.post(
        f"{url}/upload/audio",
        files={"file": ("track0.wav", _make_wav(2.0))},
    ).raise_for_status().json()
    first_path = up["audio_path"]

    appended = client.post(
        f"{url}/upload/audio",
        json={
            "mode": "append",
            "segments": [{"start_ms": 0, "end_ms": 1500, "text": "追加的补充讲解"}],
        },
    )
    assert appended.status_code == 200, appended.text
    app_data = appended.json()
    assert app_data["audio_path"] == first_path
    assert len(app_data["audio_tracks"]) == 1
    assert len(app_data["segments"]) == 2
    assert app_data["segments"][1]["start_ms"] >= app_data["segments"][0]["end_ms"]
    assert app_data["audio_duration_ms"] >= 3500

    replaced = client.post(
        f"{url}/upload/audio",
        json={
            "mode": "replace",
            "segments": [{"start_ms": 0, "end_ms": 1000, "text": "覆盖后的全新逐字稿"}],
        },
    )
    assert replaced.status_code == 200, replaced.text
    rep_data = replaced.json()
    assert rep_data["audio_path"] is None
    assert rep_data["audio_duration_ms"] == 1000
    assert rep_data["audio_tracks"] == []
    assert [s["text"] for s in rep_data["segments"]] == ["覆盖后的全新逐字稿"]
    assert client.get(f"{url}/audios").json() == []

    # 重置后再次上传真实音频文件，track_index 应干净地从 0 重新开始
    after = client.post(
        f"{url}/upload/audio",
        files={"file": ("restarted.wav", _make_wav(2.0))},
    ).raise_for_status().json()
    assert len(after["audio_tracks"]) == 1
    assert after["audio_tracks"][0]["track_index"] == 0


def test_audio_batch_rollback_on_invalid_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批量上传中存在非法文件时整体回滚，不覆盖既往录音也不残留孤立文件。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    storage_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, storage_dir=storage_dir)

    with TestClient(create_app(settings)) as client:
        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": "示例课堂"},
        ).json()
        lesson_id = lesson["id"]
        url = f"/api/v1/lessons/{lesson_id}"

        client.post(
            f"{url}/upload/audio",
            files={"file": ("good0.wav", _make_wav(2.0))},
        ).raise_for_status()
        audio_dir = storage_dir / "audio" / lesson_id
        before_files = set(audio_dir.iterdir())

        bad_resp = client.post(
            f"{url}/upload/audio",
            files=[
                ("files", ("good1.wav", _make_wav(2.0))),
                ("files", ("invalid.txt", b"not-an-audio-stream")),
            ],
        )
        assert bad_resp.status_code in {400, 415, 422}
        assert len(client.get(f"{url}/audios").json()) == 1
        assert len(client.get(f"{url}/transcript").json()) == 1
        assert set(audio_dir.iterdir()) == before_files


def test_multi_slide_batch_and_sequential_append(classroom: tuple[TestClient, str]) -> None:
    """批量与多次追加上传 PDF/PPTX 课件，页码连续递增不覆盖旧页。"""
    client, url = classroom
    batch = client.post(
        f"{url}/upload/slides",
        files=[
            ("files", ("deck1.pdf", _make_pdf("Slide 1 limits", "Slide 2 continuity"))),
            ("files", ("deck2.pptx", _make_pptx("第三页导数"))),
        ],
    )
    assert batch.status_code == 200, batch.text
    b_pages = batch.json()
    assert [p["page_index"] for p in b_pages] == [1, 2, 3]
    assert [p["extracted_text"] for p in b_pages] == [
        "Slide 1 limits",
        "Slide 2 continuity",
        "第三页导数",
    ]

    seq = client.post(
        f"{url}/upload/slides",
        files={"file": ("deck3.pdf", _make_pdf("Slide 4 differential", "Slide 5 integral"))},
    )
    assert seq.status_code == 200, seq.text
    s_pages = seq.json()
    assert [p["page_index"] for p in s_pages] == [4, 5]

    detail = client.get(url).raise_for_status().json()
    assert detail["slide_count"] == 5
    assert [p["page_index"] for p in detail["slides"]] == [1, 2, 3, 4, 5]
    for page in detail["slides"]:
        assert client.get(page["image_url"]).status_code == 200


def test_multi_board_photos_compatibility_and_captured_at_validation(
    classroom: tuple[TestClient, str],
) -> None:
    """验证单图兼容、多图批量/追加顺序以及 captured_at_ms 严格校验。"""
    client, url = classroom
    img_a = _make_board_png((200, 30, 30))
    img_b = _make_board_png((30, 180, 40))
    img_c = _make_board_png((30, 60, 210))

    # 单文件 /upload/board-photo 保持返回 dict 兼容
    single = client.post(
        f"{url}/upload/board-photo",
        files={"file": ("a.png", img_a)},
    )
    assert single.status_code == 200, single.text
    single_json = single.json()
    assert isinstance(single_json, dict)
    assert single_json["captured_at_ms"] is None

    # 多文件 /upload/board-photo 返回 list，支持单一 captured_at_ms 广播
    multi_legacy = client.post(
        f"{url}/upload/board-photo",
        data={"captured_at_ms": "5000"},
        files=[("files", ("b.png", img_b)), ("files", ("c.png", img_c))],
    )
    assert multi_legacy.status_code == 200, multi_legacy.text
    multi_json = multi_legacy.json()
    assert isinstance(multi_json, list) and len(multi_json) == 2
    assert [item["captured_at_ms"] for item in multi_json] == [5000, 5000]

    # /upload/board-photos 单文件与多文件均返回 list，支持一一对应 timestamps
    one_plural = client.post(
        f"{url}/upload/board-photos",
        files={"file": ("d.png", img_a)},
    )
    assert one_plural.status_code == 200, one_plural.text
    assert isinstance(one_plural.json(), list) and len(one_plural.json()) == 1

    two_plural = client.post(
        f"{url}/upload/board-photos",
        data={"captured_at_ms": ["12000", "15000"]},
        files=[("files", ("e.png", img_b)), ("files", ("f.png", img_c))],
    )
    assert two_plural.status_code == 200, two_plural.text
    two_json = two_plural.json()
    assert [item["captured_at_ms"] for item in two_json] == [12000, 15000]

    detail = client.get(url).raise_for_status().json()
    assert detail["board_photo_count"] == 6
    expected_ids = [
        single_json["id"],
        multi_json[0]["id"],
        multi_json[1]["id"],
        one_plural.json()[0]["id"],
        two_json[0]["id"],
        two_json[1]["id"],
    ]
    assert [p["id"] for p in detail["board_photos"]] == expected_ids

    # captured_at_ms 异常值必须返回 422
    for endpoint in ("board-photo", "board-photos"):
        for bad_data in (
            {"captured_at_ms": "not_an_int"},
            {"captured_at_ms": "-10"},
            {"captured_at_ms": str(2**63)},
        ):
            bad = client.post(
                f"{url}/upload/{endpoint}",
                data=bad_data,
                files={"file": ("bad.png", img_a)},
            )
            assert bad.status_code == 422

        mismatch = client.post(
            f"{url}/upload/{endpoint}",
            data={"captured_at_ms": ["100", "200"]},
            files=[
                ("files", ("1.png", img_a)),
                ("files", ("2.png", img_b)),
                ("files", ("3.png", img_c)),
            ],
        )
        assert mismatch.status_code == 422


def test_sqlite_additive_migration_from_legacy_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对缺少新表与新列的旧版 SQLite 数据库执行增量迁移并保持既往数据可用。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    storage_dir = tmp_path / "storage"
    storage_dir.mkdir(parents=True, exist_ok=True)
    db_path = storage_dir / "tutor.db"

    course_id = str(uuid4())
    lesson_id = str(uuid4())
    seg_id = str(uuid4())
    photo_id = str(uuid4())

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
                standard_answers_json TEXT
            );
            CREATE TABLE board_photos (
                id VARCHAR(36) PRIMARY KEY,
                created_at DATETIME NOT NULL,
                lesson_id VARCHAR(36) NOT NULL,
                raw_image_path TEXT NOT NULL,
                rectified_image_path TEXT,
                captured_at_ms INTEGER,
                ocr_text TEXT NOT NULL,
                ocr_confidence FLOAT NOT NULL,
                vlm_summary TEXT
            );
            CREATE TABLE transcript_segments (
                id VARCHAR(36) PRIMARY KEY,
                created_at DATETIME NOT NULL,
                lesson_id VARCHAR(36) NOT NULL,
                segment_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                text TEXT NOT NULL,
                confidence FLOAT NOT NULL
            );
            """,
        )
        conn.execute(
            "INSERT INTO courses (id, created_at, title, subject_type) "
            "VALUES (?, datetime('now'), ?, ?)",
            (course_id, "高等数学示例课", "math"),
        )
        conn.execute(
            "INSERT INTO lessons (id, created_at, course_id, title, status, audio_duration_ms) "
            "VALUES (?, datetime('now'), ?, ?, 'ingesting', 1000)",
            (lesson_id, course_id, "旧版示例课堂"),
        )
        conn.execute(
            "INSERT INTO transcript_segments "
            "(id, created_at, lesson_id, segment_index, start_ms, end_ms, text, confidence) "
            "VALUES (?, datetime('now'), ?, 0, 0, 1000, '历史转写片段', 1.0)",
            (seg_id, lesson_id),
        )
        conn.execute(
            "INSERT INTO board_photos "
            "(id, created_at, lesson_id, raw_image_path, ocr_text, ocr_confidence) "
            "VALUES (?, datetime('now'), ?, 'board_photos/legacy.png', '历史板书', 0.9)",
            (photo_id, lesson_id),
        )
        conn.commit()

    settings = Settings(_env_file=None, storage_dir=storage_dir)
    with TestClient(create_app(settings)) as client:
        with sqlite3.connect(db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'",
                ).fetchall()
            }
            assert "lesson_audios" in tables
            seg_cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(transcript_segments)").fetchall()
            }
            photo_cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(board_photos)").fetchall()
            }
            assert "audio_id" in seg_cols
            assert "photo_index" in photo_cols

        url = f"/api/v1/lessons/{lesson_id}"
        assert client.get(f"{url}/transcript").json()[0]["text"] == "历史转写片段"

        # 迁移后向旧课堂追加新录音和板书图片
        audio_res = client.post(
            f"{url}/upload/audio",
            files={"file": ("new_part.wav", _make_wav(2.0))},
        )
        assert audio_res.status_code == 200, audio_res.text
        assert len(audio_res.json()["segments"]) == 2
        assert len(audio_res.json()["audio_tracks"]) == 1

        photo_res = client.post(
            f"{url}/upload/board-photos",
            files={"file": ("new_board.png", _make_board_png((20, 20, 20)))},
        )
        assert photo_res.status_code == 200, photo_res.text
        assert client.get(url).json()["board_photo_count"] == 2
