"""Tests for MCP tool registration and error translation."""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mssql_legacy_mcp.mcp.db_tools import register_tools
from mssql_legacy_mcp.services.db_explorer_service import DbExplorerService

EXPECTED_TOOLS = {
    "list_connections",
    "reload_connections",
    "list_tables",
    "describe_table",
    "run_query",
}


def test_registers_required_tools(service: DbExplorerService) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)

    tools = asyncio.run(mcp.list_tools())

    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_tool_translates_domain_errors_to_tool_errors(
    service: DbExplorerService,
) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    with pytest.raises(ToolError, match="read-only"):
        tools["run_query"].fn("legacy", "DELETE FROM users")


def test_list_connections_tool_returns_safe_payload(
    service: DbExplorerService,
) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    assert tools["list_connections"].fn() == []
