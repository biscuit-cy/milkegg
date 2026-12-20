"""课堂素材上传输入。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.schemas.catalog import ORMRead

Milliseconds = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class SegmentInput(BaseModel):
    """带有效时间范围的逐字稿片段。"""

    start_ms: Milliseconds
    end_ms: Milliseconds
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    confidence: float = Field(default=1, ge=0, le=1)

    @model_validator(mode="after")
    def check_interval(self) -> "SegmentInput":
        """验证起止时间。"""
        if self.end_ms <= self.start_ms:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class TranscriptInput(BaseModel):
    """非空逐字稿。"""

    segments: list[SegmentInput] = Field(min_length=1)
    mode: Literal["replace", "append"] = "replace"


class LessonAudioRead(ORMRead):
    """单条课堂原始录音分轨。"""

    id: str
    track_index: int
    audio_path: str
    original_filename: str | None
    duration_ms: int
    offset_ms: int
    created_at: datetime


class TranscriptRead(ORMRead):
    """已导入的逐字稿片段。"""

    id: str
    lesson_id: str
    audio_id: str | None = None
    segment_index: int
    start_ms: int
    end_ms: int
    text: str
    confidence: float


class AudioRead(BaseModel):
    """音频源、分轨列表、累计时长与分段。"""

    audio_path: str | None
    audio_duration_ms: int | None
    audio_tracks: list[LessonAudioRead] = Field(default_factory=list)
    segments: list[TranscriptRead]


class MarkerInput(BaseModel):
    """一个课堂打点。"""

    timestamp_ms: Milliseconds
    note: str | None = None


class MarkerBatch(BaseModel):
    """一组课堂打点。"""

    markers: list[MarkerInput] = Field(min_length=1)

