"""使用 Edge TTS 合成 MP3 及字幕时间。"""

from pathlib import Path

import edge_tts

from app.providers.base import Speech
from app.schemas.actions import WordTiming


class EdgeTTSProvider:
    """通过 Edge TTS 流接收音频和词边界。"""

    def __init__(self, voice: str) -> None:
        self.voice = voice or "zh-CN-XiaoxiaoNeural"

    async def synthesize(self, text: str, output_path: Path) -> Speech:
        """写入音频文件并将时间边界转换为毫秒。"""
        timings: list[WordTiming] = []
        duration = 0
        source = edge_tts.Communicate(text, self.voice, boundary="WordBoundary")
        try:
            with output_path.open("xb") as output:
                async for chunk in source.stream():
                    if chunk["type"] == "audio":
                        output.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":
                        start = chunk["offset"] // 10000
                        length = chunk["duration"] // 10000
                        timings.append(
                            WordTiming(
                                text=chunk["text"],
                                offset_ms=start,
                                duration_ms=length,
                            )
                        )
                        duration = max(duration, start + length)
        except BaseException:
            output_path.unlink(missing_ok=True)
            raise
        return {"audio_path": output_path, "duration_ms": duration, "word_timings": timings}
