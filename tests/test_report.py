"""Tests for Excel report generation and formatting."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from openpyxl import load_workbook

from mssql_compact_mcp.core.config import Settings
from mssql_compact_mcp.core.errors import (
    InvalidArgumentError,
    InvalidLimitError,
    ReportError,
    SqlValidationError,
)
from mssql_compact_mcp.core.models import ReportResult
from mssql_compact_mcp.mcp.db_tools import register_tools
from mssql_compact_mcp.services.db_explorer_service import DbExplorerService
from mssql_compact_mcp.services.excel_report import (
    normalize_header,
    normalize_headers,
    sanitize_report_name,
    sanitize_sheet_name,
)


def configure_profiles(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    profiles: dict[str, dict[str, Any]],
) -> None:
    base: dict[str, Any] = {
        "host": "db.local",
        "database": "erp",
        "user": "alice",
        "password": "secret",
        "tds_version": "7.1",
    }
    payload: dict[str, dict[str, Any]] = {}
    for name, overrides in profiles.items():
        profile = dict(base)
        profile.update(overrides)
        payload[name] = profile
    write_connections(payload)
    service.reload_connections()


def assert_thin_borders(worksheet: Any, max_row: int, max_col: int) -> None:
    for row in worksheet.iter_rows(min_row=1, max_row=max_row, min_col=1, max_col=max_col):
        for cell in row:
            for side_name in ("left", "right", "top", "bottom"):
                side = getattr(cell.border, side_name)
                assert side.style == "thin"
                assert side.color.rgb == "FF000000"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("id_gestion", "id gestion"),
        ("ID_GESTION", "ID GESTION"),
        ("  nombre__completo  ", "nombre completo"),
        ("", "column"),
    ],
)
def test_normalize_header_preserves_case_and_replaces_underscores(raw: str, expected: str) -> None:
    assert normalize_header(raw) == expected


def test_normalize_headers_deduplicates_without_underscores() -> None:
    assert normalize_headers(["id_gestion", "id gestion"]) == [
        "id gestion",
        "id gestion (2)",
    ]


def test_sanitize_report_name_removes_path_components() -> None:
    assert sanitize_report_name("../../evil name") == "evil_name"
    assert sanitize_report_name("gestión 2026") == "gestión_2026"
    assert sanitize_report_name("") == "report"


def test_sanitize_sheet_name_removes_invalid_characters() -> None:
    assert sanitize_sheet_name("bad[]:*?/\\name") == "bad name"
    assert len(sanitize_sheet_name("x" * 100)) <= 31


def test_generate_report_writes_all_rows_and_metadata(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["id_gestion", "nombre_completo"],
        [(index, f"name {index}") for index in range(1, 6)],
    )

    result = service.generate_report(
        "legacy", "SELECT id_gestion, nombre_completo FROM dbo.gestion", "gestion"
    )

    assert isinstance(result, ReportResult)
    assert result.columns == ["id gestion", "nombre completo"]
    assert result.row_count == 5
    assert result.truncated is False
    assert result.max_rows is None
    path = Path(result.path)
    assert path.is_file()
    assert path.parent == settings.report_output_dir.resolve()
    assert result.filename == path.name

    workbook = load_workbook(path)
    worksheet = workbook[result.sheet_name]
    assert worksheet.max_row == 6
    assert worksheet.max_column == 2
    assert [cell.value for cell in worksheet[1]] == ["id gestion", "nombre completo"]
    assert [cell.value for cell in worksheet[2]] == [1, "name 1"]
    workbook.close()


def test_report_borders_every_used_cell_including_empty_values(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["id_gestion", "nombre", "extra"],
        [(1, "Ana", None), (2, "Luis", "X")],
    )

    result = service.generate_report("legacy", "SELECT 1", "borders")

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet.max_row == 3
    assert worksheet.max_column == 3
    assert worksheet["C2"].value is None
    assert_thin_borders(worksheet, max_row=3, max_col=3)
    workbook.close()


def test_report_header_is_bold_and_frozen(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["id_gestion", "nombre"], [(1, "Ana")])

    result = service.generate_report("legacy", "SELECT 1", "styles")

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    header = worksheet["A1"]
    assert header.font.bold is True
    assert header.fill.fill_type is None
    assert header.alignment.horizontal is None
    assert worksheet.freeze_panes == "A2"
    assert worksheet.auto_filter.ref == "A1:B2"
    assert worksheet.sheet_view.showGridLines is True
    assert worksheet.column_dimensions["A"].width >= 10
    workbook.close()


def test_report_respects_max_rows_and_reports_truncation(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [(index,) for index in range(5)],
    )

    result = service.generate_report("legacy", "SELECT 1", "limited", max_rows=2)

    assert result.row_count == 2
    assert result.max_rows == 2
    assert result.truncated is True
    executed = [sql for sql, _ in fake_pymssql.connections[0].executed]
    assert "SET ROWCOUNT 2" in executed
    assert "SET ROWCOUNT 0" in executed

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet.max_row == 3
    workbook.close()


def test_report_uses_report_max_rows_setting(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    settings.report_max_rows = 3
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [(index,) for index in range(5)],
    )

    result = service.generate_report("legacy", "SELECT 1", "configured")

    assert result.max_rows == 3
    assert result.row_count == 3
    assert result.truncated is True


def test_report_max_rows_zero_is_unlimited(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    settings.report_max_rows = 2
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [(index,) for index in range(5)],
    )

    result = service.generate_report("legacy", "SELECT 1", "unlimited", max_rows=0)

    assert result.max_rows is None
    assert result.row_count == 5
    assert result.truncated is False


def test_report_is_not_limited_by_run_query_max_limit(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    settings.max_limit = 2
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [(index,) for index in range(5)],
    )

    result = service.generate_report("legacy", "SELECT 1", "independent")

    assert result.row_count == 5
    assert result.truncated is False


def test_report_joins_datasets_across_profiles(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(
        service,
        write_connections,
        {
            "sql2022": {"tds_version": "7.4"},
            "legacy2000": {"tds_version": "7.1"},
        },
    )

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return (
                ["id_cliente", "nombre"],
                [(1, "Ana"), (2, "Luis"), (3, "Carla")],
            )
        return (
            ["id_cliente", "campo_extra"],
            [(1, "A"), (1, "A2"), (3, "C")],
        )

    fake_pymssql.handler = handler

    result = service.generate_report(
        "sql2022",
        "SELECT id_cliente, nombre FROM dbo.clientes",
        "join",
        join_connection="legacy2000",
        join_sql="SELECT id_cliente, campo_extra FROM dbo.other",
        source_key="id_cliente",
        target_key="id_cliente",
        join_type="left",
    )

    assert result.join_connection == "legacy2000"
    assert result.columns == ["id cliente", "nombre", "campo extra"]
    assert result.row_count == 4
    assert result.dataset1_count == 3
    assert result.dataset2_count == 3
    assert result.matched_count == 2
    assert result.unmatched_count == 1
    assert result.returned_count == 4
    assert result.truncated is False

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet.max_row == 5
    assert [cell.value for cell in worksheet[1]] == [
        "id cliente",
        "nombre",
        "campo extra",
    ]
    assert [cell.value for cell in worksheet[2]] == [1, "Ana", "A"]
    workbook.close()


def test_report_join_respects_max_rows(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    def handler(
        sql: str, params: tuple[Any, ...] | None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "FROM dbo.clientes" in sql:
            return ["id"], [(1,), (2,), (3,)]
        return ["id", "extra"], [(1, "A"), (2, "B"), (3, "C")]

    fake_pymssql.handler = handler

    result = service.generate_report(
        "legacy",
        "SELECT id FROM dbo.clientes",
        "join-limited",
        max_rows=2,
        join_connection="legacy",
        join_sql="SELECT id, extra FROM dbo.other",
        source_key="id",
        target_key="id",
    )

    assert result.row_count == 2
    assert result.truncated is True
    assert result.dataset1_count == 3
    assert result.returned_count == 2


def test_report_serializes_legacy_types(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    identifier = UUID("12345678-1234-5678-1234-567812345678")
    fake_pymssql.handler = lambda sql, params: (
        ["created", "day", "clock", "amount", "payload", "identifier", "elapsed", "flag"],
        [
            (
                datetime(2024, 1, 2, 3, 4, 5),
                date(2024, 1, 2),
                time(3, 4, 5),
                Decimal("12.50"),
                b"\x01\x02",
                identifier,
                timedelta(seconds=90),
                True,
            )
        ],
    )

    result = service.generate_report("legacy", "SELECT 1", "types")

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet["A2"].value == datetime(2024, 1, 2, 3, 4, 5)
    assert worksheet["A2"].number_format == "yyyy-mm-dd hh:mm:ss"
    assert worksheet["B2"].value.date() == date(2024, 1, 2)
    assert worksheet["B2"].number_format == "yyyy-mm-dd"
    assert worksheet["C2"].value == time(3, 4, 5)
    assert worksheet["C2"].number_format == "hh:mm:ss"
    assert float(worksheet["D2"].value) == 12.5
    assert worksheet["E2"].value == "AQI="
    assert worksheet["F2"].value == str(identifier)
    assert worksheet["G2"].value == "0:01:30"
    assert worksheet["H2"].value is True
    workbook.close()


def test_report_removes_illegal_characters_and_escapes_formulas(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["value"],
        [("a\x00b",), ("=1+1",), ("+cmd",), ("-cmd",), ("@cmd",)],
    )

    result = service.generate_report("legacy", "SELECT 1", "unsafe-text")

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet["A2"].value == "ab"
    assert worksheet["A3"].value == "'=1+1"
    assert worksheet["A4"].value == "'+cmd"
    assert worksheet["A5"].value == "'-cmd"
    assert worksheet["A6"].value == "'@cmd"
    workbook.close()


def test_report_truncates_long_strings(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["value"], [("x" * 40_000,)])

    result = service.generate_report("legacy", "SELECT 1", "long-text")

    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert len(worksheet["A2"].value) == 32_767
    workbook.close()


def test_report_with_empty_result_writes_headers_only(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["id_gestion", "nombre"], [])

    result = service.generate_report("legacy", "SELECT 1", "empty")

    assert result.row_count == 0
    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert worksheet.max_row == 1
    assert worksheet.auto_filter.ref == "A1:B1"
    assert_thin_borders(worksheet, max_row=1, max_col=2)
    workbook.close()


def test_report_rejects_query_without_columns(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: ([], [])

    with pytest.raises(InvalidArgumentError, match="no columns"):
        service.generate_report("legacy", "SELECT 1", "no-columns")


def test_report_deduplicates_normalized_headers(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["id_gestion", "id_gestion"], [(1, 2)])

    result = service.generate_report("legacy", "SELECT 1", "duplicates")

    assert result.columns == ["id gestion", "id gestion (2)"]
    workbook = load_workbook(result.path)
    worksheet = workbook[result.sheet_name]
    assert [cell.value for cell in worksheet[1]] == ["id gestion", "id gestion (2)"]
    workbook.close()


def test_report_sanitizes_filename_and_sheet_name(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])

    result = service.generate_report(
        "legacy",
        "SELECT secret FROM dbo.secret",
        "../../evil name",
        sheet_name="Resumen []",
    )

    path = Path(result.path)
    assert path.parent == settings.report_output_dir.resolve()
    assert result.filename.startswith("evil_name_")
    assert result.sheet_name == "Resumen"
    assert "secret" not in result.filename.lower()
    assert "SELECT" not in result.filename


def test_report_rejects_unsafe_sql_before_connecting(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(SqlValidationError):
        service.generate_report("legacy", "DELETE FROM users")

    assert fake_pymssql.connections == []


def test_report_requires_complete_join_arguments(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(InvalidArgumentError, match="required together"):
        service.generate_report("legacy", "SELECT 1", join_connection="legacy")


def test_report_rejects_negative_max_rows(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})

    with pytest.raises(InvalidLimitError, match="max_rows"):
        service.generate_report("legacy", "SELECT 1", max_rows=-1)


def test_report_write_failure_raises_report_error(
    service: DbExplorerService,
    settings: Settings,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
    tmp_path: Path,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (["value"], [(1,)])
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    settings.report_output_dir = blocked / "reports"

    with pytest.raises(ReportError, match="Could not write report file"):
        service.generate_report("legacy", "SELECT 1", "blocked")


def test_generate_report_tool_returns_compact_metadata(
    service: DbExplorerService,
    write_connections: Callable[[dict[str, dict[str, Any]]], None],
    fake_pymssql: Any,
) -> None:
    configure_profiles(service, write_connections, {"legacy": {}})
    fake_pymssql.handler = lambda sql, params: (
        ["id", "description"],
        [(index, "x" * 200) for index in range(500)],
    )
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    payload = tools["generate_report"].fn("legacy", "SELECT 1", "compact")

    assert "rows" not in payload
    assert payload["row_count"] == 500
    assert "max_rows" not in payload
    assert "join_connection" not in payload
    assert len(json.dumps(payload)) < 2000
    assert Path(payload["path"]).is_file()


def test_generate_report_tool_translates_errors(service: DbExplorerService) -> None:
    mcp = FastMCP("test")
    register_tools(mcp, service)
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}

    with pytest.raises(ToolError, match="read-only"):
        tools["generate_report"].fn("legacy", "DELETE FROM users")
