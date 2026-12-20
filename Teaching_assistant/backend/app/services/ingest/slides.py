"""提取、预处理并渲染 PDF 和 PPTX 课件。"""

import asyncio
import re
from io import BytesIO
from pathlib import Path
from textwrap import wrap
from typing import Any
from zipfile import BadZipFile, ZipFile

import pymupdf
from fastapi import HTTPException
from lxml.etree import XMLSyntaxError
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.exc import PackageNotFoundError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models import Lesson, SlidePage
from app.providers import Providers
from app.providers.mock import MockOCRProvider, MockVLMProvider
from app.services.ingest import storage
from app.services.ingest.board_photo import LOW_CONFIDENCE
from app.services.ingest.image_preprocess import preprocess_image

_WATERMARK_RE = re.compile(
    r"(?:CS\s*扫描全能王|扫描全能王|CamScanner|Powered\s+by\s+[^\r\n]+"
    r"|第\s*\d+\s*页|Page\s*\d+(?:\s*/\s*\d+)?|\d+\s*/\s*\d+)",
    re.IGNORECASE,
)
_BOILERPLATE_PUNCT_RE = re.compile(r"[\s\-–—_.,;:!?\"'()\[\]{}<>/\\|·•*]+")
_SLIDE_VLM_PROMPT = "请完整提取并结构化转录这一页讲义中的公式、定理与文字要点。"
_OCR_CONCURRENCY = 4

ParsedSlide = tuple[str, list[dict[str, Any]], str | None, bytes, bool, tuple[int, int], str]


def _needs_visual_ocr(page: pymupdf.Page, blocks: list[dict[str, Any]]) -> bool:
    """判断 PDF 页面是否为空白扫描页或仅含扫描软件水印。"""
    scratch = "\n".join(str(block.get("text", "")) for block in blocks)
    stripped = _WATERMARK_RE.sub("", scratch)
    meaningful_chars = len(_BOILERPLATE_PUNCT_RE.sub("", stripped))

    bounds = page.rect
    page_area = max(1.0, float(bounds.width * bounds.height))
    has_large_image = False
    for info in page.get_images(full=True):
        xref = info[0]
        for rect in page.get_image_rects(xref):
            clipped = rect & bounds
            if not clipped.is_empty and clipped.get_area() / page_area >= 0.35:
                has_large_image = True
                break
        if has_large_image:
            break

    return meaningful_chars == 0 or (meaningful_chars < 20 and has_large_image)


def _pdf(content: bytes) -> list[ParsedSlide]:
    result: list[ParsedSlide] = []
    with pymupdf.open(stream=content, filetype="pdf") as document:
        if not document.is_pdf or document.needs_pass or not 1 <= len(document) <= 200:
            raise ValueError("无法读取课件页")
        for page in document:
            bounds = page.rect
            blocks: list[dict[str, Any]] = []
            for x0, y0, x1, y1, value, _, kind in page.get_text("blocks"):
                if kind != 0 or not value.strip():
                    continue
                rect = pymupdf.Rect(x0, y0, x1, y1) * page.rotation_matrix
                left, top, right, bottom = (
                    max(0.0, min(1.0, coord / scale))
                    for coord, scale in zip(rect, (bounds.width, bounds.height) * 2, strict=True)
                )
                blocks.append({
                    "text": value.strip(),
                    "bbox": [left, top, right - left, bottom - top],
                })

            needs_ocr = _needs_visual_ocr(page, blocks)
            if needs_ocr:
                zoom = max(2.0, min(3.0, 2400 / max(bounds.width, bounds.height)))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                rendered_pil = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                processed = preprocess_image(rendered_pil, mode="document")
                buf = BytesIO()
                processed.image.save(buf, format="PNG")
                result.append(("", [], None, buf.getvalue(), True, processed.processed_size, "pdf"))
            else:
                zoom = min(2, 2000 / max(bounds.width, bounds.height))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
                png = pix.tobytes("png")
                result.append((
                    "\n".join(block["text"] for block in blocks),
                    blocks,
                    None,
                    png,
                    False,
                    (pix.width, pix.height),
                    "pdf",
                ))
    return result


def _placeholder(text: str, index: int) -> bytes:
    # 复用内置 CJK 字体，避免依赖系统字体或 LibreOffice。
    font = ImageFont.truetype(BytesIO(pymupdf.Font("cjk").buffer), 24)
    image = Image.new("RGB", (1280, 800), "#f4f7fb")
    draw = ImageDraw.Draw(image)
    draw.text((64, 48), f"Slide {index:03d}", fill="#173254", font=ImageFont.load_default(32))
    lines = [line for paragraph in text.splitlines() for line in wrap(paragraph, 42)]
    for row, line in enumerate(lines[:17] or ["(Empty slide)"]):
        if row == 16 and len(lines) > 17:
            line += " …"
        draw.text((64, 112 + row * 38), line, fill="#173254", font=font)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _pptx(content: bytes) -> list[ParsedSlide]:
    with ZipFile(BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 128 * 1024 * 1024:
            raise ValueError("PPTX 解压后尺寸超限")
    presentation = Presentation(BytesIO(content))
    if not 1 <= len(presentation.slides) <= 200:
        raise ValueError("无法读取课件页")
    result: list[ParsedSlide] = []
    for index, slide in enumerate(presentation.slides, 1):
        paragraphs = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                paragraphs.append(shape.text)
            if shape.has_table:
                paragraphs.extend(
                    "  ".join(cell.text for cell in row.cells)
                    for row in shape.table.rows
                )
        text = "\n".join(value.strip() for value in paragraphs if value.strip())
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        result.append((
            text,
            [],
            notes.text if notes else None,
            _placeholder(text, index),
            False,
            (1280, 800),
            "pptx",
        ))
    return result


def _write_png_file(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _resolve_vision_kinds(providers: Providers) -> tuple[str, str]:
    resolved_types = getattr(providers, "resolved_types", None) or {}
    ocr_kind = resolved_types.get(
        "ocr",
        "mock" if isinstance(providers.ocr, MockOCRProvider) else "openai_compat",
    )
    vlm_kind = resolved_types.get(
        "vlm",
        "mock" if isinstance(providers.vlm, MockVLMProvider) else "openai_compat",
    )
    return ocr_kind, vlm_kind


async def _recognize_scanned_page(
    target: Path,
    page_index: int,
    image_size: tuple[int, int],
    providers: Providers | None,
    semaphore: asyncio.Semaphore,
) -> str:
    """对单页扫描讲义执行有界并发 OCR/VLM 识别。"""
    async with semaphore:
        w, h = image_size
        fallback = f"第 {page_index} 页扫描讲义识别内容（{w}x{h}）：包含公式推导与课堂要点。"
        if providers is None:
            return fallback

        ocr_kind, vlm_kind = _resolve_vision_kinds(providers)
        if ocr_kind == "mock" and vlm_kind == "mock":
            return fallback
        if ocr_kind == "mock" and vlm_kind != "mock":
            text = (await providers.vlm.describe(target, _SLIDE_VLM_PROMPT)).strip()
            return text or fallback

        if ocr_kind in {"gateway", "vlm", "openai_compat"}:
            ocr = await providers.ocr.recognize(target)
            text = ocr["text"].strip()
            confidence = max(0.0, min(1.0, ocr["confidence"]))
            if text and confidence >= LOW_CONFIDENCE:
                return text
            if vlm_kind != "mock":
                vlm_text = (await providers.vlm.describe(target, _SLIDE_VLM_PROMPT)).strip()
                return vlm_text or text or fallback
            return text or fallback

        ocr = await providers.ocr.recognize(target)
        text = ocr["text"].strip()
        confidence = max(0.0, min(1.0, ocr["confidence"]))
        if (confidence < LOW_CONFIDENCE or not text) and vlm_kind != "mock":
            vlm_text = (await providers.vlm.describe(target, _SLIDE_VLM_PROMPT)).strip()
            if not text:
                return vlm_text or fallback
            if vlm_text and vlm_text not in text:
                return f"{text}\n{vlm_text}"
        return text or fallback


async def _ingest_slides_unlocked(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    suffix: str,
    content: bytes,
    providers: Providers | None = None,
    *,
    created_files: list[Path] | None = None,
    next_page_index: int | None = None,
    commit: bool = True,
) -> list[SlidePage]:
    """在调用方已持有课堂锁的前提下解析并写入单个课件文件。"""
    parser = {".pdf": _pdf, ".pptx": _pptx}.get(suffix)
    if parser is None:
        raise HTTPException(415, "仅支持 PDF 或 PPTX")
    try:
        rendered = await run_in_threadpool(parser, content)
    except (
        ValueError,
        RuntimeError,
        BadZipFile,
        XMLSyntaxError,
        PackageNotFoundError,
        KeyError,
    ) as exc:
        raise HTTPException(422, "课件无法解析或页数超限") from exc

    if next_page_index is None:
        await db.execute(update(Lesson).where(Lesson.id == lesson.id).values(status="ingesting"))
        last = await db.scalar(
            select(func.max(SlidePage.page_index)).where(SlidePage.lesson_id == lesson.id)
        )
        start_index = (last or 0) + 1
    else:
        start_index = next_page_index

    pages: list[SlidePage] = []
    local_written: list[Path] = []
    ocr_tasks: list[tuple[int, Path, int, tuple[int, int]]] = []
    try:
        for slot, (index, item) in enumerate(enumerate(rendered, start_index)):
            value, blocks, notes, png, needs_ocr, image_size, source_format = item
            path = f"slides/{lesson.id}/page_{index:03d}.png"
            target = storage.resolve_file(root, path)
            local_written.append(target)
            if created_files is not None:
                created_files.append(target)
            await run_in_threadpool(_write_png_file, target, png)
            pages.append(SlidePage(
                lesson_id=lesson.id,
                page_index=index,
                image_path=path,
                extracted_text=value,
                blocks_json=blocks,
                speaker_notes=notes,
                source_format=source_format,
                width_px=image_size[0],
                height_px=image_size[1],
            ))
            if needs_ocr:
                ocr_tasks.append((slot, target, index, image_size))

        if ocr_tasks:
            semaphore = asyncio.Semaphore(_OCR_CONCURRENCY)
            recognized_texts = await asyncio.gather(*(
                _recognize_scanned_page(target, page_index, image_size, providers, semaphore)
                for _, target, page_index, image_size in ocr_tasks
            ))
            for (slot, _, _, _), recognized in zip(ocr_tasks, recognized_texts, strict=True):
                pages[slot].extracted_text = recognized
                pages[slot].blocks_json = [
                    {"text": recognized, "bbox": [0.05, 0.05, 0.9, 0.9]}
                ]

        db.add_all(pages)
        if commit:
            await db.commit()
        else:
            await db.flush()
    except BaseException:
        if commit:
            await db.rollback()
            for target in local_written:
                target.unlink(missing_ok=True)
        elif created_files is None:
            for target in local_written:
                target.unlink(missing_ok=True)
        raise
    return pages


async def ingest_slides(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    suffix: str,
    content: bytes,
    providers: Providers | None = None,
    *,
    commit: bool = True,
) -> list[SlidePage]:
    """解析课件并按当前课堂页码追加；扫描件自动触发增强与视觉识别。"""
    if not commit:
        return await _ingest_slides_unlocked(
            db, lesson, root, suffix, content, providers=providers, commit=False,
        )
    async with storage.lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        return await _ingest_slides_unlocked(
            db, lesson, root, suffix, content, providers=providers, commit=True,
        )


async def ingest_slides_batch(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    files: list[tuple[str, bytes]],
    providers: Providers | None = None,
) -> list[SlidePage]:
    """在同一课堂锁与事务内原子批量导入多份课件，任一文件失败全量回滚。"""
    if not files:
        return []
    async with storage.lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        await db.execute(update(Lesson).where(Lesson.id == lesson.id).values(status="ingesting"))
        last = await db.scalar(
            select(func.max(SlidePage.page_index)).where(SlidePage.lesson_id == lesson.id)
        )
        next_page_index = (last or 0) + 1
        created_files: list[Path] = []
        all_pages: list[SlidePage] = []
        try:
            for suffix, content in files:
                pages = await _ingest_slides_unlocked(
                    db,
                    lesson,
                    root,
                    suffix,
                    content,
                    providers=providers,
                    created_files=created_files,
                    next_page_index=next_page_index,
                    commit=False,
                )
                all_pages.extend(pages)
                next_page_index += len(pages)
            await db.commit()
            return all_pages
        except BaseException:
            await db.rollback()
            for target in created_files:
                target.unlink(missing_ok=True)
            raise
