"""统一多模态模型网关客户端与载荷校验。"""

import base64
import inspect
import json
import mimetypes
from asyncio import to_thread
from pathlib import Path
from typing import Any

from openai import APIError, AsyncOpenAI

from app.providers.base import Transcript

_MIME_FALLBACKS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
    ".mp4": "audio/mp4",
}

_AUDIO_TRANSCRIBE_PROMPT = (
    "请逐句转写这段课堂音频，并输出严格 JSON，不要包含额外解释。"
    '格式为 {"segments": [{"start_ms": 0, "end_ms": 1500, '
    '"text": "转写文本", "confidence": 0.95}]}。'
    "其中 start_ms 与 end_ms 为整数毫秒时间戳，必须满足 end_ms > start_ms。"
)


class PayloadTooLargeError(ValueError):
    """请求媒体体积超出上游接口或网关配置上限。"""


def strip_markdown_fences(text: str) -> str:
    """去掉可选的 Markdown 代码围栏。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return cleaned


def _guess_mime(path: Path) -> str:
    suffix = path.suffix.lower()
    return _MIME_FALLBACKS.get(suffix) or (mimetypes.guess_type(path.name)[0] or "")


async def _image_part(path: Path) -> dict[str, Any]:
    mime = _guess_mime(path)
    if not mime.startswith("image/"):
        raise ValueError("视觉接口仅支持图片文件")
    encoded = base64.b64encode(await to_thread(path.read_bytes)).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def _uses_audio_data_uri(base_url: str) -> bool:
    """阿里云百炼兼容模式的 input_audio.data 需要携带 data URI 前缀。"""
    lowered = base_url.lower()
    return "dashscope" in lowered or "aliyuncs.com" in lowered


async def _audio_part(path: Path, *, use_data_uri: bool = False) -> dict[str, Any]:
    audio_format = {".wav": "wav", ".mp3": "mp3"}.get(path.suffix.lower())
    if audio_format is None:
        raise ValueError("chat_audio 模式仅支持 WAV/MP3，请转换为 WAV/MP3 或切换 whisper/独立 ASR")
    encoded = base64.b64encode(await to_thread(path.read_bytes)).decode("ascii")
    data = f"data:audio/{audio_format};base64,{encoded}" if use_data_uri else encoded
    return {"type": "input_audio", "input_audio": {"data": data, "format": audio_format}}


async def _media_part(path: Path, *, use_audio_data_uri: bool = False) -> dict[str, Any]:
    mime = _guess_mime(path)
    if mime.startswith("image/"):
        return await _image_part(path)
    if mime.startswith("audio/") or path.suffix.lower() in {".wav", ".mp3"}:
        return await _audio_part(path, use_data_uri=use_audio_data_uri)
    raise ValueError("多模态适配器支持图片和音频")


def _parse_ms(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"ASR 分段缺少有效的 {field}")
    return round(value)


def _parse_chat_audio_segments(raw_text: str) -> list[Transcript]:
    """解析多模态音频转写返回的 JSON 分段。"""
    cleaned = strip_markdown_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        raise ValueError("ASR 返回内容不是有效的 JSON") from None

    if isinstance(parsed, dict):
        items = parsed.get("segments")
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise ValueError("ASR 返回格式需为 JSON 数组或包含 segments 字段的对象")

    if not isinstance(items, list) or not items:
        raise ValueError("ASR 服务未返回带时间戳的语音分段")

    transcripts: list[Transcript] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("ASR 分段条目必须为对象")
        text = str(item.get("text") or "").strip()
        start_ms = _parse_ms(item.get("start_ms"), "start_ms")
        end_ms = _parse_ms(item.get("end_ms"), "end_ms")
        if start_ms < 0 or end_ms <= start_ms:
            raise ValueError("ASR 分段时间戳无效，需满足 0 <= start_ms < end_ms")
        if not text:
            continue
        raw_conf = item.get("confidence")
        if raw_conf is not None and not isinstance(raw_conf, bool):
            try:
                confidence = max(0.0, min(1.0, float(raw_conf)))
            except (TypeError, ValueError):
                confidence = 0.9
        else:
            confidence = 0.9
        transcripts.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": text,
                "confidence": confidence,
            }
        )

    if not transcripts:
        raise ValueError("ASR 服务未返回有效的非空语音分段")
    return transcripts


class MultimodalGateway:
    """共享单连接池的 OpenAI 兼容多模态网关。"""

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "",
        default_model: str = "",
        timeout: float = 90.0,
        max_audio_mb: int = 20,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.base_url = base_url.strip()
        self.default_model = default_model.strip()
        self.timeout = timeout
        self.max_audio_mb = max_audio_mb
        self._closed = False
        if client is not None:
            self.client = client
        else:
            self.client = AsyncOpenAI(
                api_key=api_key,
                base_url=self.base_url,
                timeout=timeout,
            )

    def _resolve_model(self, model: str | None) -> str:
        target = (model if model is not None else self.default_model).strip()
        if not target:
            raise ValueError("未指定调用模型名称")
        return target

    async def _chat(self, content: str | list[dict[str, Any]], *, model: str | None = None) -> str:
        target_model = self._resolve_model(model)
        try:
            result = await self.client.chat.completions.create(
                model=target_model,
                messages=[{"role": "user", "content": content}],
            )
        except APIError:
            raise RuntimeError("模型服务请求失败，请检查模型配置及服务状态") from None
        return (result.choices[0].message.content or "").strip() if result.choices else ""

    async def chat_text(self, prompt: str, *, model: str | None = None) -> str:
        """发送纯文本推理请求。"""
        return await self._chat(prompt, model=model)

    async def chat_vision(
        self, image_path: Path, prompt: str, *, model: str | None = None,
    ) -> str:
        """发送图像与提示词的多模态视觉理解请求。"""
        image_part = await _image_part(image_path)
        return await self._chat([{"type": "text", "text": prompt}, image_part], model=model)

    async def chat_audio_transcribe(
        self,
        audio_path: Path,
        *,
        model: str | None = None,
        max_audio_mb: int | None = None,
    ) -> list[Transcript]:
        """通过 Chat Completions input_audio 协议转写 WAV/MP3 并解析毫秒分段。"""
        if audio_path.suffix.lower() not in {".wav", ".mp3"}:
            raise ValueError(
                "chat_audio 模式仅支持 WAV/MP3，请转换为 WAV/MP3 或切换 whisper/独立 ASR"
            )
        limit_mb = self.max_audio_mb if max_audio_mb is None else max_audio_mb
        size_bytes = await to_thread(lambda: audio_path.stat().st_size)
        if size_bytes > limit_mb * 1024 * 1024:
            raise PayloadTooLargeError(
                f"音频文件超出 chat_audio 单次 {limit_mb} MiB 上限，"
                "请切分音频后上传或切换独立 ASR_PROVIDER / whisper 模式"
            )
        audio_part = await _audio_part(
            audio_path,
            use_data_uri=_uses_audio_data_uri(self.base_url),
        )
        raw = await self._chat(
            [{"type": "text", "text": _AUDIO_TRANSCRIBE_PROMPT}, audio_part],
            model=model,
        )
        return _parse_chat_audio_segments(raw)

    async def whisper_transcribe(
        self,
        audio_path: Path,
        *,
        model: str | None = None,
        max_audio_mb: int = 25,
    ) -> list[Transcript]:
        """通过 Whisper 兼容接口获取秒级分段时间并转换为毫秒。"""
        size_bytes = await to_thread(lambda: audio_path.stat().st_size)
        if size_bytes > max_audio_mb * 1024 * 1024:
            raise PayloadTooLargeError(
                f"音频文件超出 Whisper 单次 {max_audio_mb} MiB 上限，请切分音频或使用其他 ASR 服务"
            )
        target_model = self._resolve_model(model)
        try:
            with audio_path.open("rb") as audio:
                result = await self.client.audio.transcriptions.create(
                    file=audio,
                    model=target_model,
                    response_format="verbose_json",
                    timestamp_granularities=["segment"],
                )
        except APIError:
            raise RuntimeError("语音转写服务请求失败，请检查 ASR 配置") from None

        segments = getattr(result, "segments", None)
        if not segments:
            raise ValueError("ASR 服务未返回带时间戳的语音分段")

        transcripts: list[Transcript] = []
        for segment in segments:
            text = (
                segment["text"] if isinstance(segment, dict) else getattr(segment, "text", "")
            ).strip()
            if not text:
                continue
            start_s = segment["start"] if isinstance(segment, dict) else segment.start
            end_s = segment["end"] if isinstance(segment, dict) else segment.end
            transcripts.append(
                {
                    "start_ms": round(float(start_s) * 1000),
                    "end_ms": round(float(end_s) * 1000),
                    "text": text,
                    "confidence": 0.0,
                }
            )
        if not transcripts:
            raise ValueError("ASR 服务未返回带时间戳的语音分段")
        return transcripts

    async def chat_omni(
        self,
        prompt: str,
        media_paths: tuple[Path, ...] = (),
        *,
        model: str | None = None,
    ) -> str:
        """发送包含任意图片/音频附件的端到端多模态推理请求。"""
        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        use_data_uri = _uses_audio_data_uri(self.base_url)
        for path in media_paths:
            parts.append(await _media_part(path, use_audio_data_uri=use_data_uri))
        return await self._chat(parts, model=model)

    async def close(self) -> None:
        """关闭底层 AsyncOpenAI 连接池。"""
        if self._closed:
            return
        self._closed = True
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            result = close_fn()
            if inspect.isawaitable(result):
                await result
