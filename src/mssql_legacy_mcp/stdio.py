"""Stdio entrypoint for MCP clients that launch the server as a child process."""

from __future__ import annotations

from fastmcp import FastMCP

from .core.config import Settings, get_settings
from .mcp.db_tools import register_tools
from .wiring import build_service


def create_stdio_server(settings: Settings | None = None) -> FastMCP:
    """Build a FastMCP server that speaks the stdio transport.

    This is meant for clients such as OpenCode that spawn the server themselves.
    When no explicit settings are supplied, ``get_settings`` is used as the
    settings factory so ``reload_connections`` can still reread ``.env``.
    """

    if settings is None:
        resolved_settings = get_settings()
        settings_factory = get_settings
    else:
        resolved_settings = settings
        settings_factory = None

    _, service = build_service(resolved_settings, settings_factory=settings_factory)

    mcp = FastMCP("mssql-legacy-mcp")
    register_tools(mcp, service)
    return mcp


def run() -> None:
    """Run the MCP server over stdio, without FastAPI or a network port."""

    create_stdio_server().run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    run()
