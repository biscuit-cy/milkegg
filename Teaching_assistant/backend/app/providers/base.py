"""声明可替换的异步模型能力。"""

from pathlib import Path
from typing import Protocol, TypedDict

from app.schemas.actions import WordTiming


class Transcript(TypedDict):
    """带毫秒区间的转写片段。"""

    start_ms: int
    end_ms: int
    text: str
    confidence: float


class Speech(TypedDict):
    """合成的音频与字幕时钟。"""

    audio_path: Path | None
    duration_ms: int
    word_timings: list[WordTiming]


class OCRResult(TypedDict):
    """识别文本和置信度。"""

    text: str
    confidence: float


class LLMProvider(Protocol):
    """文本推理接口。"""

    async def generate(self, prompt: str) -> str:
        """根据提示词生成文本。"""
        ...


class VLMProvider(Protocol):
    """图像理解接口。"""

    async def describe(self, image_path: Path, prompt: str) -> str:
        """按提示词解读图像。"""
        ...


class ASRProvider(Protocol):
    """录音转写接口。"""

    async def transcribe(self, audio_path: Path) -> list[Transcript]:
        """返回带时间区间的转写。"""
        ...


class TTSProvider(Protocol):
    """语音合成接口。"""

    async def synthesize(self, text: str, output_path: Path) -> Speech:
        """合成音频并返回时间边界。"""
        ...


class OCRProvider(Protocol):
    """图像文字识别接口。"""

    async def recognize(self, image_path: Path) -> OCRResult:
        """返回文字与置信度。"""
        ...


class OmniProvider(Protocol):
    """端到端多模态推理接口。"""

    async def infer(self, prompt: str, media_paths: tuple[Path, ...] = ()) -> str:
        """结合媒体文件与提示词生成回复。"""
        ...
