"""Tests for local incident store (no external services)."""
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
        "investigation_steps": "checked metrics",
        "notes": "verified",
    })
    assert fb["feedback_id"].startswith("FB-")

    updated = store.get_incident(inc["incident_id"])
    assert updated["status"] == "resolved"
    assert updated["verified_root_cause"] == "connection pool leak"
    assert len(updated["investigations"]) == 1
    assert len(updated["feedback"]) == 1


def test_analytics_counts(tmp_path):
    store = IncidentStore(str(tmp_path / "incidents.json"))
    a = store.create_incident({"title": "A", "description": "desc here", "affected_service": "svc-a", "severity": "high", "error_logs": "", "synthetic": True})
    b = store.create_incident({"title": "B", "description": "desc here", "affected_service": "svc-b", "severity": "low", "error_logs": "", "synthetic": False})
    store.add_feedback(a["incident_id"], {"outcome": "worked", "root_cause": "bad config", "fix_applied": "fixed", "investigation_steps": "", "notes": ""})
    store.add_feedback(b["incident_id"], {"outcome": "failed", "root_cause": "unknown", "fix_applied": "restarted", "investigation_steps": "", "notes": ""})
    analytics = store.analytics()
    assert analytics["total_incidents"] == 2
    assert analytics["resolved_incidents"] == 1
    assert analytics["open_incidents"] == 1
    assert analytics["synthetic_incidents"] == 1
    assert analytics["fix_outcomes"]["worked"] == 1
    assert analytics["fix_outcomes"]["failed"] == 1
    assert analytics["by_service"]["svc-a"] == 1
