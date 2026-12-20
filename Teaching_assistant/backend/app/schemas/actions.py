"""定义带讲解溯源的统一教学动作。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

NonNegativeInt = Annotated[int, Field(ge=0)]
Milliseconds = NonNegativeInt
Coordinate = Annotated[float, Field(ge=0, le=1)]


class ProtocolModel(BaseModel):
    """拒绝契约之外的字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class TeacherAudioRef(ProtocolModel):
    """原课堂录音区间。"""

    start_ms: Milliseconds
    end_ms: Milliseconds

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        """校验原声区间顺序。"""
        if self.end_ms < self.start_ms:
            raise ValueError("原声结束时间早于开始时间")
        return self


class WordTiming(ProtocolModel):
    """字幕片段的相对时间。"""

    text: str
    offset_ms: Milliseconds
    duration_ms: Milliseconds


class CodeRunOutput(ProtocolModel):
    """代码编译运行结果。"""

    compiled: bool
    exit_code: int
    stdout: str
    stderr: str
    status: str | None = None


class SpeakPayload(ProtocolModel):
    """语音讲解载荷。"""

    text: str
    audio_url: str | None = None
    duration_ms: Milliseconds = 0
    word_timings: list[WordTiming] = Field(default_factory=list)


class PptFocusPayload(ProtocolModel):
    """课件高亮载荷。"""

    page_index: Annotated[int, Field(ge=1)]
    image_url: str | None = None
    highlight_bbox: (
        Annotated[tuple[Coordinate, Coordinate, Coordinate, Coordinate], Field(strict=False)] | None
    ) = None
    label: str | None = None


StrokeAuthor = Literal["ai_teacher", "student"]
StrokeTool = Literal["pen", "line", "arrow", "rect", "circle", "axes", "text", "latex"]


class CanvasPoint(ProtocolModel):
    """画布归一化坐标点。"""

    x: Annotated[float, Field(strict=False, ge=0.0, le=1.0)]
    y: Annotated[float, Field(strict=False, ge=0.0, le=1.0)]


class CanvasBox(ProtocolModel):
    """画布归一化矩形框。"""

    x: Annotated[float, Field(strict=False, ge=0.0, le=1.0)]
    y: Annotated[float, Field(strict=False, ge=0.0, le=1.0)]
    w: Annotated[float, Field(strict=False, gt=0.0, le=1.0)]
    h: Annotated[float, Field(strict=False, gt=0.0, le=1.0)]


class CanvasStroke(ProtocolModel):
    """AI 与学生共用的统一画布笔迹。"""

    stroke_id: str = Field(min_length=1, max_length=128)
    author: StrokeAuthor
    tool: StrokeTool
    color: str = Field(min_length=4, max_length=32)
    width: Annotated[float, Field(strict=False, gt=0.0, le=24.0)] = 2.4
    points: list[CanvasPoint] = Field(default_factory=list, max_length=4096)
    box: CanvasBox | None = None
    text: str | None = None
    latex: str | None = None
    duration_ms: Milliseconds = 650
    group_id: str = "default"
    locked: bool = False


class WhiteboardDrawPayload(ProtocolModel):
    """白板绘制载荷。"""

    op: Literal["append_latex", "append_text", "draw_callout", "clear"]
    group_id: str
    latex: str | None = None
    text: str | None = None
    caption: str | None = None
    sync_at_ms: Milliseconds | None = None
    strokes: list[CanvasStroke] = Field(default_factory=list)


class CodeActionPayload(ProtocolModel):
    """代码演示载荷。"""

    op: Literal["load_code", "highlight_lines", "run_result"]
    language: Literal["c", "python"]
    filename: str
    code: str | None = None
    highlight_lines: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list)
    run_output: CodeRunOutput | None = None


class VerifyBadgePayload(ProtocolModel):
    """校验徽章载荷。"""

    tool: Literal["sympy", "c_compiler", "python_runner", "standard_answer"]
    status: Literal["verified", "corrected", "warning", "tool_unavailable"]
    summary: str


class CheckpointPausePayload(ProtocolModel):
    """分步检查点载荷。"""

    prompt: str
    hint: str | None = None
    expected_concepts: list[str] = Field(default_factory=list)


class BranchTransitionPayload(ProtocolModel):
    """支线切换载荷。"""

    snapshot_id: str
    from_node_index: NonNegativeInt
    from_action_index: NonNegativeInt
    transition_text: str


class ActionEnvelope(ProtocolModel):
    """所有动作共享的标识、顺序和溯源信息。"""

    action_id: str
    node_id: str
    sequence: NonNegativeInt
    source_type: Literal["teacher_original", "ai_expansion"]
    teacher_audio_ref: TeacherAudioRef | None = None

    @model_validator(mode="after")
    def validate_provenance(self) -> Self:
        """老师原讲动作必须关联原声。"""
        if self.source_type == "teacher_original" and self.teacher_audio_ref is None:
            raise ValueError("老师原讲动作必须包含原声区间")
        return self


class SpeakAction(ActionEnvelope):
    """语音讲解动作。"""

    type: Literal["speak"]
    payload: SpeakPayload


class PptFocusAction(ActionEnvelope):
    """课件高亮动作。"""

    type: Literal["ppt_focus"]
    payload: PptFocusPayload


class WhiteboardDrawAction(ActionEnvelope):
    """白板绘制动作。"""

    type: Literal["whiteboard_draw"]
    payload: WhiteboardDrawPayload


class CodeDemoAction(ActionEnvelope):
    """代码演示动作。"""

    type: Literal["code_action"]
    payload: CodeActionPayload


class VerifyBadgeAction(ActionEnvelope):
    """校验徽章动作。"""

    type: Literal["verify_badge"]
    payload: VerifyBadgePayload


class CheckpointPauseAction(ActionEnvelope):
    """分步检查点动作。"""

    type: Literal["checkpoint_pause"]
    payload: CheckpointPausePayload


class BranchEnterAction(ActionEnvelope):
    """支线切换动作。"""

    type: Literal["branch_enter"]
    payload: BranchTransitionPayload


class BranchResumeAction(ActionEnvelope):
    """恢复主线动作。"""

    type: Literal["branch_resume"]
    payload: BranchTransitionPayload


class TeachingAction(
    RootModel[
        Annotated[
            SpeakAction
            | PptFocusAction
            | WhiteboardDrawAction
            | CodeDemoAction
            | VerifyBadgeAction
            | CheckpointPauseAction
            | BranchEnterAction
            | BranchResumeAction,
            Field(discriminator="type"),
        ]
    ]
):
    """使用动作类型选择载荷，序列化保留原始信封结构。"""
