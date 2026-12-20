"""加载运行环境与模型配置。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """以环境变量覆盖后端和项目根目录的配置。"""

    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR.parent / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    storage_dir: Path = Path("storage")
    database_url: str | None = Field(default=None, repr=False)
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    pipeline_mode: Literal["layered", "omni"] = "layered"

    multimodal_gateway_enabled: bool = False
    multimodal_gateway_base_url: str = ""
    multimodal_gateway_api_key: SecretStr = SecretStr("")
    multimodal_gateway_model: str = ""
    multimodal_gateway_asr_mode: Literal["chat_audio", "whisper"] = "chat_audio"
    multimodal_gateway_max_audio_mb: int = Field(default=20, ge=1, le=128)
    multimodal_gateway_timeout_seconds: float = Field(default=90.0, gt=0, le=600)

    llm_provider: str = "mock"
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_reasoning_model: str = ""
    vlm_provider: str = "mock"
    vlm_base_url: str = ""
    vlm_api_key: SecretStr = SecretStr("")
    vlm_model: str = ""
    asr_provider: str = "mock"
    asr_api_key: SecretStr = SecretStr("")
    asr_base_url: str = ""
    asr_model: str = "whisper-1"
    asr_local_model: str = "small"
    tts_provider: str = "mock"
    tts_base_url: str = ""
    tts_model: str = "qwen3-tts-flash"
    tts_voice: str = ""
    tts_api_key: SecretStr = SecretStr("")
    ocr_provider: str = "mock"
    ocr_base_url: str = ""
    ocr_api_key: SecretStr = SecretStr("")
    ocr_model: str = ""
    mineru_api_url: str = "http://127.0.0.1:8800"
    omni_provider: str = "mock"
    omni_base_url: str = ""
    omni_api_key: SecretStr = SecretStr("")
    omni_model: str = ""

    enable_sympy_verifier: bool = True
    enable_code_sandbox: bool = True
    code_sandbox_timeout_seconds: float = Field(default=3, gt=0, le=3)
    code_sandbox_max_output_chars: int = Field(default=4000, gt=0, le=4000)
    c_compiler_bin: str = "gcc"
    python_bin: str = "python"

    @property
    def storage_path(self) -> Path:
        """从后端目录解析相对存储路径。"""
        return (BACKEND_DIR / self.storage_dir).resolve()


@lru_cache
def get_settings() -> Settings:
    """取得当前进程的配置。"""
    return Settings()
