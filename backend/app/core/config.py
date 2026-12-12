"""Validated application settings for Evidence OS.

All model names, database URLs, and security settings come from environment / configuration.
Rejects any Ollama cloud configuration or cloud-tagged model names at startup.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def is_cloud_model_tag(model_name: str) -> bool:
    lower = model_name.strip().lower()
    if not lower:
        return False
    return (
        lower.endswith(":cloud")
        or lower.endswith("-cloud")
        or ":cloud-" in lower
        or "/cloud:" in lower
        or lower.startswith("cloud/")
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Environment
    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = "Evidence OS"
    app_base_url: str = "http://localhost:8080"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"
    log_document_content: bool = False

    # Database (application pool + isolated read-only analytics pool)
    database_url: str = "postgresql+asyncpg://evidence_app:evidence_app_dev@127.0.0.1:5439/evidence_os"
    analytics_database_url: str = "postgresql+asyncpg://analytics_reader:analytics_reader_dev@127.0.0.1:5439/evidence_os"
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Local Ollama inference (cloud strictly disabled)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_no_cloud: bool = True
    ollama_keep_alive: str = "15m"
    ollama_num_parallel: int = 2
    ollama_max_loaded_models: int = 3
    ollama_timeout_seconds: float = 120.0
    ollama_rerank_timeout_seconds: float = 15.0
    ollama_max_concurrent_per_model: int = 2
    ollama_max_queue_depth: int = 16
    ollama_prewarm_on_startup: bool = False

    # Model roles (all configurable, cloud tags rejected)
    default_chat_model: str = "gemma4:e2b"
    default_verifier_model: str = "qwen3.5:4b"
    default_embedding_model: str = "qwen3-embedding:0.6b"
    default_embedding_dim: int = 1024
    default_reranker_model: str = "hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0"
    default_ocr_model: str = "gemma4:e2b"
    default_sql_model: str = "gemma4:e2b"
    default_num_ctx: int = 4096
    default_max_output_tokens: int = 360

    # Security & Sessions
    session_secret: str = Field(default="dev-only-change-in-production-32-bytes-minimum")
    session_cookie_name: str = "evidence_session"
    csrf_cookie_name: str = "evidence_csrf"
    session_ttl_hours: int = 24
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080"
    login_rate_limit_attempts: int = 10
    login_rate_limit_window_seconds: int = 300

    # File uploads & storage (outside web root)
    storage_dir: str = "./data/uploads"
    max_upload_bytes: int = 50 * 1024 * 1024  # 50 MiB
    max_pdf_pages: int = 500
    max_decompressed_bytes: int = 200 * 1024 * 1024  # 200 MiB zip-bomb guard
    parser_timeout_seconds: int = 60
    parser_memory_limit_mb: int = 1024

    # Retrieval & RAG parameters
    rrf_k: int = 60
    bm25_top_k: int = 40
    vector_top_k: int = 40
    rerank_top_k: int = 8
    final_evidence_k: int = 4
    hnsw_ef_search: int = 128
    sufficiency_min_score: float = 0.25
    evidence_token_budget: int = 1100
    history_token_budget: int = 1200

    # NL-to-SQL security limits
    analytics_max_rows: int = 500
    analytics_max_bytes: int = 1024 * 1024
    analytics_max_explain_cost: float = 50000.0
    analytics_statement_timeout_ms: int = 5000
    analytics_lock_timeout_ms: int = 1000
    analytics_idle_tx_timeout_ms: int = 10000

    # Job worker
    worker_poll_interval_seconds: float = 1.0
    job_heartbeat_seconds: int = 15
    job_stale_seconds: int = 120
    job_max_attempts: int = 3

    # OpenTelemetry
    otel_enabled: bool = True
    otel_service_name: str = "evidence-os-api"

    @field_validator(
        "default_chat_model",
        "default_verifier_model",
        "default_embedding_model",
        "default_reranker_model",
        "default_ocr_model",
        "default_sql_model",
    )
    @classmethod
    def reject_cloud_models(cls, v: str) -> str:
        if is_cloud_model_tag(v):
            raise ValueError(f"Cloud-tagged Ollama model '{v}' is forbidden; local models only.")
        return v

    @model_validator(mode="after")
    def enforce_local_only_and_security(self) -> Settings:
        if not self.ollama_no_cloud:
            raise ValueError("OLLAMA_NO_CLOUD must be enabled (true/1). Ollama cloud features are forbidden.")
        if self.app_env == "production" and "dev-only" in self.session_secret:
            raise ValueError("SESSION_SECRET must be set to a strong random value in production.")
        if self.default_chat_model == self.default_verifier_model and self.app_env != "test":
            # Allowed to warn/configure, but enforce distinct default models
            raise ValueError("default_verifier_model must differ from default_chat_model for independent verification.")
        return self

    @property
    def storage_path(self) -> Path:
        p = Path(self.storage_dir).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
