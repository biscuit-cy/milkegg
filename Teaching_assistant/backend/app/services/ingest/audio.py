"""保存原声并导入毫秒级逐字稿。"""

from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from wave import Error as WaveError
from wave import open as open_wave

from fastapi import HTTPException, UploadFile
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models import Lesson, LessonAudio, TranscriptSegment
from app.providers.base import ASRProvider
from app.providers.gateway import PayloadTooLargeError
from app.schemas.ingest import SegmentInput, TranscriptInput
from app.services.ingest.storage import lesson_ingest_lock, resolve_file

SUPPORTED_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".aac", ".mp4"}
CHUNK_SIZE = 1024 * 1024
MAX_AUDIO_BYTES = 128 * 1024 * 1024


def _wav_duration_ms(target: Path) -> int:
    """读取 WAV 文件时长（毫秒）；无法解析时返回 0。"""
    try:
        with open_wave(str(target), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            return round(frames / rate * 1000) if rate > 0 else 0
    except (WaveError, EOFError, OSError):
        return 0


async def _stream_upload_to_file(upload: UploadFile, target: Path) -> int:
    """分块流式写入音频文件，避免大文件占用过多内存。"""
    await run_in_threadpool(target.parent.mkdir, parents=True, exist_ok=True)
    total = 0
    fh = await run_in_threadpool(target.open, "wb")
    try:
        while True:
            chunk = await upload.read(CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_AUDIO_BYTES:
                raise HTTPException(413, "素材超过大小限制")
            await run_in_threadpool(fh.write, chunk)
    finally:
        await run_in_threadpool(fh.close)
    if total == 0:
        raise HTTPException(422, "素材为空")
    return total


async def _transcribe_with_errors(asr: ASRProvider, target: Path) -> list[SegmentInput]:
    """调用 ASR 并将载荷、格式或校验异常映射为明确的 HTTP 状态码。"""
    try:
        raw_segments = await asr.transcribe(target)
    except PayloadTooLargeError as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        message = str(exc)
        if "仅支持" in message or "不支持" in message:
            raise HTTPException(415, message) from exc
        raise HTTPException(422, "未能获得有效的转写片段") from exc

    try:
        parsed = TranscriptInput.model_validate({"segments": raw_segments})
    except ValidationError as exc:
        raise HTTPException(422, "未能获得有效的转写片段") from exc
    return sorted(parsed.segments, key=lambda item: (item.start_ms, item.end_ms))


async def list_lesson_audios(db: AsyncSession, lesson_id: str) -> list[LessonAudio]:
    """按分轨序号读取课堂的全部录音分轨。"""
    return list(
        await db.scalars(
            select(LessonAudio)
            .where(LessonAudio.lesson_id == lesson_id)
            .order_by(LessonAudio.track_index, LessonAudio.id)
        )
    )


async def list_transcript_segments(db: AsyncSession, lesson_id: str) -> list[TranscriptSegment]:
    """按顺序读取课堂的全部逐字稿片段。"""
    return list(
        await db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.lesson_id == lesson_id)
            .order_by(TranscriptSegment.segment_index, TranscriptSegment.id)
        )
    )


async def import_transcript(
    db: AsyncSession, lesson: Lesson, data: TranscriptInput, audio_path: str | None = None,
) -> list[TranscriptSegment]:
    """按 replace 或 append 模式导入逐字稿并更新课堂音频信息。"""
    segments = sorted(data.segments, key=lambda item: (item.start_ms, item.end_ms))
    async with lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        if data.mode == "replace":
            await db.execute(
                delete(TranscriptSegment).where(TranscriptSegment.lesson_id == lesson.id)
            )
            await db.execute(delete(LessonAudio).where(LessonAudio.lesson_id == lesson.id))
            lesson.status = "ingesting"
            lesson.audio_path = audio_path
            lesson.audio_duration_ms = max(segment.end_ms for segment in segments)
            rows = [
                TranscriptSegment(
                    lesson_id=lesson.id,
                    audio_id=None,
                    segment_index=index,
                    **item.model_dump(),
                )
                for index, item in enumerate(segments)
            ]
            db.add_all(rows)
            await db.commit()
            return rows

        max_segment_index = await db.scalar(
            select(func.max(TranscriptSegment.segment_index)).where(
                TranscriptSegment.lesson_id == lesson.id
            )
        )
        max_segment_end_ms = await db.scalar(
            select(func.max(TranscriptSegment.end_ms)).where(
                TranscriptSegment.lesson_id == lesson.id
            )
        )
        offset_ms = max(lesson.audio_duration_ms or 0, max_segment_end_ms or 0)
        shift = offset_ms if min(item.start_ms for item in segments) < offset_ms else 0
        next_index = (max_segment_index if max_segment_index is not None else -1) + 1
        new_rows = [
            TranscriptSegment(
                lesson_id=lesson.id,
                audio_id=None,
                segment_index=next_index + index,
                start_ms=item.start_ms + shift,
                end_ms=item.end_ms + shift,
                text=item.text,
                confidence=item.confidence,
            )
            for index, item in enumerate(segments)
        ]
        lesson.status = "ingesting"
        if not lesson.audio_path and audio_path:
            lesson.audio_path = audio_path
        lesson.audio_duration_ms = max(offset_ms, max(row.end_ms for row in new_rows))
        db.add_all(new_rows)
        await db.commit()
        return await list_transcript_segments(db, lesson.id)


async def ingest_audios(
    db: AsyncSession,
    lesson: Lesson,
    root: Path,
    uploads: Sequence[UploadFile],
    asr: ASRProvider,
) -> tuple[list[LessonAudio], list[TranscriptSegment]]:
    """流式保存一条或多条课堂录音，按顺序偏移合并时间轴与逐字稿而不覆盖历史记录。"""
    if not uploads:
        raise HTTPException(422, "缺少音频文件")
    for upload in uploads:
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in SUPPORTED_AUDIO_SUFFIXES:
            raise HTTPException(415, "不支持此音频格式")

    async with lesson_ingest_lock(lesson.id):
        await db.refresh(lesson)
        max_track_index = await db.scalar(
            select(func.max(LessonAudio.track_index)).where(LessonAudio.lesson_id == lesson.id)
        )
        max_segment_index = await db.scalar(
            select(func.max(TranscriptSegment.segment_index)).where(
                TranscriptSegment.lesson_id == lesson.id
            )
        )
        max_segment_end_ms = await db.scalar(
            select(func.max(TranscriptSegment.end_ms)).where(
                TranscriptSegment.lesson_id == lesson.id
            )
        )
        next_track_index = (max_track_index if max_track_index is not None else -1) + 1
        next_segment_index = (max_segment_index if max_segment_index is not None else -1) + 1
        current_end_ms = max(lesson.audio_duration_ms or 0, max_segment_end_ms or 0)

        orig_status = lesson.status
        orig_audio_path = lesson.audio_path
        orig_duration_ms = lesson.audio_duration_ms
        written: list[Path] = []

        try:
            for upload in uploads:
                raw_name = Path(upload.filename).name if upload.filename else None
                suffix = Path(upload.filename or "").suffix.lower()
                relative = f"audio/{lesson.id}/{uuid4()}{suffix}"
                target = resolve_file(root, relative)
                written.append(target)

                await _stream_upload_to_file(upload, target)
                segments = await _transcribe_with_errors(asr, target)

                offset_ms = current_end_ms
                raw_end_ms = max((seg.end_ms for seg in segments), default=0)
                wav_duration_ms = (
                    await run_in_threadpool(_wav_duration_ms, target) if suffix == ".wav" else 0
                )
                track_duration_ms = max(raw_end_ms, wav_duration_ms)

                track = LessonAudio(
                    id=str(uuid4()),
                    lesson_id=lesson.id,
                    track_index=next_track_index,
                    audio_path=relative,
                    original_filename=raw_name,
                    duration_ms=track_duration_ms,
                    offset_ms=offset_ms,
                )
                db.add(track)

                seg_rows = [
                    TranscriptSegment(
                        lesson_id=lesson.id,
                        audio_id=track.id,
                        segment_index=next_segment_index + index,
                        start_ms=item.start_ms + offset_ms,
                        end_ms=item.end_ms + offset_ms,
                        text=item.text,
                        confidence=item.confidence,
                    )
                    for index, item in enumerate(segments)
                ]
                db.add_all(seg_rows)

                next_track_index += 1
                next_segment_index += len(seg_rows)
                current_end_ms = max(
                    offset_ms + track_duration_ms,
                    max((row.end_ms for row in seg_rows), default=offset_ms),
                )
                lesson.status = "ingesting"
                lesson.audio_path = lesson.audio_path or relative
                lesson.audio_duration_ms = current_end_ms

            await db.commit()
        except BaseException:
            await db.rollback()
            lesson.status = orig_status
            lesson.audio_path = orig_audio_path
            lesson.audio_duration_ms = orig_duration_ms
            for path in written:
                path.unlink(missing_ok=True)
            raise

        return await list_lesson_audios(db, lesson.id), await list_transcript_segments(
            db, lesson.id
        )


async def ingest_audio(
    db: AsyncSession, lesson: Lesson, root: Path, asr: ASRProvider, suffix: str, content: bytes,
) -> list[TranscriptSegment]:
    """兼容单文件字节流的追加录音导入入口。"""
    upload = UploadFile(file=BytesIO(content), filename=f"recording{suffix}")
    try:
        _, segments = await ingest_audios(db, lesson, root, [upload], asr)
        return segments
    finally:
        await upload.close()
