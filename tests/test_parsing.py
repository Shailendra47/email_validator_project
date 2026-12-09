import io

import pytest
from openpyxl import Workbook

from app.parsing import ParseError, parse_upload


def emails_of(entries):
    return [e for e, _ in entries]


def make_xlsx(sheets: dict[str, list[list]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_csv_with_header_detects_email_column_among_others():
    data = b"name,company,email\nAarav,Google,aarav@google.com\nPriya,Microsoft,priya@microsoft.com\n"
    entries = parse_upload("leads.csv", data)
    assert emails_of(entries) == ["aarav@google.com", "priya@microsoft.com"]
    assert all(src == "leads.csv" for _, src in entries)


def test_csv_without_header_uses_the_column_with_at_signs():
    data = b"Aarav,aarav@google.com\nPriya,priya@microsoft.com\n"
    assert emails_of(parse_upload("x.csv", data)) == ["aarav@google.com", "priya@microsoft.com"]


def test_csv_semicolon_delimiter_is_sniffed():
    data = b"name;email\nAarav;aarav@google.com\n"
    assert emails_of(parse_upload("x.csv", data)) == ["aarav@google.com"]


def test_csv_keeps_non_email_cells_under_email_header_as_invalid_entries():
    data = b"email\naarav@google.com\nnot an email\n"
    assert emails_of(parse_upload("x.csv", data)) == ["aarav@google.com", "not an email"]


def test_csv_blank_cells_are_skipped():
    data = b"email\n\naarav@google.com\n,\n"
    assert emails_of(parse_upload("x.csv", data)) == ["aarav@google.com"]


def test_csv_without_any_email_is_an_error():
    with pytest.raises(ParseError, match="no email column"):
        parse_upload("people.csv", b"name,phone\nAsha,123\n")


def test_txt_one_per_line():
    data = b"aarav@google.com\r\npriya@microsoft.com\r\nnot-an-email.com\r\n"
    assert emails_of(parse_upload("list.txt", data)) == [
        "aarav@google.com", "priya@microsoft.com", "not-an-email.com",
    ]


def test_txt_drops_header_label_line():
    data = b"Email\naarav@google.com\n"
    assert emails_of(parse_upload("list.txt", data)) == ["aarav@google.com"]


def test_txt_comma_separated_values():
    data = b"aarav@google.com, priya@microsoft.com; john@gmail.com"
    assert emails_of(parse_upload("list.txt", data)) == [
        "aarav@google.com", "priya@microsoft.com", "john@gmail.com",
    ]


def test_txt_utf8_bom_is_removed():
    data = "\ufeffaarav@google.com\n".encode("utf-8")
    assert emails_of(parse_upload("list.txt", data)) == ["aarav@google.com"]


def test_xlsx_first_sheet_by_default():
    data = make_xlsx({
        "Leads": [["name", "email"], ["Aarav", "aarav@google.com"]],
        "Other": [["email"], ["ignored@example.org"]],
    })
    assert emails_of(parse_upload("leads.xlsx", data)) == ["aarav@google.com"]


def test_xlsx_select_sheet_by_name_and_index():
    data = make_xlsx({
        "Leads": [["email"], ["first@google.com"]],
        "Other": [["email"], ["second@google.com"]],
    })
    assert emails_of(parse_upload("x.xlsx", data, sheet="Other")) == ["second@google.com"]
    assert emails_of(parse_upload("x.xlsx", data, sheet="1")) == ["second@google.com"]


def test_xlsx_unknown_sheet_is_a_clear_error():
    data = make_xlsx({"Leads": [["email"], ["a@google.com"]]})
    with pytest.raises(ParseError, match="Sheet 'Missing' not found"):
        parse_upload("x.xlsx", data, sheet="Missing")


def test_xlsx_without_email_column_detects_by_content():
    data = make_xlsx({"Sheet1": [["Name", "Contact"], ["Asha", "asha@company.io"]]})
    assert emails_of(parse_upload("x.xlsx", data)) == ["asha@company.io"]


def test_corrupt_xlsx_is_a_clear_error():
    with pytest.raises(ParseError, match="Could not open the Excel file"):
        parse_upload("broken.xlsx", b"this is not a workbook")


def test_unsupported_extension_is_rejected():
    with pytest.raises(ParseError, match="unsupported file type"):
        parse_upload("data.pdf", b"%PDF")
