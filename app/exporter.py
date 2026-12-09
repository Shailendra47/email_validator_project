"""Builds the downloadable Excel report (Valid, Invalid and All results sheets)."""

from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

HEADER_FILL = PatternFill("solid", fgColor="2563EB")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def _safe(value):
    """Stops spreadsheet apps from running a cell as a formula (CSV/Excel injection)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _write_sheet(ws, headers: list[str], data: list[list]) -> None:
    ws.append(headers)
    for cell in ws[1]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    for row in data:
        ws.append([_safe(v) for v in row])
    ws.freeze_panes = "A2"
    if data:
        ws.auto_filter.ref = ws.dimensions
    for col_index, header in enumerate(headers, start=1):
        longest = max([len(str(header))] + [len(str(row[col_index - 1])) for row in data])
        ws.column_dimensions[ws.cell(row=1, column=col_index).column_letter].width = min(longest + 2, 60)


def build_excel_report(rows: list[dict]) -> bytes:
    workbook = Workbook()

    valid_rows = [r for r in rows if r.get("is_valid")]
    invalid_rows = [r for r in rows if not r.get("is_valid")]

    ws_valid = workbook.active
    ws_valid.title = "Valid"
    _write_sheet(
        ws_valid,
        ["Valid email", "Reason", "Source"],
        [[r.get("email", ""), r.get("reason", ""), r.get("source", "")] for r in valid_rows],
    )

    _write_sheet(
        workbook.create_sheet("Invalid"),
        ["Original entry", "Reason", "Verification status", "Source"],
        [[r.get("original", ""), r.get("reason", ""), r.get("status", ""), r.get("source", "")]
         for r in invalid_rows],
    )

    _write_sheet(
        workbook.create_sheet("All results"),
        ["Source", "Original", "Email", "Status", "Reason", "Kept"],
        [[r.get("source", ""), r.get("original", ""), r.get("email", ""), r.get("status", ""),
          r.get("reason", ""), "Yes" if r.get("is_valid") else "No"] for r in rows],
    )

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
