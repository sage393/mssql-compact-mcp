"""Tests for the read-only policy and database exploration service."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from mssql_compact_mcp.core.errors import (
    InvalidLimitError,
    SqlValidationError,
    TableNotFoundError,
)
from mssql_compact_mcp.services.db_explorer_service import DbExplorerService


def configure_profile(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    **overrides: Any,
) -> None:
    profile: dict[str, Any] = {
        "host": "db.local",
        "database": "erp",
        "user": "alice",
        "password": "secret",
        "tds_version": "7.1",
    }
    profile.update(overrides)
    write_connections({"legacy": profile})
    service.reload_connections()


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO users (id) VALUES (1)",
        "UPDATE users SET name = 'x'",
        "DELETE FROM users",
        "DROP TABLE users",
        "ALTER TABLE users ADD name NVARCHAR(50)",
        "TRUNCATE TABLE users",
        "EXEC sp_who",
        "EXECUTE xp_cmdshell 'dir'",
        "CREATE TABLE users (id INT)",
        "MERGE users AS target USING other AS source ON 1 = 1 WHEN MATCHED THEN DELETE;",
        "SELECT * INTO users_backup FROM users",
        "SELECT 1; DROP TABLE users",
        "WITH source AS (SELECT 1 AS id) DELETE FROM users",
        "xp_cmdshell 'dir'",
    ],
)
def test_blocks_write_and_ddl_statements(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    sql: str,
) -> None:
    configure_profile(service, write_connections)

    with pytest.raises(SqlValidationError):
        service.run_query("legacy", sql)


def test_readonly_false_does_not_enable_writes(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profile(service, write_connections, readonly=False)

    with pytest.raises(SqlValidationError):
        service.run_query("legacy", "UPDATE users SET name = 'x'")


def test_empty_statement_is_rejected(service: DbExplorerService) -> None:
    with pytest.raises(SqlValidationError, match="must not be empty"):
        service.run_query("legacy", "   ")


def test_allows_keywords_inside_literals_comments_and_identifiers(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)
    fake_pymssql.handler = lambda sql, params: (["note"], [("ok",)])

    result = service.run_query(
        "legacy",
        "SELECT 'DROP TABLE users' AS note -- DELETE FROM users\n",
        limit=5,
    )

    assert result.rows == [{"note": "ok"}]

    bracket_result = service.run_query("legacy", "SELECT [update] FROM [dbo].[users];", limit=5)
    assert bracket_result.rows == [{"note": "ok"}]


def test_serializes_legacy_column_types(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)
    identifier = UUID("12345678-1234-5678-1234-567812345678")
    fake_pymssql.handler = lambda sql, params: (
        ["created", "amount", "payload", "identifier", "count"],
        [(datetime(2024, 1, 2, 3, 4, 5), Decimal("12.50"), b"\x01\x02", identifier, 7)],
    )

    result = service.run_query("legacy", "SELECT * FROM audit", limit=100)

    assert result.row_count == 1
    assert result.truncated is False
    assert result.rows == [
        {
            "created": "2024-01-02T03:04:05",
            "amount": "12.50",
            "payload": "AQI=",
            "identifier": str(identifier),
            "count": 7,
        }
    ]


def test_deduplicates_duplicate_column_names(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)
    fake_pymssql.handler = lambda sql, params: (["value", "value"], [(1, 2)])

    result = service.run_query("legacy", "SELECT 1 AS value, 2 AS value")

    assert result.columns == ["value", "value_2"]
    assert result.rows == [{"value": 1, "value_2": 2}]


def test_uses_set_rowcount_and_clamps_the_limit(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [(index,) for index in range(1000)],
    )

    result = service.run_query("legacy", "SELECT 1", limit=5000)

    assert result.limit == 1000
    assert result.truncated is True
    executed = [sql for sql, _ in fake_pymssql.connections[0].executed]
    assert executed == ["SET ROWCOUNT 1000", "SELECT 1", "SET ROWCOUNT 0"]


def test_rejects_non_positive_limit(service: DbExplorerService) -> None:
    with pytest.raises(InvalidLimitError):
        service.run_query("legacy", "SELECT 1", limit=0)


def test_list_tables_maps_tables_and_views(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        assert "INFORMATION_SCHEMA.TABLES" in sql
        assert params == ("dbo",)
        return (
            ["TABLE_SCHEMA", "TABLE_NAME", "TABLE_TYPE"],
            [("dbo", "Users", "BASE TABLE"), ("dbo", "ActiveUsers", "VIEW")],
        )

    fake_pymssql.handler = handler

    tables = service.list_tables("legacy", "dbo")

    assert [(table.table_name, table.table_type) for table in tables] == [
        ("Users", "table"),
        ("ActiveUsers", "view"),
    ]


def test_describe_table_returns_columns_and_primary_key(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "KEY_COLUMN_USAGE" in sql:
            assert params == ("dbo", "Users")
            return ["COLUMN_NAME"], [("id",)]
        assert params == ("dbo", "Users")
        return (
            [
                "COLUMN_NAME",
                "DATA_TYPE",
                "CHARACTER_MAXIMUM_LENGTH",
                "NUMERIC_PRECISION",
                "NUMERIC_SCALE",
                "IS_NULLABLE",
                "COLUMN_DEFAULT",
                "ORDINAL_POSITION",
            ],
            [
                ("id", "int", None, 10, 0, "NO", None, 1),
                ("name", "nvarchar", 100, None, None, "YES", None, 2),
            ],
        )

    fake_pymssql.handler = handler

    description = service.describe_table("legacy", "Users", "dbo")

    assert description.schema_name == "dbo"
    assert description.table_name == "Users"
    assert description.primary_key == ["id"]
    assert description.columns[0].is_primary_key is True
    assert description.columns[1].nullable is True
    assert description.columns[1].max_length == 100


def test_describe_table_raises_for_missing_table(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profile(service, write_connections)
    fake_pymssql.handler = lambda sql, params: ([], [])

    with pytest.raises(TableNotFoundError, match="dbo.Missing"):
        service.describe_table("legacy", "Missing", "dbo")
