"""API tests using FastAPI TestClient with mocked Hindsight/Groq services.

These tests do NOT call live Hindsight or Groq. They verify request/response
contracts, error handling, and the memory workflow wiring.
"""
from __future__ import annotations

import os
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


class FakeMemory:
    configured = True
    bank_id = "test-bank"

    def __init__(self):
        self.retained_incidents = []
        self.retained_feedback = []
        self.recall_queries = []
        self.recall_results = []
        self.fail_recall = False
        self.fail_retain = False

    def ensure_bank(self):
        return {"status": "ok", "bank_id": self.bank_id}

    def health_check(self):
        return {"configured": True, "ok": True, "bank": {"bank_id": self.bank_id}}

    def retain_incident(self, incident):
        if self.fail_retain:
            raise RuntimeError("simulated retain failure")
        self.retained_incidents.append(incident)
        return {"ok": True, "id": incident["incident_id"]}

    def retain_feedback(self, incident, feedback):
        if self.fail_retain:
            raise RuntimeError("simulated retain failure")
        self.retained_feedback.append((incident["incident_id"], feedback))
        return {"ok": True, "id": feedback["feedback_id"]}

    def recall_incidents(self, query, budget="mid", max_tokens=2048):
        if self.fail_recall:
            raise RuntimeError("simulated recall failure")
        self.recall_queries.append({"query": query, "budget": budget, "max_tokens": max_tokens})
        return {"query": query, "count": len(self.recall_results), "results": list(self.recall_results)}


class FakeLLM:
    configured = True

    def __init__(self):
        self.calls = []
        self.response = {
            "summary": "Likely null pointer due to missing field.",
            "likely_root_causes": [
                {"cause": "Null payment method mapping", "confidence": "high", "evidence": "Stack trace matches", "based_on_incident_ids": ["INC-OLD1"]}
            ],
            "recommended_investigation_steps": [
                {"step": "Check deploy diff", "rationale": "Recent deploy", "priority": 1}
            ],
            "recommended_fixes": [
                {"fix": "Add null-safe mapping", "rationale": "Worked before", "risk": "low", "based_on_incident_ids": ["INC-OLD1"], "evidence_type": "historical_verified"}
            ],
            "similar_incident_ids": ["INC-OLD1"],
            "confidence": "high",
            "confidence_reason": "Strong historical match",
            "memory_used": True,
            "evidence_gaps": [],
            "warnings": [],
        }

    def analyze_incident(self, *, incident, recalled_memories, memory_enabled, evidence_summary=None):
        self.calls.append({"incident_id": incident["incident_id"], "memory_enabled": memory_enabled, "mem_count": len(recalled_memories)})
        # Respect memory_enabled flag like the real service would be asked to.
        resp = dict(self.response)
        resp["memory_used"] = memory_enabled
        if not memory_enabled:
            resp = dict(resp)
            resp["similar_incident_ids"] = []
            resp["likely_root_causes"] = [dict(x, based_on_incident_ids=[]) for x in resp.get("likely_root_causes", [])]
            resp["recommended_fixes"] = [dict(x, based_on_incident_ids=[], evidence_type="hypothesis") for x in resp.get("recommended_fixes", [])]
            resp["confidence"] = "low"
            resp["warnings"] = ["Memory was disabled for this run; no historical evidence was used."]
        return resp


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    # Point store to temp file and reload app module cleanly.
    monkeypatch.setenv("CIPHER_DATA_FILE", str(tmp_path / "incidents.json"))
    monkeypatch.setenv("HINDSIGHT_API_URL", "https://example.hindsight.test")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-key")
    monkeypatch.setenv("HINDSIGHT_BANK_ID", "test-bank")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")

    # Reload modules so settings/store pick up env.
    import backend.config as config
    import backend.store as store_mod
    import backend.main as main

    importlib.reload(config)
    importlib.reload(store_mod)
    importlib.reload(main)

    fake_memory = FakeMemory()
    fake_llm = FakeLLM()
    main.memory = fake_memory
    main.llm = fake_llm
    # also update store to temp path instance
    main.store = store_mod.IncidentStore(str(tmp_path / "incidents.json"))

    client = TestClient(main.app)
    return client, main, fake_memory, fake_llm


def _create_incident(client):
    payload = {
        "title": "Checkout API returning 500 after deployment",
        "description": "After deployment, checkout fails with 500 for all users.",
        "affected_service": "checkout-service",
        "severity": "critical",
        "error_logs": "NullPointerException at PaymentMapper",
        "synthetic": True,
    }
    r = client.post("/api/incidents", json=payload)
    assert r.status_code == 201
    return r.json()

def test_health_endpoint(app_client):
    client, main, fake_memory, fake_llm = app_client
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["service"] == "cipher"
    assert "hindsight_configured" in body
    assert "groq_configured" in body


def test_create_incident_retains_to_hindsight(app_client):
    client, main, fake_memory, fake_llm = app_client
    body = _create_incident(client)
    assert body["incident"]["incident_id"].startswith("INC-")
    assert body["incident"]["synthetic"] is True
    assert body["hindsight"]["ok"] is True
    assert len(fake_memory.retained_incidents) == 1
    assert fake_memory.retained_incidents[0]["incident_id"] == body["incident"]["incident_id"]


def test_create_incident_reports_hindsight_failure(app_client):
    client, main, fake_memory, fake_llm = app_client
    fake_memory.fail_retain = True
    body = _create_incident(client)
    # Incident is still saved locally, but hindsight error is reported honestly.
    assert body["incident"]["incident_id"].startswith("INC-")
    assert body["hindsight"]["ok"] is False
    assert "simulated retain failure" in body["hindsight"]["error"]


def test_investigate_with_memory_uses_recall_and_llm(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]

    fake_memory.recall_results = [
        {
            "id": "mem1",
            "text": "Incident INC-OLD1 checkout NullPointerException paymentMethod null. Fix worked: null-safe mapping.",
            "type": "world",
            "document_id": "incident:INC-OLD1",
            "score": 0.92,
            "metadata": {"incident_id": "INC-OLD1", "record_type": "feedback", "outcome": "worked"},
            "incident_id": "INC-OLD1",
            "record_type": "feedback",
            "outcome": "worked",
        }
    ]

    r = client.post(f"/api/incidents/{incident_id}/investigate", json={"use_memory": True, "budget": "mid", "max_tokens": 1024})
    assert r.status_code == 200
    body = r.json()
    inv = body["investigation"]
    assert inv["memory_enabled"] is True
    assert len(inv["recalled_memories"]) == 1
    assert inv["recalled_memories"][0]["incident_id"] == "INC-OLD1"
    assert inv["analysis"]["memory_used"] is True
    assert "INC-OLD1" in inv["analysis"]["similar_incident_ids"]
    assert len(fake_memory.recall_queries) == 1
    assert len(fake_llm.calls) == 1
    assert fake_llm.calls[0]["memory_enabled"] is True
    assert fake_llm.calls[0]["mem_count"] == 1


def test_investigate_without_memory_skips_recall(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]

    r = client.post(f"/api/incidents/{incident_id}/investigate", json={"use_memory": False})
    assert r.status_code == 200
    inv = r.json()["investigation"]
    assert inv["memory_enabled"] is False
    assert inv["recalled_memories"] == []
    assert inv["analysis"]["memory_used"] is False
    assert fake_memory.recall_queries == []
    assert fake_llm.calls[-1]["memory_enabled"] is False


def test_investigate_memory_failure_returns_503(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]
    fake_memory.fail_recall = True

    r = client.post(f"/api/incidents/{incident_id}/investigate", json={"use_memory": True})
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert "Hindsight recall failed" in detail["error"]
    assert "simulated recall failure" in detail["hindsight_error"]


def test_feedback_retains_to_hindsight_and_resolves(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]

    r = client.post(f"/api/incidents/{incident_id}/feedback", json={
        "outcome": "worked",
        "root_cause": "Missing null check in PaymentMapper",
        "fix_applied": "Added null-safe mapping and redeployed",
        "investigation_steps": "Checked logs and deploy diff",
        "notes": "Verified in canary",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["feedback"]["outcome"] == "worked"
    assert body["incident"]["status"] == "resolved"
    assert body["hindsight"]["ok"] is True
    assert len(fake_memory.retained_feedback) == 1
    assert fake_memory.retained_feedback[0][0] == incident_id


def test_evaluation_runs_both_modes(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]
    fake_memory.recall_results = [
        {"incident_id": "INC-OLD1", "text": "similar incident", "score": 0.9, "metadata": {"incident_id": "INC-OLD1"}, "document_id": "incident:INC-OLD1", "record_type": "incident", "outcome": None}
    ]

    r = client.post(f"/api/incidents/{incident_id}/evaluate", json={"use_memory": True, "budget": "mid", "max_tokens": 1024})
    assert r.status_code == 200
    body = r.json()
    assert body["memory_enabled_run"]["recalled_count"] == 1
    assert body["memory_disabled_run"]["recalled_count"] == 0
    assert body["memory_enabled_run"]["analysis"]["memory_used"] is True
    assert body["memory_disabled_run"]["analysis"]["memory_used"] is False
    assert isinstance(body["comparison_notes"], list)
    # Two LLM calls (with and without memory)
    assert len(fake_llm.calls) == 2
    assert fake_llm.calls[0]["memory_enabled"] is True
    assert fake_llm.calls[1]["memory_enabled"] is False


def test_invalid_incident_payload_returns_422(app_client):
    client, main, fake_memory, fake_llm = app_client
    r = client.post("/api/incidents", json={"title": "x"})  # missing required fields
    assert r.status_code == 422

def test_seed_demo_is_idempotent_and_does_not_duplicate_records(app_client):
    client, main, fake_memory, fake_llm = app_client

    r1 = client.post("/api/demo/seed")
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["added_count"] == 4
    assert b1["skipped_count"] == 0
    assert b1["idempotent"] is True
    assert len(b1["created_incident_ids"]) == 4

    incidents_after_first = client.get("/api/incidents").json()["incidents"]
    assert len(incidents_after_first) == 4
    # all demo records are marked synthetic and carry stable demo identity
    assert all(i["synthetic"] is True for i in incidents_after_first)
    assert all(i.get("source") == "demo_seed" for i in incidents_after_first)
    assert all(i.get("demo_key") for i in incidents_after_first)
    first_ids = sorted(i["incident_id"] for i in incidents_after_first)
    first_demo_keys = sorted(i["demo_key"] for i in incidents_after_first)

    # Run seed again: must not create duplicates
    r2 = client.post("/api/demo/seed")
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["added_count"] == 0
    assert b2["skipped_count"] == 4
    assert b2["created_incident_ids"] == []
    assert sorted(b2["existing_incident_ids"]) == first_ids

    incidents_after_second = client.get("/api/incidents").json()["incidents"]
    assert len(incidents_after_second) == 4
    assert sorted(i["incident_id"] for i in incidents_after_second) == first_ids
    assert sorted(i["demo_key"] for i in incidents_after_second) == first_demo_keys

    # Hindsight retain side effects happen only for newly added demo incidents
    assert len(fake_memory.retained_incidents) == 4
    assert len(fake_memory.retained_feedback) == 4


def test_seed_demo_skips_only_demo_keys_and_preserves_user_incidents(app_client):
    client, main, fake_memory, fake_llm = app_client

    # Existing user-created incident with same title as a demo incident but no demo_key/source.
    user = client.post("/api/incidents", json={
        "title": "Checkout API returning 500 after deployment",
        "description": "Real user-reported incident, not demo seed.",
        "affected_service": "checkout-service",
        "severity": "critical",
        "error_logs": "real logs",
        "synthetic": False,
    }).json()["incident"]

    r = client.post("/api/demo/seed")
    assert r.status_code == 200
    body = r.json()
    # Demo item with same title is still added because user record lacks demo identity.
    assert body["added_count"] == 4
    assert body["skipped_count"] == 0

    incidents = client.get("/api/incidents").json()["incidents"]
    assert len(incidents) == 5
    titles = [i["title"] for i in incidents]
    assert titles.count("Checkout API returning 500 after deployment") == 2
    # Original user incident is preserved unchanged (not marked as demo seed)
    kept = [i for i in incidents if i["incident_id"] == user["incident_id"]][0]
    assert kept.get("source") != "demo_seed"
    assert kept.get("demo_key") is None
    assert kept["synthetic"] is False


def test_served_index_has_plain_new_incident_label(app_client):
    """Check the HTML FastAPI actually serves, not only the source file."""
    client, main, fake_memory, fake_llm = app_client
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")
    body = r.content
    assert b"New Incident" in body
    assert b"&#x74;" not in body
    assert b"&#116;" not in body


def test_served_root_ui_assets_and_legacy_route(app_client):
    client, main, fake_memory, fake_llm = app_client
    for path in ["/styles.css", "/drawer.css", "/command.css", "/reference-theme.css", "/reference-final.css", "/app.js", "/legacy"]:
        resp = client.get(path)
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"
    assert client.get("/nonexistent-asset").status_code == 404
