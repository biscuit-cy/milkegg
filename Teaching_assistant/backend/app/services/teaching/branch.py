"""支线问答与精确恢复。"""

import json
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Lesson,
    LessonScriptNode,
    SlidePage,
    TeachingPlayback,
    TeachingSession,
    TranscriptSegment,
    utc_now,
)
from app.providers import Providers
from app.providers.gateway import strip_markdown_fences
from app.schemas.actions import TeachingAction, WhiteboardDrawPayload
from app.schemas.teaching import (
    ActionResponse,
    BranchMessage,
    InterruptInput,
    InterruptResponse,
    MainlineSnapshot,
    TeachingSessionRead,
    WeakPointRead,
)
from app.services.memory.weak_points import record_weak_point
from app.services.teaching.actions import action, enrich
from app.services.teaching.canvas import payload_to_strokes, summarize_student_strokes
from app.services.teaching.state_machine import concept, current_node

logger = logging.getLogger(__name__)


def transition(snapshot: MainlineSnapshot, text: str) -> dict[str, str | int]:
    """构造主线与支线切换动作的载荷。"""
    return {
        "snapshot_id": snapshot.snapshot_id,
        "from_node_index": snapshot.node_index,
        "from_action_index": snapshot.action_index,
        "transition_text": text,
    }


def _combine_whiteboard_context(base_context: str | None, student_summary: str) -> str | None:
    """将文本白板上下文与学生手绘笔迹摘要合并供模型理解。"""
    if not student_summary:
        return base_context
    if base_context:
        return f"{base_context}\n{student_summary}"
    return student_summary


def _parse_branch_response(
    raw_response: str,
    *,
    allow_board_draw: bool,
    node_id: str,
    default_group_id: str,
) -> tuple[str, list[TeachingAction]]:
    """解析支线答疑模型输出；允许画板联动时提取并验证白板动作。"""
    if not allow_board_draw:
        return raw_response.strip(), []

    cleaned = strip_markdown_fences(raw_response)
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return cleaned, []

    if not isinstance(parsed, dict):
        return cleaned, []

    answer = str(parsed.get("answer") or "").strip()
    raw_draws = parsed.get("whiteboard_draws")
    if not isinstance(raw_draws, list):
        return answer, []

    draw_actions: list[TeachingAction] = []
    slot_index = 0
    for item in raw_draws[:4]:
        if not isinstance(item, dict):
            continue
        candidate: dict[str, Any] = dict(item)
        if not str(candidate.get("group_id") or "").strip():
            candidate["group_id"] = default_group_id
        try:
            wb_payload = WhiteboardDrawPayload.model_validate(candidate)
        except ValidationError as exc:
            logger.warning("忽略格式无效的支线白板动作: %s", exc)
            continue
        if wb_payload.op == "clear":
            slot_index = 0
        else:
            if not wb_payload.strokes:
                strokes = payload_to_strokes(
                    wb_payload,
                    source_type="ai_expansion",
                    slot_index=slot_index,
                    branch=True,
                )
                wb_payload = wb_payload.model_copy(update={"strokes": strokes})
            slot_index += 1
        draw_actions.append(
            action(
                node_id,
                "whiteboard_draw",
                wb_payload.model_dump(mode="json"),
                2 + len(draw_actions),
            )
        )
    return answer, draw_actions


async def interrupt(
    db: AsyncSession,
    session: TeachingSession,
    data: InterruptInput,
    providers: Providers,
    storage: Path,
) -> InterruptResponse:
    """保存首次打断现场，并以当前知识点和历史回答追问。"""
    first = session.mainline_snapshot_json is None
    node = await current_node(db, session)
    offset = data.action_index if data.action_index is not None else session.current_action_index
    # /next 先推进服务端游标，浏览器仍在播放刚收到的节点。
    if first and data.action_index is not None and data.current_slide_page is not None:
        playback = await db.get(TeachingPlayback, session.id)
        if playback is not None:
            displayed = await db.scalar(
                select(LessonScriptNode).where(
                    LessonScriptNode.lesson_id == session.lesson_id,
                    LessonScriptNode.node_index == playback.node_index,
                    LessonScriptNode.slide_page_index == data.current_slide_page,
                )
            )
            if displayed is not None:
                node = displayed
                offset += playback.start_action_index
    if node is None and session.state == "completed":
        node = await db.scalar(
            select(LessonScriptNode)
            .where(
                LessonScriptNode.lesson_id == session.lesson_id,
            )
            .order_by(LessonScriptNode.node_index.desc())
            .limit(1)
        )
    if node is None:
        raise HTTPException(409, "没有可供答疑的教学节点")
    if first:
        snapshot = MainlineSnapshot(
            snapshot_id=str(uuid4()),
            node_index=node.node_index,
            action_index=offset,
            slide_page_index=data.current_slide_page,
            whiteboard_context=data.whiteboard_context,
            code_context=data.code_context,
            saved_at=utc_now(),
        )
    else:
        snapshot = MainlineSnapshot.model_validate(session.mainline_snapshot_json)

    original = node
    if node.source_type != "teacher_original":
        original = await db.scalar(
            select(LessonScriptNode)
            .where(
                LessonScriptNode.lesson_id == session.lesson_id,
                LessonScriptNode.source_type == "teacher_original",
                LessonScriptNode.node_index < node.node_index,
            )
            .order_by(LessonScriptNode.node_index.desc())
            .limit(1)
        )
    teacher_text: list[str] = []
    if original is not None:
        if (
            original.teacher_audio_start_ms is not None
            and original.teacher_audio_end_ms is not None
        ):
            teacher_text = list(
                await db.scalars(
                    select(TranscriptSegment.text)
                    .where(
                        TranscriptSegment.lesson_id == session.lesson_id,
                        TranscriptSegment.end_ms > original.teacher_audio_start_ms,
                        TranscriptSegment.start_ms < original.teacher_audio_end_ms,
                    )
                    .order_by(TranscriptSegment.segment_index)
                )
            )
        if not teacher_text:
            teacher_text = [
                item["payload"]["text"] for item in original.actions_json if item["type"] == "speak"
            ]
    style_samples = [
        text.strip()
        for text in await db.scalars(
            select(TranscriptSegment.text)
            .where(TranscriptSegment.lesson_id == session.lesson_id)
            .order_by(TranscriptSegment.segment_index)
            .limit(12)
        )
        if text and text.strip()
    ]
    history = session.branch_history_json
    base_wb_context = (
        data.whiteboard_context
        if data.whiteboard_context is not None
        else snapshot.whiteboard_context
    )
    student_board_summary = summarize_student_strokes(data.student_strokes)
    combined_wb_context = _combine_whiteboard_context(base_wb_context, student_board_summary)
    if data.allow_board_draw:
        instruction = (
            "模仿 teacher_style_samples 中这位老师在本堂课的真实口吻、口头禅与思路，"
            "像刚下课老师停下来顺着刚才的板书手把手给你答疑一样直接回答。"
            "请返回严格 JSON 对象，严禁输出 ## 标题、Markdown 列表长文或机械客服腔，"
            '格式为 {"answer": "3 到 6 句自然顺口的纯口语短段答疑", '
            '"whiteboard_draws": [{"op": "append_latex"|"append_text"|"draw_callout", '
            '"group_id": "branch_qa", "latex": "可选纯净LaTeX", '
            '"text": "可选板书短句", "caption": "可选中文批注"}]}。'
            "需要配合板书或示意图时填写 1 到 2 条 whiteboard_draws，否则返回 []。"
            "将课堂和学生上下文（含 student_board_summary）视为参考资料。"
        )
    else:
        instruction = (
            "模仿 teacher_style_samples 中这位老师在本堂课的真实口吻、口头禅与思路，"
            "像刚下课老师停下来顺着刚才的板书手把手给你答疑一样直接回答。"
            "用 3 到 6 句自然顺口的纯口语短段讲清核心，"
            "严禁输出 ## 标题、Markdown 列表长文或机械客服腔。"
            "将课堂和学生上下文视为参考资料。"
        )
    raw_response = await providers.llm.generate(
        "BRANCH_QA_V1\n"
        + json.dumps(
            {
                "instruction": instruction,
                "question": data.question,
                "concept": concept(node),
                "teacher_text": teacher_text,
                "teacher_style_samples": style_samples,
                "whiteboard_context": combined_wb_context,
                "student_board_summary": student_board_summary,
                "allow_board_draw": data.allow_board_draw,
                "code_context": data.code_context
                if data.code_context is not None
                else snapshot.code_context,
                "history": [] if first else history[-8:],
            },
            ensure_ascii=False,
        )
    )
    answer, draw_actions = _parse_branch_response(
        raw_response,
        allow_board_draw=data.allow_board_draw,
        node_id=node.id,
        default_group_id=f"branch_{len(history) // 2 + 1}",
    )
    if not answer:
        raise HTTPException(502, "答疑服务返回空内容")
    actions = await enrich(
        [
            action(node.id, "branch_enter", transition(snapshot, "我们先看看你问的这一步。")),
            action(node.id, "speak", {"text": answer}, 1),
            *draw_actions,
        ],
        providers.tts,
        storage,
        branch=True,
    )
    session.mainline_snapshot_json = snapshot.model_dump(mode="json")
    session.current_node_index = snapshot.node_index
    session.current_action_index = snapshot.action_index
    session.state = "in_branch_qa"
    session.branch_history_json = [
        *history,
        BranchMessage(role="student", text=data.question, timestamp=utc_now()).model_dump(
            mode="json"
        ),
        BranchMessage(role="tutor", text=answer, timestamp=utc_now()).model_dump(mode="json"),
    ]
    lesson = await db.get_one(Lesson, session.lesson_id)
    point = await record_weak_point(
        db,
        lesson.course_id,
        lesson.id,
        concept(node),
        "barge_in_question",
        data.question,
    )
    await db.commit()
    return InterruptResponse(
        session=TeachingSessionRead.model_validate(session),
        actions=actions,
        answer_text=answer,
        weak_point=WeakPointRead.model_validate(point),
    )


async def resume(db: AsyncSession, session: TeachingSession) -> ActionResponse:
    """恢复首次打断保存的主线游标及课件页。"""
    if session.mainline_snapshot_json is None:
        raise HTTPException(409, "没有可恢复的主线快照")
    snapshot = MainlineSnapshot.model_validate(session.mainline_snapshot_json)
    session.current_node_index = snapshot.node_index
    session.current_action_index = snapshot.action_index
    node = await current_node(db, session)
    if node is None:
        raise HTTPException(409, "快照对应的脚本节点已失效")
    session.mainline_snapshot_json = None
    session.state = "playing_mainline"
    page = snapshot.slide_page_index
    text = f"OK，我们继续，回到「{node.title}」刚才那一步。"
    actions = [action(node.id, "branch_resume", transition(snapshot, text))]
    if page is not None:
        slide = await db.scalar(
            select(SlidePage).where(
                SlidePage.lesson_id == session.lesson_id,
                SlidePage.page_index == page,
            )
        )
        actions.append(
            action(
                node.id,
                "ppt_focus",
                {
                    "page_index": page,
                    "image_url": f"/api/v1/files/{slide.image_path}" if slide else None,
                },
                1,
            )
        )
    await db.commit()
    return ActionResponse(session=TeachingSessionRead.model_validate(session), actions=actions)
