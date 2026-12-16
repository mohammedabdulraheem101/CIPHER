"""Tests for local incident store (no external services)."""
import json
import sqlite3

import pytest

from backend.db import SCHEMA_SQL, init_schema
from backend.store import IncidentStore


def test_create_and_get_incident(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.json"))
    inc = store.create_incident({
        "title": "API 500",
        "description": "Checkout fails",
        "affected_service": "checkout",
        "severity": "high",
        "error_logs": "NullPointerException",
        "synthetic": True,
    })
    assert inc["incident_id"].startswith("INC-")
    assert inc["status"] == "open"
    assert inc["synthetic"] is True

    fetched = store.get_incident(inc["incident_id"])
    assert fetched is not None
    assert fetched["title"] == "API 500"


def test_add_investigation_and_feedback(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.json"))
    inc = store.create_incident({
        "title": "Latency spike",
        "description": "Auth slow",
        "affected_service": "auth",
        "severity": "high",
        "error_logs": "timeout",
        "synthetic": False,
    })
    inv = store.add_investigation(inc["incident_id"], {"memory_enabled": True, "analysis": {"summary": "x"}})
    assert inv["investigation_id"].startswith("INV-")

    fb = store.add_feedback(inc["incident_id"], {
        "outcome": "worked",
        "root_cause": "connection pool leak",
        "fix_applied": "fix pool config",
        "verified_root_cause": "connection pool leak",
        "verified_fix": "fix pool config",
        "investigation_steps": "checked metrics",
        "notes": "verified",
    })
    assert fb["feedback_id"].startswith("FB-")
    assert fb["synthetic"] is False
    assert fb["verification_classification"] == "unverified_observation"
    assert fb["reported_root_cause_verification_claim"] == "connection pool leak"
    assert fb["reported_fix_verification_claim"] == "fix pool config"

    updated = store.get_incident(inc["incident_id"])
    assert updated["status"] == "open"
    assert updated.get("verified_root_cause") is None
    assert updated.get("verified_fix") is None
    assert len(updated["investigations"]) == 1
    assert len(updated["feedback"]) == 1
    assert updated["verification_classification"] == "unverified_observation"
    assert updated["feedback"][0]["verification_classification"] == "unverified_observation"


def test_synthetic_verification_scope_survives_sqlite_roundtrip(tmp_path):
    database = str(tmp_path / "synthetic-feedback.db")
    store = IncidentStore(database)
    incident = store.create_incident({
        "title": "Synthetic mapping check",
        "description": "Test-only missing-field simulation.",
        "affected_service": "payments",
        "severity": "medium",
        "error_logs": "",
        "synthetic": True,
    })
    feedback = store.add_feedback(incident["incident_id"], {
        "outcome": "worked",
        "root_cause": "Reported missing-field cause",
        "fix_applied": "Test-only safe mapping",
        "verified_root_cause": "Missing field handled without exception",
        "verified_fix": "Synthetic test passed",
    })

    reopened = IncidentStore(database).get_incident(incident["incident_id"])

    assert feedback["synthetic"] is True
    assert feedback["synthetic_provenance_known"] is False
    assert feedback["verification_classification"] == "unverified_observation"
    assert reopened["synthetic"] is True
    assert reopened["synthetic_provenance_known"] is False
    assert reopened["verification_classification"] == "unverified_observation"
    assert reopened["feedback"][0]["synthetic"] is True
    assert reopened["feedback"][0]["verification_classification"] == "unverified_observation"


@pytest.mark.parametrize(
    ("synthetic", "include_synthetic", "include_verification", "known", "classification"),
    [
        (False, True, True, False, "unverified_observation"),
        (True, True, True, False, "unverified_observation"),
        (True, True, False, False, "unverified_observation"),
        (False, True, False, False, "unverified_observation"),
        (None, False, True, False, "unverified_observation"),
    ],
)
def test_all_provenance_states_survive_sqlite_roundtrip(
    tmp_path, synthetic, include_synthetic, include_verification, known, classification
):
    database = str(tmp_path / f"provenance-{classification}-{known}-{synthetic}.db")
    store = IncidentStore(database)
    payload = {
        "title": "Provenance roundtrip",
        "description": "Check evidence provenance retention.",
        "affected_service": "payments",
        "severity": "medium",
        "error_logs": "",
    }
    if include_synthetic:
        payload["synthetic"] = synthetic
    incident = store.create_incident(payload)
    feedback_payload = {
        "outcome": "worked",
        "root_cause": "Reported cause",
        "fix_applied": "Reported fix",
    }
    if include_verification:
        feedback_payload["verified_root_cause"] = "Explicitly verified cause"
    feedback = store.add_feedback(incident["incident_id"], feedback_payload)
    reopened = IncidentStore(database).get_incident(incident["incident_id"])

    assert feedback["synthetic_provenance_known"] is known
    assert feedback["verification_classification"] == classification
    assert reopened["synthetic_provenance_known"] is known
    assert reopened["verification_classification"] == classification
    assert reopened["feedback"][0]["verification_classification"] == classification


def test_legacy_sqlite_migration_keeps_false_provenance_unknown(tmp_path):
    database = tmp_path / "legacy-provenance.db"
    legacy_schema = SCHEMA_SQL.replace(
        "    synthetic_provenance_known INTEGER NOT NULL DEFAULT 0 CHECK (synthetic_provenance_known IN (0, 1)),\n",
        "",
    )
    with sqlite3.connect(database) as conn:
        conn.executescript(legacy_schema)
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, created_at, updated_at, status, synthetic, title,
                description, affected_service, severity, verified_root_cause, verified_fix
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "INC-LEGACY-FALSE", "now", "now", "resolved", 0, "Legacy record",
                "Legacy record description.", "payments", "medium", "Claimed cause", "Claimed fix",
            ),
        )
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, created_at, updated_at, status, synthetic, title,
                description, affected_service, severity, verified_root_cause, verified_fix
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "INC-LEGACY-TRUE", "now", "now", "resolved", 1, "Legacy synthetic",
                "Legacy synthetic description.", "payments", "medium", "Test cause", "Test fix",
            ),
        )
        conn.commit()
        init_schema(conn)
        rows = conn.execute(
            "SELECT incident_id, synthetic, synthetic_provenance_known FROM incidents ORDER BY incident_id"
        ).fetchall()

    assert [(row[1], row[2]) for row in rows] == [(0, 0), (1, 0)]
    store = IncidentStore(str(database))
    legacy = store.get_incident("INC-LEGACY-FALSE")
    old_synthetic = store.get_incident("INC-LEGACY-TRUE")
    assert legacy["verification_classification"] == "unverified_observation"
    assert legacy["synthetic_provenance_known"] is False
    assert old_synthetic["verification_classification"] == "unverified_observation"
    assert old_synthetic["synthetic_provenance_known"] is False


def test_reported_worked_feedback_does_not_promote_claims_to_verified(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.db"))
    incident = store.create_incident({
        "title": "Payment errors",
        "description": "Payments fail after a deploy.",
        "affected_service": "payments",
        "severity": "high",
        "error_logs": "",
    })

    feedback = store.add_feedback(incident["incident_id"], {
        "outcome": "worked",
        "root_cause": "suspected connection pool issue",
        "fix_applied": "increased connection pool size",
        "investigation_steps": "",
        "notes": "",
    })
    updated = store.get_incident(incident["incident_id"])

    assert feedback["feedback_id"].startswith("FB-")
    assert updated["status"] == "open"
    assert updated["feedback"][0]["verification_classification"] == "unverified_observation"
    assert updated.get("verified_root_cause") is None
    assert updated.get("verified_fix") is None
    assert updated["feedback"][0]["root_cause"] == "suspected connection pool issue"


def test_legacy_auto_promoted_feedback_is_returned_as_claim_not_verified(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.db"))
    incident = store.create_incident({
        "title": "Queue delays",
        "description": "Queue processing is delayed.",
        "affected_service": "queue",
        "severity": "medium",
        "error_logs": "",
    })
    store.add_feedback(incident["incident_id"], {
        "outcome": "worked",
        "root_cause": "suspected worker starvation",
        "fix_applied": "restarted the worker",
        "investigation_steps": "",
        "notes": "",
    })

    with sqlite3.connect(store.path) as conn:
        conn.execute(
            """
            UPDATE incidents
            SET status = 'resolved', verified_root_cause = ?, verified_fix = ?
            WHERE incident_id = ?
            """,
            ("suspected worker starvation", "restarted the worker", incident["incident_id"]),
        )
        conn.execute(
            "UPDATE feedback SET extra_json = ? WHERE incident_id = ?",
            (
                json.dumps({
                    "verified_root_cause": "forged legacy cause",
                    "verified_fix": "forged legacy fix",
                    "verification_classification": "verified_production",
                    "synthetic_provenance_known": True,
                }),
                incident["incident_id"],
            ),
        )

    returned = store.get_incident(incident["incident_id"])
    assert returned["status"] == "open"
    assert returned.get("verified_root_cause") is None
    assert returned.get("verified_fix") is None
    assert returned["reported_root_cause_claim"] == "suspected worker starvation"
    assert returned["reported_fix_applied_claim"] == "restarted the worker"
    assert returned["verification_warnings"]
    feedback = returned["feedback"][0]
    assert feedback["verification_classification"] == "unverified_observation"
    assert feedback["reported_root_cause_verification_claim"] == "forged legacy cause"
    assert feedback["reported_fix_verification_claim"] == "forged legacy fix"
    assert feedback.get("verified_root_cause") is None
    assert feedback.get("verified_fix") is None
    assert feedback["synthetic_provenance_known"] is False
    assert store.analytics()["top_recurring_root_causes"] == []
    with store._session() as conn:
        stored_status = conn.execute(
            "SELECT status FROM incidents WHERE incident_id = ?",
            (incident["incident_id"],),
        ).fetchone()["status"]
    assert stored_status == "resolved"


def test_failed_feedback_cannot_supply_a_verified_fix(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.db"))
    incident = store.create_incident({
        "title": "Worker errors",
        "description": "A worker fails to process jobs.",
        "affected_service": "worker",
        "severity": "medium",
        "error_logs": "",
    })

    feedback = store.add_feedback(incident["incident_id"], {
        "outcome": "failed",
        "root_cause": "unknown worker issue",
        "fix_applied": "restarted the worker",
        "verified_fix": "restarted the worker",
    })
    assert feedback["verification_classification"] == "unverified_observation"
    assert feedback["reported_fix_verification_claim"] == "restarted the worker"


def test_analytics_counts(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.json"))
    a = store.create_incident({"title": "A", "description": "desc here", "affected_service": "svc-a", "severity": "high", "error_logs": "", "synthetic": True})
    b = store.create_incident({"title": "B", "description": "desc here", "affected_service": "svc-b", "severity": "low", "error_logs": "", "synthetic": False})
    store.add_feedback(a["incident_id"], {
        "outcome": "worked",
        "root_cause": "bad config",
        "fix_applied": "fixed",
        "verified_root_cause": "bad config",
        "verified_fix": "fixed",
        "investigation_steps": "",
        "notes": "",
    })
    store.add_feedback(b["incident_id"], {"outcome": "failed", "root_cause": "unknown", "fix_applied": "restarted", "investigation_steps": "", "notes": ""})
    analytics = store.analytics()
    assert analytics["total_incidents"] == 2
    assert analytics["resolved_incidents"] == 0
    assert analytics["open_incidents"] == 2
    assert analytics["synthetic_incidents"] == 1
    assert analytics["fix_outcomes"]["worked"] == 1
    assert analytics["fix_outcomes"]["failed"] == 1
    assert analytics["by_service"]["svc-a"] == 1
