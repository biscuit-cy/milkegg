"""授课端点的请求和响应契约。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.actions import CanvasStroke, NonNegativeInt, ProtocolModel, TeachingAction
from app.schemas.reconstruction import ScriptNodeRead

Mode = Literal["continuous", "guided"]
Trigger = Literal["confusion_marker", "barge_in_question", "guided_mistake"]


class ModeInput(ProtocolModel):
    """教学模式。"""

    mode: Mode


class SessionInput(ModeInput):
    """开课请求。"""

    start_node_index: NonNegativeInt = 0


class InterruptInput(ProtocolModel):
    """提问及当前画面。"""

    question: str = Field(min_length=1, max_length=4000)
    current_slide_page: int | None = Field(default=None, ge=1)
    whiteboard_context: str | None = Field(default=None, max_length=32000)
    code_context: str | None = Field(default=None, max_length=32000)
    action_index: NonNegativeInt | None = None
    allow_board_draw: bool = False
    student_strokes: list[CanvasStroke] = Field(default_factory=list, max_length=256)


class AnswerInput(ProtocolModel):
    """检查点作答。"""

    answer: str = Field(min_length=1, max_length=4000)


class WeakPointUpdate(ProtocolModel):
    """更新掌握情况。"""

    mastery_level: float | None = Field(default=None, ge=0, le=1)
    resolved: bool | None = None


class MainlineSnapshot(BaseModel):
    """打断时的主线现场。"""

    snapshot_id: str
    node_index: int
    action_index: int
    slide_page_index: int | None
    whiteboard_context: str | None
    code_context: str | None
    saved_at: datetime


class BranchMessage(BaseModel):
    """一条支线消息。"""

    role: Literal["student", "tutor"]
    text: str
    timestamp: datetime


class TeachingSessionRead(BaseModel):
    """当前会话及主线游标。"""

    model_config = ConfigDict(from_attributes=True)
    id: str
    lesson_id: str
    mode: Mode
    state: Literal["idle", "playing_mainline", "in_branch_qa", "waiting_student_input", "completed"]
    current_node_index: int
    current_action_index: int
    mainline_snapshot_json: MainlineSnapshot | None
    branch_history_json: list[BranchMessage]
    updated_at: datetime


class WeakPointRead(BaseModel):
    """课程薄弱点及其掌握度。"""

    model_config = ConfigDict(from_attributes=True)
    id: str
    course_id: str
    lesson_id: str | None
    concept_tag: str
    trigger_source: Trigger
    summary: str
    encounter_count: int
    mastery_level: float
    last_seen_at: datetime


class ActionResponse(BaseModel):
    """会话与本次产生的动作。"""

    session: TeachingSessionRead
    actions: list[TeachingAction]


class NextResponse(ActionResponse):
    """主线推进结果。"""

    node: ScriptNodeRead | None


class InterruptResponse(ActionResponse):
    """支线答疑结果。"""

    answer_text: str
    weak_point: WeakPointRead


class AnswerResponse(ActionResponse):
    """检查点评估结果。"""

    correct: bool
    feedback: str
