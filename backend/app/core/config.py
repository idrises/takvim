from pathlib import Path

from pydantic_settings import BaseSettings

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    app_name: str = "DocQA"
    api_v1_prefix: str = ""
    database_url: str = f"sqlite:///{(_PROJECT_ROOT / 'app.db').as_posix()}"
    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 60 * 24
    admin_email: str = "admin@example.com"
    admin_password: str = "admin123"
    docs_root: str = "./data/docs"
    incoming_root: str = "./data/incoming"
    use_qdrant: bool = False
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "doc_chunks"
    cors_origins: str = ""
    google_calendar_service_account_json_path: str = ""
    google_calendar_default_calendar_id: str = ""
    google_calendar_timezone: str = "Europe/Istanbul"
    google_calendar_auto_sync_enabled: bool = True
    google_calendar_auto_sync_interval_seconds: int = 10
    google_calendar_auto_sync_start_date: str = "2011-01-01"
    google_calendar_auto_sync_days_forward: int = 365
    # If False, local changes never write back to Google Calendar.
    google_calendar_local_writes_enabled: bool = False


settings = Settings()
