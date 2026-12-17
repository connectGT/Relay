"""Application configuration for Relay (Hybrid Privacy Router + Reversible Agent)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4o-mini",
    "ollama": "qwen2.5:7b",
    "demo": "local-rule-engine",
}


@dataclass(slots=True)
class Settings:
    """Runtime settings for Relay's local/cloud router and SQLite store."""

    cloud_provider: str
    cloud_model: str
    cloud_api_key: str
    cloud_base_url: str
    local_provider: str
    local_model: str
    ollama_base_url: str
    routing_mode: str  # auto | local | cloud
    db_path: Path
    max_tool_iterations: int = 5

    @property
    def has_cloud_credentials(self) -> bool:
        if self.cloud_provider in ("gemini", "openai"):
            return bool(self.cloud_api_key)
        return False

    @classmethod
    def from_env(
        cls,
        provider: str | None = None,
        model: str | None = None,
        db_path: str | Path | None = None,
        routing_mode: str | None = None,
    ) -> "Settings":
        """Load local and cloud settings from environment/.env with optional overrides."""
        explicit_provider = (provider or os.getenv("LLM_PROVIDER", "")).strip().lower()
        mode = (routing_mode or os.getenv("ROUTING_MODE", "auto")).strip().lower()
        if mode not in ("auto", "local", "cloud"):
            mode = "auto"

        # Determine cloud target
        gemini_key = os.getenv("GEMINI_API_KEY") or ""
        openai_key = os.getenv("OPENAI_API_KEY") or ""

        if explicit_provider in ("gemini", "openai"):
            cloud_provider = explicit_provider
        elif openai_key and not gemini_key:
            cloud_provider = "openai"
        else:
            cloud_provider = "gemini"

        if cloud_provider == "gemini":
            cloud_api_key = gemini_key or os.getenv("LLM_API_KEY") or ""
            cloud_base_url = os.getenv(
                "GEMINI_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta",
            ).rstrip("/")
        else:
            cloud_api_key = openai_key or os.getenv("LLM_API_KEY") or ""
            cloud_base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

        cloud_model = (
            model
            if (model and explicit_provider in ("gemini", "openai"))
            else os.getenv("CLOUD_MODEL") or os.getenv("LLM_MODEL") or DEFAULT_MODELS[cloud_provider]
        ).strip()

        # Determine local target (Ollama when requested/available, or deterministic local engine)
        if explicit_provider == "demo":
            mode = "local"
            local_provider = "demo"
        elif explicit_provider == "ollama":
            mode = "local"
            local_provider = "ollama"
        else:
            local_provider = os.getenv("LOCAL_PROVIDER", "ollama").strip().lower()
            if local_provider not in ("ollama", "demo"):
                local_provider = "demo"

        local_model = (
            model
            if (model and explicit_provider in ("ollama", "demo"))
            else os.getenv("LOCAL_MODEL") or DEFAULT_MODELS[local_provider]
        ).strip()
        ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")

        env_db = os.getenv("ASSISTANT_DB_PATH")
        raw_db = db_path if db_path is not None else (env_db or PROJECT_ROOT / "data" / "assistant.db")
        if str(raw_db) == ":memory:":
            resolved_db = Path(":memory:")
        else:
            resolved_db = Path(raw_db)
            if not resolved_db.is_absolute():
                resolved_db = PROJECT_ROOT / resolved_db

        return cls(
            cloud_provider=cloud_provider,
            cloud_model=cloud_model,
            cloud_api_key=cloud_api_key,
            cloud_base_url=cloud_base_url,
            local_provider=local_provider,
            local_model=local_model,
            ollama_base_url=ollama_base_url,
            routing_mode=mode,
            db_path=resolved_db,
        )
