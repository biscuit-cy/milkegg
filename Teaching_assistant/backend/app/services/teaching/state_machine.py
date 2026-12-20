"""管理主线游标、教学模式与检查点。"""

import json
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ConfusionMarker,
    Lesson,
    LessonScriptNode,
    TeachingPlayback,
    TeachingSession,
    utc_now,
)
from app.providers import Providers
from app.schemas.actions import CheckpointPauseAction, SpeakAction, TeachingAction
from app.schemas.reconstruction import ScriptNodeRead
from app.schemas.teaching import (
    AnswerResponse,
    Mode,
    NextResponse,
    SessionInput,
    TeachingSessionRead,
)
from app.services.memory.weak_points import record_weak_point
from app.services.reconstruction.builder import list_script
from app.services.teaching.actions import action, enrich


def concept(node: LessonScriptNode) -> str:
    """取得可跨会话复用的知识点标签。"""
    return next(iter(node.concept_tags_json), node.title)


async def create(db: AsyncSession, lesson: Lesson, data: SessionInput) -> TeachingSession:
    """创建会话并幂等导入课堂不懂打点。"""
    nodes = await list_script(db, lesson.id)
    if not nodes:
        raise HTTPException(409, "课堂尚无教学脚本")
    if data.start_node_index not in {node.node_index for node in nodes}:
        raise HTTPException(422, "起始节点不存在")
    markers = await db.scalars(
        select(ConfusionMarker)
        .where(
            ConfusionMarker.lesson_id == lesson.id,
            ConfusionMarker.resolved.is_(False),
        )
        .order_by(ConfusionMarker.timestamp_ms, ConfusionMarker.id)
    )
    for marker in markers:
        node = next(
            (
                item
                for item in nodes
                if item.teacher_audio_start_ms is not None
                and item.teacher_audio_end_ms is not None
                and item.teacher_audio_start_ms <= marker.timestamp_ms <= item.teacher_audio_end_ms
            ),
            None,
        )
        if node is None:
            node = next(
                (
                    item
                    for item in nodes
                    if marker.linked_slide_page is not None
                    and item.slide_page_index == marker.linked_slide_page
                ),
                None,
            )
        tag = concept(node) if node is not None else marker.note or lesson.title
        await record_weak_point(
            db,
            lesson.course_id,
            lesson.id,
            tag,
            "confusion_marker",
            marker.note or "课堂标记为需要复习",
            initial=True,
        )
    session = TeachingSession(
        lesson_id=lesson.id,
        mode=data.mode,
        state="playing_mainline",
        current_node_index=data.start_node_index,
    )
    db.add(session)
    await db.commit()
    return session


async def current_node(db: AsyncSession, session: TeachingSession) -> LessonScriptNode | None:
    """定位会话游标指向的脚本节点。"""
    return await db.scalar(
        select(LessonScriptNode).where(
            LessonScriptNode.lesson_id == session.lesson_id,
            LessonScriptNode.node_index == session.current_node_index,
        )
    )


def node_actions(node: LessonScriptNode) -> list[TeachingAction]:
    """按协议顺序读取动作，必要时为不懂打点加入检查点。"""
    actions = sorted(
        (TeachingAction.model_validate(item) for item in node.actions_json),
        key=lambda item: item.root.sequence,
    )
    if node.has_confusion_marker and not any(
        isinstance(item.root, CheckpointPauseAction) for item in actions
    ):
        sequence = actions[-1].root.sequence + 1 if actions else 0
        actions.append(
            action(
                node.id,
                "checkpoint_pause",
                {
                    "prompt": f"请用自己的话解释「{concept(node)}」这一步。",
                    "hint": "先说清这一步的条件，再说它怎样得到下一步。",
                },
                sequence,
            )
        )
    return actions


async def advance(
    db: AsyncSession,
    session: TeachingSession,
    *,
    defer_completion_at: int | None = None,
) -> None:
    """将游标移动到下一节点或课堂末尾。"""
    following = await db.scalar(
        select(LessonScriptNode.node_index)
        .where(
            LessonScriptNode.lesson_id == session.lesson_id,
            LessonScriptNode.node_index > session.current_node_index,
        )
        .order_by(LessonScriptNode.node_index)
        .limit(1)
    )
    if following is None and defer_completion_at is not None:
        session.current_action_index = defer_completion_at
        session.state = "playing_mainline"
    elif following is None:
        session.current_action_index = 0
        session.current_node_index += 1
        session.state = "completed"
    else:
        session.current_action_index = 0
        session.current_node_index = following
        session.state = "playing_mainline"


async def step(
    db: AsyncSession,
    session: TeachingSession,
    providers: Providers,
    storage: Path,
    *,
    advance_cursor: bool = True,
) -> NextResponse:
    """准备当前动作；仅推进接口提交游标。"""
    if session.state in {"in_branch_qa", "waiting_student_input", "completed"}:
        return NextResponse(
            session=TeachingSessionRead.model_validate(session), node=None, actions=[]
        )
    node = await current_node(db, session)
    actions: list[TeachingAction] = []
    if node is None:
        if advance_cursor:
            session.state = "completed"
    else:
        ordered = node_actions(node)
        start = session.current_action_index
        if session.mode == "continuous":
            ordered = [item for item in ordered if not isinstance(item.root, CheckpointPauseAction)]
        for index, item in enumerate(
            ordered[session.current_action_index :], start=session.current_action_index
        ):
            actions.append(item)
            if isinstance(item.root, CheckpointPauseAction):
                if advance_cursor:
                    session.state = "waiting_student_input"
                    session.current_action_index = index
                break
        else:
            if advance_cursor:
                await advance(db, session)
        await enrich(actions, providers.tts, storage)
        if advance_cursor and actions:
            playback = await db.get(TeachingPlayback, session.id)
            if playback is None:
                playback = TeachingPlayback(session_id=session.id)
                db.add(playback)
            playback.node_index = node.node_index
            playback.start_action_index = start
    if advance_cursor:
        await db.commit()
    return NextResponse(
        session=TeachingSessionRead.model_validate(session),
        node=ScriptNodeRead.model_validate(node) if node is not None else None,
        actions=actions,
    )


async def change_mode(db: AsyncSession, session: TeachingSession, mode: Mode) -> TeachingSession:
    """切换模式并在连续模式下解除待作答状态。"""
    if mode != session.mode:
        node = await current_node(db, session)
        ordered = node_actions(node) if node is not None else []
        checkpoints = [isinstance(item.root, CheckpointPauseAction) for item in ordered]
        if node is not None and session.mainline_snapshot_json is None:
            index = session.current_action_index
            if mode == "continuous":
                index = sum(not pause for pause in checkpoints[:index])
            elif index:
                positions = [i for i, pause in enumerate(checkpoints) if not pause]
                index = positions[index] if index < len(positions) else len(checkpoints)
            session.current_action_index = index
        if session.state == "waiting_student_input" and mode == "continuous":
            session.state = "playing_mainline"
            if node is not None and session.current_action_index >= checkpoints.count(False):
                await advance(db, session)
        session.mode = mode
    await db.commit()
    return session


async def respond(
    db: AsyncSession,
    session: TeachingSession,
    answer: str,
    providers: Providers,
    storage: Path,
) -> AnswerResponse:
    """判定检查点答案，错误时保留检查点并记录薄弱点。"""
    node = await current_node(db, session)
    if session.state != "waiting_student_input" or node is None:
        raise HTTPException(409, "当前没有待作答的检查点")
    actions = node_actions(node)
    offset = session.current_action_index
    if offset >= len(actions) or not isinstance(
        checkpoint := actions[offset].root, CheckpointPauseAction
    ):
        raise HTTPException(409, "当前检查点已失效")
    payload = checkpoint.payload
    normalized = "".join(answer.casefold().split())
    expected = ["".join(item.casefold().split()) for item in payload.expected_concepts]
    correct = any(item and item == normalized for item in expected)
    if not correct:
        result = await providers.llm.generate(
            "CHECKPOINT_EVAL_V1\n"
            + json.dumps(
                {
                    "instruction": "结合问题和讲解判定回答。只返回 CORRECT 或 INCORRECT。",
                    "question": payload.prompt,
                    "answer": answer,
                    "expected_concepts": payload.expected_concepts,
                    "explanation": [
                        item.root.payload.text
                        for item in actions
                        if isinstance(item.root, SpeakAction)
                    ],
                },
                ensure_ascii=False,
            )
        )
        correct = result.strip() == "CORRECT"
    if correct:
        feedback = "答对了，这一步理解得很清楚。我们继续。"
        if offset + 1 < len(actions):
            session.current_action_index += 1
            session.state = "playing_mainline"
        else:
            await advance(db, session, defer_completion_at=len(actions))
    else:
        feedback = f"我们拆成两步。{payload.hint or '先找出题目给定的条件，再说明下一步如何得到。'}"
    output = await enrich([action(node.id, "speak", {"text": feedback})], providers.tts, storage)
    if not correct:
        session.updated_at = utc_now()
        lesson = await db.get_one(Lesson, session.lesson_id)
        await record_weak_point(
            db, lesson.course_id, lesson.id, concept(node), "guided_mistake", answer
        )
    await db.commit()
    return AnswerResponse(
        session=TeachingSessionRead.model_validate(session),
        correct=correct,
        feedback=feedback,
        actions=output,
    )
