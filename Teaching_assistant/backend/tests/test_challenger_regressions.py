"""Gate 2 边界与并发回归测试。"""

import asyncio
import io
import wave
from pathlib import Path

import httpx
import pymupdf
import pytest
from PIL import Image

from app.core.config import Settings
from app.main import create_app
from app.providers import get_providers
from app.providers.gateway import PayloadTooLargeError
from app.services.ingest.image_preprocess import preprocess_image


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), text, fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def _make_png_bytes(width: int = 80, height: int = 80) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (220, 220, 220)).save(buf, format="PNG")
    return buf.getvalue()


def _make_wav_bytes(duration_s: float = 0.5, sample_rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00\x00" * int(duration_s * sample_rate))
    return buf.getvalue()


def test_preprocess_preserves_16bit_grayscale_contrast() -> None:
    """16 位灰度图像不应在转换 RGB 时被截断为纯白。"""
    image = Image.new("I;16", (240, 180), 40000)
    for y in range(40, 140, 20):
        for x in range(20, 220):
            image.putpixel((x, y), 2000)
            image.putpixel((x, y + 1), 2000)

    result = preprocess_image(image, mode="document")

    assert "noop_uniform" not in result.applied_steps
    extrema = result.image.getextrema()
    assert any(hi > lo for lo, hi in extrema)


def test_batch_slides_upload_rolls_back_atomically_on_invalid_file(tmp_path: Path) -> None:
    """批量上传课件中途失败时应回滚已入库页与磁盘 PNG。"""
    storage_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, storage_dir=storage_dir)
    with _LessonClient(settings) as (client, lesson_id):
        valid_pdf = _make_pdf_bytes("Valid calculus slide content for rollback check.")
        response = client.post(
            f"/api/v1/lessons/{lesson_id}/upload/slides",
            files=[
                ("files", ("good.pdf", valid_pdf, "application/pdf")),
                ("files", ("bad.pdf", b"%PDF-1.4\ncorrupt", "application/pdf")),
            ],
        )
        assert response.status_code == 422

        detail = client.get(f"/api/v1/lessons/{lesson_id}").json()
        assert detail["slide_count"] == 0
        slides_dir = storage_dir / "slides" / lesson_id
        written = list(slides_dir.glob("*")) if slides_dir.exists() else []
        assert written == []


def test_batch_board_photos_upload_rolls_back_atomically_on_invalid_file(
    tmp_path: Path,
) -> None:
    """批量上传板书照片中途失败时应回滚已入库记录与磁盘图片。"""
    storage_dir = tmp_path / "storage"
    settings = Settings(_env_file=None, storage_dir=storage_dir)
    with _LessonClient(settings) as (client, lesson_id):
        response = client.post(
            f"/api/v1/lessons/{lesson_id}/upload/board-photos",
            files=[
                ("files", ("good.png", _make_png_bytes(), "image/png")),
                ("files", ("bad.png", b"not-an-image", "image/png")),
            ],
        )
        assert response.status_code == 422

        detail = client.get(f"/api/v1/lessons/{lesson_id}").json()
        assert detail["board_photo_count"] == 0
        boards_dir = storage_dir / "boards" / lesson_id
        written = list(boards_dir.glob("*")) if boards_dir.exists() else []
        assert written == []


async def test_concurrent_same_lesson_audio_uploads_do_not_collide(tmp_path: Path) -> None:
    """同一课堂并发上传两条录音时分轨序号与时间偏移不应冲突。"""
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'concurrent.db').as_posix()}",
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            course = (await client.post("/api/v1/courses", json={"title": "高等数学示例课"})).json()
            lesson = (
                await client.post(
                    f"/api/v1/courses/{course['id']}/lessons",
                    json={"title": "并发录音测试"},
                )
            ).json()
            lesson_id = lesson["id"]
            wav = _make_wav_bytes(1.0)

            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/v1/lessons/{lesson_id}/upload/audio",
                    files=[("files", ("t1.wav", wav, "audio/wav"))],
                ),
                client.post(
                    f"/api/v1/lessons/{lesson_id}/upload/audio",
                    files=[("files", ("t2.wav", wav, "audio/wav"))],
                ),
            )
            assert r1.status_code == 200
            assert r2.status_code == 200

            tracks = (await client.get(f"/api/v1/lessons/{lesson_id}/audios")).json()
            assert [track["track_index"] for track in tracks] == [0, 1]
            assert tracks[1]["offset_ms"] >= tracks[0]["duration_ms"]


async def test_whisper_gateway_respects_configured_max_audio_mb(tmp_path: Path) -> None:
    """Whisper 模式应遵守 multimodal_gateway_max_audio_mb 预检上限。"""
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://example.invalid/v1",
        multimodal_gateway_api_key="sk-test-placeholder",
        multimodal_gateway_model="gpt-6.3-astra",
        multimodal_gateway_asr_mode="whisper",
        multimodal_gateway_max_audio_mb=1,
    )
    providers = get_providers(settings)
    try:
        async def _unexpected_network_call(*_args: object, **_kwargs: object) -> object:
            raise AssertionError("超出 max_audio_mb 时应在本地预检拦截，不应发起网络调用")

        providers.asr.gateway.client.audio.transcriptions.create = _unexpected_network_call  # type: ignore[attr-defined]
        oversized = tmp_path / "oversized.mp3"
        oversized.write_bytes(b"ID3" + b"\x00" * (2 * 1024 * 1024))
        with pytest.raises(PayloadTooLargeError):
            await providers.asr.transcribe(oversized)
    finally:
        await providers.close()


class _LessonClient:
    """创建隔离测试客户端与示例课堂的上下文管理器。"""

    def __init__(self, settings: Settings) -> None:
        from fastapi.testclient import TestClient

        self._client_cm = TestClient(create_app(settings))

    def __enter__(self) -> tuple[object, str]:
        client = self._client_cm.__enter__()
        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons",
            json={"title": "示例课堂"},
        ).json()
        return client, lesson["id"]

    def __exit__(self, *args: object) -> None:
        self._client_cm.__exit__(*args)
