"""FastAPI application exposing MCP tools plus health and admin endpoints."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.utilities.lifespan import combine_lifespans

from .core.config import Settings, get_settings
from .core.logging import configure_logging
from .core.models import ConnectionSummary, ResetReport
from .mcp.db_tools import register_tools
from .wiring import build_service

APP_VERSION = "0.1.0"
logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    settings_factory: Callable[[], Settings] | None = None,
) -> FastAPI:
    """Build the FastAPI application with the MCP server mounted at ``/mcp``."""

    if settings_factory is not None:
        factory = settings_factory
    elif settings is not None:

        def factory() -> Settings:
            return settings
    else:
        factory = get_settings
    resolved_settings = settings if settings is not None else factory()
    manager, service = build_service(resolved_settings, settings_factory=factory)

    mcp = FastMCP("mssql-compact-mcp")
    register_tools(mcp, service)
    mcp_app = mcp.http_app(path="/mcp")

    app = FastAPI(
        title="MSSQL Compact MCP",
        description=(
            "Token-efficient read-only MCP server for Microsoft SQL Server 2000 through "
            "2025 and Azure SQL with strict SELECT-only queries, SET ROWCOUNT limits, "
            "compact results, and Excel exports."
        ),
        version=APP_VERSION,
        lifespan=combine_lifespans(mcp_app.lifespan),
    )
    app.state.settings = resolved_settings
    app.state.connection_manager = manager
    app.state.db_explorer_service = service

    @app.get("/", include_in_schema=False)
    def index() -> dict[str, str]:
        return {
            "name": "MSSQL Compact MCP",
            "health": "/health",
            "connections": "/admin/connections",
            "reload": "/admin/reload",
            "mcp": "/mcp",
        }

    @app.get("/health")
    def health() -> dict[str, Any]:
        profiles = service.list_connections()
        return {
            "status": "ok",
            "version": APP_VERSION,
            "profiles": len(profiles),
            "mcp_endpoint": "/mcp",
        }

    @app.get("/admin/connections", response_model=list[ConnectionSummary])
    def admin_connections() -> list[ConnectionSummary]:
        return service.list_connections()

    @app.post("/admin/reload", response_model=ResetReport)
    def admin_reload() -> ResetReport:
        return service.reload_connections()

    app.mount("/", mcp_app)
    return app


app = create_app()


def run() -> None:
    """Run the HTTP server using settings from the environment."""

    settings = get_settings()
    configure_logging(settings)
    logger.info(
        "Starting MSSQL Compact MCP %s over HTTP on %s:%s (config: %s)",
        APP_VERSION,
        settings.mcp_host,
        settings.mcp_port,
        settings.db_config_path,
    )
    application = create_app(settings=settings, settings_factory=get_settings)
    uvicorn.run(application, host=settings.mcp_host, port=settings.mcp_port)


if __name__ == "__main__":
    run()
