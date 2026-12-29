"""Environment-backed settings for local AI and selectable SQLite/Supabase storage."""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Choose exactly one persistence target: local SQLite or Supabase Free Cloud.
    # No automatic fallback is performed when Supabase is selected.
    storage_backend: str = "supabase"  # supabase | sqlite (explicit local-only mode)
    supabase_url: str = ""
    supabase_service_role_key: str = ""
    sqlite_path: str = "./data/voice_agent.sqlite3"

    default_country_code: str = "IN"
    default_timezone: str = "Asia/Kolkata"

    ollama_base_url: str = "http://localhost:11434"
    llm_model: str = "qwen2.5:3b"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 400
    llm_timeout_seconds: float = 60.0
    llm_max_tool_iterations: int = 5

    stt_model_size: str = "small.en"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"

    tts_engine: str = "piper"
    piper_model_path: str = "./models/tts/en_US-lessac-medium.onnx"
    piper_config_path: str = "./models/tts/en_US-lessac-medium.onnx.json"
    kokoro_voice: str = "af_heart"

    vad_aggressiveness: int = 2
    vad_model: str = "silero"


    app_env: str = "development"
    log_level: str = "INFO"
    kb_dir: str = "./knowledge_base"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
