from __future__ import annotations

import secrets
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Mr4 Mart OS"
    store_name: str = "Mr 4 Food Mart"
    store_address: str = "200 W Harwood Rd, Euless, TX 76039"
    retailer_id: str = "152349"
    store_code: str = "AB123"
    timezone: str = "America/Chicago"
    business_day_cutoff_hour: int = 4

    host: str = "0.0.0.0"
    port: int = 8000
    cors_origins: list[str] = []

    data_dir: str = "./data"
    db_path: str = ""
    media_dir: str = ""
    backup_dir: str = ""
    backup_keep_days: int = 30

    # Security
    jwt_secret: str = ""
    jwt_expire_hours: int = 12
    jwt_remember_days: int = 30
    cookie_secure: bool = False  # Set true behind HTTPS proxy (Tailscale / Cloudflare)
    setup_token: str = ""        # Required for first-time /setup-owner unless allow_open_setup=True
    allow_open_setup: bool = False
    auth_max_attempts: int = 5
    auth_lockout_seconds: int = 300

    # Upload safety limits
    max_upload_bytes: int = 12 * 1024 * 1024  # 12 MB per image
    max_files_per_upload: int = 5
    max_daily_uploads: int = 60

    # Ollama Local AI
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "glm-ocr"               # Dedicated OCR vision model (~1.8 GB, OmniDocBench #1)
    ollama_json_model: str = "qwen2.5-coder:7b" # Fast text->JSON structurer (Stage 2)
    ollama_fallback_model: str = "qwen3-vl:8b"
    ollama_num_ctx: int = 6144
    ollama_timeout_seconds: int = 180
    ollama_keep_alive: str = "10m"

    tx_lottery_lookup_enabled: bool = True
    tx_lottery_base_url: str = "https://www.texaslottery.com"

    def model_post_init(self, __context) -> None:
        # Reject insecure placeholder secret by replacing with fresh CSPRNG secret in memory
        if not self.jwt_secret or self.jwt_secret.startswith("change-me"):
            self.jwt_secret = secrets.token_hex(32)

    @property
    def resolved_data_dir(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()

    @property
    def resolved_db_path(self) -> Path:
        return Path(self.db_path).expanduser().resolve() if self.db_path else self.resolved_data_dir / "mr4_mart.db"

    @property
    def resolved_media_dir(self) -> Path:
        return Path(self.media_dir).expanduser().resolve() if self.media_dir else self.resolved_data_dir / "media"

    @property
    def resolved_backup_dir(self) -> Path:
        return Path(self.backup_dir).expanduser().resolve() if self.backup_dir else self.resolved_data_dir / "backups"

    def ensure_dirs(self) -> None:
        self.resolved_data_dir.mkdir(parents=True, exist_ok=True)
        self.resolved_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.resolved_media_dir.mkdir(parents=True, exist_ok=True)
        self.resolved_backup_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
