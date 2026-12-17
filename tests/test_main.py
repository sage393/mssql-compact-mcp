"""Tests for FastAPI health, admin endpoints, and MCP mounting."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.testclient import TestClient

from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.main import create_app


def test_health_admin_and_mcp_endpoints(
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
    app = create_app(settings=settings, settings_factory=lambda: settings)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["profiles"] == 1

        connections = client.get("/admin/connections")
        assert connections.status_code == 200
        payload = connections.json()
        assert payload[0]["name"] == "legacy"
        assert "password" not in payload[0]
        assert "super-secret" not in connections.text

        reload_response = client.post("/admin/reload")
        assert reload_response.status_code == 200
        assert reload_response.json()["connections"][0]["status"] == "ok"

        mcp_response = client.post("/mcp", json={})
        assert mcp_response.status_code != 404
