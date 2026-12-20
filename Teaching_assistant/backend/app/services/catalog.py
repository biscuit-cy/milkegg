"""处理课程、课堂和素材汇总查询。"""

from pathlib import Path

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    BoardPhoto,
    ConfusionMarker,
    Course,
    Lesson,
    LessonScriptNode,
    SlidePage,
    TranscriptSegment,
)
from app.schemas.catalog import (
    BoardPhotoRead,
    ConfusionMarkerRead,
    CourseCreate,
    LessonCreate,
    LessonDetailRead,
    LessonRead,
    SlidePageRead,
)
from app.services.ingest.storage import resolve_file


async def create_course(db: AsyncSession, data: CourseCreate) -> Course:
    """保存新课程。"""
    course = Course(**data.model_dump())
    db.add(course)
    await db.commit()
    return course


async def list_courses(db: AsyncSession) -> list[Course]:
    """按创建顺序读取所有课程。"""
    courses = await db.scalars(select(Course).order_by(Course.created_at, Course.id))
    return list(courses)


async def create_lesson(db: AsyncSession, course_id: str, data: LessonCreate) -> Lesson:
    """在指定课程下保存课堂。"""
    lesson = Lesson(course_id=course_id, title=data.title)
    db.add(lesson)
    await db.commit()
    return lesson


async def list_lessons(db: AsyncSession, course_id: str) -> list[Lesson]:
    """按创建顺序读取指定课程的课堂。"""
    lessons = await db.scalars(
        select(Lesson).where(Lesson.course_id == course_id).order_by(Lesson.created_at, Lesson.id)
    )
    return list(lessons)


def _slide_to_read(item: SlidePage, storage_path: Path | None) -> SlidePageRead:
    """组装课件页响应，并在历史数据缺失尺寸时从磁盘惰性回填。"""
    width_px = item.width_px
    height_px = item.height_px
    raw_format = item.source_format or "unknown"
    source_format = raw_format if raw_format in {"pdf", "pptx", "unknown"} else "unknown"

    if (width_px is None or height_px is None) and storage_path is not None and item.image_path:
        try:
            target = resolve_file(storage_path, item.image_path)
            if target.is_file():
                with Image.open(target) as img:
                    width_px, height_px = img.size
        except (HTTPException, OSError, UnidentifiedImageError, ValueError):
            pass

    if source_format == "unknown":
        if item.speaker_notes is not None or (width_px == 1280 and height_px == 800):
            source_format = "pptx"
        elif item.image_path and width_px is not None and height_px is not None:
            source_format = "pdf"

    return SlidePageRead.model_validate({
        "id": item.id,
        "lesson_id": item.lesson_id,
        "page_index": item.page_index,
        "image_path": item.image_path,
        "extracted_text": item.extracted_text,
        "blocks_json": item.blocks_json,
        "speaker_notes": item.speaker_notes,
        "source_format": source_format,
        "width_px": width_px,
        "height_px": height_px,
    })


async def lesson_detail(
    db: AsyncSession,
    lesson: Lesson,
    storage_path: Path | None = None,
) -> LessonDetailRead:
    """将课堂、素材和计数组装为详情响应。"""
    slides = [
        _slide_to_read(item, storage_path)
        for item in await db.scalars(
            select(SlidePage)
            .where(SlidePage.lesson_id == lesson.id)
            .order_by(SlidePage.page_index, SlidePage.id)
        )
    ]
    photos = [
        BoardPhotoRead.model_validate(item)
        for item in await db.scalars(
            select(BoardPhoto)
            .where(BoardPhoto.lesson_id == lesson.id)
            .order_by(BoardPhoto.photo_index, BoardPhoto.created_at, BoardPhoto.id)
        )
    ]
    markers = [
        ConfusionMarkerRead.model_validate(item)
        for item in await db.scalars(
            select(ConfusionMarker)
            .where(ConfusionMarker.lesson_id == lesson.id)
            .order_by(ConfusionMarker.timestamp_ms, ConfusionMarker.id)
        )
    ]
    transcript_count, script_node_count = (
        await db.execute(
            select(
                select(func.count())
                .select_from(TranscriptSegment)
                .where(TranscriptSegment.lesson_id == lesson.id)
                .scalar_subquery(),
                select(func.count())
                .select_from(LessonScriptNode)
                .where(LessonScriptNode.lesson_id == lesson.id)
                .scalar_subquery(),
            )
        )
    ).one()
    return LessonDetailRead(
        **LessonRead.model_validate(lesson).model_dump(),
        slide_count=len(slides),
        board_photo_count=len(photos),
        transcript_count=transcript_count,
        confusion_marker_count=len(markers),
        script_node_count=script_node_count,
        slides=slides,
        board_photos=photos,
        confusion_markers=markers,
    )
