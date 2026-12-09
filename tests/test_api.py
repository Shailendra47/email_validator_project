import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import main
from app.main import app

client = TestClient(app)


def test_index_serves_html():
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Clean your email list" in r.text


def test_static_assets_are_served():
    assert client.get("/static/css/style.css").status_code == 200
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/image/logo.png").status_code == 200
    assert client.get("/image/logo.png").status_code == 200
    assert client.get("/static/image/info_icon.png").status_code == 200
    assert client.get("/image/info_icon.png").status_code == 200


def test_health():
    assert client.get("/api/health").json() == {"status": "ok"}


def test_validate_pasted_text():
    r = client.post("/api/validate", data={
        "text": "aarav@google.com\nnot-an-email.com\nuser@nonexist.com\naarav@google.com\njohn@gmail.com",
        "dedup": "true",
        "exclude_roles": "false",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["total"] == 5
    assert body["summary"]["valid"] == 2
    assert body["summary"]["invalid"] == 3
    assert body["summary"]["duplicates"] == 1
    assert body["problems"] == []
    kept = sorted(row["email"] for row in body["results"] if row["is_valid"])
    assert kept == ["aarav@google.com", "john@gmail.com"]


def test_validate_with_dedup_off_keeps_duplicates():
    r = client.post("/api/validate", data={"text": "a@google.com\na@google.com", "dedup": "false"})
    assert r.json()["summary"]["valid"] == 2


def test_validate_exclude_roles_option():
    r = client.post("/api/validate", data={"text": "info@google.com\nsam@google.com", "exclude_roles": "true"})
    assert r.json()["summary"]["valid"] == 1


def test_validate_uploaded_csv_txt_and_xlsx_together():
    csv_bytes = b"name,email\nAarav,aarav@google.com\nBad,not-valid\n"
    txt_bytes = b"priya@microsoft.com\nthrowaway@mailinator.com\n"
    wb_buf = io.BytesIO()
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Leads"
    ws.append(["Email Address"])
    ws.append(["john@gmail.com"])
    wb.save(wb_buf)

    r = client.post(
        "/api/validate",
        data={"text": "extra@google.com"},
        files=[
            ("files", ("leads.csv", csv_bytes, "text/csv")),
            ("files", ("list.txt", txt_bytes, "text/plain")),
            ("files", ("book.xlsx", wb_buf.getvalue(),
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
        ],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["total"] == 6  # 1 pasted + 2 csv + 2 txt + 1 xlsx
    sources = {row["source"] for row in body["results"]}
    assert sources == {"Pasted text", "leads.csv", "list.txt", "book.xlsx"}
    valid = {row["email"] for row in body["results"] if row["is_valid"]}
    assert valid == {"extra@google.com", "aarav@google.com", "priya@microsoft.com", "john@gmail.com"}


def test_bad_file_is_reported_as_problem_and_good_files_still_processed():
    r = client.post(
        "/api/validate",
        data={},
        files=[
            ("files", ("people.csv", b"name,phone\nAsha,1\n", "text/csv")),
            ("files", ("ok.txt", b"aarav@google.com\n", "text/plain")),
        ],
    )
    body = r.json()
    assert r.status_code == 200
    assert body["summary"]["total"] == 1
    assert any("no email column" in p for p in body["problems"])


def test_unsupported_upload_is_reported_not_crashing():
    r = client.post(
        "/api/validate",
        data={"text": "aarav@google.com"},
        files=[("files", ("doc.pdf", b"%PDF-1.4", "application/pdf"))],
    )
    assert r.status_code == 200
    assert any("unsupported file type" in p for p in r.json()["problems"])


def test_empty_request_returns_400():
    r = client.post("/api/validate", data={"text": "   "})
    assert r.status_code == 400
    assert "No email addresses found" in r.json()["detail"]


def test_too_many_files_returns_400():
    files = [("files", (f"f{i}.txt", b"a@google.com", "text/plain")) for i in range(main.MAX_FILES + 1)]
    r = client.post("/api/validate", data={}, files=files)
    assert r.status_code == 400
    assert "Too many files" in r.json()["detail"]


def test_too_many_addresses_returns_413(monkeypatch):
    monkeypatch.setattr(main, "MAX_ADDRESSES", 3)
    r = client.post("/api/validate", data={"text": "a@google.com\nb@google.com\nc@google.com\nd@google.com"})
    assert r.status_code == 413


def test_oversized_text_is_rejected():
    big = ("a@google.com\n" * 300_000)  # about 3.6 MB, over the 1 MB field limit
    r = client.post("/api/validate", data={"text": big})
    assert r.status_code in (400, 413)
    assert "1 MB" in r.text or "exceeded maximum size" in r.text


def test_export_xlsx_has_three_sheets_and_protects_formulas():
    rows = client.post("/api/validate", data={"text": "aarav@google.com\nbad\n=HYPERLINK(\"x\")"}).json()["results"]
    r = client.post("/api/export/xlsx", json={"results": rows})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert "email_validation_report.xlsx" in r.headers["content-disposition"]

    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Valid", "Invalid", "All results"]
    assert wb["Valid"]["A2"].value == "aarav@google.com"
    invalid_values = [wb["Invalid"].cell(row=i, column=1).value for i in range(2, wb["Invalid"].max_row + 1)]
    assert "'=HYPERLINK(\"x\")" in invalid_values  # formula neutralised with a leading quote


def test_export_rejects_bad_payload():
    r = client.post("/api/export/xlsx", json={"wrong": []})
    assert r.status_code == 422


def test_security_headers_present():
    r = client.get("/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
