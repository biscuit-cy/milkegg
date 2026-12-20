"""持久化和更新课程薄弱点。"""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Course, WeakPointRecord, utc_now
from app.schemas.teaching import Trigger


async def record_weak_point(
    db: AsyncSession,
    course_id: str,
    lesson_id: str | None,
    concept_tag: str,
    trigger_source: Trigger,
    summary: str,
    *,
    initial: bool = False,
) -> WeakPointRecord:
    """合并同课程同概念的记录，由调用方提交事务。"""
    # 对课程行执行写操作，串行化同一课程的查找与插入，也兼容现有 SQLite 表。
    await db.execute(
        update(Course)
        .where(Course.id == course_id)
        .values(title=Course.title)
        .execution_options(synchronize_session=False)
    )
    point = await db.scalar(
        select(WeakPointRecord).where(
            WeakPointRecord.course_id == course_id,
            WeakPointRecord.concept_tag == concept_tag,
        )
    )
    if point is None:
        point = WeakPointRecord(
            course_id=course_id,
            lesson_id=lesson_id,
            concept_tag=concept_tag,
            trigger_source=trigger_source,
            summary=summary,
            mastery_level=0.3,
        )
        db.add(point)
    elif not initial:
        point.encounter_count += 1
        point.last_seen_at = utc_now()
        point.lesson_id = lesson_id
        point.trigger_source = trigger_source
        point.summary = summary
    await db.flush()
    return point


async def list_weak_points(db: AsyncSession, course_id: str) -> list[WeakPointRecord]:
    """按最近遇到的时间列出课程薄弱点。"""
    return list(
        await db.scalars(
            select(WeakPointRecord)
            .where(WeakPointRecord.course_id == course_id)
            .order_by(WeakPointRecord.last_seen_at.desc(), WeakPointRecord.id)
        )
    )


async def update_weak_point(
    db: AsyncSession,
    weak_point_id: str,
    *,
    mastery_level: float | None = None,
    resolved: bool | None = None,
) -> WeakPointRecord | None:
    """更新掌握度，由调用方提交事务。"""
    if mastery_level is not None and not 0 <= mastery_level <= 1:
        raise ValueError("掌握度必须介于 0 和 1 之间")
    point = await db.get(WeakPointRecord, weak_point_id)
    if point is not None:
        if mastery_level is not None:
            point.mastery_level = mastery_level
        elif resolved is not None:
            point.mastery_level = 0.95 if resolved else min(point.mastery_level, 0.94)
    return point
