"""交互授课及薄弱点接口。"""

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.api.v1.ingest import ExistingLesson
from app.api.v1.routes import Database
from app.models import Course, TeachingSession, WeakPointRecord
from app.providers.gateway import PayloadTooLargeError
from app.schemas.actions import CanvasStroke
from app.schemas.teaching import (
    ActionResponse,
    AnswerInput,
    AnswerResponse,
    InterruptInput,
    InterruptResponse,
    ModeInput,
    NextResponse,
    SessionInput,
    TeachingSessionRead,
    WeakPointRead,
    WeakPointUpdate,
)
from app.services.ingest.audio import SUPPORTED_AUDIO_SUFFIXES
from app.services.ingest.storage import upload_bytes
from app.services.memory import weak_points
from app.services.teaching import branch, state_machine

router = APIRouter(prefix="/api/v1", tags=["交互授课"])
_MAX_VOICE_INTERRUPT_MB = 24


def _parse_student_strokes(raw_json: str | None) -> list[CanvasStroke]:
    """解析并严格校验学生画布笔迹 JSON 数组。"""
    if raw_json is None or not raw_json.strip():
        return []
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise HTTPException(422, "student_strokes_json 不是有效的 JSON") from exc
    if not isinstance(parsed, list):
        raise HTTPException(422, "student_strokes_json 必须为笔迹数组")
    try:
        return [CanvasStroke.model_validate(item) for item in parsed]
    except ValidationError as exc:
        raise HTTPException(422, "student_strokes_json 包含无效笔迹数据") from exc


async def require_session(session_id: str, db: Database) -> TeachingSession:
    """读取会话或返回未找到。"""
    session = await db.get(TeachingSession, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在")
    return session


Session = Annotated[TeachingSession, Depends(require_session)]


@router.post("/lessons/{lesson_id}/sessions", response_model=TeachingSessionRead, status_code=201)
async def create_session(
    data: SessionInput, lesson: ExistingLesson, db: Database
) -> TeachingSession:
    """开启课堂授课。"""
    return await state_machine.create(db, lesson, data)


@router.get("/sessions/{session_id}", response_model=TeachingSessionRead)
async def get_session(session: Session) -> TeachingSession:
    """读取会话。"""
    return session


@router.post("/sessions/{session_id}/next")
async def next_step(request: Request, session: Session, db: Database) -> NextResponse:
    """播放并推进主线。"""
    state = request.app.state
    return await state_machine.step(db, session, state.providers, state.settings.storage_path)


@router.get("/sessions/{session_id}/stream", response_class=StreamingResponse)
async def stream(request: Request, session: Session, db: Database) -> StreamingResponse:
    """按顺序推送当前播放段的 SSE 事件。"""
    state = request.app.state
    result = await state_machine.step(
        db,
        session,
        state.providers,
        state.settings.storage_path,
        advance_cursor=False,
    )

    def events() -> Iterator[str]:
        for item in result.actions:
            yield f"event: action\ndata: {item.model_dump_json()}\n\n"
        done = json.dumps({"session_id": result.session.id, "state": result.session.state})
        yield f"event: done\ndata: {done}\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@router.post("/sessions/{session_id}/interrupt")
async def interrupt(
    data: InterruptInput,
    request: Request,
    session: Session,
    db: Database,
) -> InterruptResponse:
    """保存主线并回答支线追问。"""
    state = request.app.state
    return await branch.interrupt(db, session, data, state.providers, state.settings.storage_path)


@router.post("/sessions/{session_id}/interrupt-voice", response_model=InterruptResponse)
async def interrupt_voice(
    request: Request,
    session: Session,
    db: Database,
    file: Annotated[UploadFile, File(...)],
    current_slide_page: Annotated[int | None, Form()] = None,
    action_index: Annotated[int | None, Form()] = None,
    whiteboard_context: Annotated[str | None, Form()] = None,
    code_context: Annotated[str | None, Form()] = None,
    allow_board_draw: Annotated[bool, Form()] = True,
    student_strokes_json: Annotated[str | None, Form()] = None,
) -> InterruptResponse:
    """接收语音打断录音，转写后走支线答疑并保存主线快照。"""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in SUPPORTED_AUDIO_SUFFIXES:
        raise HTTPException(415, "不支持此音频格式")

    student_strokes = _parse_student_strokes(student_strokes_json)
    try:
        # 先校验其它参数边界，避免参数非法时浪费一次语音转写请求。
        InterruptInput(
            question="语音打断校验占位",
            current_slide_page=current_slide_page,
            whiteboard_context=whiteboard_context,
            code_context=code_context,
            action_index=action_index,
            allow_board_draw=allow_board_draw,
            student_strokes=student_strokes,
        )
    except ValidationError as exc:
        raise HTTPException(422, "打断请求参数无效") from exc

    content = await upload_bytes(file, _MAX_VOICE_INTERRUPT_MB)
    state = request.app.state
    tmp_dir = tempfile.TemporaryDirectory(prefix="tutor_voice_")
    try:
        audio_path = Path(tmp_dir.name) / f"voice{suffix}"
        await run_in_threadpool(audio_path.write_bytes, content)
        try:
            segments = await state.providers.asr.transcribe(audio_path)
        except PayloadTooLargeError as exc:
            raise HTTPException(413, str(exc)) from exc
        except ValueError as exc:
            message = str(exc)
            if "仅支持" in message or "不支持" in message:
                raise HTTPException(415, message) from exc
            raise HTTPException(422, message or "语音转写结果无效") from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc) or "语音转写服务请求失败") from exc
    finally:
        await run_in_threadpool(tmp_dir.cleanup)

    question = " ".join(
        str(seg.get("text") or "").strip()
        for seg in segments
        if str(seg.get("text") or "").strip()
    ).strip()
    if not question:
        raise HTTPException(422, "未识别到有效语音内容")

    try:
        data = InterruptInput(
            question=question[:4000],
            current_slide_page=current_slide_page,
            whiteboard_context=whiteboard_context,
            code_context=code_context,
            action_index=action_index,
            allow_board_draw=allow_board_draw,
            student_strokes=student_strokes,
        )
    except ValidationError as exc:
        raise HTTPException(422, "打断请求参数无效") from exc
    return await branch.interrupt(db, session, data, state.providers, state.settings.storage_path)


@router.post("/sessions/{session_id}/resume")
async def resume(session: Session, db: Database) -> ActionResponse:
    """从快照恢复主线。"""
    return await branch.resume(db, session)


@router.post("/sessions/{session_id}/respond")
async def respond(
    data: AnswerInput,
    request: Request,
    session: Session,
    db: Database,
) -> AnswerResponse:
    """评估当前检查点的回答。"""
    state = request.app.state
    return await state_machine.respond(
        db,
        session,
        data.answer,
        state.providers,
        state.settings.storage_path,
    )


@router.patch("/sessions/{session_id}/mode", response_model=TeachingSessionRead)
async def change_mode(data: ModeInput, session: Session, db: Database) -> TeachingSession:
    """持久化授课模式。"""
    return await state_machine.change_mode(db, session, data.mode)


@router.get("/courses/{course_id}/weak-points", response_model=list[WeakPointRead])
async def list_points(course_id: str, db: Database) -> list[WeakPointRecord]:
    """读取课程薄弱点。"""
    if await db.get(Course, course_id) is None:
        raise HTTPException(404, "课程不存在")
    return await weak_points.list_weak_points(db, course_id)


@router.patch("/weak-points/{weak_point_id}", response_model=WeakPointRead)
async def update_point(
    weak_point_id: str,
    data: WeakPointUpdate,
    db: Database,
) -> WeakPointRecord:
    """持久化薄弱点掌握度。"""
    point = await weak_points.update_weak_point(
        db,
        weak_point_id,
        mastery_level=data.mastery_level,
        resolved=data.resolved,
    )
    if point is None:
        raise HTTPException(404, "薄弱点不存在")
    await db.commit()
    return point
