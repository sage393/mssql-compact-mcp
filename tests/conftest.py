"""Shared test fixtures and pymssql fakes."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.core.connection_manager import ConnectionManager
from mssql_compact_mcp.core.models import ResolvedConnection
from mssql_compact_mcp.repositories import sqlserver_repository
from mssql_compact_mcp.repositories.sqlserver_repository import SqlServerRepository
from mssql_compact_mcp.services.db_explorer_service import DbExplorerService

QueryResult = tuple[list[str], list[tuple[Any, ...]]]
QueryHandler = Callable[[str, tuple[Any, ...] | None], QueryResult | None]


class FakeOperationalError(Exception):
    """Stand-in for pymssql.OperationalError."""


class FakeInterfaceError(Exception):
    """Stand-in for pymssql.InterfaceError."""


class FakeProgrammingError(Exception):
    """Stand-in for pymssql.ProgrammingError."""


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.description: list[tuple[Any, ...]] | None = None
        self._rows: list[tuple[Any, ...]] = []
        self.closed = False

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        self.connection.executed.append((sql, params))

        if sql.upper().startswith("SET ROWCOUNT"):
            self.description = None
            self._rows = []
            return

        handler = self.connection.fake.handler
        if handler is None:
            self.description = None
            self._rows = []
            return

        result = handler(sql, params)
        if result is None:
            self.description = None
            self._rows = []
            return

        columns, rows = result
        self.description = [(column, None, None, None, None, None, None) for column in columns]
        self._rows = list(rows)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, fake: FakePymssql) -> None:
        self.fake = fake
        self.executed: list[tuple[str, tuple[Any, ...] | None]] = []
        self.cursors: list[FakeCursor] = []
        self.closed = False

    def cursor(self) -> FakeCursor:
        cursor = FakeCursor(self)
        self.cursors.append(cursor)
        return cursor

    def close(self) -> None:
        self.closed = True


class FakePymssql:
    OperationalError = FakeOperationalError
    InterfaceError = FakeInterfaceError
    ProgrammingError = FakeProgrammingError

    def __init__(self) -> None:
        self.connect_calls: list[dict[str, Any]] = []
        self.connections: list[FakeConnection] = []
        self.handler: QueryHandler | None = None

    def connect(self, **kwargs: Any) -> FakeConnection:
        self.connect_calls.append(kwargs)
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection


@pytest.fixture
def connections_path(tmp_path: Path) -> Path:
    return tmp_path / "connections.json"


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    return tmp_path / ".env"


@pytest.fixture
def settings(connections_path: Path, tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_config_path=connections_path,
        default_login_timeout=10,
        default_query_timeout=20,
        max_limit=1000,
        report_output_dir=tmp_path / "reports",
    )


@pytest.fixture
def fake_pymssql(monkeypatch: pytest.MonkeyPatch) -> FakePymssql:
    fake = FakePymssql()
    monkeypatch.setattr(sqlserver_repository, "pymssql", fake)
    return fake


@pytest.fixture
def repository(fake_pymssql: FakePymssql) -> SqlServerRepository:
    return SqlServerRepository()


@pytest.fixture
def manager(
    settings: Settings,
    repository: SqlServerRepository,
    env_file: Path,
) -> ConnectionManager:
    return ConnectionManager(
        settings=settings,
        repository=repository,
        settings_factory=lambda: settings,
        env_file=env_file,
    )


@pytest.fixture
def service(
    manager: ConnectionManager,
    repository: SqlServerRepository,
    settings: Settings,
) -> DbExplorerService:
    return DbExplorerService(manager=manager, repository=repository, settings=settings)


@pytest.fixture
def write_connections(
    connections_path: Path,
) -> Callable[[dict[str, dict[str, Any]]], None]:
    def _write(connections: dict[str, dict[str, Any]]) -> None:
        connections_path.write_text(json.dumps({"connections": connections}), encoding="utf-8")

    return _write


@pytest.fixture
def write_env(env_file: Path) -> Callable[[dict[str, str]], None]:
    def _write(values: dict[str, str]) -> None:
        content = "\n".join(f"{key}={value}" for key, value in values.items())
        env_file.write_text(f"{content}\n", encoding="utf-8")

    return _write


@pytest.fixture
def make_profile() -> Callable[..., ResolvedConnection]:
    def _make(**overrides: Any) -> ResolvedConnection:
        values: dict[str, Any] = {
            "name": "legacy",
            "mode": "fields",
            "host": "db.local",
            "port": 1433,
            "database": "erp",
            "user": "alice",
            "password": "secret",
            "tds_version": "7.1",
            "readonly": True,
            "login_timeout": 10,
            "query_timeout": 20,
            "charset": "UTF-8",
        }
        values.update(overrides)
        return ResolvedConnection(**values)

    return _make
