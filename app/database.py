"""
MongoDB Atlas integration module.
Loads credentials and configuration from .env via python-dotenv.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

# Load environment variables from project root .env file
ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"
if ENV_FILE.exists():
    load_dotenv(dotenv_path=ENV_FILE)
else:
    load_dotenv()

logger = logging.getLogger("email_validator.database")

MONGODB_URI: str = os.getenv("MONGODB_URI", "").strip()
MONGODB_DB_NAME: str = os.getenv("MONGODB_DB_NAME", "email_validator_db").strip()
VALID_COLLECTION: str = os.getenv("MONGODB_VALID_COLLECTION", "validated_mail").strip()
INVALID_COLLECTION: str = os.getenv("MONGODB_INVALID_COLLECTION", "invalid_mail").strip()
HISTORY_COLLECTION: str = os.getenv("MONGODB_HISTORY_COLLECTION", "validation_history").strip()

client: AsyncIOMotorClient | None = None
db: AsyncIOMotorDatabase | None = None


def is_mongodb_configured() -> bool:
    """Checks whether a valid MongoDB URI is configured."""
    return bool(MONGODB_URI and not MONGODB_URI.startswith("mongodb+srv://<"))


async def init_mongodb() -> None:
    """Initializes the MongoDB client on application startup."""
    global client, db
    if not is_mongodb_configured():
        logger.info("MongoDB Atlas URI not set in .env. Running in offline/in-memory mode.")
        return

    try:
        client = AsyncIOMotorClient(
            MONGODB_URI,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
        )
        db = client[MONGODB_DB_NAME]
        await client.admin.command("ping")
        logger.info("Successfully connected to MongoDB Atlas (database: %s)", MONGODB_DB_NAME)
    except Exception as exc:
        logger.warning("Could not connect to MongoDB Atlas: %s. Operating without persistence.", exc)


async def close_mongodb() -> None:
    """Closes the MongoDB connection on application shutdown."""
    global client, db
    if client is not None:
        client.close()
        client = None
        db = None
        logger.info("Closed MongoDB Atlas connection.")


def get_database() -> AsyncIOMotorDatabase | None:
    """Returns the current MongoDB database instance, or None if not connected."""
    return db


async def ping_database() -> dict[str, Any]:
    """Tests the database connection and returns diagnostic details."""
    if not is_mongodb_configured():
        return {
            "configured": False,
            "connected": False,
            "database": None,
            "message": "MONGODB_URI is not set or contains default placeholder in .env",
        }

    if client is None:
        return {
            "configured": True,
            "connected": False,
            "database": MONGODB_DB_NAME,
            "message": "MongoDB client is not initialized",
        }

    try:
        await client.admin.command("ping")
        return {
            "configured": True,
            "connected": True,
            "database": MONGODB_DB_NAME,
            "message": "Connected to MongoDB Atlas successfully",
        }
    except Exception as exc:
        return {
            "configured": True,
            "connected": False,
            "database": MONGODB_DB_NAME,
            "message": f"Connection failed: {exc}",
        }


async def save_validation_history(record: dict[str, Any]) -> str | None:
    """
    Saves a summary of a validation batch into the 'validation_history' collection.
    Returns the string ID of the inserted document, or None if DB is not connected.
    """
    database = get_database()
    if database is None:
        return None

    try:
        data = {
            "created_at": datetime.now(timezone.utc),
            **record,
        }
        res = await database[HISTORY_COLLECTION].insert_one(data)
        return str(res.inserted_id)
    except Exception as exc:
        logger.error("Failed to save validation history to MongoDB: %s", exc)
        return None


async def save_validation_results(rows: list[dict[str, Any]], batch_id: str | None = None) -> dict[str, int]:
    """
    Saves validated email results into their dedicated collections:
      - valid emails into 'validated_mail'
      - invalid emails into 'invalid_mail'
    """
    database = get_database()
    if database is None or not rows:
        return {"valid": 0, "invalid": 0}

    now = datetime.now(timezone.utc)
    valid_docs = []
    invalid_docs = []

    for row in rows:
        item = {
            "email": row.get("email"),
            "original": row.get("original"),
            "is_valid": bool(row.get("is_valid")),
            "reason": row.get("reason"),
            "source": row.get("source"),
            "created_at": now,
        }
        if batch_id:
            item["batch_id"] = batch_id

        if row.get("is_valid"):
            valid_docs.append(item)
        else:
            invalid_docs.append(item)

    saved_valid = 0
    saved_invalid = 0

    try:
        if valid_docs:
            res_val = await database[VALID_COLLECTION].insert_many(valid_docs, ordered=False)
            saved_valid = len(res_val.inserted_ids)
        if invalid_docs:
            res_inv = await database[INVALID_COLLECTION].insert_many(invalid_docs, ordered=False)
            saved_invalid = len(res_inv.inserted_ids)
    except Exception as exc:
        logger.error("Error saving validation rows to MongoDB collections: %s", exc)

    return {"valid": saved_valid, "invalid": saved_invalid}


async def get_collection_counts() -> dict[str, int]:
    """Returns document counts for validated_mail and invalid_mail collections."""
    database = get_database()
    if database is None:
        return {VALID_COLLECTION: 0, INVALID_COLLECTION: 0}
    try:
        val_count = await database[VALID_COLLECTION].estimated_document_count()
        inv_count = await database[INVALID_COLLECTION].estimated_document_count()
        return {VALID_COLLECTION: val_count, INVALID_COLLECTION: inv_count}
    except Exception as exc:
        logger.error("Error fetching collection counts: %s", exc)
        return {VALID_COLLECTION: 0, INVALID_COLLECTION: 0}


async def get_validation_history(limit: int = 20) -> list[dict[str, Any]]:
    """Retrieves recent validation history records."""
    database = get_database()
    if database is None:
        return []

    try:
        cursor = database[HISTORY_COLLECTION].find({}).sort("created_at", -1).limit(limit)
        results = await cursor.to_list(length=limit)
        for item in results:
            if "_id" in item:
                item["id"] = str(item.pop("_id"))
            if isinstance(item.get("created_at"), datetime):
                item["created_at"] = item["created_at"].isoformat()
        return results
    except Exception as exc:
        logger.error("Failed to query validation history: %s", exc)
        return []


def resolve_collection_name(collection_key: str) -> str:
    """Maps 'valid'/'invalid' (or literal collection names) to a valid MongoDB collection."""
    key = (collection_key or "").strip().lower()
    if key in ("valid", VALID_COLLECTION.lower()):
        return VALID_COLLECTION
    if key in ("invalid", INVALID_COLLECTION.lower()):
        return INVALID_COLLECTION
    raise ValueError("Invalid collection. Expected 'valid' or 'invalid'.")


def _build_search_query(search: str) -> dict[str, Any]:
    term = (search or "").strip()
    if not term:
        return {}
    pattern = re.escape(term)
    return {
        "$or": [
            {"email": {"$regex": pattern, "$options": "i"}},
            {"original": {"$regex": pattern, "$options": "i"}},
            {"reason": {"$regex": pattern, "$options": "i"}},
            {"source": {"$regex": pattern, "$options": "i"}},
        ]
    }


def _serialize_record(doc: dict[str, Any], default_valid: bool = True) -> dict[str, Any]:
    created = doc.get("created_at")
    if isinstance(created, datetime):
        created = created.isoformat()
    email = doc.get("email") or ""
    original = doc.get("original") or email
    return {
        "id": str(doc["_id"]) if "_id" in doc else "",
        "email": email,
        "original": original,
        "is_valid": bool(doc.get("is_valid", default_valid)),
        "reason": doc.get("reason") or ("Valid" if default_valid else "Invalid"),
        "source": doc.get("source") or "Database",
        "status": doc.get("status") or ("Valid" if doc.get("is_valid", default_valid) else "Invalid"),
        "created_at": created,
    }


def _parse_object_id(record_id: str) -> ObjectId:
    try:
        return ObjectId(record_id)
    except (InvalidId, TypeError) as exc:
        raise ValueError("Invalid record ID format.") from exc


async def list_db_records(
    collection_key: str,
    search: str = "",
    page: int = 1,
    limit: int = 50,
) -> dict[str, Any]:
    """Returns paginated, searchable documents from validated_mail or invalid_mail."""
    col_name = resolve_collection_name(collection_key)
    database = get_database()
    if database is None:
        return {"items": [], "total": 0, "page": page, "limit": limit, "pages": 0, "connected": False}

    query = _build_search_query(search)
    col = database[col_name]
    total = await col.count_documents(query) if query else await col.estimated_document_count()
    skip = max(0, (page - 1) * limit)
    cursor = col.find(query).sort([("created_at", -1), ("_id", -1)]).skip(skip).limit(limit)
    docs = await cursor.to_list(length=limit)
    default_valid = col_name == VALID_COLLECTION
    pages = (total + limit - 1) // limit if limit > 0 else 0
    return {
        "items": [_serialize_record(d, default_valid=default_valid) for d in docs],
        "total": total,
        "page": page,
        "limit": limit,
        "pages": pages,
        "connected": True,
    }


async def create_db_record(
    collection_key: str,
    email: str,
    reason: str = "",
    source: str = "Manual Entry",
) -> dict[str, Any] | None:
    """Inserts a new email record into validated_mail or invalid_mail."""
    col_name = resolve_collection_name(collection_key)
    database = get_database()
    if database is None:
        return None

    is_valid = col_name == VALID_COLLECTION
    clean_reason = (reason or "").strip() or ("Valid" if is_valid else "Removed manually")
    clean_source = (source or "").strip() or "Manual Entry"
    doc: dict[str, Any] = {
        "email": email,
        "original": email,
        "is_valid": is_valid,
        "reason": clean_reason,
        "source": clean_source,
        "created_at": datetime.now(timezone.utc),
    }
    res = await database[col_name].insert_one(doc)
    doc["_id"] = res.inserted_id
    return _serialize_record(doc, default_valid=is_valid)


async def update_db_record(
    collection_key: str,
    record_id: str,
    *,
    email: str | None = None,
    reason: str | None = None,
    source: str | None = None,
    target_collection: str | None = None,
) -> dict[str, Any] | None:
    """Updates an email record or moves it between validated_mail and invalid_mail."""
    src_col_name = resolve_collection_name(collection_key)
    oid = _parse_object_id(record_id)
    database = get_database()
    if database is None:
        return None

    src_col = database[src_col_name]
    existing = await src_col.find_one({"_id": oid})
    if existing is None:
        return None

    dst_col_name = resolve_collection_name(target_collection) if target_collection else src_col_name
    is_valid = dst_col_name == VALID_COLLECTION

    updated_email = email if email is not None else (existing.get("email") or "")
    updated_reason = (
        reason.strip()
        if reason is not None
        else (existing.get("reason") or ("Valid" if is_valid else "Invalid"))
    )
    updated_source = (
        source.strip()
        if source is not None
        else (existing.get("source") or "Database")
    )

    if dst_col_name != src_col_name:
        new_doc = {
            **existing,
            "email": updated_email,
            "original": updated_email,
            "is_valid": is_valid,
            "reason": updated_reason or ("Valid" if is_valid else "Removed manually"),
            "source": updated_source or "Database",
            "updated_at": datetime.now(timezone.utc),
        }
        new_doc.pop("_id", None)
        ins = await database[dst_col_name].insert_one(new_doc)
        await src_col.delete_one({"_id": oid})
        new_doc["_id"] = ins.inserted_id
        return _serialize_record(new_doc, default_valid=is_valid)

    updates = {
        "email": updated_email,
        "original": updated_email,
        "is_valid": is_valid,
        "reason": updated_reason,
        "source": updated_source,
        "updated_at": datetime.now(timezone.utc),
    }
    await src_col.update_one({"_id": oid}, {"$set": updates})
    merged = {**existing, **updates}
    return _serialize_record(merged, default_valid=is_valid)


async def delete_db_record(collection_key: str, record_id: str) -> bool:
    """Deletes a single record by ID from validated_mail or invalid_mail."""
    col_name = resolve_collection_name(collection_key)
    oid = _parse_object_id(record_id)
    database = get_database()
    if database is None:
        return False

    res = await database[col_name].delete_one({"_id": oid})
    return res.deleted_count > 0


async def delete_history_record(record_id: str) -> bool:
    """Deletes a single validation history summary record by ID."""
    oid = _parse_object_id(record_id)
    database = get_database()
    if database is None:
        return False

    res = await database[HISTORY_COLLECTION].delete_one({"_id": oid})
    return res.deleted_count > 0


async def export_db_records(
    collection_key: str = "all",
    search: str = "",
    max_rows: int = 100_000,
) -> list[dict[str, Any]]:
    """Fetches records from MongoDB Atlas for export in CSV, TXT, or XLSX format."""
    database = get_database()
    if database is None:
        return []

    key = (collection_key or "all").strip().lower()
    if key == "all":
        targets = [(VALID_COLLECTION, True), (INVALID_COLLECTION, False)]
    else:
        col_name = resolve_collection_name(key)
        targets = [(col_name, col_name == VALID_COLLECTION)]

    query = _build_search_query(search)
    per_col_limit = max_rows if len(targets) == 1 else max_rows // 2
    rows: list[dict[str, Any]] = []
    for col_name, default_valid in targets:
        cursor = database[col_name].find(query).sort([("created_at", -1), ("_id", -1)]).limit(per_col_limit)
        docs = await cursor.to_list(length=per_col_limit)
        rows.extend(_serialize_record(d, default_valid=default_valid) for d in docs)
    return rows
