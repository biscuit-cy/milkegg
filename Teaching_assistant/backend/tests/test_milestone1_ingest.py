"""通过 HTTP 验证课堂素材采集。"""

from io import BytesIO
from pathlib import Path
from wave import open as open_wave

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from app.providers.base import OCRResult
from app.providers.mock import MockOCRProvider


def make_pdf(*texts: str) -> bytes:
    """生成带文本的测试课件。"""
    with pymupdf.open() as document:
        for text in texts:
            page = document.new_page()
            page.insert_text((72, 72), text)
        return document.tobytes()


def make_image() -> bytes:
    """生成测试板书 PNG。"""
    output = BytesIO()
    Image.new("RGB", (240, 180), "white").save(output, format="PNG")
    return output.getvalue()


def test_ingest(classroom: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """验证素材写入、低置信度摘要和安全读取。"""
    client, url = classroom

    async def weak_ocr(self: MockOCRProvider, path: Path) -> OCRResult:
        assert path.is_file()
        return {"text": "integral", "confidence": 0.4}

    monkeypatch.setattr(MockOCRProvider, "recognize", weak_ocr)
    response = client.post(
        f"{url}/upload/slides",
        files={"file": ("slides.pdf", make_pdf("limits", "derivative", "integral"))},
    )
    assert response.status_code == 200, response.text
    assert [row["page_index"] for row in response.json()] == [1, 2, 3]
    assert response.json()[0]["extracted_text"] == "limits"
    assert all(0 <= value <= 1 for value in response.json()[0]["blocks_json"][0]["bbox"])

    photo = client.post(
        f"{url}/upload/board-photo", data={"captured_at_ms": "1500"},
        files={"file": ("board.png", make_image())},
    ).json()
    assert photo["ocr_confidence"] == 0.4
    assert photo["captured_at_ms"] == 1500
    assert photo["vlm_summary"]
    assert client.get(f"/api/v1/files/{photo['rectified_image_path']}").status_code == 200

    recording = BytesIO()
    with open_wave(recording, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(32000))
    reply = client.post(f"{url}/upload/audio", files={"file": ("class.wav", recording.getvalue())})
    assert reply.status_code == 200, reply.text
    assert reply.json()["segments"][0]["end_ms"] == 2000
    assert client.get(f"/api/v1/files/{reply.json()['audio_path']}").status_code == 200
    imported = client.post(f"{url}/upload/audio", json={"segments": [
        {"start_ms": 1000, "end_ms": 3000, "text": "integral"},
    ]})
    assert imported.json()["audio_duration_ms"] == 3000

    assert client.post(f"{url}/confusion-markers", json={"timestamp_ms": 1500}).status_code == 200
    batch = {"markers": [{"timestamp_ms": 2000, "note": "示例问题"}]}
    assert client.post(f"{url}/confusion-markers", json=batch).status_code == 200
    assert client.put(f"{url}/standard-answers", json={"example": 2}).status_code == 200
    detail = client.get(url).json()
    assert detail["confusion_marker_count"] == 2
    assert detail["transcript_count"] == 1
    assert detail["standard_answers_json"] == {"example": 2}
    assert client.get(detail["slides"][0]["image_url"]).content.startswith(b"\x89PNG")
    assert client.get("/api/v1/files/missing.png").status_code == 404
    for path in ("%2e%2e/tutor.db", "slides/%2e%2e/missing.png", "%2fmissing.png",
                 "C:%5cfile.png", "missing%00.png", "%2e%2e%5cfile.png"):
        assert client.get(f"/api/v1/files/{path}").status_code in {400, 403}


def test_pptx(classroom: tuple[TestClient, str]) -> None:
    """验证中文占位页与演讲者备注。"""
    client, url = classroom
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[0])
    slide.shapes.title.text = "换元积分"
    slide.notes_slide.notes_text_frame.text = "示例讲义备注"
    output = BytesIO()
    deck.save(output)
    response = client.post(f"{url}/upload/slides", files={"file": ("deck.pptx", output.getvalue())})
    assert response.status_code == 200, response.text
    page = response.json()[0]
    assert page["extracted_text"] == "换元积分"
    assert page["speaker_notes"] == "示例讲义备注"
    assert Image.open(BytesIO(client.get(page["image_url"]).content)).size == (1280, 800)

