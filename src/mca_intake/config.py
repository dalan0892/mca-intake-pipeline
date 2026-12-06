"""Application settings, read from the environment and `.env`."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DATABASE_URL = "postgresql+psycopg://mca:mca@localhost:5432/mca_intake"


class Settings(BaseSettings):
    """Every setting has an environment variable of the same name in upper case."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = DEFAULT_DATABASE_URL
    log_level: str = "INFO"

    # External services; empty until the code that uses them is configured.
    anthropic_api_key: SecretStr | None = None
    hubspot_access_token: SecretStr | None = None
    google_credentials_file: str = "credentials.json"
    google_token_file: str = "token.json"
    drive_root_folder_id: str = ""
    sheets_spreadsheet_id: str = ""


@lru_cache
def get_settings() -> Settings:
    """Settings are read once per process."""
    return Settings()
