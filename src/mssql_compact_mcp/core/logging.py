"""Logging configuration for the HTTP and stdio entrypoints."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Settings

LOGGER_NAME = "mssql_compact_mcp"
DEFAULT_LOG_FILENAME = "mssql-compact-mcp.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
MAX_LOG_BYTES = 5_000_000
LOG_BACKUP_COUNT = 3


def resolve_log_file(settings: Settings) -> Path:
    """Return the configured log file or one next to the profile configuration."""

    if settings.log_file is not None:
        return settings.log_file
    return settings.db_config_path.parent / DEFAULT_LOG_FILENAME


def resolve_log_level(value: str) -> int:
    """Map a case-insensitive level name to a logging level.

    Invalid names fall back to ``WARNING`` so a typo cannot prevent startup.
    """

    level = logging.getLevelNamesMapping().get(value.strip().upper())
    return level if isinstance(level, int) else logging.WARNING


def configure_logging(settings: Settings) -> Path | None:
    """Configure the package logger for stderr and an optional rotating file.

    The stderr handler keeps stdio mode usable because stdout stays reserved for
    the MCP protocol. Returns the log file path, or ``None`` when the file could
    not be opened.
    """

    level = resolve_log_level(settings.log_level)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(LOG_FORMAT)

    stream_handler = logging.StreamHandler(stream=sys.stderr)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    log_path = resolve_log_file(settings)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("Could not open log file %s: %s", log_path, exc)
        return None

    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return log_path
