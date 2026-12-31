from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    postgres_user: str
    postgres_password: SecretStr
    postgres_db: str
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5434
    # Credentials come from `ant auth login` (or ANTHROPIC_API_KEY in the
    # environment), read by the SDK itself, so they are not settings here.
    vision_model: str = "claude-haiku-5-5"
    agent_model: str = "claude-haiku-5-5"
    # Price of vision_model per million tokens (Claude Haiku 5.5, prompts up to
    # 100K tokens); Message Batches cost half. Used for --budget and reports.
    vision_input_usd_per_mtok: float = 0.10
    vision_output_usd_per_mtok: float = 0.50
    photo_root: Path = PROJECT_ROOT / "photos"  # /ingest only reads below here
    # Where home is, for telling trips from everyday photos (app.trips).
    # Optional: without it, home is where photos were taken on the most days.
    home_latitude: float | None = None
    home_longitude: float | None = None
    # Thumbnails are named by photo id, so each database needs its own folder.
    thumb_dir: Path = PROJECT_ROOT / "data" / "thumbs"
    vlog_dir: Path = PROJECT_ROOT / "data" / "vlogs"   # finished videos, named <database>-<id>.mp4
    music_dir: Path = PROJECT_ROOT / "data" / "music"  # background music the app may use
    # Azure AI Document Intelligence for reading text in photos. Optional: when
    # unset, Claude reads the text instead (see app/ocr.py).
    azure_docintel_endpoint: str | None = None
    azure_docintel_key: SecretStr | None = None
    # Where other agents reach this backend; goes into the A2A agent card.
    public_url: str = "http://127.0.0.1:8010"

    @field_validator("photo_root", "thumb_dir", "vlog_dir", "music_dir")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        value = value.expanduser()  # PHOTO_ROOT=~/Pictures/照片庫 in .env
        return value if value.is_absolute() else PROJECT_ROOT / value


settings = Settings()
