"""在 Mock 模式下验证真实课堂素材（扫描 PDF、退化照片、双段大录音）全链路闭环。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.schemas.actions import TeachingAction

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_ASSET_DIR = REPO_ROOT / "测试素材" / "12.17高数"


@pytest.mark.skipif(not REAL_ASSET_DIR.is_dir(), reason="未检测到本地真实课堂测试素材目录")
def test_real_classroom_materials_full_e2e_mock_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """导入全部真实课堂样本，验证预处理、防覆盖合并、对齐、重建与教学动作流。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    pdfs = sorted(REAL_ASSET_DIR.glob("*.pdf"))
    photos = sorted(REAL_ASSET_DIR.glob("*.jpg"))
    audios = sorted(REAL_ASSET_DIR.glob("*.mp3"))
    assert len(pdfs) == 2
    assert len(photos) == 5
    assert len(audios) == 2

    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        pipeline_mode="layered",
        llm_provider="mock",
        vlm_provider="mock",
        asr_provider="mock",
        tts_provider="mock",
        ocr_provider="mock",
        omni_provider="mock",
    )

    with TestClient(create_app(settings)) as client:
        course = client.post(
            "/api/v1/courses",
            json={"title": "高等数学示例课", "subject_type": "math"},
        ).raise_for_status().json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons",
            json={"title": "授课教师A示例课堂"},
        ).raise_for_status().json()
        url = f"/api/v1/lessons/{lesson['id']}"

        # 1. 批量导入两份扫描版手写讲义 PDF（共 10 页）
        slides_resp = client.post(
            f"{url}/upload/slides",
            files=[("files", (pdf.name, pdf.read_bytes())) for pdf in pdfs],
        )
        assert slides_resp.status_code == 200, slides_resp.text
        slides = slides_resp.json()
        assert len(slides) == 10
        assert [s["page_index"] for s in slides] == list(range(1, 11))
        for slide in slides:
            text = slide["extracted_text"].strip()
            assert text != ""
            assert "扫描全能王" not in text
            assert "CamScanner" not in text
            assert len(slide["blocks_json"]) >= 1
            assert all(0 <= v <= 1 for v in slide["blocks_json"][0]["bbox"])
            assert client.get(slide["image_url"]).content.startswith(b"\x89PNG")

        # 2. 批量 + 顺序追加导入全部 5 张真实课堂照片
        p_batch = client.post(
            f"{url}/upload/board-photos",
            data={"captured_at_ms": ["500", "1000", "1500"]},
            files=[("files", (photo.name, photo.read_bytes())) for photo in photos[:3]],
        )
        assert p_batch.status_code == 200, p_batch.text
        assert len(p_batch.json()) == 3

        p_seq = client.post(
            f"{url}/upload/board-photos",
            data={"captured_at_ms": ["2500", "3200"]},
            files=[("files", (photo.name, photo.read_bytes())) for photo in photos[3:]],
        )
        assert p_seq.status_code == 200, p_seq.text
        assert len(p_seq.json()) == 2

        all_photos = p_batch.json() + p_seq.json()
        for photo in all_photos:
            has_text = (photo["ocr_text"] or "").strip() or (photo["vlm_summary"] or "").strip()
            assert has_text
            assert photo["rectified_image_path"]
            assert client.get(f"/api/v1/files/{photo['rectified_image_path']}").status_code == 200

        # 3. 顺序上传两段 ~99 MiB 真实 MP3 课堂录音（防覆盖合并）
        for idx, audio_file in enumerate(audios):
            with audio_file.open("rb") as handle:
                up = client.post(
                    f"{url}/upload/audio",
                    files={"file": (audio_file.name, handle, "audio/mpeg")},
                )
            assert up.status_code == 200, f"第 {idx + 1} 段录音上传失败: {up.text}"

        tracks = client.get(f"{url}/audios").raise_for_status().json()
        assert len(tracks) == 2
        assert [t["track_index"] for t in tracks] == [0, 1]
        assert tracks[0]["offset_ms"] == 0
        assert tracks[1]["offset_ms"] >= tracks[0]["duration_ms"]

        transcript = client.get(f"{url}/transcript").raise_for_status().json()
        assert len(transcript) >= 2
        for prev, curr in zip(transcript, transcript[1:], strict=False):
            assert curr["start_ms"] >= prev["end_ms"]

        detail = client.get(url).raise_for_status().json()
        assert detail["slide_count"] == 10
        assert detail["board_photo_count"] == 5
        assert detail["transcript_count"] == len(transcript)
        assert detail["audio_path"] == tracks[0]["audio_path"]
        assert detail["audio_duration_ms"] > 0

        # 4. 打点 -> 时间轴对齐 -> 双轨脚本重建 -> 会话授课动作流校验
        client.post(
            f"{url}/confusion-markers",
            json={"timestamp_ms": tracks[1]["offset_ms"] + 500, "note": "例题推导步骤"},
        ).raise_for_status()

        aligned = client.post(f"{url}/align").raise_for_status().json()
        assert len(aligned["alignments"]) >= 1

        reconstructed = client.post(f"{url}/reconstruct").raise_for_status().json()
        assert len(reconstructed) >= 1

        session = client.post(
            f"{url}/sessions", json={"mode": "continuous"},
        ).raise_for_status().json()
        session_url = f"/api/v1/sessions/{session['id']}"

        next_res = client.post(f"{session_url}/next").raise_for_status().json()
        assert len(next_res["actions"]) >= 1
        for raw_action in next_res["actions"]:
            parsed = TeachingAction.model_validate(raw_action).root
            if parsed.source_type == "teacher_original":
                assert parsed.teacher_audio_ref is not None

        stream = client.get(f"{session_url}/stream").raise_for_status()
        assert stream.headers["content-type"].startswith("text/event-stream")
        action_events = [
            json.loads(line.removeprefix("data: "))
            for line in stream.text.splitlines()
            if line.startswith("data: ") and '"action_id"' in line
        ]
        assert len(action_events) >= 1
        for raw_event in action_events:
            TeachingAction.model_validate(raw_event)
