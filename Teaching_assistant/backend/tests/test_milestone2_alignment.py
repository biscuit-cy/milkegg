"""验收时间轴引擎及前端使用的接口。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_milestone1_ingest import make_image, make_pdf

from app.providers.base import OCRResult
from app.providers.mock import MockLLMProvider, MockOCRProvider


def test_alignment_and_manual_override(
    classroom: tuple[TestClient, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证锚点、顺序回翻、模型二次确认与纠偏后的打点。"""
    client, url = classroom
    calls = []

    async def recognize(self: MockOCRProvider, path: Path) -> OCRResult:
        assert path.is_file()
        return {"text": "integration substitution", "confidence": 0.93}

    async def confirm(self: MockLLMProvider, prompt: str) -> str:
        calls.append(prompt)
        return "3"

    monkeypatch.setattr(MockOCRProvider, "recognize", recognize)
    monkeypatch.setattr(MockLLMProvider, "generate", confirm)
    terms = ["limits continuity", "derivative tangent", "integration substitution"]
    response = client.post(
        f"{url}/upload/slides", files={"file": ("slides.pdf", make_pdf(*terms))},
    )
    assert response.status_code == 200, response.text
    transcript = [terms[0], terms[0], terms[1], terms[2], terms[1], "unrelated filler"]
    response = client.post(f"{url}/upload/audio", json={"segments": [
        {"start_ms": index * 1000, "end_ms": (index + 1) * 1000, "text": value}
        for index, value in enumerate(transcript)
    ]})
    assert response.status_code == 200, response.text
    photo = client.post(
        f"{url}/upload/board-photo", data={"captured_at_ms": 3500},
        files={"file": ("board.png", make_image())},
    ).json()
    response = client.post(f"{url}/confusion-markers", json={"markers": [
        {"timestamp_ms": 3500}, {"timestamp_ms": 4000}, {"timestamp_ms": 7500},
    ]})
    assert response.status_code == 200, response.text

    response = client.post(f"{url}/align")
    assert response.status_code == 200, response.text
    result = response.json()
    links = result["alignments"]
    assert [link["slide_page_index"] for link in links] == [1, 2, 3, 2, 3]
    assert [link["start_ms"] for link in links] == [0, 2000, 3000, 4000, 5000]
    assert links[0]["end_ms"] == 2000
    assert links[2]["method"] == "timestamp_anchor"
    assert links[2]["board_photo_ids_json"] == [photo["id"]]
    assert links[-1]["method"] == "vlm_fallback"
    assert links[-1]["confidence"] < 0.65
    assert len(calls) == 1 and "unrelated filler" in calls[0]
    assert client.get(f"{url}/alignments").json() == links
    markers = result["confusion_markers"]
    assert [marker["linked_slide_page"] for marker in markers] == [3, 2, None]
    assert markers[0]["linked_board_photo_id"] == photo["id"]
    assert client.get(url).json()["status"] == "aligned"

    correction = {"alignment_id": links[3]["id"], "slide_page_index": 1}
    response = client.patch(f"{url}/alignments", json={"updates": [
        correction, {"alignment_id": "unknown", "slide_page_index": 1},
    ]})
    assert response.status_code == 404
    assert client.get(f"{url}/alignments").json() == links

    corrected = client.patch(f"{url}/alignments", json={"updates": [correction]}).json()
    assert corrected[3]["method"] == "manual_override"
    assert corrected[3]["confidence"] == 1.0
    assert client.get(f"{url}/alignments").json() == corrected
    assert client.get(url).json()["confusion_markers"][1]["linked_slide_page"] == 1
    refreshed = client.post(f"{url}/align").json()["alignments"]
    assert refreshed[3]["id"] == corrected[3]["id"]
    assert refreshed[3]["slide_page_index"] == 1


def test_board_only_alignment(classroom: tuple[TestClient, str]) -> None:
    """验证缺少电子课件及逐字稿时仍保留板书时间点。"""
    client, url = classroom
    assert client.post(f"{url}/align").status_code == 422
    assert client.get(url).json()["status"] == "draft"
    photo = client.post(
        f"{url}/upload/board-photo", data={"captured_at_ms": 500},
        files={"file": ("board.png", make_image())},
    ).json()
    client.post(f"{url}/confusion-markers", json={"timestamp_ms": 500})
    result = client.post(f"{url}/align").json()
    link = result["alignments"][0]
    assert link["slide_page_index"] is None
    assert link["start_ms"] == link["end_ms"] == 500
    assert result["confusion_markers"][0]["linked_board_photo_id"] == photo["id"]


def test_alignment_merges_same_slide_across_short_speech_pauses(
    classroom: tuple[TestClient, str],
) -> None:
    """相邻同页语音存在短暂自然停顿时应合并为连贯教学窗口。"""
    client, url = classroom
    terms = ["improper integral singularity", "comparison test convergence"]
    client.post(
        f"{url}/upload/slides", files={"file": ("slides.pdf", make_pdf(*terms))},
    ).raise_for_status()
    client.post(
        f"{url}/upload/audio",
        json={
            "segments": [
                {"start_ms": 80, "end_ms": 3760, "text": terms[0]},
                {"start_ms": 4400, "end_ms": 5520, "text": terms[0]},
                {"start_ms": 5920, "end_ms": 9920, "text": terms[0]},
                {"start_ms": 10500, "end_ms": 14500, "text": terms[1]},
            ]
        },
    ).raise_for_status()
    links = client.post(f"{url}/align").raise_for_status().json()["alignments"]
    assert [(link["slide_page_index"], link["start_ms"], link["end_ms"]) for link in links] == [
        (1, 80, 9920),
        (2, 10500, 14500),
    ]

