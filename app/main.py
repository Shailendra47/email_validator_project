"""
Email Validator - FastAPI application.

Run:   uvicorn app.main:app --reload
Open:  http://127.0.0.1:8000        (web page)
       http://127.0.0.1:8000/docs   (interactive API docs)
"""

from __future__ import annotations

import asyncio
import csv
import io
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from .database import (
        close_mongodb,
        create_db_record,
        delete_db_record,
        delete_history_record,
        export_db_records,
        get_collection_counts,
        get_database,
        get_validation_history,
        init_mongodb,
        list_db_records,
        ping_database,
        save_validation_history,
        save_validation_results,
        update_db_record,
    )
    from .exporter import _safe as safe_cell, build_excel_report
    from .parsing import ParseError, extract_candidates, parse_upload
    from .validator_core import sanitize_email, summarize, validate_batch
except (ImportError, ValueError):
    from database import (
        close_mongodb,
        create_db_record,
        delete_db_record,
        delete_history_record,
        export_db_records,
        get_collection_counts,
        get_database,
        get_validation_history,
        init_mongodb,
        list_db_records,
        ping_database,
        save_validation_history,
        save_validation_results,
        update_db_record,
    )
    from exporter import _safe as safe_cell, build_excel_report
    from parsing import ParseError, extract_candidates, parse_upload
    from validator_core import sanitize_email, summarize, validate_batch

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
IMAGE_DIR = STATIC_DIR / "image"

MAX_FILES = 50
MAX_FILE_BYTES = 10 * 1024 * 1024        # 10 MB per file
MAX_TEXT_BYTES = 1024 * 1024             # 1 MB of pasted text (about 50,000 addresses)
MAX_ADDRESSES = 20_000                   # addresses per run
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_mongodb()
    yield
    await close_mongodb()


app = FastAPI(
    title="Email Validator API",
    version="1.0.0",
    description="Validate and clean email lists from pasted text or .txt, .csv and .xlsx files.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/image", StaticFiles(directory=IMAGE_DIR), name="image")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health", tags=["meta"])
async def health(details: bool = False) -> dict:
    if not details:
        return {"status": "ok"}
    db_status = await ping_database()
    return {"status": "ok", "database": db_status}


@app.get("/api/db/status", tags=["meta"])
async def db_status() -> dict:
    """Returns the current MongoDB Atlas connection status and diagnostic info."""
    status = await ping_database()
    if status.get("connected"):
        status["collections"] = await get_collection_counts()
    return status


@app.get("/api/history", tags=["validation"])
async def history(limit: int = 20) -> list[dict]:
    """Retrieves recent validation batches stored in MongoDB Atlas."""
    return await get_validation_history(limit=limit)


@app.post("/api/validate", tags=["validation"])
async def validate(
    text: str = Form(default="", description="Pasted emails: one per line or separated by commas/spaces"),
    dedup: bool = Form(default=True, description="Keep only the first copy of each address"),
    exclude_roles: bool = Form(default=False, description="Remove role inboxes such as info@ and sales@"),
    sheet: str = Form(default="", description="Excel sheet name or number (default: first sheet)"),
    files: list[UploadFile] = File(default=[], description=".txt, .csv, .xlsx or .xlsm files"),
) -> dict:
    """Validates pasted text and/or uploaded files and returns every row with its verdict."""
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Too many files. The limit is {MAX_FILES} per run.")
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise HTTPException(status_code=413, detail="Pasted text is too large (1 MB limit). Upload a file instead.")

    entries: list[tuple[str, str]] = []
    problems: list[str] = []

    if text.strip():
        entries.extend((item, "Pasted text") for item in extract_candidates(text))

    for upload in files:
        if not upload.filename:
            continue
        data = await upload.read()
        if not data:
            problems.append(f"{upload.filename}: the file is empty and was skipped.")
            continue
        if len(data) > MAX_FILE_BYTES:
            problems.append(f"{upload.filename}: larger than 10 MB and was skipped.")
            continue
        try:
            entries.extend(parse_upload(upload.filename, data, sheet.strip() or None))
        except ParseError as exc:
            problems.append(str(exc))

    if not entries:
        raise HTTPException(
            status_code=400,
            detail="No email addresses found. Paste some emails or upload a file first.",
        )
    if len(entries) > MAX_ADDRESSES:
        raise HTTPException(
            status_code=413,
            detail=f"Too many addresses ({len(entries)}). The limit is {MAX_ADDRESSES} per run.",
        )

    rows = await run_in_threadpool(validate_batch, entries, dedup=dedup, exclude_roles=exclude_roles)
    summary_data = summarize(rows)

    record_id = None
    saved_counts = {"valid": 0, "invalid": 0}
    try:
        record_id = await asyncio.wait_for(
            save_validation_history({
                "summary": summary_data,
                "entry_count": len(entries),
                "problems": problems,
                "options": {"dedup": dedup, "exclude_roles": exclude_roles},
            }),
            timeout=2.0,
        )
        if record_id:
            saved_counts = await asyncio.wait_for(
                save_validation_results(rows, batch_id=record_id),
                timeout=3.0,
            )
    except Exception:
        pass

    return {
        "summary": summary_data,
        "results": rows,
        "problems": problems,
        "record_id": record_id,
        "mongodb_saved": saved_counts,
    }


class ExportRequest(BaseModel):
    results: list[dict] = Field(..., max_length=MAX_ADDRESSES)


@app.post("/api/export/xlsx", tags=["export"])
def export_xlsx(payload: ExportRequest) -> Response:
    """Returns an Excel workbook with Valid, Invalid and All results sheets."""
    content = build_excel_report(payload.results)
    return Response(
        content=content,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="email_validation_report.xlsx"'},
    )


class DbRecordCreate(BaseModel):
    collection: str = Field(default="valid", description="Target collection: 'valid' or 'invalid'")
    email: str = Field(..., min_length=1, max_length=320)
    reason: str = Field(default="", max_length=255)
    source: str = Field(default="Manual Entry", max_length=120)


class DbRecordUpdate(BaseModel):
    email: str | None = Field(default=None, max_length=320)
    reason: str | None = Field(default=None, max_length=255)
    source: str | None = Field(default=None, max_length=120)
    target_collection: str | None = Field(default=None, description="Move record to 'valid' or 'invalid'")


def _require_db():
    if get_database() is None:
        raise HTTPException(status_code=503, detail="Database is not connected.")


@app.get("/api/db/records", tags=["database"])
async def db_list_records(
    collection: str = Query(default="valid"),
    search: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=25, ge=1, le=200),
) -> dict:
    """Lists paginated records from validated_mail or invalid_mail."""
    try:
        return await list_db_records(collection, search=search, page=page, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/db/records", tags=["database"], status_code=201)
async def db_create_record(payload: DbRecordCreate) -> dict:
    """Creates a new email record in MongoDB Atlas."""
    _require_db()
    clean_email = sanitize_email(payload.email)
    if not clean_email or "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    try:
        created = await create_db_record(
            payload.collection,
            email=clean_email,
            reason=payload.reason,
            source=payload.source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": created}


@app.put("/api/db/records/{collection}/{record_id}", tags=["database"])
async def db_update_record(collection: str, record_id: str, payload: DbRecordUpdate) -> dict:
    """Updates an email record or moves it between Valid and Removed collections."""
    _require_db()
    clean_email = None
    if payload.email is not None:
        clean_email = sanitize_email(payload.email)
        if not clean_email or "@" not in clean_email:
            raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    try:
        updated = await update_db_record(
            collection,
            record_id,
            email=clean_email,
            reason=payload.reason,
            source=payload.source,
            target_collection=payload.target_collection,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    return {"item": updated}


@app.delete("/api/db/records/{collection}/{record_id}", tags=["database"])
async def db_delete_record(collection: str, record_id: str) -> dict:
    """Deletes a record from validated_mail or invalid_mail."""
    _require_db()
    try:
        deleted = await delete_db_record(collection, record_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Record not found.")
    return {"deleted": True, "id": record_id}


@app.delete("/api/db/history/{record_id}", tags=["database"])
async def db_delete_history(record_id: str) -> dict:
    """Deletes a validation history entry from MongoDB Atlas."""
    _require_db()
    try:
        deleted = await delete_history_record(record_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="History record not found.")
    return {"deleted": True, "id": record_id}


@app.get("/api/db/export", tags=["database"])
async def db_export(
    collection: str = Query(default="valid", description="'valid', 'invalid', or 'all'"),
    format: str = Query(default="csv", description="'csv', 'txt', or 'xlsx'"),
    search: str = Query(default=""),
) -> Response:
    """Downloads records directly from MongoDB Atlas in CSV, TXT, or XLSX format."""
    fmt = format.strip().lower()
    if fmt not in ("csv", "txt", "xlsx"):
        raise HTTPException(status_code=400, detail="Format must be 'csv', 'txt', or 'xlsx'.")
    try:
        rows = await export_db_records(collection, search=search)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    col_slug = collection.strip().lower()
    if fmt == "xlsx":
        content = await run_in_threadpool(build_excel_report, rows)
        return Response(
            content=content,
            media_type=XLSX_MIME,
            headers={"Content-Disposition": f'attachment; filename="db_{col_slug}_emails.xlsx"'},
        )

    if fmt == "txt":
        lines = "\n".join(r.get("email", "") for r in rows if r.get("email"))
        return Response(
            content=lines.encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="db_{col_slug}_emails.txt"'},
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Email", "Valid", "Reason", "Source", "Created At"])
    for r in rows:
        writer.writerow([
            safe_cell(r.get("email", "")),
            "Yes" if r.get("is_valid") else "No",
            safe_cell(r.get("reason", "")),
            safe_cell(r.get("source", "")),
            safe_cell(r.get("created_at") or ""),
        ])
    return Response(
        content=("\ufeff" + buf.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="db_{col_slug}_emails.csv"'},
    )


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
