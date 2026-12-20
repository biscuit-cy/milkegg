"""根据课堂时间轴生成带原声溯源和真值校验的双轨脚本。"""

import asyncio
import json
import math
import re
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models import (
    AlignmentLink,
    BoardPhoto,
    ConfusionMarker,
    Course,
    Lesson,
    LessonScriptNode,
    SlidePage,
    TranscriptSegment,
)
from app.providers.base import LLMProvider
from app.providers.gateway import strip_markdown_fences
from app.schemas.actions import (
    CheckpointPausePayload,
    CodeActionPayload,
    SpeakPayload,
    TeachingAction,
    WhiteboardDrawPayload,
)
from app.schemas.reconstruction import DraftNode, DraftScript
from app.services.teaching.canvas import payload_to_strokes
from app.verifiers.code_verifier import CodeRequest, verify_code
from app.verifiers.math_verifier import verify_math

_ACTION_PAYLOAD_SCHEMAS = {
    "speak": SpeakPayload.model_json_schema(),
    "whiteboard_draw": WhiteboardDrawPayload.model_json_schema(),
    "code_action": CodeActionPayload.model_json_schema(),
    "checkpoint_pause": CheckpointPausePayload.model_json_schema(),
}
_REBUILD_CONCURRENCY = 4
_MAX_RECONSTRUCT_ATTEMPTS = 4
_OVERLAP_MIN_RAW_LEN = 20
_OVERLAP_SPAN_LEN = 18
_SHORT_SEG_MIN_LEN = 8
_PUNCT_WS_RE = re.compile(r"[\s，。！？、；：“”‘’（）()\[\],.!?;:\"'`~·…—-]+")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_REPEAT_SENTENCE_RE = re.compile(r"([^。！？!?\n]{4,24}[。！？!?])\s*\1")
_ORAL_FILLER_MARKERS = (
    "明白没有",
    "对吧？",
    "对吧?",
    "啊，那么",
    "啊，那",
    "先先",
    "这个这个",
    "那个那个",
    "就是就是",
    "这个问题的话",
)


class ReconstructionError(ValueError):
    """无法从现有课堂素材取得合法脚本。"""


async def list_script(db: AsyncSession, lesson_id: str) -> list[LessonScriptNode]:
    """按主线顺序读取教学脚本。"""
    return list(await db.scalars(
        select(LessonScriptNode).where(LessonScriptNode.lesson_id == lesson_id)
        .order_by(LessonScriptNode.node_index)
    ))


async def _contexts(db: AsyncSession, lesson_id: str) -> list[dict[str, Any]]:
    async def rows(model: Any, order: Any) -> list[Any]:
        return list(await db.scalars(
            select(model).where(model.lesson_id == lesson_id).order_by(order, model.id)
        ))

    links = await rows(AlignmentLink, AlignmentLink.start_ms)
    slides = {page.page_index: page for page in await rows(SlidePage, SlidePage.page_index)}
    boards = {photo.id: photo for photo in await rows(BoardPhoto, BoardPhoto.id)}
    transcript = await rows(TranscriptSegment, TranscriptSegment.segment_index)
    markers = await rows(ConfusionMarker, ConfusionMarker.timestamp_ms)
    contexts = []
    for link in links:
        slide = slides.get(link.slide_page_index)
        contexts.append({
            "start_ms": link.start_ms,
            "end_ms": link.end_ms,
            "slide": {
                "page_index": slide.page_index, "text": slide.extracted_text,
                "notes": slide.speaker_notes, "blocks": slide.blocks_json,
                "image_url": "/api/v1/files/" + slide.image_path,
            } if slide else None,
            "board": [
                {"ocr": boards[key].ocr_text, "summary": boards[key].vlm_summary}
                for key in link.board_photo_ids_json if key in boards
            ],
            "transcript": [
                {"text": item.text, "start_ms": item.start_ms, "end_ms": item.end_ms}
                for item in transcript
                if item.start_ms < link.end_ms and item.end_ms > link.start_ms
            ],
            "markers": [
                {"timestamp_ms": marker.timestamp_ms, "note": marker.note}
                for marker in markers
                if link.start_ms <= marker.timestamp_ms <= link.end_ms
                and not any(
                    link.start_ms < other.start_ms <= marker.timestamp_ms for other in links
                )
            ],
        })
    return contexts


async def _materialize(
    draft: DraftNode, context: dict[str, Any], subject: str, verifier_attempt: int,
) -> LessonScriptNode:
    node_id = str(uuid4())
    original = draft.source_type == "teacher_original"
    start, end = context["start_ms"], context["end_ms"]
    actions: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []

    def add(kind: str, payload: dict[str, Any], *, original_action: bool = original) -> None:
        action = TeachingAction.model_validate({
            "action_id": f"{node_id}-{len(actions)}", "node_id": node_id,
            "sequence": len(actions), "type": kind, "payload": payload,
            "source_type": "teacher_original" if original_action else "ai_expansion",
            "teacher_audio_ref": {"start_ms": start, "end_ms": end} if original_action else None,
        })
        actions.append(action.model_dump(mode="json"))

    slide = context["slide"]
    if original and slide:
        add("ppt_focus", {
            "page_index": slide["page_index"], "image_url": slide["image_url"],
        })
    board_slot = 0
    for action in draft.actions:
        payload = action.payload.copy()
        if action.type == "whiteboard_draw":
            wb = WhiteboardDrawPayload.model_validate(payload)
            if wb.op == "clear":
                board_slot = 0
            else:
                if not wb.strokes:
                    wb = wb.model_copy(update={
                        "strokes": payload_to_strokes(
                            wb, source_type=draft.source_type, slot_index=board_slot,
                        ),
                    })
                board_slot += 1
            payload = wb.model_dump(mode="json")
        elif action.type == "code_action":
            payload.pop("run_output", None)
            code = CodeActionPayload.model_validate(payload)
            if subject == "programming" and code.code is not None:
                result = await run_in_threadpool(
                    verify_code, CodeRequest(
                        language=code.language, code=code.code,
                        expected_stdout=action.expected_stdout,
                    ),
                )
                tool = "c_compiler" if code.language == "c" else "python_runner"
                output = result.model_dump(exclude={"summary"})
                payload["run_output"] = output
                checks.append({"tool": tool, **result.model_dump()})
        add(action.type, payload)

    if subject == "math":
        for check in draft.math_checks:
            result = await run_in_threadpool(verify_math, check)
            checks.append({"tool": "sympy", "input": check.model_dump(), **result.model_dump()})

    for check in checks:
        status = check["status"]
        if status == "verified" and verifier_attempt > 0:
            status = "corrected"
        elif status not in {"verified", "corrected", "tool_unavailable"}:
            status = "warning"
        check["badge_status"] = status
        add("verify_badge", {
            "tool": check["tool"], "status": status, "summary": check["summary"],
        }, original_action=False)
    has_checkpoint = any(action.type == "checkpoint_pause" for action in draft.actions)
    if context["markers"] and not original and not has_checkpoint:
        add("checkpoint_pause", {"prompt": "请用自己的话复述刚才的关键步骤。"})
    return LessonScriptNode(
        id=node_id, title=draft.title, concept_tags_json=draft.concept_tags,
        source_type=draft.source_type, teacher_audio_start_ms=start if original else None,
        teacher_audio_end_ms=end if original else None,
        slide_page_index=slide["page_index"] if slide else None,
        has_confusion_marker=bool(context["markers"]), actions_json=actions,
        verification_json={"checks": checks, "attempts": verifier_attempt + 1} if checks else None,
    )


async def _teacher_style_samples(db: AsyncSession, lesson_id: str) -> list[str]:
    """抽取最多 3 条简短授课口吻参考，避免跨窗口剧透后续知识点。"""
    segments = list(await db.scalars(
        select(TranscriptSegment.text)
        .where(TranscriptSegment.lesson_id == lesson_id)
        .order_by(TranscriptSegment.segment_index)
        .limit(6)
    ))
    cleaned_segments = [text.strip()[:60] for text in segments if text and text.strip()]
    if len(cleaned_segments) > 2:
        samples = [cleaned_segments[0], cleaned_segments[len(cleaned_segments) // 2]]
    else:
        samples = cleaned_segments[:2]
    boards = list(await db.scalars(
        select(BoardPhoto.ocr_text)
        .where(BoardPhoto.lesson_id == lesson_id)
        .order_by(BoardPhoto.photo_index, BoardPhoto.id)
        .limit(1)
    ))
    for note in boards:
        cleaned = (note or "").strip().splitlines()
        if cleaned:
            samples.append(f"[板书习惯] {cleaned[0][:50]}")
    return samples[:3]


def _normalize_for_overlap(text: str) -> str:
    return _PUNCT_WS_RE.sub("", text).casefold()


def _has_verbatim_asr_overlap(
    nodes: list[LessonScriptNode], context: dict[str, Any],
) -> tuple[bool, list[str]]:
    """检测全部节点讲稿是否照搬原始口语片段、短句或明显口语卡顿词。"""
    raw_segments = [
        str(segment.get("text") or "").strip()
        for segment in context.get("transcript", [])
        if str(segment.get("text") or "").strip()
    ]
    if not raw_segments:
        return False, []
    raw_asr = "".join(raw_segments)
    raw_norm = _normalize_for_overlap(raw_asr)
    spoken_texts = [
        str(action["payload"].get("text") or "").strip()
        for node in nodes
        for action in node.actions_json
        if action.get("type") == "speak"
    ]
    spoken_joined = "\n".join(text for text in spoken_texts if text)
    spoken_norm = _normalize_for_overlap(spoken_joined)
    if not spoken_norm:
        return False, []

    offending: list[str] = []

    # 1. 任意连续 >= 18 字归一化片段重合（当原文归一化 >= 20 字时）
    if len(raw_norm) >= _OVERLAP_MIN_RAW_LEN and len(spoken_norm) >= _OVERLAP_SPAN_LEN:
        for offset in range(len(raw_norm) - _OVERLAP_SPAN_LEN + 1):
            span = raw_norm[offset : offset + _OVERLAP_SPAN_LEN]
            if span in spoken_norm:
                offending.append(span[:40])
                break

    # 2. 单条转写分段或短句（>= 8 字）整句照搬或 >= 85% 重合
    candidates: list[str] = []
    for seg in raw_segments:
        candidates.append(seg)
        for sub in _SENTENCE_SPLIT_RE.split(seg):
            sub_clean = sub.strip()
            if sub_clean and sub_clean != seg:
                candidates.append(sub_clean)
    for cand in candidates:
        cand_norm = _normalize_for_overlap(cand)
        if len(cand_norm) < _SHORT_SEG_MIN_LEN:
            continue
        matched = cand_norm in spoken_norm
        if not matched and len(cand_norm) >= 10:
            win = max(_SHORT_SEG_MIN_LEN, math.ceil(len(cand_norm) * 0.85))
            if win <= len(cand_norm):
                matched = any(
                    cand_norm[i : i + win] in spoken_norm
                    for i in range(len(cand_norm) - win + 1)
                )
        if matched and cand[:60] not in offending:
            offending.append(cand[:60])

    # 3. 明显口语卡顿词、重复短句或填充尾语
    for marker in _ORAL_FILLER_MARKERS:
        if marker in raw_asr and marker in spoken_joined and marker not in offending:
            offending.append(marker)
    for match in _REPEAT_SENTENCE_RE.finditer(spoken_joined):
        snippet = match.group(0)[:60]
        if snippet in raw_asr and snippet not in offending:
            offending.append(snippet)

    return bool(offending), offending[:6]


def _fallback_outline(
    contexts: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    persona = {
        "lecture_style": "遵循原课堂推导顺序与板书习惯，用自然连贯的 AI 助教口吻重新串联讲清。",
        "notation_habits": "先明确区间/条件与符号定义，再展开运算与极限/边界验证。",
    }
    plans: list[dict[str, Any]] = []
    for idx, ctx in enumerate(contexts):
        slide = ctx.get("slide") or {}
        board = " ".join(b.get("summary") or b.get("ocr") or "" for b in ctx.get("board", []))
        transcript = " ".join(t.get("text") or "" for t in ctx.get("transcript", []))
        focus = (slide.get("text") or board or transcript or f"第 {idx + 1} 段推导").strip()[:80]
        plans.append({
            "window_index": idx,
            "focus": focus,
            "role_in_derivation": "按课堂时间线推进当前知识点推导",
            "transition_from_prev": (
                "承接上一步推导结果继续往下展开" if idx > 0 else "从本节核心问题切入"
            ),
            "bridge_to_next": "为下一段例题或性质归纳做好衔接",
            "avoid_repeating": [],
        })
    return persona, plans


async def _build_lesson_outline(
    llm: LLMProvider,
    contexts: list[dict[str, Any]],
    *,
    lesson_title: str,
    subject_type: str,
    teacher_style_samples: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """多窗口时先抽取全课教案脉络与老师画像，保证跨窗口衔接不重复。"""
    default_persona, default_plans = _fallback_outline(contexts)
    compact_windows = [
        {
            "window_index": idx,
            "start_ms": ctx["start_ms"],
            "end_ms": ctx["end_ms"],
            "slide_page": ctx["slide"]["page_index"] if ctx["slide"] else None,
            "slide_summary": (ctx["slide"]["text"] or "")[:200] if ctx["slide"] else "",
            "board_summary": " ".join(
                (b.get("summary") or b.get("ocr") or "")[:120] for b in ctx["board"]
            )[:240],
            "transcript_summary": " ".join(t["text"] for t in ctx["transcript"])[:280],
        }
        for idx, ctx in enumerate(contexts)
    ]
    prompt = "LESSON_OUTLINE_V1\n" + json.dumps({
        "instructions": (
            "请通览整堂课各时间窗口，只返回严格 JSON 对象，不要附加解释或 Markdown 标题。"
            "需输出 teacher_persona（总结老师讲课逻辑、符号习惯与口吻，严禁抄录口语卡顿词）"
            "和 window_plans（按 window_index 给出每个窗口的 focus、role_in_derivation、"
            "transition_from_prev、bridge_to_next、avoid_repeating）。"
        ),
        "lesson_title": lesson_title,
        "subject_type": subject_type,
        "teacher_style_samples": teacher_style_samples,
        "windows": compact_windows,
    }, ensure_ascii=False)
    try:
        raw = await llm.generate(prompt)
        parsed = json.loads(strip_markdown_fences(raw))
    except (json.JSONDecodeError, TypeError, ValueError):
        return default_persona, default_plans
    if not isinstance(parsed, dict):
        return default_persona, default_plans

    persona = parsed.get("teacher_persona")
    if not isinstance(persona, dict) or not persona:
        persona = default_persona
    raw_plans = parsed.get("window_plans")
    if not isinstance(raw_plans, list):
        return persona, default_plans

    by_index: dict[int, dict[str, Any]] = {}
    for pos, item in enumerate(raw_plans):
        if not isinstance(item, dict):
            continue
        idx = item.get("window_index", pos)
        if isinstance(idx, int) and 0 <= idx < len(contexts):
            by_index[idx] = item
    merged = [by_index.get(idx, default_plans[idx]) for idx in range(len(contexts))]
    return persona, merged


async def _generate(
    llm: LLMProvider,
    context: dict[str, Any],
    *,
    lesson_title: str,
    subject_type: str,
    syllabus_text: str | None,
    standard_answers: dict[str, Any] | None,
    teacher_style_samples: list[str],
    teacher_persona: dict[str, Any] | None = None,
    window_plan: dict[str, Any] | None = None,
) -> list[LessonScriptNode]:
    prompt_body: dict[str, Any] = {
        "instructions": (
            "按给定 JSON Schema 直接返回 JSON，不得添加 Schema 之外的任何字段。"
            "输入文件不仅是知识点来源，更要求你理解老师讲课思路、知识推导脉络与授课口吻，"
            "以 AI 助教身份把这一段自然、流畅地重新讲给学生听（例如“老师在这一步想带大家看清……”）。"
            "【反逐字复述硬规范】无论是 teacher_original 还是 ai_expansion，严禁直接照搬或微调粘贴"
            "原始口语录音里的长段或短句（例如“好，这个问题的话我们再讲。”须改写为“接下来，我们把目光转到"
            "下一个典型问题上。”），也严禁保留“啊、那个、对吧、明白没有、先先……”等口语卡顿词与填充词；"
            "必须全部用流畅、连贯的 AI 助教讲解语言重新转述与组织。"
            "【风格参考边界】teacher_style_samples 仅参考老师口吻风格，"
            "严禁剧透或复述其他窗口的知识点；本窗口内容必须严格限定在 "
            "current_window_transcripts（即 window.transcript）与对应 slide_texts 内。"
            "先输出 teacher_original（忠实于老师原课堂推导意图与板书脉络，已自动关联原声区间），"
            "再输出 ai_expansion（延续统一口吻拆解跳步、几何直觉与易错点，"
            "严禁“非常好的问题”“下面分三点”等客服腔，严禁 ## 标题）。"
            "每个 action 的 payload 必须严格符合 action_payload_schemas 对应 type 的字段定义"
            "（如 whiteboard_draw 须含 op 与 group_id，不得臆造额外键）。"
            "请为关键推导配清晰 whiteboard_draw（公式用纯净 LaTeX 填在 latex 字段，"
            "中文提示填在 caption 或 text）。"
            "除非 window.markers 非空，不要主动插入 checkpoint_pause 考题。"
            "仅当有明确可算等式/积分/导数/极限时填 math_checks，"
            "math_checks 中的 expression 与 expected 只能使用变量 x, t, u, y, n, a, b"
            "（不要使用 p、k 等未在验算器白名单内的符号；可用具体正数如 2 或参数 a 替代），"
            "表达式须用纯 ASCII SymPy 语法（如 1/x**2、oo、pi），且必须与 whiteboard_draw 中的"
            "公式完全一致、求导/化简无误。"
            "编程示例提供完整 code_action 和预期 stdout。若有校验反馈，"
            "同步修正讲解、动作和验算内容，公式结论须以实际验算为准。"
        ),
        "lesson_title": lesson_title,
        "subject_type": subject_type,
        "syllabus_text": syllabus_text,
        "standard_answers": standard_answers,
        "teacher_style_samples": teacher_style_samples,
        "window": context,
        "schema": DraftScript.model_json_schema(),
        "action_payload_schemas": _ACTION_PAYLOAD_SCHEMAS,
    }
    if teacher_persona is not None:
        prompt_body["teacher_persona"] = teacher_persona
    if window_plan is not None:
        prompt_body["window_plan"] = window_plan

    prompt = "RECONSTRUCT_LESSON_V1\n" + json.dumps(prompt_body, ensure_ascii=False)
    feedback = ""
    last_valid: list[LessonScriptNode] | None = None
    best_score: tuple[int, int] | None = None
    minimum_checks = 0
    verifier_attempt = 0
    for attempt in range(_MAX_RECONSTRUCT_ATTEMPTS):
        response = await llm.generate(prompt + feedback)
        cleaned = strip_markdown_fences(response)
        try:
            draft = DraftScript.model_validate_json(cleaned)
            nodes = [
                await _materialize(node, context, subject_type, verifier_attempt)
                for node in draft.nodes
            ]
        except ValidationError as error:
            feedback = "\n请修复结构错误：" + str(error)[:4000]
            continue
        check_count = sum(
            len(node.verification_json["checks"]) for node in nodes if node.verification_json
        )
        if check_count < minimum_checks:
            feedback += "\n请保留原有验算条目，逐项修正错误。"
            continue
        minimum_checks = check_count
        failures = [
            check for node in nodes if node.verification_json
            for check in node.verification_json["checks"]
            if check["badge_status"] == "warning"
        ]
        has_overlap, offending_spans = _has_verbatim_asr_overlap(nodes, context)
        score = (len(failures), 1 if has_overlap else 0)
        if best_score is None or score < best_score:
            last_valid = nodes
            best_score = score
        is_final = attempt == _MAX_RECONSTRUCT_ATTEMPTS - 1
        rewrite_hint = ""
        if has_overlap and not is_final:
            quoted = "；".join(f"「{span}」" for span in offending_spans[:4])
            rewrite_hint = (
                "禁止照抄老师口语转写或口头语（如'啊、对吧、明白没有、这个问题的话我们再讲'）。"
                f"检测到以下照搬片段：{quoted}。"
                "请用流畅、连贯的助教讲解语言重新转述与组织上述片段，"
                "同时保留所有公式、whiteboard_draw 和 math_checks/code_action。"
            )
        if not failures:
            if has_overlap and not is_final:
                feedback = "\n" + rewrite_hint
                continue
            return nodes
        verifier_attempt += 1
        feedback = "\n请修正下列确定性校验失败：" + json.dumps(
            failures, ensure_ascii=False,
        ) + "\n上次草稿：" + cleaned
        if any("表达式无效或无法验算" in str(item.get("summary") or "") for item in failures):
            feedback += (
                "\n注意：SymPy 验算器仅允许变量 x, t, u, y, n, a, b"
                "（不要使用 p、k 等未在白名单内的符号；正参数请改用具体正数如 2 或参数 a），"
                "且只支持纯 ASCII 表达式。"
            )
        if rewrite_hint:
            feedback += "\n" + rewrite_hint
    if last_valid is None:
        raise ReconstructionError("模型未返回符合契约的教学脚本")
    return last_valid


async def rebuild(db: AsyncSession, lesson: Lesson, llm: LLMProvider) -> list[LessonScriptNode]:
    """构建双轨脚本并在同一事务替换旧节点。"""
    contexts = await _contexts(db, lesson.id)
    if not contexts:
        raise ReconstructionError("请先完成时间轴对齐")
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise ReconstructionError("课程不存在")
    lesson_title = lesson.title
    subject_type = course.subject_type
    syllabus_text = course.syllabus_text
    standard_answers = lesson.standard_answers_json
    style_samples = await _teacher_style_samples(db, lesson.id)

    teacher_persona: dict[str, Any] | None = None
    window_plans: list[dict[str, Any] | None] = [None] * len(contexts)
    if len(contexts) > 1:
        teacher_persona, outline_plans = await _build_lesson_outline(
            llm,
            contexts,
            lesson_title=lesson_title,
            subject_type=subject_type,
            teacher_style_samples=style_samples,
        )
        window_plans = list(outline_plans)

    semaphore = asyncio.Semaphore(_REBUILD_CONCURRENCY)

    async def _run_window(
        context: dict[str, Any], plan: dict[str, Any] | None,
    ) -> list[LessonScriptNode]:
        async with semaphore:
            return await _generate(
                llm,
                context,
                lesson_title=lesson_title,
                subject_type=subject_type,
                syllabus_text=syllabus_text,
                standard_answers=standard_answers,
                teacher_style_samples=style_samples,
                teacher_persona=teacher_persona,
                window_plan=plan,
            )

    grouped = await asyncio.gather(
        *(_run_window(context, plan) for context, plan in zip(contexts, window_plans, strict=True))
    )
    nodes = [node for batch in grouped for node in batch]
    # 先取得课堂行的写锁，再替换脚本，避免同课堂的并发写入交错。
    await db.execute(update(Lesson).where(Lesson.id == lesson.id).values(status="ready"))
    await db.execute(delete(LessonScriptNode).where(LessonScriptNode.lesson_id == lesson.id))
    for index, node in enumerate(nodes):
        node.lesson_id = lesson.id
        node.node_index = index
    db.add_all(nodes)
    await db.commit()
    return nodes
