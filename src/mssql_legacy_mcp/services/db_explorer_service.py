"""High-level database exploration with a strict read-only policy."""

from __future__ import annotations

import base64
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from ..core.config import Settings
from ..core.connection_manager import ConnectionManager
from ..core.errors import (
    InvalidArgumentError,
    InvalidLimitError,
    ReportError,
    SqlValidationError,
    TableNotFoundError,
)
from ..core.models import (
    ColumnInfo,
    ConnectionSummary,
    JoinQueryResult,
    QueryResult,
    ReportResult,
    ResetReport,
    TableDescription,
    TableInfo,
)
from ..repositories.sqlserver_repository import SqlServerRepository
from .excel_report import (
    normalize_headers,
    sanitize_report_name,
    sanitize_sheet_name,
    write_excel_report,
)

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


def _quote_identifier(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _quote_sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _format_join_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidArgumentError("Join keys must be finite numbers.")
        return format(value, "f")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidArgumentError("Join keys must be finite numbers.")
        return repr(value)
    if isinstance(value, datetime):
        return _quote_sql_string(value.isoformat(sep=" "))
    if isinstance(value, (date, time)):
        return _quote_sql_string(value.isoformat())
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex().upper()
    if isinstance(value, UUID):
        return _quote_sql_string(str(value))
    return _quote_sql_string(str(value))


def _hashable_join_key(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (bytearray, memoryview)):
        return bytes(value)
    try:
        hash(value)
    except TypeError:
        return str(value)
    return value


def _skip_sql_trivia(sql: str, index: int) -> int:
    length = len(sql)
    while index < length:
        if sql[index].isspace():
            index += 1
        elif sql.startswith("--", index):
            newline = sql.find("\n", index + 2)
            index = length if newline == -1 else newline + 1
        elif sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            index = length if end == -1 else end + 2
        else:
            break
    return index


def _starts_with_cte(sql: str) -> bool:
    index = _skip_sql_trivia(sql, 0)
    if sql[index : index + 4].lower() != "with":
        return False
    following = index + 4
    return following >= len(sql) or not (sql[following].isalnum() or sql[following] == "_")


def _find_top_level_select(sql: str) -> int | None:
    depth = 0
    index = 0
    length = len(sql)

    while index < length:
        character = sql[index]
        next_character = sql[index + 1] if index + 1 < length else ""

        if character == "-" and next_character == "-":
            newline = sql.find("\n", index + 2)
            index = length if newline == -1 else newline + 1
            continue
        if character == "/" and next_character == "*":
            end = sql.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        if character == "'":
            index += 1
            while index < length:
                if sql[index] == "'":
                    if index + 1 < length and sql[index + 1] == "'":
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if character == "[":
            index += 1
            while index < length:
                if sql[index] == "]":
                    if index + 1 < length and sql[index + 1] == "]":
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if character == '"':
            index += 1
            while index < length:
                if sql[index] == '"':
                    if index + 1 < length and sql[index + 1] == '"':
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            continue
        if character == "(":
            depth += 1
            index += 1
            continue
        if character == ")":
            depth = max(0, depth - 1)
            index += 1
            continue
        if depth == 0 and (character.isalpha() or character == "_"):
            start = index
            index += 1
            while index < length and (sql[index].isalnum() or sql[index] in {"_", "$"}):
                index += 1
            if sql[start:index].lower() == "select":
                return start
            continue
        index += 1

    return None


def _strip_trailing_terminator(sql: str) -> str:
    stripped = sql.strip()
    while stripped.endswith(";"):
        stripped = stripped[:-1].rstrip()
    return stripped


def _build_join_filter_query(join_sql: str, target_key: str, keys: list[Any]) -> str:
    statement = _strip_trailing_terminator(join_sql)
    literal_list = ", ".join(_format_join_literal(key) for key in keys)
    predicate = f"{_quote_identifier(target_key)} IN ({literal_list})"

    if _starts_with_cte(statement):
        select_index = _find_top_level_select(statement)
        if select_index is not None:
            cte_prefix = statement[:select_index].rstrip()
            main_select = statement[select_index:].strip()
            return (
                f"{cte_prefix}, __mcp_dataset2 AS ({main_select}) "
                f"SELECT * FROM __mcp_dataset2 WHERE {predicate}"
            )

    return f"SELECT * FROM ({statement}) AS __mcp_dataset2 WHERE {predicate}"


def _find_column_index(columns: list[str], name: str, field_name: str) -> int:
    if name in columns:
        return columns.index(name)

    lowered = name.lower()
    matches = [index for index, column in enumerate(columns) if column.lower() == lowered]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise InvalidArgumentError(
            f"'{field_name}' column '{name}' was not found in the query result."
        )
    raise InvalidArgumentError(f"'{field_name}' column '{name}' is ambiguous in the query result.")


def _unique_column_name(base_name: str, taken: set[str]) -> str:
    if base_name not in taken:
        return base_name
    suffix = 2
    while f"{base_name}_{suffix}" in taken:
        suffix += 1
    return f"{base_name}_{suffix}"


@dataclass
class _JoinedDataset:
    """Raw result of joining two read-only datasets in Python."""

    join_connection: str
    columns: list[str]
    rows: list[tuple[Any, ...]]
    dataset1_count: int
    dataset2_count: int
    matched_count: int
    unmatched_count: int
    returned_count: int
    truncated: bool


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
        *,
        join_connection: str | None = None,
        join_sql: str | None = None,
        source_key: str | None = None,
        target_key: str | None = None,
        join_type: str = "left",
        join_batch_size: int | None = None,
    ) -> QueryResult | JoinQueryResult:
        validate_readonly_sql(sql)
        effective_limit = self._normalize_limit(limit)
        join_parameters = (join_connection, join_sql, source_key, target_key)

        if any(value is not None for value in join_parameters):
            return self._run_join_query(
                connection_name=connection_name,
                sql=sql,
                effective_limit=effective_limit,
                join_connection=join_connection,
                join_sql=join_sql,
                source_key=source_key,
                target_key=target_key,
                join_type=join_type,
                join_batch_size=join_batch_size,
            )

        if isinstance(join_type, str) and join_type.strip().lower() != "left":
            raise InvalidArgumentError(
                "join_type requires join_connection, join_sql, source_key, and target_key."
            )
        if join_batch_size is not None:
            raise InvalidArgumentError(
                "join_batch_size requires join_connection, join_sql, source_key, and target_key."
            )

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

    def generate_report(
        self,
        connection_name: str,
        sql: str,
        report_name: str = "report",
        sheet_name: str | None = None,
        max_rows: int | None = None,
        *,
        join_connection: str | None = None,
        join_sql: str | None = None,
        source_key: str | None = None,
        target_key: str | None = None,
        join_type: str = "left",
        join_batch_size: int | None = None,
    ) -> ReportResult:
        """Export a read-only query or join to an Excel file.

        The report contains every row allowed by ``max_rows`` (or by
        ``REPORT_MAX_ROWS`` when ``max_rows`` is omitted). The returned model
        contains only the file path and a small summary, never the row values.
        """

        validate_readonly_sql(sql)
        effective_max_rows = self._normalize_report_max_rows(max_rows)
        join_parameters = (join_connection, join_sql, source_key, target_key)
        joined: _JoinedDataset | None = None

        if any(value is not None for value in join_parameters):
            joined = self._join_datasets(
                connection_name=connection_name,
                sql=sql,
                join_connection=join_connection,
                join_sql=join_sql,
                source_key=source_key,
                target_key=target_key,
                join_type=join_type,
                join_batch_size=join_batch_size,
                limit=effective_max_rows,
                dataset1_row_limit=effective_max_rows,
            )
            columns = joined.columns
            rows = joined.rows
            truncated = joined.truncated
        else:
            if isinstance(join_type, str) and join_type.strip().lower() != "left":
                raise InvalidArgumentError(
                    "join_type requires join_connection, join_sql, source_key, and target_key."
                )
            if join_batch_size is not None:
                raise InvalidArgumentError(
                    "join_batch_size requires join_connection, join_sql, source_key, and "
                    "target_key."
                )

            profile = self._manager.get_profile(connection_name)
            raw_columns, rows = self._repository.execute(profile, sql, row_limit=effective_max_rows)
            columns = list(raw_columns)
            original_row_count = len(rows)
            if effective_max_rows is not None:
                rows = rows[:effective_max_rows]
            truncated = effective_max_rows is not None and original_row_count >= effective_max_rows

        if not columns:
            raise InvalidArgumentError("The query returned no columns to export.")

        normalized_columns = normalize_headers(columns)
        safe_report_name = sanitize_report_name(report_name)
        resolved_sheet_name = sanitize_sheet_name(
            sheet_name if sheet_name is not None else safe_report_name
        )
        generated_at = datetime.now(UTC)
        output_dir = self._settings.report_output_dir.expanduser().resolve()
        filename = f"{safe_report_name}_{generated_at:%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.xlsx"
        path = output_dir / filename

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            row_count = write_excel_report(
                path=path,
                sheet_name=resolved_sheet_name,
                columns=normalized_columns,
                rows=rows,
            )
        except Exception as exc:
            raise ReportError(f"Could not write report file: {exc}") from exc

        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0

        return ReportResult(
            connection_name=connection_name,
            join_connection=joined.join_connection if joined is not None else None,
            path=str(path),
            filename=filename,
            sheet_name=resolved_sheet_name,
            columns=normalized_columns,
            row_count=row_count,
            truncated=truncated,
            size_bytes=size_bytes,
            generated_at=generated_at,
            max_rows=effective_max_rows,
            dataset1_count=joined.dataset1_count if joined is not None else None,
            dataset2_count=joined.dataset2_count if joined is not None else None,
            matched_count=joined.matched_count if joined is not None else None,
            unmatched_count=joined.unmatched_count if joined is not None else None,
            returned_count=joined.returned_count if joined is not None else None,
        )

    def _run_join_query(
        self,
        *,
        connection_name: str,
        sql: str,
        effective_limit: int,
        join_connection: str | None,
        join_sql: str | None,
        source_key: str | None,
        target_key: str | None,
        join_type: str,
        join_batch_size: int | None,
    ) -> JoinQueryResult:
        joined = self._join_datasets(
            connection_name=connection_name,
            sql=sql,
            join_connection=join_connection,
            join_sql=join_sql,
            source_key=source_key,
            target_key=target_key,
            join_type=join_type,
            join_batch_size=join_batch_size,
            limit=effective_limit,
            dataset1_row_limit=None,
        )
        serialized_rows = [
            {
                column_name: _json_safe(value)
                for column_name, value in zip(joined.columns, row, strict=False)
            }
            for row in joined.rows
        ]
        return JoinQueryResult(
            connection_name=connection_name,
            join_connection=joined.join_connection,
            columns=joined.columns,
            rows=serialized_rows,
            row_count=joined.returned_count,
            limit=effective_limit,
            truncated=joined.truncated,
            dataset1_count=joined.dataset1_count,
            dataset2_count=joined.dataset2_count,
            matched_count=joined.matched_count,
            unmatched_count=joined.unmatched_count,
            returned_count=joined.returned_count,
        )

    def _join_datasets(
        self,
        *,
        connection_name: str,
        sql: str,
        join_connection: str | None,
        join_sql: str | None,
        source_key: str | None,
        target_key: str | None,
        join_type: str,
        join_batch_size: int | None,
        limit: int | None,
        dataset1_row_limit: int | None,
    ) -> _JoinedDataset:
        join_connection_name, join_statement, source_column, target_column = (
            self._validate_join_arguments(
                join_connection=join_connection,
                join_sql=join_sql,
                source_key=source_key,
                target_key=target_key,
            )
        )
        normalized_join_type = self._validate_join_type(join_type)
        batch_size = self._resolve_join_batch_size(join_batch_size)
        validate_readonly_sql(join_statement)

        profile = self._manager.get_profile(connection_name)
        join_profile = self._manager.get_profile(join_connection_name)

        columns1, rows1 = self._repository.execute(profile, sql, row_limit=dataset1_row_limit)
        column_names1 = _dedupe_column_names(columns1)
        source_index = _find_column_index(column_names1, source_column, "source_key")

        keys: list[Any] = []
        seen_keys: set[Any] = set()
        for row in rows1:
            raw_key = row[source_index] if source_index < len(row) else None
            if raw_key is None:
                continue
            normalized_key = _hashable_join_key(raw_key)
            if normalized_key not in seen_keys:
                seen_keys.add(normalized_key)
                keys.append(raw_key)

        dataset2_columns: list[str] = []
        dataset2_rows: list[tuple[Any, ...]] = []
        for start in range(0, len(keys), batch_size):
            batch_keys = keys[start : start + batch_size]
            filter_query = _build_join_filter_query(join_statement, target_column, batch_keys)
            columns, rows = self._repository.execute(join_profile, filter_query, row_limit=None)
            if not dataset2_columns and columns:
                dataset2_columns = columns
            dataset2_rows.extend(rows)

        column_names2 = _dedupe_column_names(dataset2_columns)
        append_columns: list[int] = []
        result_columns = list(column_names1)
        taken_names = set(result_columns)
        dataset2_index: dict[Any, list[tuple[Any, ...]]] = {}

        if keys:
            target_index = _find_column_index(column_names2, target_column, "target_key")
            for index, column_name in enumerate(column_names2):
                if index == target_index:
                    continue
                output_name = _unique_column_name(column_name, taken_names)
                taken_names.add(output_name)
                append_columns.append(index)
                result_columns.append(output_name)

            for row in dataset2_rows:
                raw_target = row[target_index] if target_index < len(row) else None
                if raw_target is None:
                    continue
                dataset2_index.setdefault(_hashable_join_key(raw_target), []).append(row)

        result_rows: list[tuple[Any, ...]] = []
        matched_count = 0
        unmatched_count = 0
        total_candidates = 0

        for row in rows1:
            values1 = [
                row[index] if index < len(row) else None for index in range(len(column_names1))
            ]
            raw_source = values1[source_index]
            matches = (
                dataset2_index.get(_hashable_join_key(raw_source))
                if raw_source is not None
                else None
            )

            if matches:
                matched_count += 1
                for target_row in matches:
                    total_candidates += 1
                    if limit is not None and len(result_rows) >= limit:
                        continue
                    combined = list(values1)
                    for dataset2_column_index in append_columns:
                        combined.append(
                            target_row[dataset2_column_index]
                            if dataset2_column_index < len(target_row)
                            else None
                        )
                    result_rows.append(tuple(combined))
            else:
                unmatched_count += 1
                if normalized_join_type == "left":
                    total_candidates += 1
                    if limit is None or len(result_rows) < limit:
                        combined = list(values1)
                        combined.extend(None for _ in append_columns)
                        result_rows.append(tuple(combined))

        truncated = total_candidates > limit if limit is not None else False
        if dataset1_row_limit is not None and len(rows1) >= dataset1_row_limit:
            truncated = True

        return _JoinedDataset(
            join_connection=join_connection_name,
            columns=result_columns,
            rows=result_rows,
            dataset1_count=len(rows1),
            dataset2_count=len(dataset2_rows),
            matched_count=matched_count,
            unmatched_count=unmatched_count,
            returned_count=len(result_rows),
            truncated=truncated,
        )

    @staticmethod
    def _validate_join_arguments(
        *,
        join_connection: str | None,
        join_sql: str | None,
        source_key: str | None,
        target_key: str | None,
    ) -> tuple[str, str, str, str]:
        values = {
            "join_connection": join_connection.strip() if isinstance(join_connection, str) else "",
            "join_sql": join_sql.strip() if isinstance(join_sql, str) else "",
            "source_key": source_key.strip() if isinstance(source_key, str) else "",
            "target_key": target_key.strip() if isinstance(target_key, str) else "",
        }
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise InvalidArgumentError(
                "join_connection, join_sql, source_key, and target_key are required together "
                "and must not be empty."
            )
        return (
            values["join_connection"],
            values["join_sql"],
            values["source_key"],
            values["target_key"],
        )

    @staticmethod
    def _validate_join_type(join_type: str) -> str:
        normalized = join_type.strip().lower() if isinstance(join_type, str) else ""
        if normalized not in {"left", "inner"}:
            raise InvalidArgumentError("join_type must be 'left' or 'inner'.")
        return normalized

    def _resolve_join_batch_size(self, join_batch_size: int | None) -> int:
        batch_size = self._settings.join_batch_size if join_batch_size is None else join_batch_size
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise InvalidArgumentError(
                "join_batch_size must be an integer greater than or equal to 1."
            )
        return batch_size

    def _normalize_limit(self, limit: int) -> int:
        if limit < 1:
            raise InvalidLimitError("limit must be greater than or equal to 1.")
        return min(limit, self._settings.max_limit)

    def _normalize_report_max_rows(self, max_rows: int | None) -> int | None:
        value = self._settings.report_max_rows if max_rows is None else max_rows
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidArgumentError("max_rows must be an integer greater than or equal to 0.")
        if value < 0:
            raise InvalidLimitError("max_rows must be greater than or equal to 0.")
        return value or None

    @staticmethod
    def _validate_identifier(value: str, field_name: str) -> str:
        identifier = value.strip() if isinstance(value, str) else ""
        if not identifier:
            raise InvalidArgumentError(f"'{field_name}' must not be empty.")
        if len(identifier) > 128:
            raise InvalidArgumentError(f"'{field_name}' must be 128 characters or fewer.")
        return identifier
