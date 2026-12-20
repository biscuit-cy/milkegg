"""验证 R3 统一多模态网关、模块化替换与 GPT-6.3 Astra 请求构造。"""

import ast
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from wave import open as open_wave

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.providers import get_providers
from app.providers.gateway import MultimodalGateway
from app.providers.real import (
    OpenAICompatASRProvider,
    OpenAICompatLLMProvider,
    OpenAICompatOCRProvider,
    OpenAICompatOmniProvider,
    OpenAICompatVLMProvider,
    RapidOCRProvider,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = Path(__file__).resolve().parents[1] / "app" / "services"
TEST_GATEWAY_KEY = "sk-test-astra-000000"
TEST_OVERRIDE_KEY = "sk-test-override-000000"


def _clear_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理环境变量中可能影响测试隔离的配置项。"""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def _gateway_of(provider: Any) -> Any:
    """读取适配器内部绑定的网关实例。"""
    return getattr(provider, "gateway", None) or getattr(provider, "_gateway", None)


def _client_of(gateway: Any) -> Any:
    """读取网关封装的底层客户端实例。"""
    return getattr(gateway, "client", None) or getattr(gateway, "_client", None)


def _make_wav_bytes(duration_frames: int = 8000) -> bytes:
    """生成最小可用单声道 WAV 音频字节流。"""
    from io import BytesIO

    buf = BytesIO()
    with open_wave(buf, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(duration_frames * 2))
    return buf.getvalue()


def _make_png_bytes() -> bytes:
    """生成最小可用 PNG 图像字节流。"""
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (64, 48), (240, 240, 240)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeAsyncOpenAI:
    """记录请求参数并返回可控响应的模拟 AsyncOpenAI 客户端。"""

    def __init__(
        self,
        chat_contents: list[str] | None = None,
        whisper_segments: list[dict[str, Any]] | None = None,
    ) -> None:
        self.chat_calls: list[dict[str, Any]] = []
        self.audio_calls: list[dict[str, Any]] = []
        self.closed = False
        self._chat_queue = list(chat_contents or [])
        self._whisper_segments = whisper_segments or [
            {"start": 0.0, "end": 1.8, "text": "示例微积分导数定义"},
        ]
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._chat_create),
        )
        self.audio = SimpleNamespace(
            transcriptions=SimpleNamespace(create=self._audio_create),
        )

    async def _chat_create(self, **kwargs: Any) -> Any:
        self.chat_calls.append(kwargs)
        content = self._chat_queue.pop(0) if self._chat_queue else "ok"
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        )

    async def _audio_create(self, **kwargs: Any) -> Any:
        self.audio_calls.append(kwargs)
        return SimpleNamespace(segments=self._whisper_segments)

    async def close(self) -> None:
        self.closed = True


def _build_gateway_with_fake_client(
    fake_client: _FakeAsyncOpenAI,
    model: str = "gpt-6.3-astra",
) -> MultimodalGateway:
    """使用参数检查兼容构造 MultimodalGateway 并注入模拟客户端。"""
    import inspect

    sig = inspect.signature(MultimodalGateway)
    kwargs: dict[str, Any] = {"client": fake_client}
    if "base_url" in sig.parameters:
        kwargs["base_url"] = "https://astra.example.invalid/v1"
    if "api_key" in sig.parameters:
        kwargs["api_key"] = TEST_GATEWAY_KEY
    if "model" in sig.parameters:
        kwargs["model"] = model
    elif "default_model" in sig.parameters:
        kwargs["default_model"] = model
    if "timeout" in sig.parameters:
        kwargs["timeout"] = 30.0
    elif "timeout_seconds" in sig.parameters:
        kwargs["timeout_seconds"] = 30.0
    if "settings" in sig.parameters:
        kwargs["settings"] = Settings(
            _env_file=None,
            multimodal_gateway_enabled=True,
            multimodal_gateway_base_url="https://astra.example.invalid/v1",
            multimodal_gateway_api_key=TEST_GATEWAY_KEY,
            multimodal_gateway_model=model,
        )
    return MultimodalGateway(**kwargs)


@pytest.mark.parametrize("provider_value", ["auto", "gateway"])
async def test_unified_gateway_shares_single_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider_value: str,
) -> None:
    """开启统一网关后，LLM/VLM/OCR/ASR 共用同一网关与底层客户端实例。"""
    _clear_settings_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key=TEST_GATEWAY_KEY,
        multimodal_gateway_model="gpt-6.3-astra",
        llm_provider=provider_value,
        vlm_provider=provider_value,
        asr_provider=provider_value,
        ocr_provider=provider_value,
        omni_provider=provider_value,
    )
    providers = get_providers(settings)
    try:
        assert isinstance(providers.llm, OpenAICompatLLMProvider)
        assert isinstance(providers.vlm, OpenAICompatVLMProvider)
        assert isinstance(providers.ocr, OpenAICompatOCRProvider)
        assert isinstance(providers.asr, OpenAICompatASRProvider)
        assert isinstance(providers.omni, OpenAICompatOmniProvider)

        for cap in ("llm", "vlm", "ocr", "asr", "omni"):
            assert providers.resolved_types[cap] == "gateway"

        gw_llm = _gateway_of(providers.llm)
        gw_vlm = _gateway_of(providers.vlm)
        gw_ocr = _gateway_of(providers.ocr)
        gw_asr = _gateway_of(providers.asr)
        gw_omni = _gateway_of(providers.omni)
        assert gw_llm is not None
        assert gw_llm is gw_vlm is gw_ocr is gw_asr is gw_omni

        client = _client_of(gw_llm)
        assert client is not None
        assert client is _client_of(gw_vlm) is _client_of(gw_ocr) is _client_of(gw_asr)
    finally:
        await providers.close()


async def test_gateway_disabled_auto_falls_back_to_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    """未开启统一网关时，auto 模式安全回退到离线 mock。"""
    _clear_settings_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        multimodal_gateway_enabled=False,
        llm_provider="auto",
        vlm_provider="auto",
        asr_provider="auto",
        ocr_provider="auto",
        omni_provider="auto",
    )
    providers = get_providers(settings)
    try:
        for cap in ("llm", "vlm", "asr", "ocr", "omni"):
            assert providers.resolved_types[cap] == "mock"
            assert type(getattr(providers, cap)).__name__.startswith("Mock")
    finally:
        await providers.close()


async def test_modular_capability_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单模块覆盖仅替换指定能力，其余模块保持共享统一网关。"""
    _clear_settings_env(monkeypatch)
    base_settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key=TEST_GATEWAY_KEY,
        multimodal_gateway_model="gpt-6.3-astra",
        llm_provider="auto",
        vlm_provider="auto",
        ocr_provider="auto",
        asr_provider="openai_compat",
        asr_base_url="https://asr.example.invalid/v1",
        asr_api_key=TEST_OVERRIDE_KEY,
        asr_model="whisper-custom",
    )
    providers = get_providers(base_settings)
    try:
        assert providers.resolved_types["asr"] == "openai_compat"
        assert providers.resolved_types["llm"] == "gateway"
        assert providers.resolved_types["vlm"] == "gateway"
        assert providers.resolved_types["ocr"] == "gateway"

        shared_gw = _gateway_of(providers.llm)
        assert shared_gw is _gateway_of(providers.vlm) is _gateway_of(providers.ocr)
        assert _gateway_of(providers.asr) is not shared_gw
        assert _client_of(_gateway_of(providers.asr)) is not _client_of(shared_gw)
    finally:
        await providers.close()

    rapid_settings = base_settings.model_copy(
        update={"asr_provider": "auto", "ocr_provider": "rapidocr"},
    )
    rapid_providers = get_providers(rapid_settings)
    try:
        assert isinstance(rapid_providers.ocr, RapidOCRProvider)
        assert rapid_providers.resolved_types["ocr"] == "rapidocr"
        assert _gateway_of(rapid_providers.llm) is _gateway_of(rapid_providers.vlm)
        assert _gateway_of(rapid_providers.llm) is _gateway_of(rapid_providers.asr)
    finally:
        await rapid_providers.close()

    vlm_ocr_settings = base_settings.model_copy(
        update={"asr_provider": "auto", "ocr_provider": "vlm"},
    )
    vlm_ocr_providers = get_providers(vlm_ocr_settings)
    try:
        assert vlm_ocr_providers.resolved_types["ocr"] == "vlm"
        fake = _FakeAsyncOpenAI(chat_contents=["手写板书：链式求导法则"])
        shared_gw = _gateway_of(vlm_ocr_providers.vlm)
        assert shared_gw is not None
        if hasattr(shared_gw, "client"):
            monkeypatch.setattr(shared_gw, "client", fake)
        else:
            monkeypatch.setattr(shared_gw, "_client", fake)
        img_path = tmp_path / "board.png"
        img_path.write_bytes(_make_png_bytes())
        ocr_result = await vlm_ocr_providers.ocr.recognize(img_path)
        assert "链式求导法则" in ocr_result["text"]
        assert ocr_result["confidence"] > 0
        assert len(fake.chat_calls) == 1
    finally:
        await vlm_ocr_providers.close()


async def test_per_capability_model_override_shares_gateway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在共享同一网关连接时，单独覆盖各模块模型名会正确落到对应请求中。"""
    _clear_settings_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        storage_dir=tmp_path / "storage",
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key=TEST_GATEWAY_KEY,
        multimodal_gateway_model="gpt-6.3-astra",
        llm_provider="auto",
        llm_model="gpt-math-specialist",
        vlm_provider="auto",
        vlm_model="gpt-vision-specialist",
        asr_provider="auto",
    )
    providers = get_providers(settings)
    try:
        shared_gw = _gateway_of(providers.llm)
        assert shared_gw is _gateway_of(providers.vlm) is _gateway_of(providers.asr)
        fake = _FakeAsyncOpenAI(
            chat_contents=[
                "函数极限定理说明",
                "板书矩阵特征值",
                json.dumps({"segments": [{"start_ms": 0, "end_ms": 1500, "text": "连续性定理"}]}),
            ],
        )
        if hasattr(shared_gw, "client"):
            monkeypatch.setattr(shared_gw, "client", fake)
        else:
            monkeypatch.setattr(shared_gw, "_client", fake)

        img_path = tmp_path / "slide.png"
        img_path.write_bytes(_make_png_bytes())
        wav_path = tmp_path / "clip.wav"
        wav_path.write_bytes(_make_wav_bytes())

        await providers.llm.generate("讲解极限定义")
        await providers.vlm.describe(img_path, "识别公式")
        await providers.asr.transcribe(wav_path)

        assert [call["model"] for call in fake.chat_calls] == [
            "gpt-math-specialist",
            "gpt-vision-specialist",
            "gpt-6.3-astra",
        ]
    finally:
        await providers.close()


def test_no_direct_model_client_in_business_services() -> None:
    """业务服务层不得直接导入或实例化 OpenAI / httpx 客户端。"""
    forbidden_calls = {"AsyncOpenAI", "OpenAI", "AsyncClient", "Client"}
    forbidden_imports = {"openai", "httpx"}

    for py_file in sorted(SERVICES_DIR.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_imports, (
                        f"{py_file} 不应直接导入 {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_imports, (
                    f"{py_file} 不应直接导入 {node.module}"
                )
            elif isinstance(node, ast.Call):
                name = ""
                if isinstance(node.func, ast.Name):
                    name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                assert name not in forbidden_calls, f"{py_file} 不应直接实例化 {name}"


def test_dotenv_astra_config_and_health_no_secret_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """从 .env 解析 GPT-6.3 Astra 配置且 /health 与 .env.example 不泄露真实密钥。"""
    _clear_settings_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join([
            "MULTIMODAL_GATEWAY_ENABLED=true",
            "MULTIMODAL_GATEWAY_BASE_URL=https://astra.example.invalid/v1",
            f"MULTIMODAL_GATEWAY_API_KEY={TEST_GATEWAY_KEY}",
            "MULTIMODAL_GATEWAY_MODEL=gpt-6.3-astra",
            "MULTIMODAL_GATEWAY_ASR_MODE=chat_audio",
            "LLM_PROVIDER=auto",
            "VLM_PROVIDER=auto",
            "ASR_PROVIDER=auto",
            "OCR_PROVIDER=auto",
        ]),
        encoding="utf-8",
    )
    settings = Settings(_env_file=env_file, storage_dir=tmp_path / "storage")
    assert settings.multimodal_gateway_enabled is True
    assert settings.multimodal_gateway_model == "gpt-6.3-astra"
    assert settings.multimodal_gateway_api_key.get_secret_value() == TEST_GATEWAY_KEY
    assert TEST_GATEWAY_KEY not in repr(settings)

    from app.main import create_app

    with TestClient(create_app(settings)) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert TEST_GATEWAY_KEY not in health.text
        payload = health.json()
        assert payload["status"] == "ok"
        for cap in ("llm", "vlm", "asr", "ocr"):
            assert payload["providers"][cap] == "gateway"

    example_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "MULTIMODAL_GATEWAY_ENABLED",
        "MULTIMODAL_GATEWAY_BASE_URL",
        "MULTIMODAL_GATEWAY_API_KEY",
        "MULTIMODAL_GATEWAY_MODEL=gpt-6.3-astra",
        "MULTIMODAL_GATEWAY_ASR_MODE",
    ):
        assert key in example_text
    assert "sk-" not in example_text


async def test_gateway_request_construction_and_parsers(tmp_path: Path) -> None:
    """校验网关文本、视觉、音频转写（含围栏JSON与格式/体积守卫）及Whisper载荷构造。"""
    img_path = tmp_path / "board.png"
    img_bytes = _make_png_bytes()
    img_path.write_bytes(img_bytes)

    wav_path = tmp_path / "lesson.wav"
    wav_bytes = _make_wav_bytes()
    wav_path.write_bytes(wav_bytes)

    fenced_segments = "```json\n" + json.dumps([
        {"start_ms": 0, "end_ms": 1200, "text": "定积分的换元法"},
    ]) + "\n```"
    wrapped_segments = json.dumps({
        "segments": [
            {
                "start_ms": 1200,
                "end_ms": 2600,
                "text": "注意上下限同步替换",
                "confidence": 0.96,
            },
        ],
    })
    fake = _FakeAsyncOpenAI(
        chat_contents=[
            "极限存在准则讲解",
            "板书公式：\\int_a^b f(x)dx",
            fenced_segments,
            wrapped_segments,
            "not-valid-json",
            "[]",
        ],
    )
    gw = _build_gateway_with_fake_client(fake, model="gpt-6.3-astra")
    try:
        text_reply = await gw.chat_text("请解释夹逼准则", model="gpt-6.3-astra")
        assert text_reply == "极限存在准则讲解"
        assert fake.chat_calls[0]["model"] == "gpt-6.3-astra"

        vision_reply = await gw.chat_vision(img_path, "提取板书", model="gpt-6.3-astra")
        assert "f(x)" in vision_reply
        vision_parts = fake.chat_calls[1]["messages"][0]["content"]
        image_part = next(p for p in vision_parts if p.get("type") == "image_url")
        expected_b64 = base64.b64encode(img_bytes).decode("ascii")
        assert expected_b64 in image_part["image_url"]["url"]

        seg_list = await gw.chat_audio_transcribe(wav_path, model="gpt-6.3-astra", max_audio_mb=5)
        assert len(seg_list) == 1
        assert seg_list[0]["text"] == "定积分的换元法"
        assert seg_list[0]["confidence"] == pytest.approx(0.9)
        audio_parts = fake.chat_calls[2]["messages"][0]["content"]
        audio_part = next(p for p in audio_parts if p.get("type") == "input_audio")
        assert audio_part["input_audio"]["format"] == "wav"
        assert audio_part["input_audio"]["data"] == base64.b64encode(wav_bytes).decode("ascii")

        seg_wrapped = await gw.chat_audio_transcribe(
            wav_path, model="gpt-6.3-astra", max_audio_mb=5,
        )
        assert seg_wrapped[0]["confidence"] == pytest.approx(0.96)
        assert seg_wrapped[0]["end_ms"] == 2600

        with pytest.raises(ValueError):
            await gw.chat_audio_transcribe(wav_path, max_audio_mb=5)
        with pytest.raises(ValueError):
            await gw.chat_audio_transcribe(wav_path, max_audio_mb=5)

        m4a_path = tmp_path / "unsupported.m4a"
        m4a_path.write_bytes(b"fake-m4a-data")
        with pytest.raises(ValueError):
            await gw.chat_audio_transcribe(m4a_path, max_audio_mb=5)

        big_wav = tmp_path / "oversized.wav"
        big_wav.write_bytes(b"\x00" * (2 * 1024 * 1024 + 128))
        with pytest.raises(ValueError):
            await gw.chat_audio_transcribe(big_wav, max_audio_mb=2)

        whisper_res = await gw.whisper_transcribe(wav_path, model="whisper-1", max_audio_mb=25)
        assert whisper_res[0]["text"] == "示例微积分导数定义"
        assert whisper_res[0]["end_ms"] == 1800
        assert fake.audio_calls[0]["response_format"] == "verbose_json"
        assert fake.audio_calls[0]["timestamp_granularities"] == ["segment"]

        with pytest.raises(ValueError):
            await gw.whisper_transcribe(big_wav, max_audio_mb=1)
    finally:
        await gw.close()
    assert fake.closed is True


async def test_ocr_provider_parsing_omni_aliasing_and_unknown_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 OCR 置信度钳位与回退、omni 模式指针复用及未知配置报错。"""
    _clear_settings_env(monkeypatch)
    fake = _FakeAsyncOpenAI(
        chat_contents=[
            json.dumps({"text": "y' = 2x", "confidence": 1.4}),
            "纯文本回退公式 z = x^2 + y^2",
        ],
    )
    gw = _build_gateway_with_fake_client(fake)
    settings = Settings(
        _env_file=None,
        multimodal_gateway_enabled=True,
        multimodal_gateway_base_url="https://astra.example.invalid/v1",
        multimodal_gateway_api_key=TEST_GATEWAY_KEY,
        multimodal_gateway_model="gpt-6.3-astra",
        pipeline_mode="omni",
        omni_provider="gateway",
    )
    ocr = OpenAICompatOCRProvider(settings, gateway=gw)
    img_path = tmp_path / "eq.png"
    img_path.write_bytes(_make_png_bytes())

    res_json = await ocr.recognize(img_path)
    assert res_json == {"text": "y' = 2x", "confidence": 1.0}

    res_plain = await ocr.recognize(img_path)
    assert res_plain["text"] == "纯文本回退公式 z = x^2 + y^2"
    assert res_plain["confidence"] == pytest.approx(0.9)

    omni_providers = get_providers(settings)
    try:
        assert omni_providers.llm is omni_providers.vlm is omni_providers.omni
        assert isinstance(omni_providers.omni, OpenAICompatOmniProvider)
    finally:
        await omni_providers.close()

    with pytest.raises(ValueError):
        get_providers(settings.model_copy(update={"llm_provider": "unknown_vendor"}))


async def test_dashscope_audio_uses_data_uri_prefix(tmp_path: Path) -> None:
    """阿里云百炼兼容端点应以 data URI 形式封装 input_audio.data。"""
    wav_path = tmp_path / "clip.wav"
    wav_bytes = _make_wav_bytes()
    wav_path.write_bytes(wav_bytes)
    fake = _FakeAsyncOpenAI(
        chat_contents=[
            json.dumps({"segments": [{"start_ms": 0, "end_ms": 1000, "text": "反常积分收敛性"}]}),
        ],
    )
    gw = MultimodalGateway(
        api_key=TEST_GATEWAY_KEY,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3.8-omni-flash",
        client=fake,  # type: ignore[arg-type]
    )
    try:
        segs = await gw.chat_audio_transcribe(wav_path, max_audio_mb=5)
        assert segs[0]["text"] == "反常积分收敛性"
        audio_part = next(
            part
            for part in fake.chat_calls[0]["messages"][0]["content"]
            if part.get("type") == "input_audio"
        )
        expected_b64 = base64.b64encode(wav_bytes).decode("ascii")
        assert audio_part["input_audio"]["data"] == f"data:audio/wav;base64,{expected_b64}"
    finally:
        await gw.close()
