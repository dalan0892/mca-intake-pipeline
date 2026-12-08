"""Application settings, read from the environment and `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Final, Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DATABASE_URL = "postgresql+psycopg://mca:mca@localhost:5432/mca_intake"

API_KEY_MIN_LENGTH: Final = 32
"""The shortest API key a role accepts; `make keys` generates 43 characters."""

API_KEY_MAX_LENGTH: Final = 993
"""The longest API key a role accepts: `Bearer <key>` fits the API's 1000-character header limit."""

BLOB_MAX_BYTES: Final = 25 * 1024 * 1024
"""The largest file (a raw email or an attachment) the API stores: 25 MiB."""

API_KEY_FIELDS: Final = ("api_key_filter", "api_key_agent", "api_key_human")
"""The settings that hold the API key of each role."""


class Settings(BaseSettings):
    """Every setting has an environment variable of the same name in upper case."""

    # A settings error never shows the input, which holds keys and the database URL.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    database_url: str = DEFAULT_DATABASE_URL
    log_level: str = "INFO"

    # Raw emails and attachments, stored once each under `ab/cd/<sha256>`.
    blob_dir: Path = Path("data/blobs")
    blob_max_bytes: int = BLOB_MAX_BYTES

    # API keys, one per role; an empty or missing key means that role cannot call the API.
    api_key_filter: SecretStr | None = None
    api_key_agent: SecretStr | None = None
    api_key_human: SecretStr | None = None

    # External services; empty until the code that uses them is configured.
    anthropic_api_key: SecretStr | None = None
    hubspot_access_token: SecretStr | None = None
    google_credentials_file: str = "credentials.json"
    google_token_file: str = "token.json"
    drive_root_folder_id: str = ""
    sheets_spreadsheet_id: str = ""

    @field_validator(*API_KEY_FIELDS, mode="before")
    @classmethod
    def _empty_key_is_unset(cls, value: object) -> object:
        if value == "" or (isinstance(value, SecretStr) and not value.get_secret_value()):
            return None
        return value

    @field_validator(*API_KEY_FIELDS)
    @classmethod
    def _key_is_long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < API_KEY_MIN_LENGTH:
            raise ValueError(f"an API key needs at least {API_KEY_MIN_LENGTH} characters")
        if value is not None and len(value.get_secret_value()) > API_KEY_MAX_LENGTH:
            raise ValueError(f"an API key has at most {API_KEY_MAX_LENGTH} characters")
        if value is not None and any(char.isspace() for char in value.get_secret_value()):
            raise ValueError("an API key has no whitespace")
        return value

    @model_validator(mode="after")
    def _keys_are_distinct(self) -> Self:
        keys = [key.get_secret_value() for key in self._configured_keys()]
        if len(set(keys)) != len(keys):
            raise ValueError("two roles have the same API key")
        return self

    def _configured_keys(self) -> list[SecretStr]:
        keys = (self.api_key_filter, self.api_key_agent, self.api_key_human)
        return [key for key in keys if key is not None]


@lru_cache
def get_settings() -> Settings:
    """Settings are read once per process."""
    return Settings()
