"""构造统一动作并补齐语音与画布笔迹元数据。"""

import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from app.providers.base import TTSProvider
from app.schemas.actions import SpeakAction, TeachingAction, WordTiming
from app.services.ingest.storage import resolve_file
from app.services.teaching.canvas import enrich_node_whiteboard_strokes

logger = logging.getLogger(__name__)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{1,3}|[^\s]")


def _estimate_speech_timings(text: str) -> tuple[int, list[WordTiming]]:
    """在 TTS 不可用时按文本长度估算字幕时间边界。"""
    tokens = _TOKEN_RE.findall(text.strip())
    if not tokens:
        return 0, []
    timings: list[WordTiming] = []
    offset = 0
    for token in tokens:
        duration = max(240, min(900, len(token) * 180))
        timings.append(WordTiming(text=token, offset_ms=offset, duration_ms=duration))
        offset += duration
    return offset, timings


def action(node_id: str, kind: str, payload: dict[str, Any], sequence: int = 0) -> TeachingAction:
    """构造经过协议校验的 AI 补充动作。"""
    return TeachingAction.model_validate(
        {
            "action_id": str(uuid4()),
            "node_id": node_id,
            "sequence": sequence,
            "type": kind,
            "source_type": "ai_expansion",
            "payload": payload,
        }
    )


async def enrich(
    actions: list[TeachingAction],
    tts: TTSProvider,
    storage: Path,
    *,
    branch: bool = False,
) -> list[TeachingAction]:
    """为动作列表补齐统一白板笔迹与语音时间边界。"""
    # 兼容直接传入列表就地更新的调用方，同时返回补齐后的列表。
    actions[:] = enrich_node_whiteboard_strokes(actions, branch=branch)
    for item in actions:
        speech = item.root
        if not isinstance(speech, SpeakAction):
            continue
        payload = speech.payload
        if payload.audio_url and payload.duration_ms and payload.word_timings:
            continue
        ext = str(getattr(tts, "file_extension", ".mp3") or ".mp3")
        if not ext.startswith("."):
            ext = f".{ext}"
        path = resolve_file(storage, f"tts/{uuid4()}{ext}")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = await tts.synthesize(payload.text, path)
        except Exception as exc:
            logger.warning("TTS 合成失败，降级为无音频字幕模式: %s", exc)
            path.unlink(missing_ok=True)
            est_duration, est_timings = _estimate_speech_timings(payload.text)
            if not payload.duration_ms:
                payload.duration_ms = est_duration
            if not payload.word_timings:
                payload.word_timings = est_timings
            continue
        audio = result["audio_path"]
        if audio is not None and audio.resolve() != path.resolve():
            path.unlink(missing_ok=True)
        if audio is not None and not payload.audio_url:
            relative = audio.resolve().relative_to(storage.resolve())
            payload.audio_url = "/api/v1/files/" + quote(relative.as_posix())
        if not payload.duration_ms:
            payload.duration_ms = result["duration_ms"]
        if not payload.word_timings:
            payload.word_timings = result["word_timings"]
    return actions
