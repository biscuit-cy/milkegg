"""OpenAI 兼容推理、视觉、OCR 和语音转写适配器。"""

import json
from asyncio import to_thread
from pathlib import Path
from typing import Any, Literal

from app.core.config import Settings
from app.providers.base import OCRResult, Transcript, VLMProvider
from app.providers.gateway import MultimodalGateway, strip_markdown_fences

_OCR_PROMPT = (
    "请准确识别图片中的全部文字、数学公式和代码内容，尽量保留行结构与 LaTeX 数学表达。"
    '请优先返回 JSON 对象：{"text": "识别出的完整内容", "confidence": 0.95}；'
    "若无法返回 JSON，也可直接输出纯文本。"
)


def _parse_ocr_response(raw: str) -> OCRResult:
    """解析视觉 OCR 返回的 JSON 或纯文本。"""
    stripped = strip_markdown_fences(raw)
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        text = raw.strip()
        return {"text": text, "confidence": 0.9 if text else 0.0}

    if isinstance(parsed, dict) and "text" in parsed:
        text = str(parsed.get("text") or "").strip()
        raw_conf = parsed.get("confidence")
        if raw_conf is not None and not isinstance(raw_conf, bool):
            try:
                confidence = max(0.0, min(1.0, float(raw_conf)))
            except (TypeError, ValueError):
                confidence = 0.9 if text else 0.0
        else:
            confidence = 0.9 if text else 0.0
        return {"text": text, "confidence": confidence}

    text = raw.strip()
    return {"text": text, "confidence": 0.9 if text else 0.0}


class OpenAICompatClient:
    """读取能力配置并委托统一多模态网关执行请求。"""

    def __init__(
        self,
        settings: Settings,
        capability: str,
        *,
        gateway: MultimodalGateway | None = None,
        model_override: str | None = None,
    ) -> None:
        prefix = capability.upper()
        if gateway is not None:
            self.gateway = gateway
            configured_model = (
                model_override
                if model_override is not None
                else getattr(settings, f"{capability}_model", "")
            ).strip()
            self.model = configured_model or gateway.default_model
            if not self.model:
                raise ValueError(f"请配置 {prefix}_MODEL 或 MULTIMODAL_GATEWAY_MODEL")
        else:
            key = getattr(settings, f"{capability}_api_key").get_secret_value().strip()
            base_url = getattr(settings, f"{capability}_base_url").strip()
            self.model = (
                model_override
                if model_override is not None
                else getattr(settings, f"{capability}_model", "")
            ).strip()
            if not key or key == f"your_{capability}_api_key_here":
                raise ValueError(f"请配置 {prefix}_API_KEY")
            if not base_url or not self.model:
                raise ValueError(f"请配置 {prefix}_BASE_URL 和 {prefix}_MODEL")
            self.gateway = MultimodalGateway(
                api_key=key,
                base_url=base_url,
                default_model=self.model,
                timeout=settings.multimodal_gateway_timeout_seconds,
                max_audio_mb=settings.multimodal_gateway_max_audio_mb,
            )
        self.client = self.gateway.client

    async def close(self) -> None:
        """关闭底层多模态网关连接池。"""
        await self.gateway.close()


class OpenAICompatLLMProvider(OpenAICompatClient):
    """文本推理与重建 JSON 输出。"""

    def __init__(
        self,
        settings: Settings,
        *,
        gateway: MultimodalGateway | None = None,
        capability: str = "llm",
        model_override: str | None = None,
    ) -> None:
        super().__init__(settings, capability, gateway=gateway, model_override=model_override)

    async def generate(self, prompt: str) -> str:
        """返回文本，重建任务重试无效 JSON。"""
        if not prompt.startswith("RECONSTRUCT_LESSON_V1\n"):
            return await self.gateway.chat_text(prompt, model=self.model)
        for attempt in range(3):
            instruction = "\n只返回符合给定 JSON Schema 的 JSON 对象。"
            if attempt:
                instruction += "上次返回不可解析，请去掉解释和 Markdown 围栏。"
            result = strip_markdown_fences(
                await self.gateway.chat_text(prompt + instruction, model=self.model)
            )
            try:
                parsed = json.loads(result)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return json.dumps(parsed, ensure_ascii=False)
        raise ValueError("模型多次返回无效的 JSON 对象")


class OpenAICompatVLMProvider(OpenAICompatClient):
    """通过 Data URL 提交图片进行视觉理解。"""

    def __init__(
        self,
        settings: Settings,
        *,
        gateway: MultimodalGateway | None = None,
        capability: str = "vlm",
        model_override: str | None = None,
    ) -> None:
        super().__init__(settings, capability, gateway=gateway, model_override=model_override)

    async def describe(self, image_path: Path, prompt: str) -> str:
        """按提示解读图片。"""
        return await self.gateway.chat_vision(image_path, prompt, model=self.model)


class OpenAICompatOCRProvider(OpenAICompatClient):
    """通过多模态视觉接口执行 OCR 文字与公式识别。"""

    def __init__(
        self,
        settings: Settings,
        *,
        gateway: MultimodalGateway | None = None,
        capability: str = "ocr",
        model_override: str | None = None,
    ) -> None:
        super().__init__(settings, capability, gateway=gateway, model_override=model_override)

    async def recognize(self, image_path: Path) -> OCRResult:
        """返回识别文本与置信度。"""
        raw = await self.gateway.chat_vision(image_path, _OCR_PROMPT, model=self.model)
        return _parse_ocr_response(raw)


class VLMBackedOCRProvider:
    """复用已配置的 VLM 能力实现 OCR 接口。"""

    def __init__(self, vlm: VLMProvider) -> None:
        self.vlm = vlm

    async def recognize(self, image_path: Path) -> OCRResult:
        """调用 VLM 提取文字并解析结构化置信度。"""
        raw = await self.vlm.describe(image_path, _OCR_PROMPT)
        return _parse_ocr_response(raw)


class OpenAICompatASRProvider(OpenAICompatClient):
    """支持 chat_audio 与 Whisper 两种模式的语音转写适配器。"""

    def __init__(
        self,
        settings: Settings,
        *,
        gateway: MultimodalGateway | None = None,
        capability: str = "asr",
        asr_mode: Literal["chat_audio", "whisper"] | None = None,
        model_override: str | None = None,
    ) -> None:
        super().__init__(settings, capability, gateway=gateway, model_override=model_override)
        self.asr_mode: Literal["chat_audio", "whisper"] = (
            asr_mode
            if asr_mode is not None
            else ("chat_audio" if settings.asr_provider == "gateway" else "whisper")
        )
        self.max_audio_mb = settings.multimodal_gateway_max_audio_mb

    async def transcribe(self, audio_path: Path) -> list[Transcript]:
        """按配置的转写协议返回带毫秒时间戳的分段。"""
        if self.asr_mode == "chat_audio":
            return await self.gateway.chat_audio_transcribe(
                audio_path,
                model=self.model,
                max_audio_mb=self.max_audio_mb,
            )
        return await self.gateway.whisper_transcribe(
            audio_path,
            model=self.model,
            max_audio_mb=self.max_audio_mb,
        )


class OpenAICompatOmniProvider(OpenAICompatLLMProvider):
    """端到端多模态接口，同时满足 LLM 与 VLM 能力协议。"""

    def __init__(
        self,
        settings: Settings,
        *,
        gateway: MultimodalGateway | None = None,
        capability: str = "omni",
        model_override: str | None = None,
    ) -> None:
        super().__init__(
            settings,
            gateway=gateway,
            capability=capability,
            model_override=model_override,
        )

    async def infer(self, prompt: str, media_paths: tuple[Path, ...] = ()) -> str:
        """将图片或音频与文本放在同一请求中。"""
        return await self.gateway.chat_omni(prompt, media_paths, model=self.model)

    async def describe(self, image_path: Path, prompt: str) -> str:
        """为分层业务接口提供图像推理能力。"""
        return await self.infer(prompt, (image_path,))


class RapidOCRProvider:
    """调用可选的本地 OCR 依赖（按需延迟加载以保持工厂轻量）。"""

    def __init__(self) -> None:
        self._engine: Any = None

    def _get_engine(self) -> Any:
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError:
                raise ValueError("RapidOCR 未安装，请安装后端项目的 [ocr] 可选依赖") from None
            self._engine = RapidOCR()
        return self._engine

    async def recognize(self, image_path: Path) -> OCRResult:
        """返回识别文字及行级置信度均值。"""
        engine = self._get_engine()
        rows, _ = await to_thread(engine, str(image_path))
        if not rows:
            return {"text": "", "confidence": 0.0}
        return {
            "text": "\n".join(row[1] for row in rows),
            "confidence": sum(row[2] for row in rows) / len(rows),
        }
