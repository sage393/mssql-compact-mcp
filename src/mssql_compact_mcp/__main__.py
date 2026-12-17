"""Allow ``python -m mssql_compact_mcp`` to start the HTTP server."""

from __future__ import annotations

from .main import run

if __name__ == "__main__":
    run()
