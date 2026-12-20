"""验证 R1 图像预处理鲁棒性、纯 Pillow 回退、扫描件识别及视觉路由。"""

import builtins
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageStat

from app.core.config import Settings
from app.main import create_app
from app.providers.base import OCRResult
from app.providers.mock import MockOCRProvider
from app.services.ingest.image_preprocess import PreprocessResult, preprocess_image

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_ASSET_DIR = REPO_ROOT / "测试素材" / "12.17高数"


def _make_uneven_document_image(size: tuple[int, int] = (900, 640)) -> Image.Image:
    """生成带光照梯度、反光斑与彩色笔迹的模拟白纸讲义图。"""
    w, h = size
    img = Image.new("RGB", (w, h), (235, 232, 224))
    px = img.load()
    assert px is not None
    for y in range(h):
        shade = int(155 + 95 * (x_ratio := 0.5))
        del x_ratio
        for x in range(w):
            # 左侧偏暗阴影 + 右上角高光反光
            val = 140 + int(105 * (x / w)) - int(35 * (y / h))
            if (x - int(w * 0.78)) ** 2 + (y - int(h * 0.22)) ** 2 < 90**2:
                val = min(255, val + 45)
            val = max(90, min(252, val))
            px[x, y] = (val, max(85, val - 2), max(80, val - 6))
    del shade
    draw = ImageDraw.Draw(img)
    draw.line([(80, 140), (780, 140)], fill=(20, 20, 25), width=6)
    draw.rectangle([(120, 220), (420, 320)], outline=(200, 35, 35), width=6)
    draw.line([(460, 240), (760, 310)], fill=(25, 65, 205), width=6)
    draw.ellipse([(180, 390), (540, 520)], outline=(30, 30, 30), width=5)
    return img


def _make_skewed_document_image(angle_deg: float = 6.5) -> Image.Image:
    """生成带明显水平倾斜文本行特征的模拟讲义图。"""
    base = Image.new("RGB", (960, 720), (242, 240, 235))
    draw = ImageDraw.Draw(base)
    for row in range(6):
        y = 140 + row * 85
        for col in range(10):
            x0 = 120 + col * 72
            draw.rectangle([(x0, y), (x0 + 48, y + 18)], fill=(25, 25, 28))
    return base.rotate(
        angle_deg,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=(242, 240, 235),
    )


def _make_low_contrast_image() -> Image.Image:
    """生成低对比度灰雾笔迹图像。"""
    img = Image.new("RGB", (800, 500), (195, 195, 195))
    draw = ImageDraw.Draw(img)
    for idx in range(5):
        y = 90 + idx * 75
        draw.line([(90, y), (690, y)], fill=(158, 158, 158), width=7)
    return img


def _make_dark_chalkboard_image() -> Image.Image:
    """生成带局部光照变化与彩色粉笔字迹的深色黑板图像。"""
    w, h = 920, 620
    img = Image.new("RGB", (w, h), (26, 46, 34))
    px = img.load()
    assert px is not None
    for y in range(h):
        for x in range(w):
            boost = int(28 * (x / w))
            px[x, y] = (20 + boost // 2, 42 + boost, 30 + boost // 2)
    draw = ImageDraw.Draw(img)
    draw.line([(90, 140), (790, 140)], fill=(245, 245, 238), width=6)
    draw.rectangle([(140, 220), (430, 340)], outline=(245, 215, 70), width=6)
    draw.line([(480, 240), (780, 330)], fill=(95, 225, 245), width=6)
    return img


def _make_partial_cropped_image() -> Image.Image:
    """生成内容紧贴图像四边的局部裁切图像。"""
    img = Image.new("RGB", (720, 480), (242, 240, 236))
    draw = ImageDraw.Draw(img)
    draw.line([(0, 120), (719, 120)], fill=(20, 20, 20), width=8)
    draw.line([(0, 260), (719, 260)], fill=(20, 20, 20), width=8)
    draw.line([(20, 0), (20, 479)], fill=(25, 60, 195), width=8)
    draw.line([(700, 0), (700, 479)], fill=(195, 35, 35), width=8)
    return img


def _pil_to_png_bytes(image: Image.Image) -> bytes:
    """将 PIL 图像编码为 PNG 字节流。"""
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _make_scanned_pdf(watermark_text: str | None = None) -> bytes:
    """生成仅含整页扫描图（可选仅水印文字）的 PDF。"""
    scan = _make_uneven_document_image((1000, 1400))
    scan_bytes = _pil_to_png_bytes(scan)
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(15, 15, 580, 825), stream=scan_bytes)
        if watermark_text:
            page.insert_text((360, 815), watermark_text, fontsize=10)
        return doc.tobytes()


def test_preprocess_degraded_synthetic_images() -> None:
    """验证光照不均、倾斜、低对比度、深浅底色保色、局部裁切与极小/纯白图边界。"""
    uneven = _make_uneven_document_image()
    res_uneven = preprocess_image(uneven, mode="auto")
    assert isinstance(res_uneven, PreprocessResult)
    assert res_uneven.image.mode == "RGB"
    assert res_uneven.illumination_corrected is True
    assert res_uneven.is_dark_board is False
    # 红蓝墨水色度保留（未退化为灰度）
    red_sample = res_uneven.image.getpixel((120, 220))
    blue_sample = res_uneven.image.getpixel((610, 275))
    assert red_sample[0] > red_sample[2]
    assert blue_sample[2] > blue_sample[0]

    skewed = _make_skewed_document_image(6.5)
    res_skew = preprocess_image(skewed, mode="document")
    assert abs(res_skew.detected_skew_deg) >= 1.5
    assert res_skew.image.size[0] >= res_skew.processed_size[0] or res_skew.processed_size[0] > 0

    low_c = _make_low_contrast_image()
    raw_std = ImageStat.Stat(low_c.convert("L")).stddev[0]
    res_low = preprocess_image(low_c, mode="document")
    proc_std = ImageStat.Stat(res_low.image.convert("L")).stddev[0]
    assert proc_std > raw_std

    chalk = _make_dark_chalkboard_image()
    res_chalk = preprocess_image(chalk, mode="auto")
    assert res_chalk.is_dark_board is True
    assert res_chalk.illumination_corrected is True
    yellow_px = res_chalk.image.getpixel((140, 220))
    assert yellow_px[0] > yellow_px[2]

    cropped = _make_partial_cropped_image()
    res_crop = preprocess_image(cropped, mode="auto")
    assert res_crop.perspective_warped is False
    assert res_crop.image.size[0] >= cropped.size[0]
    assert res_crop.image.size[1] >= cropped.size[1]

    white = Image.new("RGB", (240, 180), "white")
    res_white = preprocess_image(white, mode="auto")
    assert res_white.image.mode == "RGB"
    assert "noop_uniform" in res_white.applied_steps
    assert res_white.illumination_corrected is False

    tiny = Image.new("RGB", (6, 5), (180, 180, 180))
    res_tiny = preprocess_image(tiny, mode="auto")
    assert res_tiny.image.mode == "RGB"
    assert "noop_uniform" in res_tiny.applied_steps

    huge = Image.new("RGB", (2600, 1950), (240, 240, 240))
    ImageDraw.Draw(huge).line([(100, 100), (2400, 1800)], fill=(20, 20, 20), width=12)
    res_huge = preprocess_image(huge, mode="auto")
    assert max(res_huge.processed_size) <= 2048


def test_preprocess_pure_pillow_without_cv2(monkeypatch: pytest.MonkeyPatch) -> None:
    """无 cv2/numpy 时纯 Pillow 预处理路径正常工作。"""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "cv2" or name.startswith("cv2."):
            raise ImportError("cv2 disabled for pure-pillow test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    for img, mode in (
        (_make_skewed_document_image(6.0), "document"),
        (_make_dark_chalkboard_image(), "board"),
        (_make_uneven_document_image(), "auto"),
    ):
        res = preprocess_image(img, mode=mode)
        assert res.image.mode == "RGB"
        assert res.perspective_warped is False
        assert res.illumination_corrected is True


@pytest.mark.parametrize(
    ("pdf_kind", "watermark"),
    [
        ("scanned_empty", None),
        ("watermark_camscanner", "CamScanner 第 1 页"),
        ("watermark_cn", "扫描全能王 1 / 2"),
    ],
)
def test_scanned_and_watermark_pdfs_trigger_visual_ocr(
    classroom: tuple[TestClient, str],
    pdf_kind: str,
    watermark: str | None,
) -> None:
    """扫描版或仅含扫描水印的 PDF 触发预处理与视觉识别，返回非空结构化文本。"""
    del pdf_kind
    client, url = classroom
    pdf_bytes = _make_scanned_pdf(watermark_text=watermark)
    resp = client.post(
        f"{url}/upload/slides",
        files={"file": ("scan.pdf", pdf_bytes)},
    )
    assert resp.status_code == 200, resp.text
    pages = resp.json()
    assert len(pages) == 1
    page = pages[0]
    assert page["extracted_text"].strip() != ""
    if watermark:
        assert page["extracted_text"].strip() != watermark.strip()
    assert len(page["blocks_json"]) >= 1
    assert all(0 <= v <= 1 for v in page["blocks_json"][0]["bbox"])
    assert client.get(page["image_url"]).content.startswith(b"\x89PNG")


def test_native_text_pdf_preserves_exact_text(classroom: tuple[TestClient, str]) -> None:
    """包含真实原生文本的 PDF 保持精确原生文本不被覆盖。"""
    client, url = classroom
    with pymupdf.open() as doc:
        for text in ("limits", "derivative", "integral"):
            p = doc.new_page()
            p.insert_text((72, 72), text)
        pdf_bytes = doc.tobytes()
    resp = client.post(f"{url}/upload/slides", files={"file": ("native.pdf", pdf_bytes)})
    assert resp.status_code == 200, resp.text
    assert [row["extracted_text"] for row in resp.json()] == ["limits", "derivative", "integral"]


@pytest.fixture
def gateway_classroom(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, str, Any]]:
    """构造启用统一网关且拦截上游请求的匿名测试课堂。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key="sk-test-astra-000000",
        multimodal_gateway_model="gpt-6.3-astra",
        llm_provider="auto",
        vlm_provider="auto",
        asr_provider="auto",
        ocr_provider="auto",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": "示例课堂"},
        ).json()
        yield client, f"/api/v1/lessons/{lesson['id']}", app


def test_gateway_ocr_does_not_double_call_vlm(
    gateway_classroom: tuple[TestClient, str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """网关驱动 OCR 高置信成功时，板书和扫描页均只触发 1 次视觉模型调用。"""
    client, url, app = gateway_classroom
    vision_calls: list[dict[str, Any]] = []
    gw = getattr(app.state.providers.ocr, "gateway", None) or getattr(
        app.state.providers.ocr, "_gateway", None,
    )
    assert gw is not None
    raw_client = getattr(gw, "client", None) or getattr(gw, "_client", None)
    assert raw_client is not None

    async def fake_create(**kwargs: Any) -> Any:
        vision_calls.append(kwargs)
        from types import SimpleNamespace

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"text": "导数几何意义与切线方程", "confidence": 0.93}',
                    ),
                ),
            ],
        )

    monkeypatch.setattr(raw_client.chat.completions, "create", fake_create)

    photo_resp = client.post(
        f"{url}/upload/board-photo",
        files={"file": ("board.png", _pil_to_png_bytes(_make_dark_chalkboard_image()))},
    )
    assert photo_resp.status_code == 200, photo_resp.text
    assert len(vision_calls) == 1
    assert "导数几何意义" in photo_resp.json()["ocr_text"]

    slide_resp = client.post(
        f"{url}/upload/slides",
        files={"file": ("scan.pdf", _make_scanned_pdf())},
    )
    assert slide_resp.status_code == 200, slide_resp.text
    assert len(vision_calls) == 2
    assert "导数几何意义" in slide_resp.json()[0]["extracted_text"]


def test_mock_ocr_does_not_suppress_non_mock_vlm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR 为 mock 而 VLM 为非 mock 时，MockOCR 的 1.0 置信度不得压制真实 VLM。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key="sk-test-astra-000000",
        multimodal_gateway_model="gpt-6.3-astra",
        llm_provider="auto",
        vlm_provider="auto",
        asr_provider="auto",
        ocr_provider="mock",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.provider_types["ocr"] == "mock"
        assert app.state.provider_types["vlm"] == "gateway"

        vlm_calls: list[Path] = []
        mock_ocr_called = False

        async def spy_vlm(image_path: Path, prompt: str) -> str:
            del prompt
            vlm_calls.append(image_path)
            return "真实视觉识别：微分中值定理板书"

        async def spy_mock_ocr(self: MockOCRProvider, path: Path) -> OCRResult:
            nonlocal mock_ocr_called
            del path
            mock_ocr_called = True
            return {"text": "示例板书", "confidence": 1.0}

        monkeypatch.setattr(app.state.providers.vlm, "describe", spy_vlm)
        monkeypatch.setattr(MockOCRProvider, "recognize", spy_mock_ocr)

        course = client.post("/api/v1/courses", json={"title": "高等数学示例课"}).json()
        lesson = client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": "示例课堂"},
        ).json()
        url = f"/api/v1/lessons/{lesson['id']}"

        photo = client.post(
            f"{url}/upload/board-photo",
            files={"file": ("board.png", _pil_to_png_bytes(_make_dark_chalkboard_image()))},
        )
        assert photo.status_code == 200, photo.text
        assert photo.json()["vlm_summary"] == "真实视觉识别：微分中值定理板书"
        assert "微分中值定理" in photo.json()["ocr_text"]
        assert mock_ocr_called is False
        assert len(vlm_calls) == 1

        slides = client.post(
            f"{url}/upload/slides",
            files={"file": ("scan.pdf", _make_scanned_pdf())},
        )
        assert slides.status_code == 200, slides.text
        assert "微分中值定理" in slides.json()[0]["extracted_text"]
        assert len(vlm_calls) == 2


@pytest.mark.skipif(not REAL_ASSET_DIR.is_dir(), reason="未检测到本地真实课堂测试素材目录")
def test_real_scanned_pdfs_and_classroom_photos_mock_mode(
    classroom: tuple[TestClient, str],
) -> None:
    """在 Mock 模式下验证真实扫描 PDF 与退化课堂照片的预处理和结构化导入。"""
    client, url = classroom
    pdf_files = sorted(REAL_ASSET_DIR.glob("*.pdf"))
    jpg_files = sorted(REAL_ASSET_DIR.glob("*.jpg"))
    assert pdf_files, "素材目录应包含至少一份扫描 PDF"
    assert jpg_files, "素材目录应包含至少一张课堂照片"

    # 直接验证真实大分辨率课堂照片预处理稳定输出
    with Image.open(jpg_files[0]) as raw_photo:
        pre_res = preprocess_image(raw_photo, mode="auto")
        assert pre_res.image.mode == "RGB"
        assert max(pre_res.processed_size) <= 2048
        assert pre_res.illumination_corrected is True

    # 扫描 PDF 导入产生非空结构化文本与标准归一化框
    pdf_resp = client.post(
        f"{url}/upload/slides",
        files={"file": (pdf_files[0].name, pdf_files[0].read_bytes())},
    )
    assert pdf_resp.status_code == 200, pdf_resp.text
    pages = pdf_resp.json()
    assert len(pages) >= 1
    for page in pages:
        assert page["extracted_text"].strip() != ""
        assert "扫描全能王" not in page["extracted_text"]
        assert len(page["blocks_json"]) >= 1
        assert all(0 <= v <= 1 for v in page["blocks_json"][0]["bbox"])

    # 课堂照片导入产生非空识别文本与可访问的矫正图像
    photo_resp = client.post(
        f"{url}/upload/board-photo",
        files={"file": (jpg_files[0].name, jpg_files[0].read_bytes())},
    )
    assert photo_resp.status_code == 200, photo_resp.text
    photo_json = photo_resp.json()
    assert photo_json["ocr_text"].strip() != ""
    assert client.get(f"/api/v1/files/{photo_json['rectified_image_path']}").status_code == 200
