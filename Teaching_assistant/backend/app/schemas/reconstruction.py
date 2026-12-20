"""教学脚本读模型与模型输出契约。"""

from datetime import datetime
from typing import Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from app.schemas.actions import ProtocolModel, TeachingAction
from app.verifiers.math_verifier import MathRequest


class DraftAction(ProtocolModel):
    """由模型提供的课堂动作内容。"""

    type: Literal["speak", "whiteboard_draw", "code_action", "checkpoint_pause"]
    payload: dict[str, Any]
    expected_stdout: str | None = None


class DraftNode(ProtocolModel):
    """单轨教学节点草稿。"""

    title: str = Field(min_length=1, max_length=200)
    concept_tags: list[str] = Field(default_factory=list, max_length=20)
    source_type: Literal["teacher_original", "ai_expansion"]
    actions: list[DraftAction] = Field(min_length=1, max_length=16)
    math_checks: list[MathRequest] = Field(default_factory=list, max_length=8)


class DraftScript(ProtocolModel):
    """单个对齐窗口的双轨教学草稿。"""

    nodes: list[DraftNode] = Field(min_length=2, max_length=8)

    @model_validator(mode="after")
    def validate_tracks(self) -> Self:
        """要求原讲在前，且存在 AI 补充。"""
        types = [node.source_type for node in self.nodes]
        if types != sorted(types, reverse=True) or len(set(types)) != 2:
            raise ValueError("请先输出原讲节点，再输出 AI 补充节点")
        return self


class ScriptNodeRead(ProtocolModel):
    """包含统一动作和校验详情的脚本节点。"""

    model_config = ConfigDict(from_attributes=True)
    id: str
    lesson_id: str
    node_index: int
    title: str
    concept_tags_json: list[str]
    source_type: Literal["teacher_original", "ai_expansion"]
    teacher_audio_start_ms: int | None
    teacher_audio_end_ms: int | None
    slide_page_index: int | None
    has_confusion_marker: bool
    actions_json: list[TeachingAction]
    verification_json: dict[str, Any] | None
    created_at: datetime
