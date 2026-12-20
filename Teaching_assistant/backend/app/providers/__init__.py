"""根据配置组装可插拔模型能力并复用共享多模态网关。"""

from dataclasses import dataclass, field

from app.core.config import Settings, get_settings
from app.providers.base import (
    ASRProvider,
    LLMProvider,
    OCRProvider,
    OmniProvider,
    TTSProvider,
    VLMProvider,
)
from app.providers.edge_tts_provider import EdgeTTSProvider
from app.providers.gateway import MultimodalGateway
from app.providers.mock import (
    MockASRProvider,
    MockLLMProvider,
    MockOCRProvider,
    MockOmniProvider,
    MockTTSProvider,
    MockVLMProvider,
)
from app.providers.qwen_tts_provider import QwenTTSProvider, resolve_dashscope_tts_url
from app.providers.real import (
    OpenAICompatASRProvider,
    OpenAICompatClient,
    OpenAICompatLLMProvider,
    OpenAICompatOCRProvider,
    OpenAICompatOmniProvider,
    OpenAICompatVLMProvider,
    RapidOCRProvider,
    VLMBackedOCRProvider,
)

_ALLOWED_PROVIDERS: dict[str, set[str]] = {
    "llm": {"mock", "openai_compat", "gateway", "auto"},
    "vlm": {"mock", "openai_compat", "gateway", "auto"},
    "asr": {"mock", "openai_compat", "gateway", "auto"},
    "ocr": {"mock", "rapidocr", "vlm", "openai_compat", "gateway", "auto"},
    "omni": {"mock", "openai_compat", "gateway", "auto"},
    "tts": {"mock", "edge_tts", "qwen_tts"},
}


@dataclass(frozen=True, slots=True)
class Providers:
    """业务层可使用的模型能力集合。"""

    llm: LLMProvider
    vlm: VLMProvider
    asr: ASRProvider
    tts: TTSProvider
    ocr: OCRProvider
    omni: OmniProvider
    resolved_types: dict[str, str] = field(default_factory=dict)

    async def close(self) -> None:
        """去重关闭底层多模态网关与连接池。"""
        gateways: dict[int, MultimodalGateway] = {}
        fallback_clients: dict[int, OpenAICompatClient] = {}
        for provider in (self.llm, self.vlm, self.asr, self.ocr, self.omni):
            gateway = getattr(provider, "gateway", None)
            if isinstance(gateway, MultimodalGateway):
                gateways[id(gateway)] = gateway
            elif isinstance(provider, OpenAICompatClient):
                fallback_clients[id(provider)] = provider
        for gateway in gateways.values():
            await gateway.close()
        for client in fallback_clients.values():
            await client.close()
        tts_close = getattr(self.tts, "close", None)
        if callable(tts_close):
            await tts_close()


def _resolve_kind(settings: Settings, capability: str) -> str:
    raw = getattr(settings, f"{capability}_provider").strip()
    allowed = _ALLOWED_PROVIDERS[capability]
    if raw not in allowed:
        options = " / ".join(sorted(allowed))
        raise ValueError(f"{capability.upper()}_PROVIDER 仅支持 {options}")
    if capability == "tts":
        return raw
    if raw == "gateway" or (
        settings.multimodal_gateway_enabled
        and (raw == "auto" or f"{capability}_provider" not in settings.model_fields_set)
    ):
        return "gateway"
    if raw == "auto":
        return "mock"
    return raw


def _gateway_credentials(settings: Settings, capability: str) -> tuple[str, str, str]:
    key = settings.multimodal_gateway_api_key.get_secret_value().strip()
    base_url = settings.multimodal_gateway_base_url.strip()
    cap_model_field = f"{capability}_model"
    # Settings.asr_model 默认值为 "whisper-1"，仅在用户显式设置时覆盖网关默认模型。
    if capability == "asr" and cap_model_field not in settings.model_fields_set:
        cap_model = ""
    else:
        cap_model = getattr(settings, cap_model_field, "").strip()
    model = cap_model or settings.multimodal_gateway_model.strip()
    if not key or key == "your_multimodal_gateway_api_key_here":
        raise ValueError("请配置 MULTIMODAL_GATEWAY_API_KEY")
    if not base_url:
        raise ValueError("请配置 MULTIMODAL_GATEWAY_BASE_URL")
    if not model:
        raise ValueError(f"请配置 {capability.upper()}_MODEL 或 MULTIMODAL_GATEWAY_MODEL")
    return base_url, key, model


def _compat_credentials(settings: Settings, capability: str) -> tuple[str, str, str]:
    prefix = capability.upper()
    key = getattr(settings, f"{capability}_api_key").get_secret_value().strip()
    base_url = getattr(settings, f"{capability}_base_url").strip()
    model = getattr(settings, f"{capability}_model").strip()
    if not key or key == f"your_{capability}_api_key_here":
        raise ValueError(f"请配置 {prefix}_API_KEY")
    if not base_url or not model:
        raise ValueError(f"请配置 {prefix}_BASE_URL 和 {prefix}_MODEL")
    return base_url, key, model


def get_providers(settings: Settings | None = None) -> Providers:
    """按配置构建并池化多模态适配器。"""
    settings = settings if settings is not None else get_settings()
    resolved = {
        cap: _resolve_kind(settings, cap)
        for cap in ("llm", "vlm", "asr", "tts", "ocr", "omni")
    }
    use_omni = settings.pipeline_mode == "omni" and resolved["omni"] in {
        "gateway",
        "openai_compat",
    }

    # 先校验全部所需凭据，避免后续能力校验失败时留下未关闭的连接池。
    specs: dict[str, tuple[str, str, str, str]] = {}
    for cap in ("omni", "llm", "vlm", "asr", "ocr"):
        if use_omni and cap in {"llm", "vlm"}:
            continue
        kind = resolved[cap]
        if kind == "gateway":
            base_url, key, model = _gateway_credentials(settings, cap)
            default_model = settings.multimodal_gateway_model.strip() or model
            specs[cap] = (base_url, key, model, default_model)
        elif kind == "openai_compat":
            base_url, key, model = _compat_credentials(settings, cap)
            specs[cap] = (base_url, key, model, model)

    timeout = settings.multimodal_gateway_timeout_seconds
    pool: dict[tuple[str, str, float], MultimodalGateway] = {}

    def borrow_gateway(capability: str) -> tuple[MultimodalGateway, str]:
        base_url, key, model, default_model = specs[capability]
        pool_key = (base_url, key, timeout)
        gateway = pool.get(pool_key)
        if gateway is None:
            gateway = MultimodalGateway(
                api_key=key,
                base_url=base_url,
                default_model=default_model,
                timeout=timeout,
                max_audio_mb=settings.multimodal_gateway_max_audio_mb,
            )
            pool[pool_key] = gateway
        return gateway, model

    omni_kind = resolved["omni"]
    if omni_kind in {"gateway", "openai_compat"}:
        omni_gw, omni_model = borrow_gateway("omni")
        omni: OmniProvider = OpenAICompatOmniProvider(
            settings, gateway=omni_gw, capability="omni", model_override=omni_model,
        )
    else:
        omni = MockOmniProvider()

    if use_omni:
        llm: LLMProvider = omni
        vlm: VLMProvider = omni
        resolved["llm"] = omni_kind
        resolved["vlm"] = omni_kind
    else:
        llm_kind = resolved["llm"]
        if llm_kind in {"gateway", "openai_compat"}:
            llm_gw, llm_model = borrow_gateway("llm")
            llm = OpenAICompatLLMProvider(
                settings, gateway=llm_gw, capability="llm", model_override=llm_model,
            )
        else:
            llm = MockLLMProvider()

        vlm_kind = resolved["vlm"]
        if vlm_kind in {"gateway", "openai_compat"}:
            vlm_gw, vlm_model = borrow_gateway("vlm")
            vlm = OpenAICompatVLMProvider(
                settings, gateway=vlm_gw, capability="vlm", model_override=vlm_model,
            )
        else:
            vlm = MockVLMProvider()

    asr_kind = resolved["asr"]
    if asr_kind in {"gateway", "openai_compat"}:
        asr_gw, asr_model = borrow_gateway("asr")
        asr_mode = settings.multimodal_gateway_asr_mode if asr_kind == "gateway" else "whisper"
        asr: ASRProvider = OpenAICompatASRProvider(
            settings,
            gateway=asr_gw,
            capability="asr",
            asr_mode=asr_mode,
            model_override=asr_model,
        )
    else:
        asr = MockASRProvider()

    tts: TTSProvider
    if resolved["tts"] == "qwen_tts":
        tts_key = (
            settings.tts_api_key.get_secret_value().strip()
            or settings.multimodal_gateway_api_key.get_secret_value().strip()
        )
        if not tts_key or tts_key.startswith("your_"):
            raise ValueError("请配置 TTS_API_KEY 或 MULTIMODAL_GATEWAY_API_KEY 以启用 Qwen3-TTS")
        tts = QwenTTSProvider(
            api_key=tts_key,
            voice=settings.tts_voice or "Ethan",
            model=settings.tts_model or "qwen3-tts-flash",
            endpoint_url=resolve_dashscope_tts_url(
                settings.tts_base_url,
                settings.multimodal_gateway_base_url,
            ),
        )
    elif resolved["tts"] == "edge_tts":
        tts = EdgeTTSProvider(settings.tts_voice)
    else:
        tts = MockTTSProvider()

    ocr_kind = resolved["ocr"]
    if ocr_kind in {"gateway", "openai_compat"}:
        ocr_gw, ocr_model = borrow_gateway("ocr")
        ocr: OCRProvider = OpenAICompatOCRProvider(
            settings, gateway=ocr_gw, capability="ocr", model_override=ocr_model,
        )
    elif ocr_kind == "vlm":
        ocr = VLMBackedOCRProvider(vlm)
    elif ocr_kind == "rapidocr":
        ocr = RapidOCRProvider()
    else:
        ocr = MockOCRProvider()

    return Providers(
        llm=llm,
        vlm=vlm,
        asr=asr,
        tts=tts,
        ocr=ocr,
        omni=omni,
        resolved_types=resolved,
    )
