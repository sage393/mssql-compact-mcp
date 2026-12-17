"""Low-level pymssql access for legacy Microsoft SQL Server instances."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from contextlib import suppress
from typing import Any

import pymssql

from ..core.errors import DatabaseError
from ..core.models import ColumnInfo, ResolvedConnection, TableInfo

logger = logging.getLogger(__name__)

_TABLES_QUERY = """
SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE
FROM INFORMATION_SCHEMA.TABLES
WHERE TABLE_SCHEMA = %s
  AND TABLE_TYPE IN ('BASE TABLE', 'VIEW')
ORDER BY TABLE_NAME
""".strip()

_COLUMNS_QUERY = """
SELECT COLUMN_NAME,
       DATA_TYPE,
       CHARACTER_MAXIMUM_LENGTH,
       NUMERIC_PRECISION,
       NUMERIC_SCALE,
       IS_NULLABLE,
       COLUMN_DEFAULT,
       ORDINAL_POSITION
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = %s
  AND TABLE_NAME = %s
ORDER BY ORDINAL_POSITION
""".strip()

_PRIMARY_KEY_QUERY = """
SELECT kcu.COLUMN_NAME
FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS AS tc
INNER JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE AS kcu
        ON tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
       AND tc.TABLE_SCHEMA = kcu.TABLE_SCHEMA
       AND tc.TABLE_NAME = kcu.TABLE_NAME
WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
  AND tc.TABLE_SCHEMA = %s
  AND tc.TABLE_NAME = %s
ORDER BY kcu.ORDINAL_POSITION
""".strip()


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


class SqlServerRepository:
    """Thin, thread-safe wrapper around pymssql connections.

    One connection is cached per profile. Each connection is protected by its
    own lock because pymssql connections are not thread-safe and FastMCP may
    execute synchronous tools in worker threads.
    """

    def __init__(self) -> None:
        self._connections: dict[str, Any] = {}
        self._locks: dict[str, threading.RLock] = {}
        self._registry_lock = threading.RLock()

    def connect(self, profile: ResolvedConnection) -> Any:
        """Open a new pymssql connection for the given profile."""

        logger.debug(
            "Connecting to %s:%s/%s with TDS %s (encryption=%s, read_only_intent=%s)",
            profile.host,
            profile.port,
            profile.database,
            profile.tds_version,
            profile.encryption,
            profile.read_only_intent,
        )

        kwargs: dict[str, Any] = {
            "server": profile.host,
            "port": str(profile.port),
            "user": profile.user,
            "password": profile.password,
            "database": profile.database,
            "tds_version": profile.tds_version,
            "login_timeout": profile.login_timeout,
            "timeout": profile.query_timeout,
            "charset": profile.charset,
            "autocommit": True,
            "appname": "mssql-compact-mcp",
        }
        if profile.encryption is not None:
            kwargs["encryption"] = profile.encryption
        if profile.read_only_intent:
            kwargs["read_only"] = True

        return pymssql.connect(**kwargs)

    def execute(
        self,
        profile: ResolvedConnection,
        sql: str,
        params: Sequence[Any] | None = None,
        *,
        row_limit: int | None = None,
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Execute a statement and return ``(columns, rows)``.

        When ``row_limit`` is provided, ``SET ROWCOUNT`` is used around the
        statement and reset afterwards. This works on SQL Server 2000 through
        2025 without ``OFFSET/FETCH`` or ``ROW_NUMBER()``.
        """

        with self._profile_lock(profile.name):
            try:
                connection = self._get_connection(profile)
            except Exception as exc:
                logger.error("Could not connect to profile '%s': %s", profile.name, exc)
                raise DatabaseError(
                    f"Could not connect to profile '{profile.name}': {exc}"
                ) from exc

            try:
                return self._execute_once(connection, profile.name, sql, params, row_limit)
            except (pymssql.OperationalError, pymssql.InterfaceError):
                logger.warning("Connection to profile '%s' failed; retrying once", profile.name)
                self._close_connection(profile.name)
                try:
                    connection = self._get_connection(profile)
                    return self._execute_once(connection, profile.name, sql, params, row_limit)
                except (pymssql.OperationalError, pymssql.InterfaceError) as exc:
                    self._close_connection(profile.name)
                    logger.error(
                        "Connection to profile '%s' failed after retry: %s", profile.name, exc
                    )
                    raise DatabaseError(
                        f"Connection to profile '{profile.name}' failed: {exc}"
                    ) from exc
                except Exception as exc:
                    logger.error("Query failed on profile '%s': %s", profile.name, exc)
                    raise DatabaseError(f"Query failed on profile '{profile.name}': {exc}") from exc
            except Exception as exc:
                logger.error("Query failed on profile '%s': %s", profile.name, exc)
                raise DatabaseError(f"Query failed on profile '{profile.name}': {exc}") from exc

    def fetch_tables(self, profile: ResolvedConnection, schema: str) -> list[TableInfo]:
        """Return the tables and views that belong to ``schema``."""

        columns, rows = self.execute(profile, _TABLES_QUERY, (schema,))
        if not columns:
            return []

        tables: list[TableInfo] = []
        for row in rows:
            raw_type = str(row[2]).upper()
            table_type = "view" if raw_type == "VIEW" else "table"
            tables.append(
                TableInfo(
                    schema_name=str(row[0]),
                    table_name=str(row[1]),
                    table_type=table_type,
                )
            )
        return tables

    def fetch_columns(
        self,
        profile: ResolvedConnection,
        table_name: str,
        schema: str,
    ) -> list[ColumnInfo]:
        """Return column metadata and primary-key flags for a table or view."""

        columns, rows = self.execute(profile, _COLUMNS_QUERY, (schema, table_name))
        if not columns:
            return []

        pk_columns: set[str] = set()
        pk_result_columns, pk_rows = self.execute(profile, _PRIMARY_KEY_QUERY, (schema, table_name))
        if pk_result_columns:
            pk_columns = {str(row[0]) for row in pk_rows}

        result: list[ColumnInfo] = []
        for row in rows:
            name = str(row[0])
            result.append(
                ColumnInfo(
                    name=name,
                    data_type=str(row[1]),
                    max_length=_optional_int(row[2]),
                    numeric_precision=_optional_int(row[3]),
                    numeric_scale=_optional_int(row[4]),
                    nullable=str(row[5]).upper() == "YES",
                    column_default=None if row[6] is None else str(row[6]),
                    ordinal_position=int(row[7]),
                    is_primary_key=name in pk_columns,
                )
            )
        return result

    def close_all(self) -> int:
        """Close every cached connection and return how many were closed."""

        with self._registry_lock:
            connections = list(self._connections.values())
            self._connections.clear()

        for connection in connections:
            with suppress(Exception):
                connection.close()
        return len(connections)

    def _profile_lock(self, profile_name: str) -> threading.RLock:
        with self._registry_lock:
            return self._locks.setdefault(profile_name, threading.RLock())

    def _get_connection(self, profile: ResolvedConnection) -> Any:
        with self._registry_lock:
            connection = self._connections.get(profile.name)
            if connection is None:
                connection = self.connect(profile)
                self._connections[profile.name] = connection
            return connection

    def _close_connection(self, profile_name: str) -> None:
        with self._registry_lock:
            connection = self._connections.pop(profile_name, None)
        if connection is not None:
            with suppress(Exception):
                connection.close()

    def _execute_once(
        self,
        connection: Any,
        profile_name: str,
        sql: str,
        params: Sequence[Any] | None,
        row_limit: int | None,
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        cursor = connection.cursor()
        try:
            if row_limit is not None:
                cursor.execute(f"SET ROWCOUNT {int(row_limit)}")

            if params is not None:
                cursor.execute(sql, tuple(params))
            else:
                cursor.execute(sql)

            description = cursor.description
            if not description:
                return [], []

            columns = [str(column[0]) for column in description]
            rows = [tuple(row) for row in (cursor.fetchall() or [])]
            return columns, rows
        finally:
            reset_failed = False
            if row_limit is not None:
                try:
                    cursor.execute("SET ROWCOUNT 0")
                except Exception:
                    reset_failed = True

            with suppress(Exception):
                cursor.close()

            if reset_failed:
                self._close_connection(profile_name)
