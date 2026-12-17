"""Tests for profile parsing, environment resolution, and hot reload."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mssql_compact_mcp.core.connection_manager import ConnectionManager
from mssql_compact_mcp.core.errors import (
    ConnectionNotFoundError,
    ProfileConfigurationError,
)
from mssql_compact_mcp.repositories.sqlserver_repository import SqlServerRepository


def test_resolves_url_profile(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "legacy": {
                "url": (
                    "mssql://alice:s3cret@db.local:1434/erp"
                    "?tds_version=7.1&login_timeout=5&timeout=11"
                )
            }
        }
    )

    report = manager.reset_all()
    profile = manager.get_profile("legacy")

    assert report.connections[0].status == "ok"
    assert profile.mode == "url"
    assert profile.host == "db.local"
    assert profile.port == 1434
    assert profile.database == "erp"
    assert profile.user == "alice"
    assert profile.password == "s3cret"
    assert profile.tds_version == "7.1"
    assert profile.login_timeout == 5
    assert profile.query_timeout == 11
    assert profile.readonly is True


def test_url_decodes_percent_encoded_credentials(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {"legacy": {"url": "mssql://user:p%40ss%3Aword@db.local/erp?tds_version=7.1"}}
    )

    manager.reset_all()
    profile = manager.get_profile("legacy")

    assert profile.user == "user"
    assert profile.password == "p@ss:word"
    assert profile.port == 1433


def test_explicit_fields_override_url_values(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "mixed": {
                "url": ("mssql://url_user:url_password@url-host:1444/url_db?tds_version=7.1"),
                "host": "field-host",
                "database": "field_db",
                "user": "field_user",
                "password": "field_password",
                "tds_version": "7.4",
            }
        }
    )

    manager.reset_all()
    profile = manager.get_profile("mixed")

    assert profile.mode == "fields"
    assert profile.host == "field-host"
    assert profile.port == 1444
    assert profile.database == "field_db"
    assert profile.user == "field_user"
    assert profile.password == "field_password"
    assert profile.tds_version == "7.4"


def test_parses_encryption_and_read_only_intent_from_url(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "azure": {
                "url": (
                    "mssql://alice:s3cret@azure.database.windows.net/erp"
                    "?tds_version=7.4&encryption=require&read_only_intent=true"
                )
            }
        }
    )

    manager.reset_all()
    profile = manager.get_profile("azure")

    assert profile.encryption == "require"
    assert profile.read_only_intent is True


def test_explicit_fields_override_url_encryption(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "mixed": {
                "url": (
                    "mssql://url_user:url_password@url-host/url_db"
                    "?tds_version=7.4&encryption=off&read_only_intent=false"
                ),
                "host": "field-host",
                "database": "field_db",
                "user": "field_user",
                "password": "field_password",
                "encryption": "require",
                "read_only_intent": True,
            }
        }
    )

    manager.reset_all()
    profile = manager.get_profile("mixed")

    assert profile.encryption == "require"
    assert profile.read_only_intent is True


def test_rejects_invalid_encryption(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "azure": {
                "host": "azure.database.windows.net",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "encryption": "strict",
            }
        }
    )

    report = manager.reset_all()

    assert report.connections[0].status == "error"
    assert "encryption" in (report.connections[0].error or "").lower()


def test_resolves_encryption_from_environment(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEGACY_ENCRYPTION", "require")
    write_connections(
        {
            "modern": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "tds_version": "7.4",
                "encryption": "${LEGACY_ENCRYPTION}",
            }
        }
    )

    manager.reset_all()

    assert manager.get_profile("modern").encryption == "require"


def test_resolves_environment_variables_in_url_and_fields(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEGACY_HOST", "env-host")
    monkeypatch.setenv("LEGACY_USER", "env_user")
    monkeypatch.setenv("LEGACY_PASSWORD", "env_password")
    write_connections(
        {
            "from-url": {
                "url": (
                    "mssql://${LEGACY_USER}:${LEGACY_PASSWORD}@${LEGACY_HOST}:1433"
                    "/erp?tds_version=7.1"
                )
            },
            "from-fields": {
                "host": "${LEGACY_HOST}",
                "database": "erp",
                "user": "${LEGACY_USER}",
                "password": "${LEGACY_PASSWORD}",
                "tds_version": "7.4",
            },
        }
    )

    manager.reset_all()

    assert manager.get_profile("from-url").password == "env_password"
    assert manager.get_profile("from-url").host == "env-host"
    assert manager.get_profile("from-fields").user == "env_user"
    assert manager.get_profile("from-fields").tds_version == "7.4"


def test_resolves_environment_variables_in_numeric_fields(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEGACY_PORT", "1445")
    monkeypatch.setenv("LEGACY_TDS", "7.3")
    monkeypatch.setenv("LEGACY_QUERY_TIMEOUT", "99")
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "port": "${LEGACY_PORT}",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "tds_version": "${LEGACY_TDS}",
                "query_timeout": "${LEGACY_QUERY_TIMEOUT}",
            }
        }
    )

    manager.reset_all()
    profile = manager.get_profile("legacy")

    assert profile.port == 1445
    assert profile.tds_version == "7.3"
    assert profile.query_timeout == 99


def test_resolves_environment_variables_from_dotenv(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    write_env: Callable[[dict[str, str]], None],
) -> None:
    write_env({"LEGACY_PASSWORD": "from-dotenv"})
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "${LEGACY_PASSWORD}",
                "tds_version": "7.1",
            }
        }
    )

    manager.reset_all()

    assert manager.get_profile("legacy").password == "from-dotenv"


def test_missing_environment_variable_marks_only_that_profile(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "healthy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
            },
            "broken": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "${DOES_NOT_EXIST}",
            },
        }
    )

    report = manager.reset_all()

    assert [connection.name for connection in manager.list_connections()] == ["healthy"]
    assert len(report.connections) == 2
    assert report.connections[1].status == "error"
    assert "DOES_NOT_EXIST" in (report.connections[1].error or "")
    with pytest.raises(ProfileConfigurationError, match="DOES_NOT_EXIST"):
        manager.get_profile("broken")


def test_requires_host_database_user_and_password(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections({"incomplete": {"host": "db.local", "database": "erp"}})

    report = manager.reset_all()

    assert report.connections[0].status == "error"
    assert "user" in (report.connections[0].error or "")
    assert "password" in (report.connections[0].error or "")
    with pytest.raises(ProfileConfigurationError):
        manager.get_profile("incomplete")


def test_normalizes_numeric_tds_version(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "tds_version": 7,
            },
            "modern": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "tds_version": 7.4,
            },
        }
    )

    manager.reset_all()

    assert manager.get_profile("legacy").tds_version == "7.0"
    assert manager.get_profile("modern").tds_version == "7.4"


def test_rejects_unsupported_tds_version(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
                "tds_version": "9.9",
            }
        }
    )

    report = manager.reset_all()

    assert report.connections[0].status == "error"
    assert "TDS version" in (report.connections[0].error or "")


def test_applies_defaults(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "secret",
            }
        }
    )

    manager.reset_all()
    profile = manager.get_profile("legacy")

    assert profile.port == 1433
    assert profile.tds_version == "7.4"
    assert profile.login_timeout == 10
    assert profile.query_timeout == 20
    assert profile.charset == "UTF-8"
    assert profile.readonly is True
    assert profile.encryption is None
    assert profile.read_only_intent is False


def test_list_connections_never_exposes_credentials(
    manager: ConnectionManager,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {"legacy": {"url": "mssql://alice:super-secret@db.local:1433/erp?tds_version=7.1"}}
    )

    manager.reset_all()
    payload = json.dumps(
        [summary.model_dump(mode="json") for summary in manager.list_connections()]
    )

    assert "super-secret" not in payload
    assert "mssql://" not in payload
    assert "password" not in payload
    assert "alice" not in payload
    assert set(json.loads(payload)[0]) == {
        "name",
        "mode",
        "host",
        "port",
        "database",
        "tds_version",
        "encryption",
        "readonly",
        "read_only_intent",
    }


def test_reset_all_closes_connections_and_reloads_files(
    manager: ConnectionManager,
    repository: SqlServerRepository,
    fake_pymssql: Any,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    write_env: Callable[[dict[str, str]], None],
) -> None:
    write_env({"LEGACY_PASSWORD": "first-password"})
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "${LEGACY_PASSWORD}",
                "tds_version": "7.1",
            }
        }
    )
    manager.reset_all()
    profile = manager.get_profile("legacy")
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])
    repository.execute(profile, "SELECT 1")

    assert fake_pymssql.connections[0].closed is False

    write_env({"REPORTING_PASSWORD": "second-password"})
    write_connections(
        {
            "reporting": {
                "host": "sql2022.local",
                "database": "reporting",
                "user": "reporter",
                "password": "${REPORTING_PASSWORD}",
                "tds_version": "7.4",
            }
        }
    )

    report = manager.reset_all()

    assert report.closed_connections == 1
    assert fake_pymssql.connections[0].closed is True
    assert [connection.name for connection in manager.list_connections()] == ["reporting"]
    assert manager.get_profile("reporting").password == "second-password"
    assert report.connections[0].status == "ok"
    with pytest.raises(ConnectionNotFoundError):
        manager.get_profile("legacy")


def test_reset_all_reports_missing_configuration_file(
    manager: ConnectionManager,
) -> None:
    report = manager.reset_all()

    assert report.closed_connections == 0
    assert report.connections == []
    assert any("not found" in error for error in report.errors)
    with pytest.raises(ConnectionNotFoundError, match="Configuration error"):
        manager.get_profile("legacy")


def test_reset_all_reloads_settings_from_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DB_CONFIG_PATH", raising=False)

    first_path = tmp_path / "first.json"
    second_path = tmp_path / "second.json"
    first_path.write_text(
        json.dumps(
            {
                "connections": {
                    "first": {
                        "host": "first-host",
                        "database": "erp",
                        "user": "alice",
                        "password": "secret",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    second_path.write_text(
        json.dumps(
            {
                "connections": {
                    "second": {
                        "host": "second-host",
                        "database": "erp",
                        "user": "alice",
                        "password": "secret",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"
    env_file.write_text("DB_CONFIG_PATH=first.json\n", encoding="utf-8")

    manager = ConnectionManager()

    assert manager.get_profile("first").host == "first-host"

    env_file.write_text("DB_CONFIG_PATH=second.json\n", encoding="utf-8")
    report = manager.reset_all()

    assert report.config_path == "second.json"
    assert manager.get_profile("second").host == "second-host"
    with pytest.raises(ConnectionNotFoundError):
        manager.get_profile("first")
