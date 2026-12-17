"""Tests for the stdio entrypoint used by local MCP clients."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from fastmcp import FastMCP

from mssql_compact_mcp import stdio
from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.stdio import create_stdio_server

EXPECTED_TOOLS = {
    "list_connections",
    "reload_connections",
    "list_tables",
    "describe_table",
    "run_query",
    "generate_report",
}


def test_stdio_server_registers_required_tools(settings: Settings) -> None:
    mcp = create_stdio_server(settings=settings)

    tools = asyncio.run(mcp.list_tools())

    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_stdio_server_uses_configured_profiles(
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    write_connections(
        {
            "legacy": {
                "host": "db.local",
                "database": "erp",
                "user": "alice",
                "password": "super-secret",
                "tds_version": "7.1",
            }
        }
    )
    mcp = create_stdio_server(settings=settings)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    payload = tools["list_connections"].fn()

    assert payload[0]["name"] == "legacy"
    assert "password" not in payload[0]
    assert "super-secret" not in str(payload)


def test_run_uses_stdio_transport(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    calls: list[tuple[str | None, bool | None]] = []
    configured: list[Settings] = []

    def fake_run(
        self: FastMCP,
        transport: str | None = None,
        show_banner: bool | None = None,
        **kwargs: Any,
    ) -> None:
        calls.append((transport, show_banner))

    monkeypatch.setattr(FastMCP, "run", fake_run)
    monkeypatch.setattr(stdio, "get_settings", lambda: settings)
    monkeypatch.setattr(stdio, "configure_logging", configured.append)

    stdio.run()

    assert calls == [("stdio", False)]
    assert configured == [settings]
