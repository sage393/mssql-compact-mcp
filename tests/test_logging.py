"""Tests for log level, log file resolution, and redaction."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.core.logging import (
    DEFAULT_LOG_FILENAME,
    LOGGER_NAME,
    configure_logging,
    resolve_log_file,
    resolve_log_level,
)
from mssql_compact_mcp.core.models import ResolvedConnection

logger = logging.getLogger(f"{LOGGER_NAME}.test")


@pytest.fixture(autouse=True)
def _reset_logging(tmp_path: Path) -> Iterator[None]:
    yield
    package_logger = logging.getLogger(LOGGER_NAME)
    for handler in list(package_logger.handlers):
        package_logger.removeHandler(handler)
        handler.close()
    package_logger.setLevel(logging.NOTSET)
    package_logger.propagate = True


def _with_log(settings: Settings, path: Path, level: str = "INFO") -> Settings:
    return settings.model_copy(update={"log_file": path, "log_level": level})


def test_default_log_file_is_next_to_configuration(settings: Settings) -> None:
    expected = settings.db_config_path.parent / DEFAULT_LOG_FILENAME

    assert resolve_log_file(settings) == expected


def test_configure_logging_writes_to_explicit_file(
    settings: Settings,
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "server.log"
    configured = _with_log(settings, log_file)

    returned = configure_logging(configured)
    logger.warning("connection failed")

    assert returned == log_file
    assert "connection failed" in log_file.read_text(encoding="utf-8")


def test_log_level_filters_less_severe_messages(
    settings: Settings,
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "server.log"
    configure_logging(_with_log(settings, log_file, "WARNING"))

    logger.info("hidden detail")
    logger.warning("visible warning")

    content = log_file.read_text(encoding="utf-8")
    assert "hidden detail" not in content
    assert "visible warning" in content


def test_configure_logging_does_not_duplicate_handlers(
    settings: Settings,
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "server.log"
    configured = _with_log(settings, log_file)

    configure_logging(configured)
    configure_logging(configured)
    logger.warning("only once")

    assert log_file.read_text(encoding="utf-8").count("only once") == 1


def test_invalid_level_falls_back_to_warning(
    settings: Settings,
    tmp_path: Path,
) -> None:
    assert resolve_log_level("verbose") == logging.WARNING

    log_file = tmp_path / "server.log"
    configure_logging(_with_log(settings, log_file, "verbose"))

    logger.info("hidden detail")
    logger.warning("visible warning")

    content = log_file.read_text(encoding="utf-8")
    assert "hidden detail" not in content
    assert "visible warning" in content


def test_unwritable_log_file_does_not_raise(
    settings: Settings,
    tmp_path: Path,
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    configured = _with_log(settings, blocker / "server.log")

    assert configure_logging(configured) is None


def test_profile_repr_does_not_leak_password(
    settings: Settings,
    tmp_path: Path,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    log_file = tmp_path / "server.log"
    configure_logging(_with_log(settings, log_file))
    profile = make_profile(password="super-secret")

    logger.warning("profile=%r", profile)

    assert "super-secret" not in log_file.read_text(encoding="utf-8")
