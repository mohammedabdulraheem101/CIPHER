"""Tests for SQLite store constraints, indexes, concurrency, and streaming JSON migration."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.db import connect_sqlite
from backend.migrate import migrate_json_to_sqlite, verify_migration
from backend.store import IncidentStore


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_legacy_json_path_maps_to_db_without_touching_json(tmp_path):
    json_path = tmp_path / "incidents.json"
    legacy_data = {
        "incidents": [{
            "incident_id": "INC-LEGACY",
            "created_at": "2026-12-15T08:00:00.000000Z",
            "updated_at": "2026-12-15T08:30:00.000000Z",
            "status": "open",
            "synthetic": False,
            "title": "Legacy incident",
            "description": "Historical incident data",
            "affected_service": "checkout-service",
            "severity": "high",
            "error_logs": "Legacy trace",
            "investigations": [],
            "feedback": [],
        }],
        "knowledge": [],
        "meetings": [],
        "projects": [],
        "project_updates": [],
    }
    sentinel = json.dumps(legacy_data)
    json_path.write_text(sentinel, encoding="utf-8")

    store = IncidentStore(str(json_path))
    assert store.path == tmp_path / "incidents.db"
    assert store.path.exists()
    assert json_path.read_text(encoding="utf-8") == sentinel
    assert store.get_incident("INC-LEGACY")["title"] == "Legacy incident"

    inc = store.create_incident({
        "title": "DB pool exhaustion",
        "description": "Requests timing out on auth-service",
        "affected_service": "auth-service",
        "severity": "high",
        "error_logs": "HikariPool timeout",
        "synthetic": False,
    })
    assert store.get_incident(inc["incident_id"])["title"] == "DB pool exhaustion"
    assert json_path.read_text(encoding="utf-8") == sentinel
    reopened = IncidentStore(str(json_path))
    assert {item["incident_id"] for item in reopened.list_incidents()} == {
        "INC-LEGACY",
        inc["incident_id"],
    }


def test_legacy_json_mismatch_fails_closed_without_modifying_either_store(tmp_path):
    json_path = tmp_path / "incidents.json"
    json_path.write_text(json.dumps({
        "incidents": [{
            "incident_id": "INC-LEGACY",
            "created_at": "2026-12-15T08:00:00.000000Z",
            "updated_at": "2026-12-15T08:30:00.000000Z",
            "status": "open",
            "synthetic": False,
            "title": "Legacy incident",
            "description": "Historical incident data",
            "affected_service": "checkout-service",
            "severity": "high",
            "error_logs": "Legacy trace",
            "investigations": [],
            "feedback": [],
        }],
        "knowledge": [],
        "meetings": [],
        "projects": [],
        "project_updates": [],
    }), encoding="utf-8")
    db_path = tmp_path / "incidents.db"
    IncidentStore(str(db_path))
    source_before = _sha256(json_path)
    db_before = _sha256(db_path)

    with pytest.raises(RuntimeError, match="Refusing to start to avoid hiding incident history"):
        IncidentStore(str(json_path))

    assert _sha256(json_path) == source_before
    assert _sha256(db_path) == db_before


def test_foreign_keys_indexes_and_integrity_check(tmp_path):
    db_path = tmp_path / "cipher.db"
    store = IncidentStore(str(db_path))
    assert store.integrity_check() == {
        "ok": True,
        "integrity_check": ["ok"],
        "foreign_key_violations": [],
    }

    conn = connect_sqlite(db_path)
    try:
        fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk_enabled == 1

        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'"
            ).fetchall()
        }
        assert {
            "idx_incidents_created_at",
            "idx_incidents_affected_service",
            "idx_incidents_demo_key_source",
            "idx_investigations_incident_seq",
            "idx_feedback_incident_seq",
            "idx_knowledge_dedupe",
            "idx_project_updates_project_created",
        }.issubset(indexes)

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO investigations (
                    investigation_id, incident_id, seq, created_at, payload_json
                ) VALUES ('INV-ORPHAN', 'INC-MISSING', 0, '2026-01-01T00:00:00Z', '{}')
                """
            )
    finally:
        conn.close()


def test_streaming_migration_handles_out_of_order_sections_and_verifies_parity(tmp_path):
    # Put project_updates BEFORE projects to verify deferred FK enforcement within transaction
    source_data = {
        "project_updates": [
            {
                "update_id": "PUP-1",
                "project_id": "PRJ-1",
                "created_at": "2026-12-15T10:05:00.000000Z",
                "record_type": "project_update",
                "kind": "blocker",
                "title": "Schema lock",
                "content": "Migration waiting on DBA signoff",
                "source": "standup",
                "synthetic": False,
                "provenance": {
                    "source": "standup",
                    "captured_at": "2026-12-15T10:05:00.000000Z",
                    "project_id": "PRJ-1",
                    "record_type": "project_update",
                },
            }
        ],
        "projects": [
            {
                "project_id": "PRJ-1",
                "created_at": "2026-12-15T10:00:00.000000Z",
                "updated_at": "2026-12-15T10:05:00.000000Z",
                "record_type": "project",
                "name": "Reliability Q4",
                "description": "Reduce checkout 500s",
                "owner": "Sam",
                "status": "blocked",
                "synthetic": False,
            }
        ],
        "knowledge": [
            {
                "knowledge_id": "KNOW-1",
                "created_at": "2026-12-15T09:00:00.000000Z",
                "updated_at": "2026-12-15T09:00:00.000000Z",
                "record_type": "knowledge",
                "title": "Rollback Guide",
                "content": "Run blue/green switch and verify 5xx rate.",
                "category": "runbook",
                "source": "wiki",
                "tags": ["deploy", "rollback"],
                "synthetic": True,
                "provenance": {
                    "source": "wiki",
                    "category": "runbook",
                    "captured_at": "2026-12-15T09:00:00.000000Z",
                    "record_type": "knowledge",
                },
            }
        ],
        "meetings": [
            {
                "meeting_id": "MTG-1",
                "created_at": "2026-12-15T11:00:00.000000Z",
                "updated_at": "2026-12-15T11:10:00.000000Z",
                "record_type": "meeting",
                "title": "Postmortem Sync",
                "meeting_date": "2026-12-15",
                "participants": ["Alex", "Sam"],
                "notes": "Decided to add schema validation.",
                "project_id": "PRJ-1",
                "source": "manual_entry",
                "synthetic": False,
                "analysis": {
                    "summary": "Add schema validation",
                    "action_items": [{"action": "Add test", "owner": "Alex", "status": "open"}],
                },
                "provenance": {
                    "source": "manual_entry",
                    "captured_at": "2026-12-15T11:00:00.000000Z",
                    "record_type": "meeting_notes",
                },
            }
        ],
        "incidents": [
            {
                "incident_id": "INC-100",
                "created_at": "2026-12-15T08:00:00.000000Z",
                "updated_at": "2026-12-15T08:30:00.000000Z",
                "status": "resolved",
                "synthetic": True,
                "demo_key": "demo-checkout",
                "source": "demo_seed",
                "title": "Checkout 500",
                "description": "Null paymentMethod",
                "affected_service": "checkout-service",
                "severity": "critical",
                "error_logs": "NullPointerException",
                "resolved_at": "2026-12-15T08:30:00.000000Z",
                "verified_root_cause": "Missing null check",
                "verified_fix": "Added guard",
                "investigations": [
                    {
                        "investigation_id": "INV-1",
                        "created_at": "2026-12-15T08:10:00.000000Z",
                        "memory_enabled": True,
                        "recalled_memories": [{"score": 0.9125, "incident_id": "INC-001"}],
                        "analysis": {"confidence": "high"},
                    }
                ],
                "feedback": [
                    {
                        "feedback_id": "FB-1",
                        "created_at": "2026-12-15T08:30:00.000000Z",
                        "outcome": "worked",
                        "root_cause": "Missing null check",
                        "fix_applied": "Added guard",
                        "investigation_steps": "Checked trace",
                        "notes": "Verified",
                    }
                ],
            }
        ],
    }

    json_path = tmp_path / "source.json"
    json_path.write_text(json.dumps(source_data, indent=2), encoding="utf-8")
    before_hash = _sha256(json_path)

    db_path = tmp_path / "target.db"
    report = migrate_json_to_sqlite(json_path, db_path)
    assert report["ok"] is True
    assert report["verification"]["ok"] is True
    assert report["migrated_counts"] == {
        "incidents": 1,
        "investigations": 1,
        "feedback": 1,
        "knowledge": 1,
        "meetings": 1,
        "projects": 1,
        "project_updates": 1,
    }
    assert _sha256(json_path) == before_hash

    store = IncidentStore(str(db_path))
    migrated_incident = store.get_incident("INC-100")
    assert migrated_incident["reported_root_cause_claim"] == "Missing null check"
    assert migrated_incident["reported_fix_applied_claim"] == "Added guard"
    assert migrated_incident.get("verified_root_cause") is None
    assert migrated_incident.get("verified_fix") is None
    with sqlite3.connect(db_path) as conn:
        stored_fields = conn.execute(
            "SELECT verified_root_cause, verified_fix FROM incidents WHERE incident_id = ?",
            ("INC-100",),
        ).fetchone()
    assert stored_fields == ("Missing null check", "Added guard")
    assert store.find_incident_by_demo_key("demo-checkout")["incident_id"] == "INC-100"
    assert store.find_knowledge_by_dedupe(
        title=" rollback guide ",
        source=" WIKI ",
        content="run blue/green switch and verify 5xx rate.",
    )["knowledge_id"] == "KNOW-1"
    assert store.platform_summary() == {
        "incidents": 1,
        "knowledge": 1,
        "meetings": 1,
        "projects": 1,
        "project_updates": 1,
        "blocked_projects": 1,
        "unresolved_actions": 1,
    }


def test_migration_rolls_back_on_foreign_key_violation_and_overwrite_guard(tmp_path):
    bad_data = {
        "incidents": [],
        "knowledge": [],
        "meetings": [],
        "projects": [],
        "project_updates": [
            {
                "update_id": "PUP-BAD",
                "project_id": "PRJ-DOES-NOT-EXIST",
                "created_at": "2026-12-15T10:00:00.000000Z",
                "kind": "note",
                "title": "Orphan",
                "content": "No parent project",
                "source": "manual",
                "synthetic": False,
                "provenance": {},
            }
        ],
    }
    bad_json = tmp_path / "bad.json"
    bad_json.write_text(json.dumps(bad_data), encoding="utf-8")
    bad_db = tmp_path / "bad.db"

    with pytest.raises(sqlite3.IntegrityError):
        migrate_json_to_sqlite(bad_json, bad_db)

    assert not bad_db.exists()
    assert not tmp_path.joinpath("bad.db.staging").exists()

    good_json = tmp_path / "good.json"
    good_json.write_text(json.dumps({"incidents": [], "knowledge": [], "meetings": [], "projects": [], "project_updates": []}), encoding="utf-8")
    good_db = tmp_path / "good.db"
    migrate_json_to_sqlite(good_json, good_db)

    with pytest.raises(FileExistsError):
        migrate_json_to_sqlite(good_json, good_db, overwrite=False)

    report = migrate_json_to_sqlite(good_json, good_db, overwrite=True)
    assert report["ok"] is True


def test_verify_migration_detects_tampering(tmp_path):
    data = {
        "incidents": [],
        "knowledge": [
            {
                "knowledge_id": "KNOW-9",
                "created_at": "2026-12-15T09:00:00.000000Z",
                "updated_at": "2026-12-15T09:00:00.000000Z",
                "record_type": "knowledge",
                "title": "Original",
                "content": "Original content",
                "category": "lesson",
                "source": "postmortem",
                "tags": [],
                "synthetic": False,
                "provenance": {"source": "postmortem"},
            }
        ],
        "meetings": [],
        "projects": [],
        "project_updates": [],
    }
    json_path = tmp_path / "src.json"
    json_path.write_text(json.dumps(data), encoding="utf-8")
    db_path = tmp_path / "dst.db"
    migrate_json_to_sqlite(json_path, db_path)

    conn = connect_sqlite(db_path)
    try:
        conn.execute("UPDATE knowledge SET title = 'Altered' WHERE knowledge_id = 'KNOW-9'")
    finally:
        conn.close()

    with pytest.raises(RuntimeError, match="Migration verification failed"):
        verify_migration(json_path, db_path)


def test_concurrent_store_writes_preserve_all_records(tmp_path):
    store = IncidentStore(str(tmp_path / "concurrent.db"))

    def create_one(idx: int) -> str:
        inc = store.create_incident({
            "title": f"Incident {idx}",
            "description": f"Concurrent incident description {idx}",
            "affected_service": "checkout-service",
            "severity": "medium",
            "error_logs": "",
            "synthetic": True,
        })
        store.add_investigation(inc["incident_id"], {"memory_enabled": False, "analysis": {"idx": idx}})
        return inc["incident_id"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(create_one, range(18)))

    assert len(set(ids)) == 18
    listed = store.list_incidents()
    assert len(listed) == 18
    assert all(len(item["investigations"]) == 1 for item in listed)
    assert store.integrity_check()["ok"] is True
