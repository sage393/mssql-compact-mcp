"""Excel report generation helpers.

The writer uses openpyxl in write-only mode to keep memory usage low for large
reports. Every cell in the used range receives a thin border, and headers are
normalized by replacing underscores with spaces while preserving their case.
"""

from __future__ import annotations

import base64
import math
import re
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_MAX_CELL_LENGTH = 32_767
_MAX_COLUMN_WIDTH = 60
_MIN_COLUMN_WIDTH = 10
_MAX_EXACT_INTEGER = 10**15
_DATETIME_FORMAT = "yyyy-mm-dd hh:mm:ss"
_DATE_FORMAT = "yyyy-mm-dd"
_TIME_FORMAT = "hh:mm:ss"

_THIN_SIDE = Side(style="thin", color="B0B0B0")
_CELL_BORDER = Border(
    left=_THIN_SIDE,
    right=_THIN_SIDE,
    top=_THIN_SIDE,
    bottom=_THIN_SIDE,
)
_HEADER_FILL = PatternFill(fill_type="solid", fgColor="1F4E78")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
_DATA_ALIGNMENT = Alignment(vertical="top")


def normalize_header(name: str) -> str:
    """Normalize a single Excel header.

    Underscores become spaces, repeated whitespace is collapsed, and the
    original case is preserved (``id_gestion`` becomes ``id gestion``).
    """

    text = str(name).replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text or "column"


def normalize_headers(columns: Sequence[str]) -> list[str]:
    """Normalize headers and make them unique without reintroducing underscores."""

    used: set[str] = set()
    result: list[str] = []

    for column in columns:
        base = normalize_header(column)
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base} ({suffix})"
            suffix += 1
        used.add(candidate)
        result.append(candidate)

    return result


def sanitize_report_name(name: str) -> str:
    """Return a filesystem-safe report name without path separators."""

    text = re.sub(r"[^\w.-]+", "_", str(name).strip())
    text = text.strip("._-")
    return text[:80] or "report"


def sanitize_sheet_name(name: str, fallback: str = "Report") -> str:
    """Return a valid Excel worksheet name."""

    text = re.sub(r"[\[\]:*?/\\]", " ", str(name))
    text = re.sub(r"\s+", " ", text).strip().strip("'")
    text = text[:31].strip()
    return text or fallback[:31].strip() or "Report"


def _safe_text(value: str) -> str:
    """Remove characters Excel rejects and neutralize formula prefixes."""

    text = ILLEGAL_CHARACTERS_RE.sub("", value)
    if len(text) > _MAX_CELL_LENGTH:
        text = text[:_MAX_CELL_LENGTH]
    if text and text[0] in "=+-@":
        text = "'" + text
    return text


def excel_cell(value: Any) -> tuple[Any, str | None]:
    """Convert a database value into an openpyxl value and number format.

    ``None`` becomes an empty string so the cell is still written and receives
    its border. Values that Excel cannot represent natively are converted to
    text.
    """

    if value is None:
        return "", None
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int):
        if abs(value) >= _MAX_EXACT_INTEGER:
            return _safe_text(str(value)), None
        return value, None
    if isinstance(value, float):
        if not math.isfinite(value):
            return _safe_text(str(value)), None
        return value, None
    if isinstance(value, Decimal):
        if not value.is_finite():
            return _safe_text(str(value)), None
        return value, None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.replace(tzinfo=None)
        return value, _DATETIME_FORMAT
    if isinstance(value, date):
        return value, _DATE_FORMAT
    if isinstance(value, time):
        if value.tzinfo is not None:
            value = value.replace(tzinfo=None)
        return value, _TIME_FORMAT
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii"), None
    if isinstance(value, UUID):
        return str(value), None
    if isinstance(value, timedelta):
        return _safe_text(str(value)), None
    return _safe_text(str(value)), None


def _display_length(value: Any, number_format: str | None) -> int:
    if number_format == _DATETIME_FORMAT:
        return 19
    if number_format == _DATE_FORMAT:
        return 10
    if number_format == _TIME_FORMAT:
        return 8
    if value is None:
        return 0
    return len(str(value))


def _styled_cell(worksheet: Any, value: Any, *, header: bool) -> WriteOnlyCell:
    cell = WriteOnlyCell(worksheet, value=value)
    cell.border = _CELL_BORDER
    if header:
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _HEADER_ALIGNMENT
    else:
        cell.alignment = _DATA_ALIGNMENT
    return cell


def write_excel_report(
    *,
    path: Path,
    sheet_name: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> int:
    """Write an Excel report and return the number of data rows written.

    The caller is responsible for normalizing ``columns``. Every cell in the
    used rectangular range receives a thin border, including empty values.
    """

    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(title=sanitize_sheet_name(sheet_name))
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A2"

    widths = [max(len(str(column)), _MIN_COLUMN_WIDTH - 2) for column in columns]
    worksheet.append([_styled_cell(worksheet, column, header=True) for column in columns])

    row_count = 0
    for row in rows:
        cells: list[WriteOnlyCell] = []
        for index in range(len(columns)):
            raw_value = row[index] if index < len(row) else None
            value, number_format = excel_cell(raw_value)
            cell = _styled_cell(worksheet, value, header=False)
            if number_format is not None:
                cell.number_format = number_format
            widths[index] = max(widths[index], _display_length(value, number_format))
            cells.append(cell)
        worksheet.append(cells)
        row_count += 1

    for index, width in enumerate(widths, start=1):
        letter = get_column_letter(index)
        worksheet.column_dimensions[letter].width = min(
            _MAX_COLUMN_WIDTH, max(_MIN_COLUMN_WIDTH, width + 2)
        )

    last_column = get_column_letter(max(len(columns), 1))
    worksheet.auto_filter.ref = f"A1:{last_column}{max(row_count + 1, 1)}"

    try:
        workbook.save(path)
    finally:
        workbook.close()

    return row_count
