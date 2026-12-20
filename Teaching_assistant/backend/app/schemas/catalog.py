"""定义课程、课堂和素材 API 契约。"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, computed_field

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
SubjectType = Literal["math", "programming", "general"]
LessonStatus = Literal["draft", "ingesting", "aligned", "ready", "failed"]


class HealthResponse(BaseModel):
    """只公开服务状态和适配器类型。"""

    status: Literal["ok"] = "ok"
    pipeline_mode: Literal["layered", "omni"]
    providers: dict[str, str]


class ORMRead(BaseModel):
    """支持直接从 ORM 实体读取响应。"""

    model_config = ConfigDict(from_attributes=True)


class CourseCreate(BaseModel):
    """创建课程的输入。"""

    title: Title
    subject_type: SubjectType = "general"
    syllabus_text: str | None = None


class CourseRead(CourseCreate, ORMRead):
    """课程基本信息。"""

    id: str
    created_at: datetime


class LessonCreate(BaseModel):
    """创建课堂的输入。"""

    title: Title


class LessonRead(LessonCreate, ORMRead):
    """课堂基本信息。"""

    id: str
    course_id: str
    status: LessonStatus
    audio_path: str | None
    audio_duration_ms: int | None
    standard_answers_json: dict[str, Any] | None
    created_at: datetime


class SlideBlock(BaseModel):
    """课件文字及其归一化位置。"""

    text: str
    bbox: tuple[float, float, float, float]


class SlidePageRead(ORMRead):
    """已解析课件页。"""

    id: str
    lesson_id: str
    page_index: int
    image_path: str
    extracted_text: str
    blocks_json: list[SlideBlock]
    speaker_notes: str | None
    source_format: Literal["pdf", "pptx", "unknown"] = "unknown"
    width_px: int | None = None
    height_px: int | None = None

    @computed_field
    @property
    def image_url(self) -> str:
        """返回课件页图的访问地址。"""
        return f"/api/v1/files/{self.image_path}"

    @computed_field
    @property
    def aspect_ratio(self) -> float | None:
        """返回课件页图的宽高比。"""
        if (
            self.width_px is None
            or self.height_px is None
            or self.width_px <= 0
            or self.height_px <= 0
        ):
            return None
        return round(self.width_px / self.height_px, 4)

    @computed_field
    @property
    def orientation(self) -> Literal["portrait", "landscape", "square"] | None:
        """根据宽高像素判断版式方向。"""
        if (
            self.width_px is None
            or self.height_px is None
            or self.width_px <= 0
            or self.height_px <= 0
        ):
            return None
        if self.height_px > self.width_px:
            return "portrait"
        if self.width_px == self.height_px:
            return "square"
        return "landscape"

    @computed_field
    @property
    def recommended_view_mode(self) -> Literal["paged", "scroll"]:
        """根据课件格式与版式推荐默认展示形式。"""
        if self.source_format == "pdf" or (
            self.source_format == "unknown" and self.orientation == "portrait"
        ):
            return "scroll"
        return "paged"


class BoardPhotoRead(ORMRead):
    """板书照片及识别信息。"""

    id: str
    lesson_id: str
    raw_image_path: str
    rectified_image_path: str | None
    captured_at_ms: int | None
    ocr_text: str
    ocr_confidence: float
    vlm_summary: str | None


class ConfusionMarkerRead(ORMRead):
    """课堂不懂打点及其关联。"""

    id: str
    lesson_id: str
    timestamp_ms: int
    note: str | None
    linked_slide_page: int | None
    linked_board_photo_id: str | None
    resolved: bool


class LessonDetailRead(LessonRead):
    """课堂详情及素材汇总。"""

    slide_count: int
    board_photo_count: int
    transcript_count: int
    confusion_marker_count: int
    script_node_count: int
    slides: list[SlidePageRead]
    board_photos: list[BoardPhotoRead]
    confusion_markers: list[ConfusionMarkerRead]
