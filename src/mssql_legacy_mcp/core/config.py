"""Application settings loaded from environment variables and ``.env``."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ENV_FILE = Path(".env")


class Settings(BaseSettings):
    """Runtime settings for the MCP server.

    Values are read from environment variables first and then from ``.env``.
    """

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    db_config_path: Path = Path("./connections.json")
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8000, ge=1, le=65535)
    max_limit: int = Field(default=1000, ge=1)
    default_login_timeout: int = Field(default=15, ge=1)
    default_query_timeout: int = Field(default=30, ge=1)
    join_batch_size: int = Field(default=500, ge=1)
    report_output_dir: Path = Path("./reports")
    report_max_rows: int = Field(default=0, ge=0)
    log_level: str = "WARNING"
    log_file: Path | None = None


def get_settings() -> Settings:
    """Return a fresh :class:`Settings` instance.

    A new instance is created on every call so that ``.env`` changes can be
    picked up by ``ConnectionManager.reset_all()``.
    """

    return Settings()
