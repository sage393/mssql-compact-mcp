"""Tests for the pymssql repository, including mocked connections."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mssql_compact_mcp.core.models import ResolvedConnection
from mssql_compact_mcp.repositories.sqlserver_repository import SqlServerRepository


def test_connect_passes_tds_version_and_timeouts(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    profile = make_profile(
        host="legacy-db",
        port=1434,
        database="erp",
        user="sa",
        password="secret",
        tds_version="7.1",
        login_timeout=7,
        query_timeout=13,
    )

    repository.execute(profile, "SELECT 1")

    assert fake_pymssql.connect_calls == [
        {
            "server": "legacy-db",
            "port": "1434",
            "user": "sa",
            "password": "secret",
            "database": "erp",
            "tds_version": "7.1",
            "login_timeout": 7,
            "timeout": 13,
            "charset": "UTF-8",
            "autocommit": True,
            "appname": "mssql-compact-mcp",
        }
    ]


def test_connect_passes_encryption_and_read_only_intent(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    profile = make_profile(encryption="require", read_only_intent=True)

    repository.execute(profile, "SELECT 1")

    connect_call = fake_pymssql.connect_calls[0]
    assert connect_call["encryption"] == "require"
    assert connect_call["read_only"] is True


def test_row_limit_wraps_query_and_resets_rowcount(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])
    profile = make_profile()

    columns, rows = repository.execute(profile, "SELECT 1", row_limit=3)

    assert columns == ["value"]
    assert rows == [(1,)]
    assert [sql for sql, _ in fake_pymssql.connections[0].executed] == [
        "SET ROWCOUNT 3",
        "SELECT 1",
        "SET ROWCOUNT 0",
    ]


def test_parameters_are_forwarded(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    fake_pymssql.handler = lambda sql, params: (["value"], [(params,)])
    profile = make_profile()

    _, rows = repository.execute(profile, "SELECT * FROM users WHERE id = %s", (7,), row_limit=None)

    assert rows == [((7,),)]
    executed_with_params = [
        params
        for sql, params in fake_pymssql.connections[0].executed
        if not sql.startswith("SET ROWCOUNT")
    ]
    assert executed_with_params == [(7,)]


def test_cached_connection_is_reused(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])
    profile = make_profile()

    repository.execute(profile, "SELECT 1")
    repository.execute(profile, "SELECT 2")

    assert len(fake_pymssql.connect_calls) == 1
    assert len(fake_pymssql.connections) == 1


def test_reconnects_once_after_operational_error(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    attempts = {"count": 0}

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise fake_pymssql.OperationalError("connection lost")
        return ["value"], [(42,)]

    fake_pymssql.handler = handler
    profile = make_profile()

    _, rows = repository.execute(profile, "SELECT 1")

    assert rows == [(42,)]
    assert len(fake_pymssql.connect_calls) == 2
    assert fake_pymssql.connections[0].closed is True


def test_close_all_closes_cached_connections(
    repository: SqlServerRepository,
    fake_pymssql: Any,
    make_profile: Callable[..., ResolvedConnection],
) -> None:
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])
    profile = make_profile()

    repository.execute(profile, "SELECT 1")
    closed = repository.close_all()

    assert closed == 1
    assert fake_pymssql.connections[0].closed is True
    assert repository.close_all() == 0
