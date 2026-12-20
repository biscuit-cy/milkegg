"""注册里程碑零的全部持久化实体。"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.core.database import Base


def utc_now() -> datetime:
    """返回带时区的 UTC 当前时间。"""
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """在 SQLite 等驱动上恢复 UTC 时区。"""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """将时间归一化后写入数据库。"""
        if value is None:
            return None
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """为数据库返回的时间补齐 UTC 时区。"""
        return value.replace(tzinfo=UTC) if value is not None else None


class Record:
    """为各实体提供 UUID 主键及创建时间。"""

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Course(Record, Base):
    """课程。"""

    __tablename__ = "courses"

    title: Mapped[str] = mapped_column(Text)
    subject_type: Mapped[str] = mapped_column(Text, default="general")
    syllabus_text: Mapped[str | None] = mapped_column(Text)


class Lesson(Record, Base):
    """课堂。"""

    __tablename__ = "lessons"

    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="draft")
    audio_path: Mapped[str | None] = mapped_column(Text)
    audio_duration_ms: Mapped[int | None] = mapped_column()
    standard_answers_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class SlidePage(Record, Base):
    """课件页。"""

    __tablename__ = "slide_pages"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    page_index: Mapped[int] = mapped_column()
    image_path: Mapped[str] = mapped_column(Text)
    extracted_text: Mapped[str] = mapped_column(Text)
    blocks_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    speaker_notes: Mapped[str | None] = mapped_column(Text)
    source_format: Mapped[str] = mapped_column(Text, default="unknown")
    width_px: Mapped[int | None] = mapped_column()
    height_px: Mapped[int | None] = mapped_column()


class BoardPhoto(Record, Base):
    """板书照片。"""

    __tablename__ = "board_photos"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    photo_index: Mapped[int] = mapped_column(default=0)
    raw_image_path: Mapped[str] = mapped_column(Text)
    rectified_image_path: Mapped[str | None] = mapped_column(Text)
    captured_at_ms: Mapped[int | None] = mapped_column()
    ocr_text: Mapped[str] = mapped_column(Text)
    ocr_confidence: Mapped[float] = mapped_column()
    vlm_summary: Mapped[str | None] = mapped_column(Text)


class LessonAudio(Record, Base):
    """课堂原始录音分轨。"""

    __tablename__ = "lesson_audios"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    track_index: Mapped[int] = mapped_column()
    audio_path: Mapped[str] = mapped_column(Text)
    original_filename: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int] = mapped_column(default=0)
    offset_ms: Mapped[int] = mapped_column(default=0)


class TranscriptSegment(Record, Base):
    """录音转写片段。"""

    __tablename__ = "transcript_segments"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    audio_id: Mapped[str | None] = mapped_column(
        ForeignKey("lesson_audios.id", ondelete="SET NULL"), index=True, default=None
    )
    segment_index: Mapped[int] = mapped_column()
    start_ms: Mapped[int] = mapped_column()
    end_ms: Mapped[int] = mapped_column()
    text: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column()


class ConfusionMarker(Record, Base):
    """课堂不懂打点。"""

    __tablename__ = "confusion_markers"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    timestamp_ms: Mapped[int] = mapped_column()
    note: Mapped[str | None] = mapped_column(Text)
    linked_slide_page: Mapped[int | None] = mapped_column()
    linked_board_photo_id: Mapped[str | None] = mapped_column(
        ForeignKey("board_photos.id", ondelete="SET NULL"), index=True
    )
    resolved: Mapped[bool] = mapped_column(default=False)


class AlignmentLink(Record, Base):
    """时间轴对齐区间。"""

    __tablename__ = "alignment_links"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    start_ms: Mapped[int] = mapped_column()
    end_ms: Mapped[int] = mapped_column()
    slide_page_index: Mapped[int | None] = mapped_column()
    board_photo_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column()
    method: Mapped[str] = mapped_column(Text)


class LessonScriptNode(Record, Base):
    """教学脚本节点。"""

    __tablename__ = "lesson_script_nodes"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    node_index: Mapped[int] = mapped_column()
    title: Mapped[str] = mapped_column(Text)
    concept_tags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_type: Mapped[str] = mapped_column(Text)
    teacher_audio_start_ms: Mapped[int | None] = mapped_column()
    teacher_audio_end_ms: Mapped[int | None] = mapped_column()
    slide_page_index: Mapped[int | None] = mapped_column()
    has_confusion_marker: Mapped[bool] = mapped_column(default=False)
    actions_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    verification_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class TeachingSession(Record, Base):
    """互动授课会话。"""

    __tablename__ = "teaching_sessions"

    lesson_id: Mapped[str] = mapped_column(ForeignKey("lessons.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(Text, default="continuous")
    state: Mapped[str] = mapped_column(Text, default="idle")
    current_node_index: Mapped[int] = mapped_column(default=0)
    current_action_index: Mapped[int] = mapped_column(default=0)
    mainline_snapshot_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    branch_history_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)
    __mapper_args__ = {"version_id_col": updated_at, "version_id_generator": lambda _: utc_now()}


class TeachingPlayback(Base):
    """记录客户端最近收到的节点，独立于下一次推进的游标。"""

    __tablename__ = "teaching_playback"

    session_id: Mapped[str] = mapped_column(
        ForeignKey("teaching_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    node_index: Mapped[int] = mapped_column()
    start_action_index: Mapped[int] = mapped_column()


class WeakPointRecord(Record, Base):
    """薄弱点记录。"""

    __tablename__ = "weak_points"

    course_id: Mapped[str] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    lesson_id: Mapped[str | None] = mapped_column(
        ForeignKey("lessons.id", ondelete="SET NULL"), index=True
    )
    concept_tag: Mapped[str] = mapped_column(Text)
    trigger_source: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    encounter_count: Mapped[int] = mapped_column(default=1)
    mastery_level: Mapped[float] = mapped_column(default=0.0)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
