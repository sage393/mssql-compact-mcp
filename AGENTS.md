# AGENTS.md

## Project

`mssql-legacy-mcp` is a conceptual, read-only MCP server for Microsoft SQL Server
2000 through 2025 and Azure SQL (SQL authentication only). It combines FastAPI,
FastMCP, and `pymssql`/FreeTDS.

Keep the package name, version `0.1.0`, and the `pymssql` driver unchanged
unless the user explicitly asks for a migration.

## Commands

Use `uv`, not `pip`, `poetry`, or manual virtual environments.

```bash
uv sync
uv run ruff format --check .
uv run ruff check .
uv run pytest -q
```

Run the tests on Python 3.14 in an isolated environment:

```bash
UV_PROJECT_ENVIRONMENT=.venv314 uv sync --python 3.14 --locked
UV_PROJECT_ENVIRONMENT=.venv314 uv run --python 3.14 ruff check .
UV_PROJECT_ENVIRONMENT=.venv314 uv run --python 3.14 pytest -q
```

Build and run:

```bash
uv build
uv run mssql-legacy-mcp
uv run mssql-legacy-mcp-stdio
```

## Architecture

- `src/mssql_legacy_mcp/core/config.py`: application settings and `.env` loading.
- `src/mssql_legacy_mcp/core/logging.py`: log level, log file resolution, stderr
  and rotating file handlers.
- `src/mssql_legacy_mcp/core/models.py`: Pydantic models, TDS and encryption types.
- `src/mssql_legacy_mcp/core/connection_manager.py`: profile loading, URL/field
  precedence, `${VAR}` interpolation, caching, and hot reload.
- `src/mssql_legacy_mcp/repositories/sqlserver_repository.py`: `pymssql`
  connections, metadata queries, `SET ROWCOUNT`, and retry behavior.
- `src/mssql_legacy_mcp/services/db_explorer_service.py`: read-only SQL validation,
  row-limit handling, and JSON-safe result serialization.
- `src/mssql_legacy_mcp/mcp/db_tools.py`: the five MCP tools and `ToolError` mapping.
- `src/mssql_legacy_mcp/wiring.py`: shared connection manager and service
  construction for the HTTP and stdio entrypoints.
- `src/mssql_legacy_mcp/stdio.py`: stdio transport entrypoint for local MCP
  clients that launch the process themselves.
- `src/mssql_legacy_mcp/main.py`: FastAPI application, `/health`, `/admin/*`, and
  FastMCP mounted at `/mcp`.
- `tests/conftest.py`: fake `pymssql` fixtures. The test suite never needs a live
  SQL Server.

## Non-negotiable invariants

- All repository artifacts must be in English: code, comments, docstrings, logs,
  errors, tests, README, examples, and MCP tool descriptions.
- `run_query` is always read-only. There is no opt-in for writes, even when a
  profile sets `readonly: false`.
- Accept only one `SELECT` or `WITH` statement. Reject writes, DDL, `EXEC`,
  `xp_*`, `SELECT INTO`, and multiple statements.
- Row limiting must use `SET ROWCOUNT`. Do not introduce `OFFSET/FETCH` or
  `ROW_NUMBER()`.
- Never expose passwords or credential-bearing URLs through tools, logs, or
  admin endpoints. Never log raw SQL text or row values either.
- Allowed TDS versions: `4.2`, `5.0`, `7.0`, `7.1`, `7.2`, `7.3`, `7.4`.
  Default is `7.4`; SQL Server 2000 uses `7.1`. TDS 8.0 is not supported.
- `encryption` and `read_only_intent` are optional. When unset, do not change the
  existing `pymssql.connect` behavior.
- Keep the MCP endpoint mounted exactly at `/mcp`.
- Both transports must register the same five tools through `register_tools`; do
  not duplicate tool logic or SQL policy in `stdio.py`.
- Keep the five existing tools unless the user explicitly requests another one:
  `list_connections`, `reload_connections`, `list_tables`, `describe_table`,
  `run_query`.

## Change checklist

When adding or changing a connection profile field:

1. Update `ConnectionProfileConfig` and `ResolvedConnection` in `core/models.py`.
2. Resolve explicit fields and URL query parameters in `connection_manager.py`.
3. Pass the value to `pymssql.connect` only when it is set and relevant.
4. Expose it in summaries/status only if it is not secret.
5. Update `connections.example.json`, `.env.example`, and `README.md`.
6. Add tests for URL parsing, field precedence, defaults, and pass-through.

When changing SQL validation or row limiting, add security regression tests and
keep the existing blocked-statement tests passing.

## Testing

- Tests must mock `pymssql`; do not require Docker or a live SQL Server.
- Real integration tests are manual and optional. Do not add them to the default
  test suite.
- SQL Server 2016 is Windows-only; there is no official Linux Docker image.
  Use a Windows VM/instance, or a 2017+ container with compatibility level 130
  as an approximation.
- SQL Server 2000 has no official container. Use a Windows VM/instance with
  TDS `7.1` and preferably `encryption: "off"`.
- Keep the suite green on Python 3.12 and 3.14.

## Code style

- Python 3.12+, full type hints, and `from __future__ import annotations`.
- Ruff line length is 100; lint rules are `E`, `F`, `I`, `B`, `UP`, `SIM`.
- Use English docstrings and error messages.
- Prefer small functions and dependency injection through the manager, repository,
  and service layers.
- Do not print or log credentials.

## Security

- Never commit `.env` or `connections.json`; only the example files belong in Git.
- Recommend database accounts with read-only permissions.
- `/admin/reload` is unauthenticated. Keep the server bound to `127.0.0.1` unless
  it is behind an authenticated proxy.
- Do not weaken the SQL allowlist or secret redaction to make a test pass.

## Scope guardrails

- Do not rename the package, change version `0.1.0`, or switch drivers unless the
  user explicitly asks.
- Do not add Entra ID, Windows integrated authentication, TDS 8.0 strict mode, or
  Always Encrypted support without an explicit request.
- Do not add production-hardening claims to the README: this is a conceptual
  implementation.
- Run `ruff` and `pytest` before committing. Use conventional commit messages.
