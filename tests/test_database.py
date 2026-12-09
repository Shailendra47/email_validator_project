import asyncio
import pytest
from fastapi.testclient import TestClient

from app.database import (
    get_validation_history,
    is_mongodb_configured,
    ping_database,
    save_validation_history,
)
from app.main import app

client = TestClient(app)


def test_is_mongodb_configured_with_placeholder(monkeypatch):
    monkeypatch.setattr("app.database.MONGODB_URI", "mongodb+srv://<username>:<password>@cluster0.abcde.mongodb.net/")
    assert not is_mongodb_configured()


def test_is_mongodb_configured_when_empty(monkeypatch):
    monkeypatch.setattr("app.database.MONGODB_URI", "")
    assert not is_mongodb_configured()


def test_is_mongodb_configured_with_valid_string(monkeypatch):
    monkeypatch.setattr("app.database.MONGODB_URI", "mongodb+srv://user:pass@cluster.mongodb.net/test")
    assert is_mongodb_configured()


def test_ping_database_when_unconfigured(monkeypatch):
    monkeypatch.setattr("app.database.MONGODB_URI", "")
    res = asyncio.run(ping_database())
    assert res["configured"] is False
    assert res["connected"] is False


def test_save_and_get_history_without_db():
    # When DB is None, these functions return None and [] safely without raising exceptions
    saved_id = asyncio.run(save_validation_history({"summary": {"total": 10, "valid": 5}}))
    assert saved_id is None

    history = asyncio.run(get_validation_history())
    assert isinstance(history, list)


def test_api_health_default():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_api_health_with_details():
    r = client.get("/api/health?details=true")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert "database" in data


def test_api_db_status():
    r = client.get("/api/db/status")
    assert r.status_code == 200
    data = r.json()
    assert "configured" in data
    assert "connected" in data


def test_api_history_endpoint():
    r = client.get("/api/history")
    assert r.status_code == 200
    assert isinstance(r.json(), list)


def test_api_db_records_when_disconnected():
    r = client.get("/api/db/records?collection=valid")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["connected"] is False


def test_api_db_records_invalid_collection():
    r = client.get("/api/db/records?collection=unknown")
    assert r.status_code == 400


def test_api_db_crud_and_export(monkeypatch):
    from bson import ObjectId

    sample_id = str(ObjectId())
    store = [
        {
            "id": sample_id,
            "email": "alice@example.com",
            "original": "alice@example.com",
            "is_valid": True,
            "reason": "Valid",
            "source": "Manual Entry",
            "status": "Valid",
            "created_at": "2026-11-26T12:00:00+00:00",
        }
    ]

    monkeypatch.setattr("app.main.get_database", lambda: object())

    async def fake_create(col, email, reason="", source="Manual Entry"):
        doc = {
            "id": str(ObjectId()),
            "email": email,
            "original": email,
            "is_valid": col == "valid",
            "reason": reason or "Valid",
            "source": source,
            "status": "Valid",
            "created_at": "2026-11-26T12:05:00+00:00",
        }
        store.append(doc)
        return doc

    async def fake_update(col, rid, *, email=None, reason=None, source=None, target_collection=None):
        for item in store:
            if item["id"] == rid:
                if email is not None:
                    item["email"] = email
                if reason is not None:
                    item["reason"] = reason
                if source is not None:
                    item["source"] = source
                if target_collection is not None:
                    item["is_valid"] = target_collection == "valid"
                return item
        return None

    async def fake_delete(col, rid):
        before = len(store)
        store[:] = [d for d in store if d["id"] != rid]
        return len(store) < before

    async def fake_export(col="all", search="", max_rows=100000):
        return list(store)

    monkeypatch.setattr("app.main.create_db_record", fake_create)
    monkeypatch.setattr("app.main.update_db_record", fake_update)
    monkeypatch.setattr("app.main.delete_db_record", fake_delete)
    monkeypatch.setattr("app.main.export_db_records", fake_export)

    # Create
    created = client.post("/api/db/records", json={"collection": "valid", "email": "BOB@Example.com"})
    assert created.status_code == 201
    bob_id = created.json()["item"]["id"]
    assert created.json()["item"]["email"] == "bob@example.com"

    # Update & move to invalid
    updated = client.put(
        f"/api/db/records/valid/{bob_id}",
        json={"reason": "Role inbox", "target_collection": "invalid"},
    )
    assert updated.status_code == 200
    assert updated.json()["item"]["reason"] == "Role inbox"
    assert updated.json()["item"]["is_valid"] is False

    # Export CSV, TXT, XLSX
    csv_r = client.get("/api/db/export?collection=all&format=csv")
    assert csv_r.status_code == 200
    assert "alice@example.com" in csv_r.text
    assert "bob@example.com" in csv_r.text

    txt_r = client.get("/api/db/export?collection=valid&format=txt")
    assert txt_r.status_code == 200
    assert "alice@example.com" in txt_r.text

    xlsx_r = client.get("/api/db/export?collection=all&format=xlsx")
    assert xlsx_r.status_code == 200
    assert xlsx_r.content[:2] == b"PK"

    # Delete
    deleted = client.delete(f"/api/db/records/invalid/{bob_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

    missing = client.delete(f"/api/db/records/invalid/{bob_id}")
    assert missing.status_code == 404
