"""Stdio entrypoint for MCP clients that launch the server as a child process."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastmcp import FastMCP

from .core.config import Settings, get_settings
from .core.logging import configure_logging, resolve_log_file
from .mcp.db_tools import register_tools
from .wiring import build_service

logger = logging.getLogger(__name__)


def create_stdio_server(
    settings: Settings | None = None,
    *,
    settings_factory: Callable[[], Settings] | None = None,
) -> FastMCP:
    """Build a FastMCP server that speaks the stdio transport.

    This is meant for clients such as OpenCode that spawn the server themselves.
    When no explicit settings are supplied, ``get_settings`` is used as the
    settings factory so ``reload_connections`` can still reread ``.env``.
    """

    resolved_settings = settings if settings is not None else get_settings()
    factory = settings_factory
    if factory is None and settings is None:
        factory = get_settings

    _, service = build_service(resolved_settings, settings_factory=factory)

    mcp = FastMCP("mssql-compact-mcp")
    register_tools(mcp, service)
    return mcp


def run() -> None:
    """Run the MCP server over stdio, without FastAPI or a network port."""

    settings = get_settings()
    configure_logging(settings)
    logger.info(
        "Starting MSSQL Compact MCP over stdio (config: %s, log: %s)",
        settings.db_config_path,
        resolve_log_file(settings),
    )
    create_stdio_server(settings, settings_factory=get_settings).run(
        transport="stdio",
        show_banner=False,
    )


if __name__ == "__main__":
    run()
