"""FastMCP tool definitions for database exploration."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..core.errors import MssqlLegacyError
from ..services.db_explorer_service import DbExplorerService

logger = logging.getLogger(__name__)


@contextmanager
def _tool_errors(tool_name: str) -> Iterator[None]:
    """Translate domain errors into tool errors and log failures."""

    try:
        yield
    except MssqlLegacyError as exc:
        logger.warning("Tool '%s' failed: %s", tool_name, exc)
        raise ToolError(str(exc)) from exc
    except Exception:
        logger.exception("Tool '%s' failed unexpectedly", tool_name)
        raise


def register_tools(mcp: FastMCP, service: DbExplorerService) -> None:
    """Register every MCP tool on the given server."""

    @mcp.tool
    def list_connections() -> list[dict[str, Any]]:
        """List configured SQL Server connection profiles.

        Passwords and credential-bearing URLs are never returned.
        """

        with _tool_errors("list_connections"):
            return [summary.model_dump(mode="json") for summary in service.list_connections()]

    @mcp.tool
    def reload_connections() -> dict[str, Any]:
        """Close active connections and reload ``.env`` and ``connections.json``.

        This works without restarting the server and returns the state of every
        configured profile.
        """

        with _tool_errors("reload_connections"):
            return service.reload_connections().model_dump(mode="json")

    @mcp.tool
    def list_tables(connection_name: str, schema: str = "dbo") -> list[dict[str, Any]]:
        """List tables and views in a schema.

        Uses ``INFORMATION_SCHEMA.TABLES`` so it works on SQL Server 2000
        through 2025 and Azure SQL.
        """

        with _tool_errors("list_tables"):
            return [
                table.model_dump(mode="json")
                for table in service.list_tables(connection_name, schema)
            ]

    @mcp.tool
    def describe_table(
        connection_name: str,
        table_name: str,
        schema: str = "dbo",
    ) -> dict[str, Any]:
        """Describe columns, data types, nullability, and primary keys of a table."""

        with _tool_errors("describe_table"):
            return service.describe_table(connection_name, table_name, schema).model_dump(
                mode="json"
            )

    @mcp.tool
    def run_query(
        connection_name: str,
        sql: str,
        limit: int = 100,
        join_connection: str | None = None,
        join_sql: str | None = None,
        source_key: str | None = None,
        target_key: str | None = None,
        join_type: Literal["left", "inner"] = "left",
        join_batch_size: int | None = None,
    ) -> dict[str, Any]:
        """Run a small read-only SELECT/WITH query for case-specific checks.

        Use this tool for small previews or targeted lookups that need only a
        few rows. It also supports small joins, but do not use it to export
        full tables or large result sets. When the user wants an Excel file,
        all rows, or a full result, use ``generate_report`` instead.

        It returns rows as JSON. The default ``limit`` is 100 and values above
        ``MAX_LIMIT`` (default 1000) are clamped. Results include
        ``connection_name``, ``columns``, ``rows``, ``row_count``, ``limit``,
        and ``truncated``; joined results add ``join_connection``,
        ``dataset1_count``, ``dataset2_count``, ``matched_count``,
        ``unmatched_count``, and ``returned_count``. If ``truncated`` is true,
        the row limit was reached and the result may be incomplete.

        Omit all join parameters for a normal query. Provide
        ``join_connection``, ``join_sql``, ``source_key`` and ``target_key``
        together to match dataset 1 against dataset 2 in Python;
        ``join_type`` and ``join_batch_size`` are only valid in join mode.
        Write, DDL, EXEC and multi-statement queries are always rejected. Row
        limiting uses ``SET ROWCOUNT`` for SQL Server 2000 compatibility
        instead of ``OFFSET/FETCH`` or ``ROW_NUMBER()``. Column names from
        dataset 2 that collide with dataset 1 are suffixed.

        Args:
            connection_name: Connection profile for dataset 1 (``sql``).
            sql: Single read-only SELECT/WITH query for dataset 1.
            limit: Maximum returned rows (default 100). Values above
                ``MAX_LIMIT`` (default 1000) are clamped. In join mode,
                applies to the final joined result.
            join_connection: Optional connection profile for dataset 2. It can
                be the same profile or a different one.
            join_sql: Optional single read-only SELECT/WITH query for dataset 2.
            source_key: Column name in dataset 1 used for matching.
            target_key: Column name in dataset 2 used for matching.
            join_type: Join type for join mode, either ``left`` or ``inner``.
                Only valid together with the four join parameters.
            join_batch_size: Optional number of keys sent per ``IN (...)``
                query to dataset 2 in join mode. Defaults to
                ``JOIN_BATCH_SIZE`` (500).
        """

        with _tool_errors("run_query"):
            return service.run_query(
                connection_name,
                sql,
                limit,
                join_connection=join_connection,
                join_sql=join_sql,
                source_key=source_key,
                target_key=target_key,
                join_type=join_type,
                join_batch_size=join_batch_size,
            ).model_dump(mode="json")

    @mcp.tool
    def generate_report(
        connection_name: str,
        sql: str,
        report_name: str = "report",
        sheet_name: str | None = None,
        max_rows: int | None = None,
        join_connection: str | None = None,
        join_sql: str | None = None,
        source_key: str | None = None,
        target_key: str | None = None,
        join_type: Literal["left", "inner"] = "left",
        join_batch_size: int | None = None,
    ) -> dict[str, Any]:
        """Export a read-only query or join to an Excel (.xlsx) report.

        Use this tool when the user asks for an Excel file or report, needs
        all rows, or needs more rows than a small preview, including joins
        between datasets from the same or different connection profiles. Use
        ``run_query`` for small, case-specific checks that only need a few
        rows.

        The report is written to ``REPORT_OUTPUT_DIR`` (default ``./reports``);
        the directory is created if needed. The tool returns only the absolute
        file path and a compact summary, never the row values; the file itself
        is not embedded in the response.

        The summary includes ``connection_name``, ``path``, ``filename``,
        ``sheet_name``, ``columns`` (normalized Excel headers), ``row_count``,
        ``truncated``, ``size_bytes``, and ``generated_at``. When a row cap is
        active it also includes ``max_rows``; join reports add
        ``join_connection``, ``dataset1_count``, ``dataset2_count``,
        ``matched_count``, ``unmatched_count``, and ``returned_count``. If
        ``truncated`` is true, the row cap was reached and the report may be
        incomplete.

        With the default configuration (``REPORT_MAX_ROWS=0``) all rows are
        exported. The Excel file has normalized headers (``id_gestion``
        becomes ``id gestion``) and thin borders on every used cell.

        Omit all join parameters for a normal query. Provide
        ``join_connection``, ``join_sql``, ``source_key`` and ``target_key``
        together to join dataset 1 against dataset 2 in Python, even when the
        datasets come from different profiles; ``join_type`` and
        ``join_batch_size`` are only valid in join mode. Write, DDL, EXEC and
        multi-statement queries are always rejected.

        Args:
            connection_name: Connection profile for dataset 1 (``sql``).
            sql: Single read-only SELECT/WITH query for dataset 1.
            report_name: Base name for the ``.xlsx`` file and default sheet
                name. Unsafe characters are replaced with underscores; a
                timestamp and short suffix are appended to the final filename.
            sheet_name: Optional worksheet name. Defaults to the sanitized
                ``report_name``.
            max_rows: Optional row cap. Use ``0`` for all rows; omit (or pass
                null) to use ``REPORT_MAX_ROWS`` (default 0, which also means
                all rows). In join reports, it also caps the rows read from
                dataset 1. Negative values are rejected.
            join_connection: Optional connection profile for dataset 2. It can
                be the same profile or a different one.
            join_sql: Optional single read-only SELECT/WITH query for dataset 2.
            source_key: Column name in dataset 1 used for matching.
            target_key: Column name in dataset 2 used for matching.
            join_type: Join type for join mode, either ``left`` or ``inner``.
                Only valid together with the four join parameters.
            join_batch_size: Optional number of keys sent per ``IN (...)``
                query to dataset 2 in join mode. Defaults to
                ``JOIN_BATCH_SIZE`` (500).
        """

        with _tool_errors("generate_report"):
            return service.generate_report(
                connection_name,
                sql,
                report_name,
                sheet_name,
                max_rows,
                join_connection=join_connection,
                join_sql=join_sql,
                source_key=source_key,
                target_key=target_key,
                join_type=join_type,
                join_batch_size=join_batch_size,
            ).model_dump(mode="json", exclude_none=True)
