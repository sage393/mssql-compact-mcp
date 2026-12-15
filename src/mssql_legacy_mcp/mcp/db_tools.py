"""FastMCP tool definitions for database exploration."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..core.errors import MssqlLegacyError
from ..services.db_explorer_service import DbExplorerService


def register_tools(mcp: FastMCP, service: DbExplorerService) -> None:
    """Register every MCP tool on the given server."""

    @mcp.tool
    def list_connections() -> list[dict[str, Any]]:
        """List configured SQL Server connection profiles.

        Passwords and credential-bearing URLs are never returned.
        """

        try:
            return [summary.model_dump(mode="json") for summary in service.list_connections()]
        except MssqlLegacyError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    def reload_connections() -> dict[str, Any]:
        """Close active connections and reload ``.env`` and ``connections.json``.

        This works without restarting the server and returns the state of every
        configured profile.
        """

        try:
            return service.reload_connections().model_dump(mode="json")
        except MssqlLegacyError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    def list_tables(connection_name: str, schema: str = "dbo") -> list[dict[str, Any]]:
        """List tables and views in a schema.

        Uses ``INFORMATION_SCHEMA.TABLES`` so it works on SQL Server 2000
        through 2025 and Azure SQL.
        """

        try:
            return [
                table.model_dump(mode="json")
                for table in service.list_tables(connection_name, schema)
            ]
        except MssqlLegacyError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool
    def describe_table(
        connection_name: str,
        table_name: str,
        schema: str = "dbo",
    ) -> dict[str, Any]:
        """Describe columns, data types, nullability, and primary keys of a table."""

        try:
            return service.describe_table(connection_name, table_name, schema).model_dump(
                mode="json"
            )
        except MssqlLegacyError as exc:
            raise ToolError(str(exc)) from exc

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

        try:
            return service.run_query(connection_name, sql, limit).model_dump(mode="json")
        except MssqlLegacyError as exc:
            raise ToolError(str(exc)) from exc
