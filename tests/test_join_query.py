"""Tests for joining two read-only datasets in Python."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.core.errors import InvalidArgumentError, SqlValidationError
from mssql_compact_mcp.core.models import JoinQueryResult, QueryResult
from mssql_compact_mcp.mcp.db_tools import register_tools
from mssql_compact_mcp.services.db_explorer_service import DbExplorerService


def configure_profiles(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    profiles: dict[str, dict[str, Any]],
) -> None:
    base: dict[str, Any] = {
        "host": "db.local",
        "database": "erp",
        "user": "alice",
        "password": "secret",
        "tds_version": "7.1",
    }
    payload: dict[str, dict[str, Any]] = {}
    for name, overrides in profiles.items():
        profile = dict(base)
        profile.update(overrides)
        payload[name] = profile
    write_connections(payload)
    service.reload_connections()


def extract_join_literals(sql: str) -> list[str]:
    match = re.search(r"IN \((.*)\)\s*$", sql)
    assert match is not None
    return [part.strip() for part in match.group(1).split(",")]


def test_normal_run_query_is_unchanged(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])

    result = service.run_query("legacy", "SELECT 1")

    assert isinstance(result, QueryResult)
    assert result.model_dump(mode="json") == {
        "connection_name": "legacy",
        "columns": ["value"],
        "rows": [{"value": 1}],
        "row_count": 1,
        "limit": 100,
        "truncated": False,
    }


def test_left_join_combines_datasets_across_profiles(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(
        service,
        write_connections,
        {
            "sql2022": {"tds_version": "7.4"},
            "legacy2000": {"tds_version": "7.1"},
        },
    )
    join_queries: list[str] = []

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return (
                ["id_cliente", "nombre"],
                [(1, "Ana"), (2, "Luis"), (3, "Carla")],
            )
        if "__mcp_dataset2" in sql:
            join_queries.append(sql)
            return (
                ["id_cliente", "campo_extra"],
                [(1, "A"), (1, "A2"), (3, "C")],
            )
        raise AssertionError(sql)

    fake_pymssql.handler = handler

    result = service.run_query(
        "sql2022",
        "SELECT id_cliente, nombre FROM dbo.clientes",
        limit=10,
        join_connection="legacy2000",
        join_sql="SELECT id_cliente, campo_extra FROM dbo.tabla_grande WITH (NOLOCK)",
        source_key="id_cliente",
        target_key="id_cliente",
        join_type="left",
    )

    assert isinstance(result, JoinQueryResult)
    assert result.join_connection == "legacy2000"
    assert result.columns == ["id_cliente", "nombre", "campo_extra"]
    assert result.rows == [
        {"id_cliente": 1, "nombre": "Ana", "campo_extra": "A"},
        {"id_cliente": 1, "nombre": "Ana", "campo_extra": "A2"},
        {"id_cliente": 2, "nombre": "Luis", "campo_extra": None},
        {"id_cliente": 3, "nombre": "Carla", "campo_extra": "C"},
    ]
    assert result.dataset1_count == 3
    assert result.dataset2_count == 3
    assert result.matched_count == 2
    assert result.unmatched_count == 1
    assert result.returned_count == 4
    assert result.row_count == 4
    assert result.truncated is False
    assert len(join_queries) == 1
    assert "[id_cliente] IN (1, 2, 3)" in join_queries[0]
    assert [call["tds_version"] for call in fake_pymssql.connect_calls] == ["7.4", "7.1"]


def test_inner_join_omits_unmatched_rows(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id", "nombre"], [(1, "Ana"), (2, "Luis")]
        return ["id", "extra"], [(1, "A")]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id, nombre FROM dbo.clientes",
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
        join_type="inner",
    )

    assert result.rows == [{"id": 1, "nombre": "Ana", "extra": "A"}]
    assert result.dataset1_count == 2
    assert result.dataset2_count == 1
    assert result.matched_count == 1
    assert result.unmatched_count == 1
    assert result.returned_count == 1
    assert result.truncated is False


def test_text_keys_are_quoted_and_escaped(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    join_queries: list[str] = []

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["clave", "nombre"], [("O'Brien", "Ana"), ("plain", "Luis")]
        join_queries.append(sql)
        return ["clave", "extra"], [("O'Brien", "matched")]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT clave, nombre FROM dbo.clientes",
        join_connection="legacy",
        join_sql="SELECT clave, extra FROM dbo.other",
        source_key="clave",
        target_key="clave",
    )

    assert len(join_queries) == 1
    assert "IN ('O''Brien', 'plain')" in join_queries[0]
    assert result.rows[0]["extra"] == "matched"
    assert result.rows[1]["extra"] is None


def test_join_avoids_column_name_collisions(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id", "nombre"], [(1, "Ana")]
        return ["id", "nombre"], [(1, "Luis")]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id, nombre FROM dbo.clientes",
        join_connection="legacy",
        join_sql="SELECT id, nombre FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert result.columns == ["id", "nombre", "nombre_2"]
    assert result.rows == [{"id": 1, "nombre": "Ana", "nombre_2": "Luis"}]


def test_join_serializes_legacy_column_types(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return (
                ["id", "created", "amount", "day"],
                [(1, datetime(2024, 1, 2, 3, 4, 5), Decimal("12.50"), date(2024, 1, 2))],
            )
        return (
            ["id", "payload", "weight"],
            [(1, b"\x01\x02", Decimal("3.25"))],
        )

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id, created, amount, day FROM dbo.clientes",
        join_connection="legacy",
        join_sql="SELECT id, payload, weight FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert result.rows == [
        {
            "id": 1,
            "created": "2024-01-02T03:04:05",
            "amount": "12.50",
            "day": "2024-01-02",
            "payload": "AQI=",
            "weight": "3.25",
        }
    ]


def test_default_batch_size_splits_into_batches_of_500(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    join_queries: list[str] = []

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.big" in sql:
            return ["id"], [(index,) for index in range(1, 502)]
        join_queries.append(sql)
        literals = extract_join_literals(sql)
        return ["id", "extra"], [(int(value), f"e{value}") for value in literals]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id FROM dbo.big",
        limit=1000,
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert len(join_queries) == 2
    assert len(extract_join_literals(join_queries[0])) == 500
    assert len(extract_join_literals(join_queries[1])) == 1
    assert result.dataset1_count == 501
    assert result.dataset2_count == 501
    assert result.matched_count == 501
    assert result.unmatched_count == 0
    assert result.returned_count == 501


def test_uses_configured_join_batch_size(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    settings.join_batch_size = 2
    configure_profiles(service, write_connections, {"legacy": {}})
    join_queries: list[str] = []

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.small" in sql:
            return ["id"], [(index,) for index in range(1, 6)]
        join_queries.append(sql)
        literals = extract_join_literals(sql)
        return ["id", "extra"], [(int(value), f"e{value}") for value in literals]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id FROM dbo.small",
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert [extract_join_literals(sql) for sql in join_queries] == [
        ["1", "2"],
        ["3", "4"],
        ["5"],
    ]
    assert result.dataset2_count == 5


def test_explicit_join_batch_size_overrides_settings(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    settings.join_batch_size = 10
    configure_profiles(service, write_connections, {"legacy": {}})
    join_queries: list[str] = []

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.small" in sql:
            return ["id"], [(index,) for index in range(1, 6)]
        join_queries.append(sql)
        literals = extract_join_literals(sql)
        return ["id", "extra"], [(int(value), f"e{value}") for value in literals]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id FROM dbo.small",
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
        join_batch_size=2,
    )

    assert [extract_join_literals(sql) for sql in join_queries] == [
        ["1", "2"],
        ["3", "4"],
        ["5"],
    ]
    assert result.dataset2_count == 5


def test_join_respects_limit_and_reports_truncation(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id"], [(1,), (2,), (3,)]
        return ["id", "extra"], [(1, "A"), (2, "B"), (3, "C")]

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id FROM dbo.clientes",
        limit=2,
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert result.rows == [{"id": 1, "extra": "A"}, {"id": 2, "extra": "B"}]
    assert result.returned_count == 2
    assert result.row_count == 2
    assert result.limit == 2
    assert result.truncated is True
    assert result.dataset1_count == 3


def test_no_non_null_keys_skips_second_dataset(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id", "nombre"], [(None, "Ana"), (None, "Luis")]
        raise AssertionError("The second dataset must not be queried without keys")

    fake_pymssql.handler = handler

    result = service.run_query(
        "legacy",
        "SELECT id, nombre FROM dbo.clientes",
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert result.columns == ["id", "nombre"]
    assert result.rows == [
        {"id": None, "nombre": "Ana"},
        {"id": None, "nombre": "Luis"},
    ]
    assert result.dataset2_count == 0
    assert result.matched_count == 0
    assert result.unmatched_count == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"join_connection": "legacy"},
        {"join_sql": "SELECT 1"},
        {"source_key": "id"},
        {"target_key": "id"},
        {"join_connection": "legacy", "join_sql": "SELECT 1", "source_key": "id"},
    ],
)
def test_requires_all_join_parameters(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    kwargs: dict[str, Any],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(InvalidArgumentError, match="required together"):
        service.run_query("legacy", "SELECT 1", **kwargs)


def test_rejects_invalid_join_type(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(InvalidArgumentError, match="join_type"):
        service.run_query(
            "legacy",
            "SELECT id FROM dbo.clientes",
            join_connection="legacy",
            join_sql="SELECT id FROM dbo.other",
            source_key="id",
            target_key="id",
            join_type="outer",
        )


def test_rejects_invalid_join_batch_size(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(InvalidArgumentError, match="join_batch_size"):
        service.run_query(
            "legacy",
            "SELECT id FROM dbo.clientes",
            join_connection="legacy",
            join_sql="SELECT id FROM dbo.other",
            source_key="id",
            target_key="id",
            join_batch_size=0,
        )


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM users",
        "SELECT 1; DROP TABLE users",
        "EXEC xp_cmdshell 'dir'",
        "SELECT * INTO backup FROM users",
    ],
)
def test_blocks_unsafe_join_sql(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
    sql: str,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(SqlValidationError):
        service.run_query(
            "legacy",
            "SELECT id FROM dbo.clientes",
            join_connection="legacy",
            join_sql=sql,
            source_key="id",
            target_key="id",
        )

    assert fake_pymssql.connections == []


def test_blocks_unsafe_primary_sql_in_join_mode(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(SqlValidationError):
        service.run_query(
            "legacy",
            "DELETE FROM users",
            join_connection="legacy",
            join_sql="SELECT id FROM dbo.other",
            source_key="id",
            target_key="id",
        )

    assert fake_pymssql.connections == []


def test_missing_source_key_raises(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["id"], [(1,)])

    with pytest.raises(InvalidArgumentError, match="source_key"):
        service.run_query(
            "legacy",
            "SELECT id FROM dbo.clientes",
            join_connection="legacy",
            join_sql="SELECT id FROM dbo.other",
            source_key="missing",
            target_key="id",
        )


def test_missing_target_key_raises(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id"], [(1,)]
        return ["other"], [(1,)]

    fake_pymssql.handler = handler

    with pytest.raises(InvalidArgumentError, match="target_key"):
        service.run_query(
            "legacy",
            "SELECT id FROM dbo.clientes",
            join_connection="legacy",
            join_sql="SELECT other FROM dbo.other",
            source_key="id",
            target_key="id",
        )


def test_run_query_tool_forwards_join_arguments(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id", "nombre"], [(1, "Ana"), (2, "Luis")]
        return ["id", "extra"], [(1, "A")]

    fake_pymssql.handler = handler
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    payload = tools["run_query"].fn(
        "legacy",
        "SELECT id, nombre FROM dbo.clientes",
        10,
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
        join_type="inner",
        join_batch_size=50,
    )

    assert payload["columns"] == ["id", "nombre", "extra"]
    assert payload["rows"] == [{"id": 1, "nombre": "Ana", "extra": "A"}]
    assert payload["matched_count"] == 1
    assert payload["unmatched_count"] == 1
    assert payload["returned_count"] == 1
    assert payload["dataset1_count"] == 2
    assert payload["dataset2_count"] == 1


def test_run_query_tool_translates_join_errors(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    with pytest.raises(ToolError, match="join_connection, join_sql"):
        tools["run_query"].fn(
            "legacy",
            "SELECT 1",
            join_connection="legacy",
        )
