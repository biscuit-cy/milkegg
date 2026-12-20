"""课堂时间轴响应与人工纠偏输入。"""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.catalog import ConfusionMarkerRead, ORMRead


class AlignmentRead(ORMRead):
    """已持久化的时间轴区间。"""

    id: str
    lesson_id: str
    start_ms: int
    end_ms: int
    slide_page_index: int | None
    board_photo_ids_json: list[str]
    confidence: float
    method: Literal["timestamp_anchor", "monotonic_dp", "vlm_fallback", "manual_override"]


class AlignmentResult(BaseModel):
    """对齐区间与重挂后的打点。"""

    alignments: list[AlignmentRead]
    confusion_markers: list[ConfusionMarkerRead]


class AlignmentUpdate(BaseModel):
    """单个区间的人工页码。"""

    alignment_id: str = Field(min_length=1)
    slide_page_index: int = Field(strict=True, ge=1)


class AlignmentPatch(BaseModel):
    """批量人工修正。"""

    updates: list[AlignmentUpdate] = Field(min_length=1)

