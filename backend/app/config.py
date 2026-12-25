import os
from typing import List, Union
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application Settings for Kannada Heritage AI Backend.
    Loads configurations from environment variables or .env file.
    """
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    APP_NAME: str = "Kannada Heritage AI - Epigraphy Backend"
    APP_VERSION: str = "1.0.0"
    APP_ENV: str = "development"
    DEBUG: bool = True
    PORT: int = 8000
    HOST: str = "0.0.0.0"

    # CORS origins list
    CORS_ORIGINS: Union[List[str], str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000"
    ]

    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "text"

    DATA_DIR: str = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
    UPLOAD_DIR: str = os.path.join(os.path.dirname(os.path.dirname(__file__)), "uploads")
    STORAGE_UPLOADS_DIR: str = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage", "uploads")
    STORAGE_JOBS_DIR: str = os.path.join(os.path.dirname(os.path.dirname(__file__)), "storage", "jobs")

    INFERENCE_DEVICE: str = "cpu"
    MOCK_INFERENCE: bool = False
    ADAPTER_MODE: str = "mock"  # "mock" or "local"
    TRANSLATION_ENGINE: str = "hybrid"  # "hybrid", "morphological", "vector", or "neural"
    JOB_CONCURRENCY: int = 1    # Single-worker asyncio queue by default (GPU jobs must not run concurrently)
    JOB_TTL_SECONDS: int = 3600 # 1 hour in-memory retention before eviction
    RATE_LIMIT_ANALYZE_PER_MINUTE: int = 60  # Maximum analysis uploads allowed per minute per IP
    UPLOAD_RETENTION_DAYS: int = 7           # Automatic deletion retention period for raw uploads

    @field_validator("TRANSLATION_ENGINE")
    @classmethod
    def validate_translation_engine(cls, v: str) -> str:
        allowed = {"hybrid", "morphological", "vector", "neural"}
        normalized = (v or "hybrid").strip().lower()
        if normalized not in allowed:
            raise ValueError(f"TRANSLATION_ENGINE must be one of {sorted(allowed)}, got '{v}'")
        return normalized


    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str):
            return [i.strip() for i in v.split(",") if i.strip()]
        return v


settings = Settings()
