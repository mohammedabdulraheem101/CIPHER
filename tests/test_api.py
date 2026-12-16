"""API tests using FastAPI TestClient with mocked Hindsight/Groq services.

These tests do NOT call live Hindsight or Groq. They verify request/response
contracts, error handling, and the memory workflow wiring.
"""
from __future__ import annotations

import os
import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.llm import GroqQuotaExhaustedError, LLMProviderFallbackError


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

    def recall_incidents(self, query, budget="mid", max_tokens=2048, exclude_incident_id=None):
        if self.fail_recall:
            raise RuntimeError("simulated recall failure")
        self.recall_queries.append({
            "query": query,
            "budget": budget,
            "max_tokens": max_tokens,
            "exclude_incident_id": exclude_incident_id,
        })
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
    monkeypatch.setenv("FREELLMAPI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_PRIMARY_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")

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

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    return client, main, fake_memory, fake_llm


def test_api_rejects_remote_and_forwarded_requests(app_client):
    _, main, _, _ = app_client

    remote_client = TestClient(main.app, client=("198.51.100.10", 50000))
    remote_response = remote_client.get("/api/health")
    assert remote_response.status_code == 403
    assert "local-only" in remote_response.json()["detail"]

    forwarded_client = TestClient(
        main.app,
        client=("127.0.0.1", 50000),
        headers={"X-Forwarded-For": "198.51.100.10"},
    )
    forwarded_response = forwarded_client.get("/api/incidents")
    assert forwarded_response.status_code == 403


def _create_incident(client, synthetic=True):
    payload = {
        "title": "Checkout API returning 500 after deployment",
        "description": "After deployment, checkout fails with 500 for all users.",
        "affected_service": "checkout-service",
        "severity": "critical",
        "error_logs": "NullPointerException at PaymentMapper",
        "synthetic": synthetic,
    }
    r = client.post("/api/incidents", json=payload)
    assert r.status_code == 201
    return r.json()


def test_agent_provider_quota_exhaustion_returns_http_502(app_client):
    client, main, _, _ = app_client
    incident = _create_incident(client)

    class PrimaryQuotaError(RuntimeError):
        status_code = 429

    class ExhaustedLLM:
        configured = True

        def create_chat_completion_with_provider(self, **kwargs):
            raise LLMProviderFallbackError(
                PrimaryQuotaError("rate limit"),
                GroqQuotaExhaustedError(["groq-primary", "groq-fallback"]),
                primary_model="openai/gpt-oss-120b",
            )

    main.llm = ExhaustedLLM()
    response = client.post(
        f"/api/agent/incidents/{incident['incident']['incident_id']}/run",
        json={"max_steps": 1},
    )

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["status"] == "failed"
    assert detail["error"]["category"] == "all_providers_rate_limited"
    assert detail["error"]["recommendations_generated"] is False
    assert "No recommendation was generated" in detail["summary"]

def test_health_endpoint(app_client):
    client, main, fake_memory, fake_llm = app_client
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["service"] == "cipher"
    assert "hindsight_configured" in body
    assert "groq_configured" in body
    assert body["freellmapi_configured"] is False
    assert body["llm_configured"] is True
    assert body["primary_provider"] == "groq"
    assert "db_file" not in body
    assert "data_file" not in body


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


@pytest.mark.parametrize(
    ("synthetic", "claim_field"),
    [
        (False, "verified_root_cause"),
        (False, "verified_fix"),
        (True, "both"),
    ],
)
def test_forged_verification_claims_remain_untrusted_through_api_and_sqlite(
    app_client, synthetic, claim_field
):
    client, main, fake_memory, _ = app_client
    created = _create_incident(client, synthetic=synthetic)
    incident_id = created["incident"]["incident_id"]
    payload = {
        "outcome": "worked",
        "root_cause": "Missing null check in PaymentMapper",
        "fix_applied": "Added null-safe mapping and redeployed",
        "investigation_steps": "Checked logs and deploy diff",
        "notes": "Verified in canary",
    }
    if claim_field in {"verified_root_cause", "both"}:
        payload["verified_root_cause"] = "Forged root cause verification"
    if claim_field in {"verified_fix", "both"}:
        payload["verified_fix"] = "Forged fix verification"
    r = client.post(f"/api/incidents/{incident_id}/feedback", json=payload)

    assert r.status_code == 200
    body = r.json()
    assert body["feedback"]["outcome"] == "worked"
    assert body["feedback"]["synthetic"] is synthetic
    assert body["feedback"]["synthetic_provenance_known"] is False
    assert body["feedback"]["verification_classification"] == "unverified_observation"
    assert body["feedback"].get("verified_root_cause") is None
    assert body["feedback"].get("verified_fix") is None
    assert body["incident"]["status"] == "open"
    assert body["incident"]["verification_classification"] == "unverified_observation"
    assert body["incident"].get("verified_root_cause") is None
    assert body["incident"].get("verified_fix") is None
    assert body["hindsight"]["ok"] is True
    assert len(fake_memory.retained_feedback) == 1
    assert fake_memory.retained_feedback[0][0] == incident_id
    retained = fake_memory.retained_feedback[0][1]
    assert retained["verification_classification"] == "unverified_observation"
    assert "verified_root_cause" not in retained
    assert "verified_fix" not in retained

    with main.store._session() as conn:
        incident_row = conn.execute(
            "SELECT status, synthetic_provenance_known, verified_root_cause, verified_fix "
            "FROM incidents WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        feedback_row = conn.execute(
            "SELECT extra_json FROM feedback WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
    assert incident_row["status"] == "open"
    assert incident_row["synthetic_provenance_known"] == 0
    assert incident_row["verified_root_cause"] is None
    assert incident_row["verified_fix"] is None
    stored_extra = json.loads(feedback_row["extra_json"])
    assert "verified_root_cause" not in stored_extra
    assert "verified_fix" not in stored_extra
    if claim_field in {"verified_root_cause", "both"}:
        assert stored_extra["reported_root_cause_verification_claim"] == "Forged root cause verification"
    if claim_field in {"verified_fix", "both"}:
        assert stored_extra["reported_fix_verification_claim"] == "Forged fix verification"


def test_public_feedback_is_unauthenticated_but_cannot_verify(app_client):
    client, _, _, _ = app_client
    response = client.post("/api/incidents", json={
        "title": "Forged provenance incident",
        "description": "Caller tries to assert verified provenance.",
        "affected_service": "payments",
        "severity": "medium",
        "error_logs": "",
        "synthetic": False,
        "synthetic_provenance_known": True,
        "verification_classification": "verified_production",
        "verified_root_cause": "Forged incident-level verification",
        "verified_fix": "Forged incident-level fix",
    })
    assert response.status_code == 201
    incident = response.json()["incident"]
    assert incident["synthetic_provenance_known"] is False
    assert incident["verification_classification"] == "unverified_observation"
    assert incident.get("verified_root_cause") is None
    assert incident.get("verified_fix") is None

    response = client.post(
        f"/api/incidents/{incident['incident_id']}/feedback",
        json={
            "outcome": "worked",
            "root_cause": "Caller-provided cause",
            "fix_applied": "Caller-provided fix",
            "verified_root_cause": "Forged verification",
            "verified_fix": "Forged verification",
        },
    )

    assert response.status_code == 200
    assert response.json()["feedback"]["verification_classification"] == "unverified_observation"


def test_no_public_verification_operation_is_exposed(app_client):
    client, main, _, _ = app_client
    incident = _create_incident(client)["incident"]

    response = client.post(
        f"/api/incidents/{incident['incident_id']}/verify",
        json={"verified_fix": "Caller claim", "synthetic": False},
    )

    assert response.status_code == 404
    assert not any(
        route.path.endswith("/verify") or route.path.endswith("/verification")
        for route in main.app.routes
    )


def test_omitted_synthetic_provenance_stays_unknown_through_api(app_client):
    client, _, fake_memory, _ = app_client
    response = client.post("/api/incidents", json={
        "title": "Legacy-style incident",
        "description": "Synthetic provenance was not supplied.",
        "affected_service": "checkout-service",
        "severity": "high",
        "error_logs": "",
    })

    assert response.status_code == 201
    incident = response.json()["incident"]
    assert incident["synthetic"] is False
    assert incident["synthetic_provenance_known"] is False
    assert incident["verification_classification"] == "unverified_observation"

    feedback_response = client.post(
        f"/api/incidents/{incident['incident_id']}/feedback",
        json={
            "outcome": "worked",
            "root_cause": "Reported cause",
            "fix_applied": "Reported fix",
            "verified_root_cause": "Claimed verified cause",
            "verified_fix": "Claimed verified fix",
        },
    )

    assert feedback_response.status_code == 200
    body = feedback_response.json()
    assert body["feedback"]["synthetic_provenance_known"] is False
    assert body["feedback"]["verification_classification"] == "unverified_observation"
    assert body["incident"]["verification_classification"] == "unverified_observation"
    assert fake_memory.retained_feedback[0][1]["verification_classification"] == "unverified_observation"


def test_reported_worked_feedback_does_not_mark_incident_resolved(app_client):
    client, main, fake_memory, fake_llm = app_client
    created = _create_incident(client)
    incident_id = created["incident"]["incident_id"]

    response = client.post(f"/api/incidents/{incident_id}/feedback", json={
        "outcome": "worked",
        "root_cause": "Suspected null mapping issue",
        "fix_applied": "Added a null guard",
    })

    assert response.status_code == 200
    body = response.json()
    assert body["incident"]["status"] == "open"
    assert body["incident"].get("verified_root_cause") is None
    assert body["incident"].get("verified_fix") is None
    assert body["feedback"]["root_cause"] == "Suspected null mapping issue"
    assert "verified_fix" not in fake_memory.retained_feedback[0][1]


def test_failed_outcome_with_forged_fix_is_stored_as_a_claim(app_client):
    client, _, _, _ = app_client
    incident = _create_incident(client)["incident"]

    response = client.post(f"/api/incidents/{incident['incident_id']}/feedback", json={
        "outcome": "failed",
        "root_cause": "Unknown mapping issue",
        "fix_applied": "Added a null guard",
        "verified_fix": "Added a null guard",
    })

    assert response.status_code == 200
    feedback = response.json()["feedback"]
    assert feedback["verification_classification"] == "unverified_observation"
    assert feedback["reported_fix_verification_claim"] == "Added a null guard"
    assert feedback.get("verified_fix") is None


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
    assert fake_memory.recall_queries[0]["exclude_incident_id"] == incident_id

    # One persisted evaluation record contains both real runs, and its ID can
    # be used to attach engineer feedback to this comparison.
    assert body["investigation_id"]
    stored = client.get(f"/api/incidents/{incident_id}").json()["incident"]["investigations"]
    evaluation = next(item for item in stored if item["investigation_id"] == body["investigation_id"])
    assert evaluation["evaluation"]["memory_enabled_run"]["analysis"] == body["memory_enabled_run"]["analysis"]
    assert evaluation["evaluation"]["memory_disabled_run"]["analysis"] == body["memory_disabled_run"]["analysis"]


def test_investigation_excludes_current_incident_from_hindsight(app_client):
    client, main, fake_memory, fake_llm = app_client
    incident_id = _create_incident(client)["incident"]["incident_id"]

    response = client.post(
        f"/api/incidents/{incident_id}/investigate",
        json={"use_memory": True, "budget": "low", "max_tokens": 512},
    )

    assert response.status_code == 200
    assert fake_memory.recall_queries[0]["exclude_incident_id"] == incident_id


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
