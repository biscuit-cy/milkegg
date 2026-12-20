"""校正板书照片并提取文字与图像摘要。"""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, ImageMath, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models import BoardPhoto, Lesson
from app.providers import Providers
from app.providers.mock import MockOCRProvider, MockVLMProvider
from app.services.ingest.image_preprocess import MAX_PIXEL_AREA, preprocess_image
from app.services.ingest.storage import lesson_ingest_lock, resolve_file

LOW_CONFIDENCE = 0.65
_BOARD_VLM_PROMPT = "提取板书中的知识点与公式。"


def _normalize_raw_to_rgba(image: Image.Image) -> Image.Image:
    """将常规及 16-bit/浮点灰度图安全归一化为 8 位 RGBA，避免高位深被截断为全白。"""
    if image.mode.startswith("I") or image.mode == "F":
        work = image.convert("I") if image.mode.startswith("I") and image.mode != "I" else image
        lo, hi = work.getextrema()
        if hi > lo:
            if image.mode.startswith("I") and lo >= 0 and hi <= 255:
                gray = work.convert("L")
            else:
                scale = 255.0 / (hi - lo)
                gray = ImageMath.lambda_eval(
                    lambda env: env["convert"](
                        env["min"](env["max"]((env["img"] - lo) * scale, 0), 255),
                        "L",
                    ),
                    img=work,
                )
        else:
            fill_val = max(0, min(255, int(round(lo))))
            gray = Image.new("L", work.size, fill_val)
        return gray.convert("RGBA")
    return image.convert("RGBA")


def _save_images(content: bytes, raw: Path, rectified: Path) -> None:
    try:
        with Image.open(BytesIO(content)) as image:
            if image.width * image.height > MAX_PIXEL_AREA:
                raise ValueError("照片尺寸超限")
            processed = preprocess_image(image, mode="board")
            _normalize_raw_to_rgba(image).save(raw, format="PNG")
            processed.image.save(rectified, format="PNG")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(422, "无法读取板书照片") from exc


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


async def _ingest_board_photo_unlocked(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    providers: Providers,
    captured_at_ms: int | None,
    content: bytes,
    *,
    created_files: list[Path] | None = None,
    next_photo_index: int | None = None,
    commit: bool = True,
) -> BoardPhoto:
    """在调用方已持有课堂锁的前提下预处理并写入单张板书照片。"""
    photo_id = str(uuid4())
    prefix = f"boards/{lesson.id}"
    raw_path = f"{prefix}/raw_{photo_id}.png"
    rectified_path = f"{prefix}/rectified_{photo_id}.png"
    raw, rectified = (resolve_file(root, path) for path in (raw_path, rectified_path))
    raw.parent.mkdir(parents=True, exist_ok=True)
    local_written = [raw, rectified]
    if created_files is not None:
        created_files.extend(local_written)

    orig_status = lesson.status
    try:
        await run_in_threadpool(_save_images, content, raw, rectified)
        ocr_kind, vlm_kind = _resolve_vision_kinds(providers)
        if ocr_kind == "mock" and vlm_kind != "mock":
            summary = await providers.vlm.describe(rectified, _BOARD_VLM_PROMPT)
            ocr_text = summary
            confidence = 0.0
        else:
            ocr = await providers.ocr.recognize(rectified)
            ocr_text = ocr["text"]
            confidence = max(0.0, min(1.0, ocr["confidence"]))
            summary = None
            need_vlm = (confidence < LOW_CONFIDENCE or not ocr_text.strip()) and not (
                ocr_kind in {"gateway", "vlm", "openai_compat"}
                and bool(ocr_text.strip())
                and confidence >= LOW_CONFIDENCE
            )
            if need_vlm:
                summary = await providers.vlm.describe(rectified, _BOARD_VLM_PROMPT)

        if next_photo_index is None:
            last_index = await db.scalar(
                select(func.max(BoardPhoto.photo_index)).where(BoardPhoto.lesson_id == lesson.id)
            )
            photo_index = (last_index if last_index is not None else -1) + 1
        else:
            photo_index = next_photo_index

        photo = BoardPhoto(
            id=photo_id,
            lesson_id=lesson.id,
            photo_index=photo_index,
            captured_at_ms=captured_at_ms,
            raw_image_path=raw_path,
            rectified_image_path=rectified_path,
            ocr_text=ocr_text,
            ocr_confidence=confidence,
            vlm_summary=summary,
        )
        lesson.status = "ingesting"
        db.add(photo)
        if commit:
            await db.commit()
        else:
            await db.flush()
        return photo
    except BaseException:
        if commit:
            await db.rollback()
            lesson.status = orig_status
            for target in local_written:
                target.unlink(missing_ok=True)
        elif created_files is None:
            for target in local_written:
                target.unlink(missing_ok=True)
        raise


async def ingest_board_photo(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    providers: Providers,
    captured_at_ms: int | None,
    content: bytes,
    *,
    commit: bool = True,
) -> BoardPhoto:
    """预处理板书照片并写入 OCR 与视觉摘要。"""
    if not commit:
        return await _ingest_board_photo_unlocked(
            db, lesson, root, providers, captured_at_ms, content, commit=False,
        )
    async with lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        return await _ingest_board_photo_unlocked(
            db, lesson, root, providers, captured_at_ms, content, commit=True,
        )


async def ingest_board_photos_batch(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    items: list[tuple[bytes, int | None]],
    providers: Providers,
) -> list[BoardPhoto]:
    """在同一课堂锁与事务内原子批量导入多张板书照片，任一失败全量回滚。"""
    if not items:
        return []
    async with lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        last_index = await db.scalar(
            select(func.max(BoardPhoto.photo_index)).where(BoardPhoto.lesson_id == lesson.id)
        )
        next_index = (last_index if last_index is not None else -1) + 1
        orig_status = lesson.status
        created_files: list[Path] = []
        photos: list[BoardPhoto] = []
        try:
            for content, captured_at_ms in items:
                photo = await _ingest_board_photo_unlocked(
                    db,
                    lesson,
                    root,
                    providers,
                    captured_at_ms,
                    content,
                    created_files=created_files,
                    next_photo_index=next_index,
                    commit=False,
                )
                photos.append(photo)
                next_index += 1
            await db.commit()
            return photos
        except BaseException:
            await db.rollback()
            lesson.status = orig_status
            for target in created_files:
                target.unlink(missing_ok=True)
            raise
