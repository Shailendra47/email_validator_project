"""
Turns pasted text and uploaded files into a list of (raw_value, source_name) pairs.
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections import Counter

from openpyxl import load_workbook


class ParseError(ValueError):
    """A file could not be read, or has no usable email column."""


_TOKEN_SPLIT = re.compile(r"[\s,;|\t]+")

HEADER_NAMES = frozenset({
    "email", "emails", "email id", "email_id", "email address", "email_address",
    "e-mail", "mail", "contact email", "contact_email",
})


def extract_candidates(text: str) -> list[str]:
    """
    Splits pasted text into candidate addresses.
    - One per line, or several per line separated by commas, semicolons, spaces or tabs.
    - When a line holds an address with '@', other words on that line (names, labels) are dropped.
    - Lines with no '@' are kept, so non-email entries show up as invalid.
    """
    candidates: list[str] = []
    for line in text.splitlines():
        tokens = [t for t in _TOKEN_SPLIT.split(line.strip()) if t]
        if not tokens:
            continue
        with_at = [t for t in tokens if "@" in t]
        candidates.extend(with_at if with_at else tokens)
    return candidates


def _is_email_header(cell: str) -> bool:
    name = cell.strip().lower()
    return name in HEADER_NAMES or "email" in name


def _split_cell(cell: str) -> list[str]:
    return extract_candidates(cell) if "@" in cell else [cell]


def _entries_from_table(rows: list[list[str]], filename: str) -> list[tuple[str, str]]:
    rows = [r for r in rows if any(cell for cell in r)]
    if not rows:
        return []

    header = rows[0]
    column = next((i for i, cell in enumerate(header) if _is_email_header(cell)), None)
    if column is not None:
        data = rows[1:]
    else:
        # No recognisable header: use the column that holds the most '@' values.
        counts: Counter[int] = Counter()
        for row in rows:
            for i, cell in enumerate(row):
                if "@" in cell:
                    counts[i] += 1
        if not counts:
            raise ParseError(f"{filename}: no email column found.")
        column = counts.most_common(1)[0][0]
        # A first row with no '@' in the detected column is a header, e.g. "Contact".
        first_cell = header[column] if column < len(header) else ""
        data = rows[1:] if "@" not in first_cell else rows

    entries: list[tuple[str, str]] = []
    for row in data:
        if column < len(row) and row[column]:
            entries.extend((item, filename) for item in _split_cell(row[column]))
    return entries


def _entries_from_text(text: str, filename: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    first_idx = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first_idx is not None:
        first = lines[first_idx].strip()
        if "@" not in first and first.lower() in HEADER_NAMES:
            lines = lines[first_idx + 1:]  # drop a header label such as "email"
    return [(item, filename) for item in extract_candidates("\n".join(lines))]


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _csv_rows(text: str) -> list[list[str]]:
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]


def _excel_rows(data: bytes, sheet: str | None) -> list[list[str]]:
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ParseError(f"Could not open the Excel file ({exc}).") from exc

    try:
        if sheet is None or str(sheet).strip() == "":
            worksheet = workbook.worksheets[0]
        elif str(sheet).strip().isdigit():
            index = int(sheet)
            if index >= len(workbook.worksheets):
                raise ParseError(f"Sheet number {index} does not exist in this workbook.")
            worksheet = workbook.worksheets[index]
        else:
            if sheet not in workbook.sheetnames:
                raise ParseError(
                    f"Sheet '{sheet}' not found. Available sheets: {', '.join(workbook.sheetnames)}."
                )
            worksheet = workbook[sheet]

        return [
            ["" if cell is None else str(cell).strip() for cell in row]
            for row in worksheet.iter_rows(values_only=True)
        ]
    finally:
        workbook.close()


def parse_upload(filename: str, data: bytes, sheet: str | None = None) -> list[tuple[str, str]]:
    """Parses one uploaded file. Raises ParseError with a readable message on failure."""
    ext = os.path.splitext(filename)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        return _entries_from_table(_excel_rows(data, sheet), filename)
    if ext == ".csv":
        return _entries_from_table(_csv_rows(_decode(data)), filename)
    if ext == ".txt":
        return _entries_from_text(_decode(data), filename)
    raise ParseError(f"{filename}: unsupported file type. Use .txt, .csv or .xlsx.")
