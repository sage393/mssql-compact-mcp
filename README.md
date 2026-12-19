# MSSQL Compact MCP

A Python MCP server for exploring Microsoft SQL Server databases from **SQL Server 2000 through 2025**, plus **Azure SQL Database** and **Azure SQL Managed Instance** with SQL authentication. It uses [`pymssql`](https://pypi.org/project/pymssql/) with a configurable FreeTDS `tds_version` per connection profile, and exposes its tools over Streamable HTTP with FastMCP mounted inside FastAPI.

It is designed to reduce LLM token usage: strict `SELECT`-only access, `SET ROWCOUNT` limits, compact result payloads, and Excel exports that keep large query outputs out of the model context.

This is a conceptual/reference implementation focused on read-only exploration and legacy compatibility. It is not hardened for production deployment.

## Features

- Token-efficient design: strict read-only SQL policy, row limits, compact responses, and Excel reports for large results.
- Connection profiles defined by `mssql://` URL, individual host/port fields, or both.
- `${VAR_NAME}` interpolation in URLs and individual fields.
- Explicit fields override values parsed from the URL.
- Optional TLS with `encryption` (`default`, `off`, `request`, `require`).
- Optional read-only intent for SQL Server 2012+ and Azure SQL.
- Two transports: Streamable HTTP at `/mcp` and stdio for local MCP clients that
  launch the server themselves.
- Hot reload of `.env` and `connections.json` through `reload_connections` or `POST /admin/reload`.
- Strict read-only SQL policy for every query, regardless of the profile's `readonly` flag.
- Row limiting with `SET ROWCOUNT`, compatible with SQL Server 2000 (no `OFFSET/FETCH` or `ROW_NUMBER()`).
- Optional in-memory left/inner join between two read-only queries, including queries against different profiles.
- Excel reports through `generate_report`, with full result export, joins across profiles, normalized headers, and bordered cells.
- Credential-free connection listings.
- Persistent server log with a configurable level and file path.
- Health and administration endpoints in FastAPI.

## Requirements

- Python 3.12 or newer (3.12 and 3.14 are supported).
- [`uv`](https://docs.astral.sh/uv/).
- Network access to the target SQL Server instance.

`pymssql` ships prebuilt wheels with the required FreeTDS client libraries for the supported Python versions.

## Install

```bash
git clone https://github.com/sage393/mssql-compact-mcp.git
cd mssql-compact-mcp
uv sync
```

The repository, package, and console scripts use hyphens (`mssql-compact-mcp`).
The importable Python module uses underscores (`mssql_compact_mcp`), because
Python identifiers cannot contain hyphens.

## Configuration

### 1. Environment file

Copy the example and edit the values:

```bash
cp .env.example .env
```

| Variable | Default | Description |
| --- | --- | --- |
| `DB_CONFIG_PATH` | `./connections.json` | Path to the connection profiles file. |
| `MCP_HOST` | `127.0.0.1` | FastAPI bind host. |
| `MCP_PORT` | `8000` | FastAPI bind port. |
| `MAX_LIMIT` | `1000` | Maximum accepted row limit for `run_query`. Larger values are clamped. |
| `DEFAULT_LOGIN_TIMEOUT` | `15` | Login timeout in seconds when a profile does not set one. |
| `DEFAULT_QUERY_TIMEOUT` | `30` | Query timeout in seconds when a profile does not set one. |
| `JOIN_BATCH_SIZE` | `500` | Maximum number of keys sent in each `IN (...)` query for the second dataset of a joined `run_query` or `generate_report`. |
| `REPORT_OUTPUT_DIR` | `./reports` | Directory where `generate_report` writes `.xlsx` files. Relative paths resolve from the working directory. |
| `REPORT_MAX_ROWS` | `0` | Maximum rows exported by `generate_report`. `0` means no limit. |
| `LOG_LEVEL` | `WARNING` | Minimum server log level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |
| `LOG_FILE` | `mssql-compact-mcp.log` next to `DB_CONFIG_PATH` | Log file path. Relative paths resolve from the working directory. |

### 2. Connection profiles

Copy the example file:

```bash
cp connections.example.json connections.json
```

The file has the following shape:

```json
{
  "connections": {
    "legacy2000": {
      "url": "mssql://${MSSQL_LEGACY_USER}:${MSSQL_LEGACY_PASSWORD}@legacy-db.local:1433/ERP?tds_version=7.1",
      "readonly": true
    },
    "sql2022": {
      "host": "${MSSQL_2022_HOST}",
      "port": 1433,
      "database": "Reporting",
      "user": "${MSSQL_2022_USER}",
      "password": "${MSSQL_2022_PASSWORD}",
      "tds_version": "7.4",
      "encryption": "require",
      "readonly": true,
      "read_only_intent": true,
      "login_timeout": 15,
      "query_timeout": 60
    },
    "azureSql": {
      "host": "${AZURE_SQL_HOST}",
      "port": 1433,
      "database": "${AZURE_SQL_DATABASE}",
      "user": "${AZURE_SQL_USER}",
      "password": "${AZURE_SQL_PASSWORD}",
      "tds_version": "7.4",
      "encryption": "require",
      "readonly": true,
      "login_timeout": 30,
      "query_timeout": 60
    }
  }
}
```

Supported profile fields:

| Field | Description |
| --- | --- |
| `url` | `mssql://user:password@host:port/database?tds_version=7.1` |
| `host` | SQL Server host name or IP address. |
| `port` | TCP port, default `1433`. |
| `database` | Database name. |
| `user` | Login name. |
| `password` | Login password. |
| `tds_version` | TDS protocol version. Defaults to `7.4`. |
| `encryption` | TLS mode: `default`, `off`, `request`, or `require`. Defaults to the FreeTDS setting. |
| `readonly` | Informational flag; all MCP queries are always read-only. |
| `read_only_intent` | Opt-in read-only intent for SQL Server 2012+ and Azure SQL. Requires SQL Server 2012 or newer. |
| `login_timeout` | Login timeout in seconds. |
| `query_timeout` | Query timeout in seconds. |
| `charset` | pymssql charset, default `UTF-8`. |

The URL also accepts `encryption`, `readonly`, `read_only_intent`, `login_timeout`, `query_timeout` (or `timeout`), and `charset` query parameters.

### Environment interpolation

Both `url` and individual fields support `${VAR_NAME}` placeholders:

```json
"password": "${MSSQL_PASSWORD}"
```

Resolution order:

1. Process environment variables.
2. Values from `.env`.

A missing variable makes that profile invalid. Other profiles remain usable, and the error is reported by `reload_connections`.

Placeholders are resolved in every string field, including `url`, `encryption`, `port`, `tds_version`, and timeout fields. For URL credentials, percent-encode reserved characters such as `@`, `:`, and `/`, or define the credentials as individual fields instead.

### Precedence

When a profile defines both `url` and individual fields, the individual fields win:

```json
{
  "url": "mssql://url_user:url_password@old-host:1433/old_db?tds_version=7.1",
  "host": "new-host",
  "database": "new_db",
  "user": "field_user",
  "password": "field_password",
  "tds_version": "7.4",
  "encryption": "require"
}
```

After resolution, `host`, `database`, `user`, and `password` are required.

`list_connections` reports `mode` as `url` when the connection identity comes only from the URL, and as `fields` when any explicit connection field is present. Invalid profiles are isolated: they appear as errors in the reload report while valid profiles remain usable.

### TDS versions

| SQL Server version | Recommended `tds_version` |
| --- | --- |
| SQL Server 2000 | `7.1` |
| SQL Server 2005 | `7.2` |
| SQL Server 2008 / 2008 R2 | `7.3` |
| SQL Server 2012 – 2025 | `7.4` |
| Azure SQL Database / Managed Instance | `7.4` |

Allowed values: `4.2`, `5.0`, `7.0`, `7.1`, `7.2`, `7.3`, `7.4`.

TDS `7.4` is also the value used by current SQL Server releases (2017, 2019, 2022, and 2025). TDS `8.0` is not supported by pymssql; passing `8.0` is interpreted by the driver as `7.1`.

### Encryption and TLS

Set `encryption` when the server requires TLS:

- `require`: only allow encrypted connections. Use it for Azure SQL and servers with Force Encryption.
- `request`: encrypt when the server supports it.
- `off`: disable encryption. Only for trusted networks and old servers.
- `default`: use the FreeTDS configuration.

Certificate validation and CA settings are controlled by FreeTDS (for example, `freetds.conf`), not by the connection profile.

TDS 8.0 "strict encryption" is **not** supported by pymssql. If a server is configured with strict encryption only, use a different driver such as `pyodbc` with ODBC Driver 18 or `mssql-python`.

### Read-only intent

`read_only_intent=true` passes `read_only=True` to pymssql, which asks the server for read-only intent. It is useful for AlwaysOn availability groups and Azure SQL read-only replicas. The option requires SQL Server 2012 or newer; leave it disabled for older servers.

This flag is optional and does not replace the SQL validator. `run_query` and `generate_report` always reject writes and DDL regardless of the profile settings.

### Authentication limitations

- Only SQL logins are supported through pymssql.
- Microsoft Entra ID (formerly Azure AD) authentication is not supported.
- Windows integrated authentication is not exposed by pymssql directly; it requires additional FreeTDS/Kerberos configuration.
- Azure SQL connections must use a SQL login and `encryption: "require"`.

## Run the server

```bash
cp .env.example .env
cp connections.example.json connections.json
uv run mssql-compact-mcp
```

Alternative:

```bash
uv run uvicorn mssql_compact_mcp.main:app --host 127.0.0.1 --port 8000
```

Or:

```bash
uv run python -m mssql_compact_mcp
```

Endpoints:

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Liveness check and profile count. |
| `GET` | `/admin/connections` | Credential-free profile summaries. |
| `POST` | `/admin/reload` | Close connections and hot-reload `.env` and `connections.json`. |
| `*` | `/mcp` | MCP Streamable HTTP endpoint. |

### Stdio mode

MCP clients that launch servers as child processes can use the stdio entrypoint
instead of HTTP:

```bash
uv run mssql-compact-mcp-stdio
```

The client speaks MCP over `stdin`/`stdout` and stops the process when it exits.
Stdio mode does not start FastAPI, so `/health` and `/admin/*` are unavailable;
use the MCP tools instead. Diagnostics are written to `stderr` and to the log file
described in [Logs and troubleshooting](#logs-and-troubleshooting), keeping
`stdout` clean for the protocol.

`.env` and `connections.json` are resolved relative to the process working
directory. Start the process from the repository root, set `cwd` in the client
configuration, or set `DB_CONFIG_PATH` to an absolute path.

### MCP client configuration

Point an MCP client at the HTTP endpoint:

```json
{
  "mcpServers": {
    "mssql-legacy": {
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

#### OpenCode 2.x

OpenCode V2 configures MCP servers under `mcp.servers`. Use a `local` server to
let OpenCode start and stop the process itself:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mssql-compact-mcp": {
        "type": "local",
        "command": [
          "uv", "run",
          "--no-sync",
          "--project", "C:\\mssql-compact-mcp",
          "mssql-compact-mcp-stdio"
        ],
        "cwd": "C:\\mssql-compact-mcp",
        "protocol": "legacy",
        "timeout": {
          "startup": 30000,
          "execution": 120000
        }
      }
    }
  }
}
```

Or register it from the CLI:

```bash
opencode mcp add mssql-compact-mcp -- uv run --no-sync --project /path/to/mssql-compact-mcp mssql-compact-mcp-stdio
```

Notes:

- Run `uv sync` once beforehand. `--no-sync` prevents OpenCode from resolving
  dependencies on every launch.
- `--project` points to the checkout that contains `pyproject.toml`.
- `cwd` lets `.env` and `connections.json` resolve. Alternatively set
  `DB_CONFIG_PATH` in the server `environment` object.
- `protocol: "legacy"` skips the `2026-07-28` probe; FastMCP currently answers
  with the classic `initialize` handshake.
- Use the absolute path to `uv`, or point `command` at
  `.venv/Scripts/mssql-compact-mcp-stdio.exe` on Windows, when OpenCode does not
  inherit your shell `PATH`.
- Add `"disabled": true` to keep the server configured without starting it, then
  connect on demand from `/mcps`.
- `environment` can pass `LOG_LEVEL` and `LOG_FILE`. With the default settings,
  the log is written inside `cwd`.
- With stdio, OpenCode starts the process when it opens the session or directory
  and stops it when the session closes. It does not start on the first tool call.

To keep using the HTTP server instead, configure a `remote` server:

```jsonc
{
  "mcp": {
    "servers": {
      "mssql-compact-mcp": {
        "type": "remote",
        "url": "http://127.0.0.1:8000/mcp",
        "oauth": false,
        "protocol": "legacy"
      }
    }
  }
}
```

### Logs and troubleshooting

The server writes its own diagnostics to a rotating file. By default it is
`mssql-compact-mcp.log` next to `connections.json`:

```text
./mssql-compact-mcp.log
C:\mssql-compact-mcp\mssql-compact-mcp.log
C:\ProgramData\mssql-compact-mcp\mssql-compact-mcp.log
```

Set `LOG_FILE` to use another path, and `LOG_LEVEL` to change verbosity. The
default `WARNING` level keeps the file quiet until something fails. The file
rotates at 5 MB with three backups.

The log records:

- profile configuration errors and missing or invalid configuration files;
- connection, reconnection, and query failures;
- tool errors, including unexpected exceptions with a traceback.

It never records passwords, credential-bearing URLs, SQL text, or row values.

Tail the log on Windows:

```powershell
Get-Content .\mssql-compact-mcp.log -Tail 50 -Wait
```

On Linux or macOS:

```bash
tail -f mssql-compact-mcp.log
```

Tool errors are also returned to the MCP client and appear in the conversation
(for example, in OpenCode). For transport or handshake problems, inspect
OpenCode's own log:

```bash
opencode debug paths log
```

That command prints the directory that contains `opencode.log` on any platform.

The console script and the stdio entrypoint configure file logging. Starting
`uvicorn mssql_compact_mcp.main:app` directly only writes to the console; if you
run the HTTP server as a Windows service, configure stdout/stderr redirection in
NSSM or WinSW.

## MCP tools

| Tool | Description |
| --- | --- |
| `list_connections()` | Lists profiles without passwords or credential-bearing URLs. |
| `reload_connections()` | Closes connections, reloads `.env` and `connections.json`, and returns each profile's status. |
| `list_tables(connection_name, schema="dbo")` | Lists tables and views using `INFORMATION_SCHEMA.TABLES`. |
| `describe_table(connection_name, table_name, schema="dbo")` | Returns columns, types, lengths/precision, nullability, defaults, and primary keys. |
| `run_query(connection_name, sql, limit=100, join_connection=None, join_sql=None, source_key=None, target_key=None, join_type="left", join_batch_size=None)` | Runs one read-only `SELECT`/`WITH` query with a `SET ROWCOUNT` limit, optionally joining a second read-only dataset in Python. Intended for small, case-specific checks. |
| `generate_report(connection_name, sql, report_name="report", sheet_name=None, max_rows=None, join_connection=None, join_sql=None, source_key=None, target_key=None, join_type="left", join_batch_size=None)` | Exports one read-only query or join to an Excel file and returns only the path and summary metadata. |

### Joined queries

`run_query` and `generate_report` can join two read-only datasets in a single tool call:

- `sql` runs against `connection_name` and is the first dataset.
- `join_sql` runs against `join_connection` and is the second dataset. The profiles can be the same or different (for example, SQL Server 2000 with `tds_version: "7.1"`).
- `source_key` and `target_key` identify the join columns in the first and second datasets.
- `join_type` is `"left"` (default) or `"inner"`.
- `join_batch_size` overrides `JOIN_BATCH_SIZE` for this call.

Both queries pass the read-only SQL policy. Unique non-null `source_key` values are sent to the second dataset through one or more read-only queries using `<target_key> IN (...)`. Numeric keys are formatted without quotes and string values escape single quotes as `''`. The match is performed in Python. `run_query` returns the usual `columns`, `rows`, `row_count`, `limit`, and `truncated` fields plus `dataset1_count`, `dataset2_count`, `matched_count`, `unmatched_count`, and `returned_count`; `generate_report` writes the joined rows to Excel and returns the same counters as metadata. Column names from the second dataset that collide with the first dataset are suffixed (`_2`, `_3`, ...); the second dataset's key column is not duplicated.

### `run_query` vs `generate_report`

- Use `run_query` for small, case-specific checks. It returns rows as JSON, defaults to `limit=100`, and clamps to `MAX_LIMIT` (default `1000`).
- Use `generate_report` when you need all rows, or when the result comes from a join between two profiles. It writes an `.xlsx` file and returns only the path and a small summary, so rows never flood the MCP conversation.

### Excel reports

`generate_report` exports the result of a normal query or a Python-side join to an `.xlsx` file:

```python
generate_report(
    connection_name="sql2022",
    sql="SELECT id_gestion, fecha, monto FROM dbo.gestion",
    report_name="gestion",
    max_rows=None,
)
```

Example response (no row values):

```json
{
  "connection_name": "sql2022",
  "path": "/absolute/path/reports/gestion_20261217_101500_ab12cd34.xlsx",
  "filename": "gestion_20261217_101500_ab12cd34.xlsx",
  "sheet_name": "gestion",
  "columns": ["id gestion", "fecha", "monto"],
  "row_count": 45231,
  "truncated": false,
  "size_bytes": 123456,
  "generated_at": "2026-12-17T10:15:00Z"
}
```

Formatting:

- Thin black borders on every used cell, including empty values within the used range.
- Bold headers without fill or special alignment.
- Headers are normalized by replacing underscores with spaces while preserving case (`id_gestion` becomes `id gestion`). Duplicate headers get a numeric suffix.
- Frozen header row, autofilter, visible Excel gridlines, and auto-sized columns (capped at 60 characters).
- Native date/time and numeric cells; binary values become base64 text; illegal Excel characters are removed; formula-like text is prefixed with `'`.
- `REPORT_OUTPUT_DIR` is created automatically. Filenames are `<report_name>_<UTC timestamp>_<random suffix>.xlsx`; SQL text is never used in filenames.
- `max_rows` overrides `REPORT_MAX_ROWS` for one call; `0` means no limit. In join reports, `max_rows` also limits the rows read from dataset 1.
- The path is local to the MCP server. In HTTP mode the client must access the same filesystem or share the directory.

### Query safety

Both `run_query` and `generate_report` always enforce a single read-only statement:

- Only `SELECT` or `WITH` may be the first keyword.
- `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `EXEC`, `EXECUTE`, `CREATE`, `MERGE`, `SELECT ... INTO`, `DBCC`, `BACKUP`, `RESTORE`, `SHUTDOWN`, `GRANT`, `REVOKE`, `DENY`, and `xp_*` are rejected.
- Multiple statements are rejected.
- Keywords inside comments or string literals are ignored.
- `run_query` rows are limited with `SET ROWCOUNT <limit>` and the session is reset with `SET ROWCOUNT 0`. Reports use `SET ROWCOUNT` only when `max_rows` or `REPORT_MAX_ROWS` sets a positive limit.

The `readonly` profile field is informational only. Setting it to `false` does **not** enable writes.

## Development

```bash
uv sync
uv run ruff check .
uv run pytest
```

### Test with Python 3.12 and 3.14

Use separate virtual environments so the default `.venv` is not replaced:

```bash
UV_PROJECT_ENVIRONMENT=.venv312 uv sync --python 3.12
UV_PROJECT_ENVIRONMENT=.venv312 uv run --python 3.12 ruff check .
UV_PROJECT_ENVIRONMENT=.venv312 uv run --python 3.12 pytest

UV_PROJECT_ENVIRONMENT=.venv314 uv sync --python 3.14
UV_PROJECT_ENVIRONMENT=.venv314 uv run --python 3.14 ruff check .
UV_PROJECT_ENVIRONMENT=.venv314 uv run --python 3.14 pytest
```

`uv` downloads the requested interpreter automatically when it is not installed.

### Optional: test against a real SQL Server 2022

The automated tests use a fake `pymssql`. To validate a real handshake, start SQL Server 2022 with Docker:

```bash
docker run --name mssql2022 \
  -e ACCEPT_EULA=Y \
  -e MSSQL_SA_PASSWORD='Str0ng!Passw0rd' \
  -p 1433:1433 \
  -d mcr.microsoft.com/mssql/server:2022-latest
```

Then create a profile pointing to `127.0.0.1` with `tds_version: "7.4"` and use `list_tables`, `describe_table`, `run_query`, or `generate_report`. Add `encryption: "require"` to test TLS. Remove the container with `docker rm -f mssql2022` when finished.

## Security notes

- Keep `.env` and `connections.json` out of version control (already covered by `.gitignore`).
- Use a database account with read-only permissions on the target database.
- The server never returns passwords or full connection URLs through MCP or admin endpoints.
- `POST /admin/reload` is unauthenticated; bind the server to `127.0.0.1` or put it behind an authenticated reverse proxy when exposing it to a network.

## License

MIT License. Copyright (c) 2026 Samuel González <sage393@gmail.com>. See [LICENSE](LICENSE).
