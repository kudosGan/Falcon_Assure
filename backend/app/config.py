"""All settings come from the environment or the .env file at the repository root."""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    product_name: str = "Falcon Assure"
    academy_url: str = "http://localhost:4321"  # the Academy (tutorial site)
    deployment_mode: str = "multi"  # "single" or "multi"
    demo_mode: bool = False

    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "falcon"
    owner_db_password: str = ""
    app_db_password: str = ""

    app_origin: str = "http://localhost:5173"
    cookie_secure: bool = False
    session_hours: int = 12

    upload_dir: str = str(ROOT / "uploads")
    max_upload_mb: int = 10

    redis_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 1025
    mail_from: str = "no-reply@falcon.example"

    ai_model: str = "claude-sonnet-5-6"
    anthropic_api_key: str = ""
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1"

    stripe_secret_key: str = ""
    stripe_price_id: str = ""
    stripe_webhook_secret: str = ""

    def _url(self, user: str, password: str) -> str:
        return f"postgresql+psycopg://{user}:{password}@{self.db_host}:{self.db_port}/{self.db_name}"

    @property
    def owner_database_url(self) -> str:
        return self._url("falcon_owner", self.owner_db_password)

    @property
    def database_url(self) -> str:
        return self._url("falcon_app", self.app_db_password)


settings = Settings()
