"""Tests for new platform workflows (mocked Hindsight/Groq; no live network calls)."""
from __future__ import annotations

import importlib
import pytest
from fastapi.testclient import TestClient


class FakeMemory:
    configured = True
    bank_id = "test-bank"

    def __init__(self):
        self.retained = []
        self.recall_results = []
        self.fail_recall = False

    def ensure_bank(self):
        return {"status": "ok", "bank_id": self.bank_id}

    def health_check(self):
        return {"configured": True, "ok": True, "bank": {"bank_id": self.bank_id}}

    def retain_incident(self, incident):
        self.retained.append(("incident", incident["incident_id"]))
        return {"ok": True}

    def retain_feedback(self, incident, feedback):
        self.retained.append(("feedback", feedback["feedback_id"]))
        return {"ok": True}

    def retain_knowledge(self, record):
        self.retained.append(("knowledge", record["knowledge_id"]))
        return {"ok": True, "id": record["knowledge_id"]}

    def retain_meeting(self, meeting, analysis=None):
        self.retained.append(("meeting", meeting["meeting_id"]))
        return {"ok": True, "id": meeting["meeting_id"]}

    def retain_project_update(self, project, update):
        self.retained.append(("project_update", update["update_id"]))
        return {"ok": True, "id": update["update_id"]}

    def recall_incidents(self, query, budget="mid", max_tokens=2048, exclude_incident_id=None):
        return {"query": query, "count": len(self.recall_results), "results": list(self.recall_results)}

    def recall_memory(self, query, budget="mid", max_tokens=2048):
        if self.fail_recall:
            raise RuntimeError("simulated recall failure")
        return {"query": query, "count": len(self.recall_results), "results": list(self.recall_results), "evidence_summary": {"total_results": len(self.recall_results)}}


class FakeLLM:
    configured = True

    def analyze_incident(self, **kwargs):
        return {"summary": "ok", "likely_root_causes": [], "recommended_investigation_steps": [], "recommended_fixes": [], "similar_incident_ids": [], "confidence": "low", "confidence_reason": "", "memory_used": kwargs.get("memory_enabled", True), "evidence_gaps": [], "warnings": []}

    def answer_knowledge_question(self, *, question, recalled_memories, evidence_summary=None):
        return {"answer": f"Grounded answer for: {question}", "confidence": "medium", "confidence_reason": "Based on retrieved memories.", "supporting_evidence": [{"source_id": (recalled_memories[0].get('document_id') if recalled_memories else 'none'), "claim": "supported", "why_relevant": "relevant"}], "uncertainties": [] if recalled_memories else ["No evidence found."], "recommended_next_actions": [], "memory_used": True}

    def analyze_meeting(self, *, meeting):
        return {"summary": "Team discussed rollout.", "decisions": [{"decision": "Use canary deploy", "owner": "", "evidence_quote": "use canary"}], "action_items": [{"action": "Update runbook", "owner": "Alex", "due_date": "", "status": "open", "evidence_quote": "update runbook"}], "risks": ["Rollback plan unclear"], "open_questions": [], "confidence": "high", "confidence_reason": "Notes are explicit."}

    def answer_project_question(self, *, project, updates, question, recalled_memories, evidence_summary=None):
        return {"answer": f"Project {project.get('name')} status based on records.", "status_assessment": "blocked" if project.get('status') == 'blocked' else "on_track", "confidence": "medium", "confidence_reason": "Based on project updates and recalled memory.", "evidence": [{"source_id": project.get('project_id'), "claim": "project record"}], "blockers": ["DB migration"] if project.get('status') == 'blocked' else [], "next_actions": ["Review blocker"], "uncertainties": []}


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("CIPHER_DATA_FILE", str(tmp_path / "incidents.json"))
    monkeypatch.setenv("HINDSIGHT_API_URL", "https://example.hindsight.test")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-key")
    monkeypatch.setenv("HINDSIGHT_BANK_ID", "test-bank")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_PRIMARY_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")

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
    main.store = store_mod.IncidentStore(str(tmp_path / "incidents.json"))

    client = TestClient(main.app, client=("127.0.0.1", 50000))
    return client, main, fake_memory, fake_llm


def test_knowledge_create_dedup_and_retain(app_client):
    client, main, fake_memory, fake_llm = app_client
    payload = {"title": "Rollback runbook", "content": "Use blue/green rollback and verify health checks.", "category": "runbook", "source": "postmortem", "tags": ["deploy"], "synthetic": True}
    r = client.post("/api/knowledge", json=payload)
    assert r.status_code == 201
    body = r.json()
    assert body["deduped"] is False
    assert body["knowledge"]["knowledge_id"].startswith("KNOW-")
    assert body["hindsight"]["ok"] is True
    assert ("knowledge", body["knowledge"]["knowledge_id"]) in fake_memory.retained

    r2 = client.post("/api/knowledge", json=payload)
    assert r2.status_code == 201
    body2 = r2.json()
    assert body2["deduped"] is True
    assert body2["knowledge"]["knowledge_id"] == body["knowledge"]["knowledge_id"]
    # no extra retain for duplicate
    assert len([x for x in fake_memory.retained if x[0] == "knowledge"]) == 1


def test_knowledge_ask_uses_recall_and_groq(app_client):
    client, main, fake_memory, fake_llm = app_client
    fake_memory.recall_results = [{"text": "Rollback runbook says use blue/green.", "document_id": "knowledge:KNOW-1", "metadata": {"record_type": "knowledge"}}]
    r = client.post("/api/knowledge/ask", json={"question": "How do we rollback?", "budget": "mid", "max_tokens": 512})
    assert r.status_code == 200
    body = r.json()
    assert body["question"] == "How do we rollback?"
    assert "Grounded answer" in body["answer"]["answer"]
    assert body["answer"]["memory_used"] is True
    assert len(body["recalled_memories"]) == 1


def test_knowledge_ask_reports_hindsight_failure(app_client):
    client, main, fake_memory, fake_llm = app_client
    fake_memory.fail_recall = True
    r = client.post("/api/knowledge/ask", json={"question": "How do we rollback?"})
    assert r.status_code == 503
    assert "Hindsight recall failed" in r.json()["detail"]["error"]


def test_meeting_analyze_and_retain(app_client):
    client, main, fake_memory, fake_llm = app_client
    create = client.post("/api/meetings", json={"title": "Postmortem", "meeting_date": "2026-12-10", "participants": ["Alex"], "notes": "We decided to use canary. Alex will update runbook.", "source": "manual_entry"})
    assert create.status_code == 201
    meeting_id = create.json()["meeting"]["meeting_id"]

    r = client.post(f"/api/meetings/{meeting_id}/analyze", json={"retain": True})
    assert r.status_code == 200
    body = r.json()
    assert body["analysis"]["summary"]
    assert len(body["analysis"]["action_items"]) == 1
    assert body["hindsight"]["ok"] is True
    assert ("meeting", meeting_id) in fake_memory.retained

    listed = client.get("/api/meetings").json()["meetings"]
    assert listed[0]["analysis"]["decisions"][0]["decision"] == "Use canary deploy"


def test_project_update_and_ask(app_client):
    client, main, fake_memory, fake_llm = app_client
    p = client.post("/api/projects", json={"name": "Checkout Reliability", "description": "Reduce 500s", "owner": "Sam", "status": "active"}).json()["project"]
    pid = p["project_id"]

    u = client.post(f"/api/projects/{pid}/updates", json={"kind": "blocker", "title": "DB migration blocked", "content": "Schema migration waiting for approval.", "source": "standup"})
    assert u.status_code == 201
    ub = u.json()
    assert ub["hindsight"]["ok"] is True
    assert ub["project"]["status"] == "blocked"
    assert ("project_update", ub["update"]["update_id"]) in fake_memory.retained

    fake_memory.recall_results = [{"text": "Project Checkout Reliability blocked on DB migration approval.", "document_id": f"project:{pid}:update:{ub['update']['update_id']}", "metadata": {"record_type": "project_update", "project_id": pid}}]
    ask = client.post(f"/api/projects/{pid}/ask", json={"question": "What is blocking this project?"})
    assert ask.status_code == 200
    ans = ask.json()["answer"]
    assert ans["status_assessment"] in {"blocked", "at_risk", "on_track", "unknown"}
    assert "Checkout Reliability" in ans["answer"]
    assert len(ask.json()["recalled_memories"]) == 1


def test_proactive_signals_from_actual_records(app_client):
    client, main, fake_memory, fake_llm = app_client
    # create two incidents same service to trigger recurring signal
    for i in range(2):
        client.post("/api/incidents", json={"title": f"Checkout 500 #{i}", "description": "Checkout fails with 500 error", "affected_service": "checkout-service", "severity": "high", "error_logs": "err", "synthetic": True})

    # meeting with open action item
    m = client.post("/api/meetings", json={"title": "Ops sync", "meeting_date": "", "participants": [], "notes": "Need to update runbook", "source": "manual_entry"}).json()["meeting"]
    client.post(f"/api/meetings/{m['meeting_id']}/analyze", json={"retain": False})

    # blocked project
    p = client.post("/api/projects", json={"name": "Proj", "description": "", "owner": "", "status": "active"}).json()["project"]
    client.post(f"/api/projects/{p['project_id']}/updates", json={"kind": "blocker", "title": "Blocked", "content": "waiting", "source": "manual"})

    r = client.get("/api/proactive")
    assert r.status_code == 200
    body = r.json()
    types = {s["type"] for s in body["signals"]}
    assert "recurring_incident_service" in types
    assert "unresolved_action_item" in types
    assert "blocked_project" in types
    # every signal has evidence
    assert all(len(s.get("evidence") or []) > 0 for s in body["signals"])
