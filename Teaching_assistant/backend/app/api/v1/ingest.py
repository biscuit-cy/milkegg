"""课堂素材上传、打点与文件读取端点。"""

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as FormUploadFile

from app.api.v1.routes import Database
from app.models import (
    BoardPhoto,
    ConfusionMarker,
    Lesson,
    LessonAudio,
    SlidePage,
    TranscriptSegment,
)
from app.schemas.catalog import (
    BoardPhotoRead,
    ConfusionMarkerRead,
    LessonRead,
    SlidePageRead,
)
from app.schemas.ingest import (
    AudioRead,
    LessonAudioRead,
    MarkerBatch,
    MarkerInput,
    TranscriptInput,
    TranscriptRead,
)
from app.services.ingest import audio, board_photo, slides
from app.services.ingest.storage import resolve_file, upload_bytes

router = APIRouter(prefix="/api/v1", tags=["课堂素材"])

_MULTIPART_FILES_SCHEMA = {
    "type": "object",
    "properties": {
        "file": {"type": "string", "format": "binary"},
        "files": {"type": "array", "items": {"type": "string", "format": "binary"}},
    },
}

_BOARD_PHOTO_FORM_SCHEMA = {
    "type": "object",
    "properties": {
        **_MULTIPART_FILES_SCHEMA["properties"],
        "captured_at_ms": {"type": "integer", "minimum": 0},
    },
}


async def require_lesson(lesson_id: str, db: Database) -> Lesson:
    """读取当前课堂或返回 404。"""
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(404, "课堂不存在")
    return lesson


ExistingLesson = Annotated[Lesson, Depends(require_lesson)]


def _extract_uploads(form: FormData, *, missing_detail: str) -> list[FormUploadFile]:
    """从已打开的 multipart 表单按提交顺序收集 file/files 文件。"""
    uploads = [
        value
        for key, value in form.multi_items()
        if key in {"file", "files"} and isinstance(value, FormUploadFile)
    ]
    if not uploads:
        raise HTTPException(422, missing_detail)
    return uploads


def _parse_captured_at_ms(form: FormData, file_count: int) -> list[int | None]:
    """校验并对齐多张板书照片的可选 captured_at_ms 表单字段。"""
    raw_values: list[str] = []
    for key, value in form.multi_items():
        if key != "captured_at_ms":
            continue
        if not isinstance(value, str):
            raise HTTPException(422, "captured_at_ms 必须为非负整数")
        stripped = value.strip()
        if stripped:
            raw_values.append(stripped)

    parsed_values: list[int] = []
    for item in raw_values:
        if not (item.isascii() and item.isdigit()):
            raise HTTPException(422, "captured_at_ms 必须为非负整数")
        number = int(item)
        if number < 0 or number > 2**63 - 1:
            raise HTTPException(422, "captured_at_ms 超出有效范围")
        parsed_values.append(number)

    if len(parsed_values) == 0:
        return [None] * file_count
    if len(parsed_values) == 1:
        return [parsed_values[0]] * file_count
    if len(parsed_values) == file_count:
        return parsed_values
    raise HTTPException(422, "captured_at_ms 数量须为 0、1 或与上传文件数量一致")


async def _ingest_board_photo_batch(
    request: Request, lesson: Lesson, db: Database,
) -> list[BoardPhoto]:
    """解析单个或多个板书照片请求并原子批量入库。"""
    async with request.form(max_files=50) as form:
        uploads = _extract_uploads(form, missing_detail="缺少板书照片")
        timestamps = _parse_captured_at_ms(form, len(uploads))
        items = [
            (await upload_bytes(upload, 24), captured_at_ms)
            for upload, captured_at_ms in zip(uploads, timestamps, strict=True)
        ]
    return await board_photo.ingest_board_photos_batch(
        db,
        lesson,
        request.app.state.settings.storage_path,
        items,
        providers=request.app.state.providers,
    )


@router.post(
    "/lessons/{lesson_id}/upload/slides",
    response_model=list[SlidePageRead],
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": _MULTIPART_FILES_SCHEMA},
    }}},
)
async def upload_slides(
    request: Request, lesson: ExistingLesson, db: Database,
) -> list[SlidePage]:
    """上传一个或多个 PDF/PPTX 并原子顺序追加课件页。"""
    async with request.form(max_files=50) as form:
        uploads = _extract_uploads(form, missing_detail="缺少课件文件")
        items: list[tuple[str, bytes]] = []
        for upload in uploads:
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in {".pdf", ".pptx"}:
                raise HTTPException(415, "仅支持 PDF 或 PPTX")
            items.append((suffix, await upload_bytes(upload, 32)))
    return await slides.ingest_slides_batch(
        db,
        lesson,
        request.app.state.settings.storage_path,
        items,
        providers=request.app.state.providers,
    )


@router.post(
    "/lessons/{lesson_id}/upload/audio",
    response_model=AudioRead,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": TranscriptInput.model_json_schema()},
        "multipart/form-data": {"schema": _MULTIPART_FILES_SCHEMA},
    }}},
)
async def upload_audio(request: Request, lesson: ExistingLesson, db: Database) -> AudioRead:
    """接收逐字稿 JSON（replace/append）或一条或多条 multipart 录音（追加不覆盖）。"""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    tracks: list[LessonAudio]
    segments: list[TranscriptSegment]
    if media_type == "application/json":
        try:
            data = TranscriptInput.model_validate_json(await request.body())
        except ValidationError as exc:
            raise HTTPException(422, "逐字稿格式或时间区间无效") from exc
        segments = await audio.import_transcript(db, lesson, data)
        tracks = await audio.list_lesson_audios(db, lesson.id)
    elif media_type == "multipart/form-data":
        async with request.form(max_files=20) as form:
            uploads = _extract_uploads(form, missing_detail="缺少音频文件")
            tracks, segments = await audio.ingest_audios(
                db,
                lesson,
                request.app.state.settings.storage_path,
                uploads,
                request.app.state.providers.asr,
            )
    else:
        raise HTTPException(415, "请上传录音文件或逐字稿 JSON")
    return AudioRead(
        audio_path=lesson.audio_path,
        audio_duration_ms=lesson.audio_duration_ms,
        audio_tracks=[LessonAudioRead.model_validate(track) for track in tracks],
        segments=[TranscriptRead.model_validate(segment) for segment in segments],
    )


@router.post(
    "/lessons/{lesson_id}/upload/board-photo",
    response_model=BoardPhotoRead | list[BoardPhotoRead],
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": _BOARD_PHOTO_FORM_SCHEMA},
    }}},
)
async def upload_board_photo(
    request: Request, lesson: ExistingLesson, db: Database,
) -> BoardPhoto | list[BoardPhoto]:
    """上传单张或多张带可选课堂时间戳的板书照片。"""
    photos = await _ingest_board_photo_batch(request, lesson, db)
    return photos[0] if len(photos) == 1 else photos


@router.post(
    "/lessons/{lesson_id}/upload/board-photos",
    response_model=list[BoardPhotoRead],
    openapi_extra={"requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": _BOARD_PHOTO_FORM_SCHEMA},
    }}},
)
async def upload_board_photos(
    request: Request, lesson: ExistingLesson, db: Database,
) -> list[BoardPhoto]:
    """批量上传板书照片并始终返回照片列表。"""
    return await _ingest_board_photo_batch(request, lesson, db)


@router.get("/lessons/{lesson_id}/audios", response_model=list[LessonAudioRead])
async def list_lesson_audios(lesson: ExistingLesson, db: Database) -> list[LessonAudio]:
    """按分轨序号读取课堂的录音分轨列表。"""
    return await audio.list_lesson_audios(db, lesson.id)


@router.get("/lessons/{lesson_id}/transcript", response_model=list[TranscriptRead])
async def list_lesson_transcript(lesson: ExistingLesson, db: Database) -> list[TranscriptSegment]:
    """按顺序读取课堂的合并逐字稿片段。"""
    return await audio.list_transcript_segments(db, lesson.id)


@router.post("/lessons/{lesson_id}/confusion-markers", response_model=list[ConfusionMarkerRead])
async def add_markers(
    data: MarkerBatch | MarkerInput, lesson: ExistingLesson, db: Database,
) -> list[ConfusionMarker]:
    """保存单个或多个课堂打点。"""
    inputs = data.markers if isinstance(data, MarkerBatch) else [data]
    markers = [ConfusionMarker(lesson_id=lesson.id, **item.model_dump()) for item in inputs]
    db.add_all(markers)
    await db.commit()
    return markers


@router.put("/lessons/{lesson_id}/standard-answers", response_model=LessonRead)
async def put_answers(data: dict[str, Any], lesson: ExistingLesson, db: Database) -> Lesson:
    """替换课堂标准答案。"""
    lesson.standard_answers_json = data
    await db.commit()
    return lesson


@router.get("/files/{subpath:path}", response_class=FileResponse)
def get_file(request: Request, subpath: str) -> FileResponse:
    """只读取存储根目录内可访问的媒体文件。"""
    path = resolve_file(request.app.state.settings.storage_path, subpath)
    media_type = {
        ".png": "image/png", ".mp3": "audio/mpeg", ".wav": "audio/wav",
        ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".ogg": "audio/ogg",
        ".flac": "audio/flac", ".webm": "audio/webm", ".aac": "audio/aac",
    }.get(path.suffix.lower())
    if media_type is None or not path.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(path, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})
