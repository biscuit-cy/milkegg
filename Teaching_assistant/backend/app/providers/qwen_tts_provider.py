"""基于开源 Qwen3-TTS（阿里云百炼托管）合成自然人声 WAV 与字幕时间轴。"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import struct
import wave
from pathlib import Path
from typing import Any

import httpx

from app.providers.base import Speech
from app.schemas.actions import WordTiming

_DEFAULT_CN_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
)
_DEFAULT_INTL_URL = (
    "https://dashscope-intl.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
)
_DEFAULT_MODEL = "qwen3-tts-flash"
_DEFAULT_VOICE = "Ethan"
_MAX_CHUNK_CHARS = 480

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./+-]+|[\u4e00-\u9fff]{1,2}|[^\s]")
_STRONG_PUNCT = set("。！？!?；;\n")
_MEDIUM_PUNCT = set("，、：:,")


def resolve_dashscope_tts_url(tts_base_url: str, gateway_base_url: str) -> str:
    """根据显式配置或网关地域解析 DashScope 多模态 TTS 地址。"""
    explicit = tts_base_url.strip()
    if explicit:
        return explicit
    if "dashscope-intl.aliyuncs.com" in gateway_base_url.lower():
        return _DEFAULT_INTL_URL
    return _DEFAULT_CN_URL


def _split_chunks(text: str, max_chars: int = _MAX_CHUNK_CHARS) -> list[str]:
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    sentences = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(cleaned) if seg.strip()]
    chunks: list[str] = []
    buf = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(sentence), max_chars):
                chunks.append(sentence[i : i + max_chars])
            continue
        if buf and len(buf) + len(sentence) > max_chars:
            chunks.append(buf)
            buf = sentence
        else:
            buf = f"{buf}{sentence}"
    if buf:
        chunks.append(buf)
    return chunks


def _extract_pcm_from_wav(raw: bytes) -> tuple[int, int, int, bytes]:
    """解析可能带有流式 0xFFFFFFFF 长度占位的 WAV，返回 (channels, sample_width, rate, pcm)。"""
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError("返回的音频不是有效的 RIFF/WAVE 数据")

    channels = 1
    sample_rate = 24000
    bits_per_sample = 16
    offset = 12
    total = len(raw)

    while offset + 8 <= total:
        chunk_id = raw[offset : offset + 4]
        chunk_size = struct.unpack_from("<I", raw, offset + 4)[0]
        data_start = offset + 8
        if chunk_id == b"fmt " and data_start + 16 <= total:
            _audio_fmt, channels, sample_rate, _byte_rate, _block_align, bits_per_sample = (
                struct.unpack_from("<HHIIHH", raw, data_start)
            )
        elif chunk_id == b"data":
            # DashScope 流式 WAV 的 data chunk size 可能是 0xFFFFFFFF 或超出剩余字节数。
            if chunk_size == 0xFFFFFFFF or data_start + chunk_size > total:
                pcm = raw[data_start:]
            else:
                pcm = raw[data_start : data_start + chunk_size]
            sample_width = max(1, bits_per_sample // 8)
            frame_bytes = max(1, channels * sample_width)
            aligned_len = len(pcm) - (len(pcm) % frame_bytes)
            return channels, sample_width, sample_rate, pcm[:aligned_len]
        if chunk_size == 0xFFFFFFFF:
            break
        advance = chunk_size + (chunk_size % 2)
        offset = data_start + advance

    raise ValueError("WAV 数据中未找到有效的 data 音频块")


def _write_clean_wav(
    target: Path,
    *,
    channels: int,
    sample_width: int,
    sample_rate: int,
    pcm: bytes,
) -> int:
    """原子写出标准可定位 WAV 并返回精确毫秒时长。"""
    tmp_path = target.with_suffix(f".{os.getpid()}.tmp")
    try:
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(sample_width)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    bytes_per_sec = max(1, sample_rate * channels * sample_width)
    return max(200, round(len(pcm) / bytes_per_sec * 1000))


def _wav_duration_ms(path: Path) -> int:
    with wave.open(str(path), "rb") as wf:
        rate = max(1, wf.getframerate())
        return max(200, round(wf.getnframes() / rate * 1000))


def build_punctuation_timings(text: str, duration_ms: int) -> list[WordTiming]:
    """保留全部标点并按停顿权重生成与真实音频等长的词级时间边界。"""
    tokens = _TOKEN_RE.findall(text.strip())
    if not tokens or duration_ms <= 0:
        return []

    weights: list[float] = []
    for tok in tokens:
        if len(tok) == 1 and tok in _STRONG_PUNCT:
            weights.append(2.4)
        elif len(tok) == 1 and tok in _MEDIUM_PUNCT:
            weights.append(1.4)
        elif tok.isascii():
            weights.append(max(1.1, len(tok) * 0.45))
        else:
            weights.append(float(len(tok)))

    total_weight = sum(weights) or 1.0
    timings: list[WordTiming] = []
    cursor = 0.0
    for idx, (tok, weight) in enumerate(zip(tokens, weights, strict=True)):
        start_ms = round(cursor)
        if idx == len(tokens) - 1:
            end_ms = duration_ms
        else:
            cursor += (weight / total_weight) * duration_ms
            end_ms = max(start_ms + 30, min(duration_ms, round(cursor)))
        timings.append(
            WordTiming(
                text=tok,
                offset_ms=start_ms,
                duration_ms=max(30, end_ms - start_ms),
            )
        )
    return timings


class QwenTTSProvider:
    """调用开源 Qwen3-TTS（百炼托管）生成高自然度中文人声 WAV。"""

    file_extension = ".wav"

    def __init__(
        self,
        *,
        api_key: str,
        voice: str = _DEFAULT_VOICE,
        model: str = _DEFAULT_MODEL,
        endpoint_url: str = _DEFAULT_CN_URL,
        timeout: float = 45.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.voice = (voice or _DEFAULT_VOICE).strip()
        self.model = (model or _DEFAULT_MODEL).strip()
        self.endpoint_url = endpoint_url.strip() or _DEFAULT_CN_URL
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def close(self) -> None:
        """释放底层 HTTP 连接池。"""
        if self._owns_client:
            await self._client.aclose()

    def _cache_path(self, output_path: Path, text: str) -> Path:
        digest = hashlib.sha256(f"{self.model}|{self.voice}|{text}".encode()).hexdigest()[:20]
        return output_path.parent / f"qwen_{digest}.wav"

    async def _synthesize_chunk(self, text: str) -> bytes:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "input": {
                "text": text,
                "voice": self.voice,
                "language_type": "Chinese",
            },
        }
        response = await self._client.post(self.endpoint_url, headers=headers, json=payload)
        if response.status_code >= 400:
            raise RuntimeError(f"Qwen3-TTS 请求失败 (HTTP {response.status_code})")
        body = response.json()
        output = body.get("output") if isinstance(body, dict) else None
        audio_info = output.get("audio") if isinstance(output, dict) else None
        if not isinstance(audio_info, dict):
            code = body.get("code") if isinstance(body, dict) else "unknown"
            raise RuntimeError(f"Qwen3-TTS 未返回音频字段 ({code})")

        raw_b64 = audio_info.get("data")
        if isinstance(raw_b64, str) and raw_b64.strip():
            return base64.b64decode(raw_b64)

        audio_url = audio_info.get("url")
        if isinstance(audio_url, str) and audio_url.strip():
            dl = await self._client.get(audio_url)
            if dl.status_code >= 400 or not dl.content:
                raise RuntimeError(f"下载 Qwen3-TTS 音频失败 (HTTP {dl.status_code})")
            return dl.content

        raise RuntimeError("Qwen3-TTS 响应中缺少 audio.url 与 audio.data")

    async def synthesize(self, text: str, output_path: Path) -> Speech:
        """合成修复好头部的标准 WAV 音频，并附带保留标点的精确词级时间边界。"""
        cleaned = text.strip()
        if not cleaned:
            return {"audio_path": None, "duration_ms": 0, "word_timings": []}

        cache_file = self._cache_path(output_path, cleaned)
        if cache_file.is_file() and cache_file.stat().st_size > 44:
            duration_ms = _wav_duration_ms(cache_file)
            return {
                "audio_path": cache_file,
                "duration_ms": duration_ms,
                "word_timings": build_punctuation_timings(cleaned, duration_ms),
            }

        chunks = _split_chunks(cleaned)
        pcm_parts: list[bytes] = []
        channels = 1
        sample_width = 2
        sample_rate = 24000
        for idx, chunk in enumerate(chunks):
            raw_wav = await self._synthesize_chunk(chunk)
            c, sw, sr, pcm = _extract_pcm_from_wav(raw_wav)
            if idx == 0:
                channels, sample_width, sample_rate = c, sw, sr
            pcm_parts.append(pcm)

        combined_pcm = b"".join(pcm_parts)
        duration_ms = _write_clean_wav(
            cache_file,
            channels=channels,
            sample_width=sample_width,
            sample_rate=sample_rate,
            pcm=combined_pcm,
        )
        return {
            "audio_path": cache_file,
            "duration_ms": duration_ms,
            "word_timings": build_punctuation_timings(cleaned, duration_ms),
        }
