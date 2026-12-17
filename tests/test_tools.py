"""Tests for MCP tool registration and error translation."""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mssql_compact_mcp.mcp.db_tools import register_tools
from mssql_compact_mcp.services.db_explorer_service import DbExplorerService

EXPECTED_TOOLS = {
    "list_connections",
    "reload_connections",
    "list_tables",
    "describe_table",
    "run_query",
    "generate_report",
}


def test_registers_required_tools(service: DbExplorerService) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)

    tools = asyncio.run(mcp.list_tools())

    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_run_query_schema_documents_join_parameters(service: DbExplorerService) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    properties = tools["run_query"].parameters["properties"]

    assert "dataset 1" in properties["source_key"]["description"]
    assert "dataset 2" in properties["target_key"]["description"]
    assert "same profile or a different one" in properties["join_connection"]["description"]
    assert "final" in properties["limit"]["description"]
    assert properties["join_type"]["enum"] == ["left", "inner"]
    assert "JOIN_BATCH_SIZE" in properties["join_batch_size"]["description"]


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


def test_tool_failure_is_logged_without_sql_text(
    service: DbExplorerService,
) -> None:
    records: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = CaptureHandler()
    package_logger = logging.getLogger("mssql_compact_mcp")
    package_logger.addHandler(handler)
    try:
        mcp = FastMCP("test")
        register_tools(mcp, service)
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

        with pytest.raises(ToolError, match="read-only"):
            tools["run_query"].fn("legacy", "DELETE FROM users")
    finally:
        package_logger.removeHandler(handler)

    messages = [record.getMessage() for record in records]
    assert any("run_query" in message for message in messages)
    assert all("DELETE" not in message for message in messages)
