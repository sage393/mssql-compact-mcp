"""High-level database exploration with a strict read-only policy."""

from __future__ import annotations

import base64
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from ..core.config import Settings
from ..core.connection_manager import ConnectionManager
from ..core.errors import (
    InvalidArgumentError,
    InvalidLimitError,
    SqlValidationError,
    TableNotFoundError,
)
from ..core.models import (
    ColumnInfo,
    ConnectionSummary,
    QueryResult,
    ResetReport,
    TableDescription,
    TableInfo,
)
from ..repositories.sqlserver_repository import SqlServerRepository

_BLOCKED_KEYWORDS = frozenset(
    {
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "truncate",
        "exec",
        "execute",
        "create",
        "merge",
        "into",
        "dbcc",
        "backup",
        "restore",
        "shutdown",
        "grant",
        "revoke",
        "deny",
    }
)

_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FIRST_KEYWORD_PATTERN = re.compile(r"\s*\(*\s*([A-Za-z_][A-Za-z0-9_]*)")


def _mask_literals_and_comments(sql: str) -> str:
    """Mask comments, string literals, and quoted identifiers.

    Masking prevents blocked keywords inside literals or comments from causing
    false positives while keeping the remaining statement structure intact.
    """

    result: list[str] = []
    index = 0
    length = len(sql)

    while index < length:
        character = sql[index]
        next_character = sql[index + 1] if index + 1 < length else ""

        if character == "-" and next_character == "-":
            index += 2
            while index < length and sql[index] not in "\r\n":
                index += 1
            result.append(" ")
        elif character == "/" and next_character == "*":
            end = sql.find("*/", index + 2)
            if end == -1:
                raise SqlValidationError("Unterminated block comment in SQL statement.")
            index = end + 2
            result.append(" ")
        elif character == "'":
            index += 1
            terminated = False
            while index < length:
                if sql[index] == "'":
                    if index + 1 < length and sql[index + 1] == "'":
                        index += 2
                        continue
                    index += 1
                    terminated = True
                    break
                index += 1
            if not terminated:
                raise SqlValidationError("Unterminated string literal in SQL statement.")
            result.append("''")
        elif character == "[":
            index += 1
            terminated = False
            while index < length:
                if sql[index] == "]":
                    if index + 1 < length and sql[index + 1] == "]":
                        index += 2
                        continue
                    index += 1
                    terminated = True
                    break
                index += 1
            if not terminated:
                raise SqlValidationError("Unterminated bracketed identifier in SQL statement.")
            result.append(" ")
        elif character == '"':
            index += 1
            terminated = False
            while index < length:
                if sql[index] == '"':
                    if index + 1 < length and sql[index + 1] == '"':
                        index += 2
                        continue
                    index += 1
                    terminated = True
                    break
                index += 1
            if not terminated:
                raise SqlValidationError("Unterminated quoted identifier in SQL statement.")
            result.append(" ")
        else:
            result.append(character)
            index += 1

    return "".join(result)


def validate_readonly_sql(sql: str) -> None:
    """Reject anything that is not a single read-only ``SELECT``/``WITH`` query.

    The check is intentionally conservative and always active: even profiles
    configured with ``readonly: false`` can only issue read-only queries.
    """

    if not sql or not sql.strip():
        raise SqlValidationError("SQL statement must not be empty.")

    masked = _mask_literals_and_comments(sql)
    statements = [part for part in masked.split(";") if part.strip()]
    if len(statements) != 1:
        raise SqlValidationError("Only a single SQL statement is allowed.")

    statement = statements[0]
    match = _FIRST_KEYWORD_PATTERN.match(statement)
    if match is None:
        raise SqlValidationError("SQL statement must start with SELECT or WITH.")

    first_keyword = match.group(1).lower()
    if first_keyword not in {"select", "with"}:
        raise SqlValidationError(
            "Only read-only SELECT queries are allowed. Write and DDL statements are blocked."
        )

    for token in _IDENTIFIER_PATTERN.findall(statement):
        normalized = token.lower()
        if normalized in _BLOCKED_KEYWORDS:
            raise SqlValidationError(f"SQL keyword '{token}' is not allowed.")
        if normalized.startswith("xp_"):
            raise SqlValidationError("Extended stored procedures are not allowed.")


def _dedupe_column_names(columns: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    result: list[str] = []

    for index, column in enumerate(columns):
        base_name = column or f"column_{index + 1}"
        occurrences = seen.get(base_name, 0)
        seen[base_name] = occurrences + 1
        result.append(base_name if occurrences == 0 else f"{base_name}_{occurrences + 1}")

    return result


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, timedelta):
        return str(value)
    return str(value)


class DbExplorerService:
    """Application service that exposes safe database exploration operations."""

    def __init__(
        self,
        *,
        manager: ConnectionManager,
        repository: SqlServerRepository,
        settings: Settings | None = None,
    ) -> None:
        self._manager = manager
        self._repository = repository
        self._settings = settings or manager.settings

    def list_connections(self) -> list[ConnectionSummary]:
        return self._manager.list_connections()

    def reload_connections(self) -> ResetReport:
        return self._manager.reset_all()

    def list_tables(self, connection_name: str, schema: str = "dbo") -> list[TableInfo]:
        profile = self._manager.get_profile(connection_name)
        schema_name = self._validate_identifier(schema, "schema")
        return self._repository.fetch_tables(profile, schema_name)

    def describe_table(
        self,
        connection_name: str,
        table_name: str,
        schema: str = "dbo",
    ) -> TableDescription:
        profile = self._manager.get_profile(connection_name)
        schema_name = self._validate_identifier(schema, "schema")
        table_identifier = self._validate_identifier(table_name, "table_name")

        columns: list[ColumnInfo] = self._repository.fetch_columns(
            profile, table_identifier, schema_name
        )
        if not columns:
            raise TableNotFoundError(
                f"Table or view '{schema_name}.{table_identifier}' was not found "
                f"in profile '{connection_name}'."
            )

        primary_key = [column.name for column in columns if column.is_primary_key]
        return TableDescription(
            schema_name=schema_name,
            table_name=table_identifier,
            columns=columns,
            primary_key=primary_key,
        )

    def run_query(
        self,
        connection_name: str,
        sql: str,
        limit: int = 100,
    ) -> QueryResult:
        validate_readonly_sql(sql)
        effective_limit = self._normalize_limit(limit)
        profile = self._manager.get_profile(connection_name)

        columns, rows = self._repository.execute(profile, sql, row_limit=effective_limit)
        column_names = _dedupe_column_names(columns)
        serialized_rows = [
            {
                column_name: _json_safe(value)
                for column_name, value in zip(column_names, row, strict=False)
            }
            for row in rows
        ]

        return QueryResult(
            connection_name=connection_name,
            columns=column_names,
            rows=serialized_rows,
            row_count=len(serialized_rows),
            limit=effective_limit,
            truncated=len(serialized_rows) >= effective_limit,
        )

    def _normalize_limit(self, limit: int) -> int:
        if limit < 1:
            raise InvalidLimitError("limit must be greater than or equal to 1.")
        return min(limit, self._settings.max_limit)

    @staticmethod
    def _validate_identifier(value: str, field_name: str) -> str:
        identifier = value.strip() if isinstance(value, str) else ""
        if not identifier:
            raise InvalidArgumentError(f"'{field_name}' must not be empty.")
        if len(identifier) > 128:
            raise InvalidArgumentError(f"'{field_name}' must be 128 characters or fewer.")
        return identifier
