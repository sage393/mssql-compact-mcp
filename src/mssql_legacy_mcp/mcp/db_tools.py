"""FastMCP tool definitions for database exploration."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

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
    ) -> dict[str, Any]:
        """Run a single read-only SELECT/WITH query.

        Write and DDL statements are always rejected. Row limiting uses
        ``SET ROWCOUNT`` for SQL Server 2000 compatibility instead of
        ``OFFSET/FETCH`` or ``ROW_NUMBER()``.
        """

        with _tool_errors("run_query"):
            return service.run_query(connection_name, sql, limit).model_dump(mode="json")
