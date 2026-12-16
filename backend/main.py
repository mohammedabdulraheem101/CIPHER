from __future__ import annotations

import ipaddress
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .agent import run_agent
from .assistant import AssistantToolValidationError, run_assistant_chat
from .llm import GroqReasoningService, describe_exception
from .memory import HindsightMemoryService
from .models import (
    AgentRunRequest,
    AssistantChatRequest,
    FeedbackCreate,
    IncidentCreate,
    InvestigationRequest,
    KnowledgeCreate,
    KnowledgeAskRequest,
    MeetingCreate,
    MeetingAnalyzeRequest,
    ProjectCreate,
    ProjectUpdateCreate,
    ProjectAskRequest,
)
from .store import IncidentStore

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("cipher")

app = FastAPI(
    title="CIPHER - Experience-Driven AI Incident Intelligence",
    version="1.0.0",
    description="AI incident investigation agent that learns from past incidents using Hindsight Cloud.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Accept"],
)


@app.middleware("http")
async def restrict_api_to_loopback(request: Request, call_next):
    if request.url.path == "/api" or request.url.path.startswith("/api/"):
        client = request.client
        forwarded_headers = any(
            name == "forwarded"
            or name == "x-real-ip"
            or name.startswith("x-forwarded-")
            for name in request.headers
        )
        try:
            is_loopback = client is not None and ipaddress.ip_address(client.host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback or forwarded_headers:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "CIPHER API is local-only. Remote access requires a separately "
                        "authenticated deployment gateway."
                    )
                },
            )
    return await call_next(request)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response

store = IncidentStore(settings.data_file)
memory = HindsightMemoryService(settings)
llm = GroqReasoningService(settings)

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
_ROOT_STATIC_FILES = {
    "styles.css",
    "drawer.css",
    "command.css",
    "reference-theme.css",
    "reference-final.css",
    "app.js",
}


@app.exception_handler(RuntimeError)
async def runtime_error_handler(_: Request, exc: RuntimeError):
    # Used for config/service-unavailable errors (e.g. missing Hindsight/Groq config)
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/api/health")
def health() -> dict[str, Any]:
    freellmapi_configured = settings.freellmapi_configured()
    groq_configured = settings.groq_configured()
    primary_provider = "freellmapi" if freellmapi_configured else "groq"
    primary_model = settings.freellmapi_model if freellmapi_configured else settings.groq_model
    return {
        "status": "ok",
        "service": "cipher",
        "hindsight_configured": memory.configured,
        "groq_configured": groq_configured,
        "freellmapi_configured": freellmapi_configured,
        "llm_configured": freellmapi_configured or groq_configured,
        "bank_id": settings.hindsight_bank_id,
        "model": settings.groq_model,
        "primary_provider": primary_provider,
        "primary_model": primary_model,
        "fallback_model": settings.groq_fallback_model,
        "groq_primary_model": settings.groq_model,
        "storage_backend": "sqlite",
    }


@app.get("/api/health/hindsight")
def hindsight_health() -> dict[str, Any]:
    result = memory.health_check()
    if not result.get("ok"):
        # Return 503 but include real error details (no faking)
        raise HTTPException(status_code=503, detail=result)
    return result


@app.get("/api/health/groq")
def groq_health() -> dict[str, Any]:
    if not settings.groq_configured():
        raise HTTPException(status_code=503, detail={"configured": False, "ok": False, "error": "GROQ_API_KEY missing"})
    try:
        client = llm.client()
        # Real lightweight API call: list models.
        models = client.models.list()
        available = []
        for m in getattr(models, "data", [])[:50]:
            mid = getattr(m, "id", None)
            if mid:
                available.append(mid)
        primary_ok = settings.groq_model in available if available else None
        fallback_model = settings.groq_fallback_model
        fallback_ok = fallback_model in available if available and fallback_model else None
        return {
            "configured": True,
            "ok": True,
            "configured_model": settings.groq_model,
            "configured_primary_model": settings.groq_model,
            "configured_fallback_model": fallback_model,
            "configured_model_available": primary_ok,
            "configured_primary_model_available": primary_ok,
            "configured_fallback_model_available": fallback_ok,
            "available_models_sample": available[:20],
        }
    except Exception as e:
        err = describe_exception(e)
        logger.error("Groq health check failed (%s): %s", err.get("type"), err.get("detail") or err.get("message"))
        raise HTTPException(status_code=503, detail={"configured": True, "ok": False, **err})


@app.post("/api/incidents", status_code=201)
def create_incident(payload: IncidentCreate) -> dict[str, Any]:
    incident = store.create_incident(payload.model_dump())
    hindsight_result: dict[str, Any]
    try:
        memory.ensure_bank()
        hindsight_result = {"ok": True, "retain": memory.retain_incident(incident)}
    except Exception as e:
        # Incident is saved locally, but we report the real Hindsight failure.
        logger.exception("Failed to retain incident in Hindsight")
        err = describe_exception(e)
        hindsight_result = {"ok": False, "error": err.get("message") or str(e), "error_detail": err}
    return {"incident": incident, "hindsight": hindsight_result}


@app.get("/api/incidents")
def list_incidents() -> dict[str, Any]:
    return {"incidents": store.list_incidents_compact()}


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str) -> dict[str, Any]:
    incident = store.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    return {"incident": incident}

@app.post("/api/agent/incidents/{incident_id}/run")
def run_autonomous_agent(incident_id: str, req: AgentRunRequest) -> dict[str, Any]:
    if not llm.configured:
        raise HTTPException(status_code=503, detail="No LLM provider is configured. Configure FreeLLMAPI or Groq.")
    if not store.get_incident(incident_id):
        raise HTTPException(status_code=404, detail="Incident not found")
    result = run_agent(incident_id=incident_id, store=store, memory=memory, llm=llm, max_steps=req.max_steps)
    if result.get("status") == "failed":
        raise HTTPException(status_code=502, detail=result)
    return result


@app.post("/api/assistant/chat")
def assistant_chat(req: AssistantChatRequest) -> dict[str, Any]:
    if not llm.configured:
        raise HTTPException(
            status_code=503,
            detail={"error": "No LLM provider is configured. Set FREELLMAPI_API_KEY or GROQ_API_KEY in .env."},
        )
    try:
        return run_assistant_chat(
            message=req.message,
            history=[t.model_dump() for t in req.history],
            incident_id=req.incident_id,
            store=store,
            memory=memory,
            llm=llm,
        )
    except AssistantToolValidationError as e:
        logger.warning("Assistant returned an invalid tool call: %s", e)
        raise HTTPException(
            status_code=502,
            detail={
                "error": "Groq returned an invalid assistant tool call",
                "message": str(e),
                "tool_name": e.tool_name,
                "available_tools": list(e.supplied_names),
            },
        )
    except Exception as e:
        err = describe_exception(e)
        logger.error("Assistant chat failed: %s | %s", err.get("type"), err.get("detail") or err.get("message"))
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Assistant reasoning failed",
                "provider": llm.primary_provider,
                "model": llm.primary_model,
                "llm_error": err,
                "groq_error": err,
            },
        )



@app.post("/api/incidents/{incident_id}/investigate")
def investigate_incident(incident_id: str, req: InvestigationRequest) -> dict[str, Any]:
    incident = store.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")

    query = _build_recall_query(incident)
    recalled: list[dict[str, Any]] = []
    recall_payload: dict[str, Any] | None = None

    if req.use_memory:
        try:
            memory.ensure_bank()
            recall_payload = memory.recall_incidents(
                query,
                budget=req.budget,
                max_tokens=req.max_tokens,
                exclude_incident_id=incident_id,
            )
            recalled = recall_payload.get("results", [])
        except Exception as e:
            logger.exception("Hindsight recall failed")
            err = describe_exception(e)
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "Hindsight recall failed; investigation aborted because memory was requested.",
                    "hindsight_error": err.get("message") or str(e),
                    "hindsight_error_detail": err,
                    "hint": "Check HINDSIGHT_API_URL/HINDSIGHT_API_KEY and network access, or retry with memory disabled for comparison mode.",
                },
            )
    else:
        recall_payload = {"query": query, "count": 0, "results": [], "memory_disabled": True}

    try:
        analysis = llm.analyze_incident(
            incident=incident,
            recalled_memories=recalled,
            memory_enabled=req.use_memory,
            evidence_summary=(recall_payload or {}).get("evidence_summary"),
        )
    except Exception as e:
        err = describe_exception(e)
        logger.error(
            "Groq analysis failed during investigate (incident_id=%s model=%s memory_enabled=%s): %s | %s",
            incident_id,
            settings.groq_model,
            req.use_memory,
            err.get("type"),
            err.get("detail") or err.get("message"),
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Groq analysis failed",
                "model": settings.groq_model,
                "groq_error": err,
                "hint": "Check GROQ_API_KEY, GROQ_MODEL availability, and Groq request limits/connectivity.",
            },
        )

    investigation = {
        "query": query,
        "memory_enabled": req.use_memory,
        "memory_budget": req.budget,
        "memory_max_tokens": req.max_tokens,
        "recalled_memories": recalled,
        "recall_meta": {k: v for k, v in (recall_payload or {}).items() if k != "results"},
        "analysis": analysis,
    }
    stored = store.add_investigation(incident_id, investigation)
    if not stored:
        raise HTTPException(status_code=404, detail="Incident not found when saving investigation")
    return {"incident_id": incident_id, "investigation": stored}


@app.post("/api/incidents/{incident_id}/evaluate")
def evaluate_incident(incident_id: str, req: InvestigationRequest) -> dict[str, Any]:
    """Run investigation twice (memory enabled vs disabled) for comparison.

    The memory-enabled run uses real Hindsight recall. The memory-disabled run
    skips recall and asks Groq to reason only from the current incident.
    """
    incident = store.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")

    query = _build_recall_query(incident)

    # Memory-enabled run (real Hindsight)
    try:
        memory.ensure_bank()
        recall_payload = memory.recall_incidents(
            query,
            budget=req.budget,
            max_tokens=req.max_tokens,
            exclude_incident_id=incident_id,
        )
        recalled = recall_payload.get("results", [])
    except Exception as e:
        logger.exception("Hindsight recall failed during evaluation")
        err = describe_exception(e)
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Hindsight recall failed; cannot complete memory-enabled evaluation.",
                "hindsight_error": err.get("message") or str(e),
                "hindsight_error_detail": err,
            },
        )

    try:
        with_memory = llm.analyze_incident(
            incident=incident,
            recalled_memories=recalled,
            memory_enabled=True,
            evidence_summary=recall_payload.get("evidence_summary"),
        )
    except Exception as e:
        err = describe_exception(e)
        logger.error(
            "Groq analysis failed during evaluate/memory-enabled (incident_id=%s model=%s): %s | %s",
            incident_id,
            settings.groq_model,
            err.get("type"),
            err.get("detail") or err.get("message"),
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Groq analysis failed (memory-enabled run)",
                "model": settings.groq_model,
                "groq_error": err,
            },
        )

    try:
        without_memory = llm.analyze_incident(incident=incident, recalled_memories=[], memory_enabled=False)
    except Exception as e:
        err = describe_exception(e)
        logger.error(
            "Groq analysis failed during evaluate/memory-disabled (incident_id=%s model=%s): %s | %s",
            incident_id,
            settings.groq_model,
            err.get("type"),
            err.get("detail") or err.get("message"),
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Groq analysis failed (memory-disabled run)",
                "model": settings.groq_model,
                "groq_error": err,
            },
        )

    result = {
        "incident_id": incident_id,
        "query": query,
        "memory_enabled_run": {
            "recalled_count": len(recalled),
            "recalled_memories": recalled,
            "recall_meta": {k: v for k, v in recall_payload.items() if k != "results"},
            "analysis": with_memory,
        },
        "memory_disabled_run": {
            "recalled_count": 0,
            "recalled_memories": [],
            "analysis": without_memory,
        },
        "comparison_notes": _comparison_notes(with_memory, without_memory),
    }

    # Store evaluation as an investigation record for auditability.
    stored = store.add_investigation(incident_id, {
        "type": "evaluation",
        "query": query,
        "memory_enabled": True,
        "memory_budget": req.budget,
        "memory_max_tokens": req.max_tokens,
        "recalled_memories": recalled,
        "recall_meta": {k: v for k, v in recall_payload.items() if k != "results"},
        "analysis": with_memory,
        "evaluation": result,
    })
    if not stored:
        raise HTTPException(status_code=404, detail="Incident not found when saving evaluation")
    result["investigation_id"] = stored["investigation_id"]
    return result


@app.post("/api/incidents/{incident_id}/feedback")
def submit_feedback(incident_id: str, payload: FeedbackCreate) -> dict[str, Any]:
    incident = store.get_incident(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")

    # optional: validate investigation_id belongs to incident
    if payload.investigation_id:
        known = {inv.get("investigation_id") for inv in incident.get("investigations", [])}
        if payload.investigation_id not in known:
            raise HTTPException(status_code=400, detail="investigation_id does not belong to this incident")

    fb = store.add_feedback(incident_id, payload.model_dump())
    if not fb:
        raise HTTPException(status_code=404, detail="Incident not found when saving feedback")

    updated_incident = store.get_incident(incident_id) or incident
    hindsight_result: dict[str, Any]
    try:
        memory.ensure_bank()
        hindsight_result = {"ok": True, "retain": memory.retain_feedback(updated_incident, fb)}
    except Exception as e:
        logger.exception("Failed to retain feedback in Hindsight")
        err = describe_exception(e)
        hindsight_result = {"ok": False, "error": err.get("message") or str(e), "error_detail": err}

    return {"incident": updated_incident, "feedback": fb, "hindsight": hindsight_result}


@app.get("/api/analytics")
def analytics() -> dict[str, Any]:
    return {"analytics": store.analytics(), "incidents": store.list_incidents_compact()}

# ---------- Organizational Memory / Knowledge (Phase 1) ----------
@app.post("/api/knowledge", status_code=201)
def create_knowledge(payload: KnowledgeCreate) -> dict[str, Any]:
    existing = store.find_knowledge_by_dedupe(title=payload.title, source=payload.source, content=payload.content)
    if existing:
        return {"knowledge": existing, "deduped": True, "hindsight": {"ok": None, "skipped": True, "reason": "duplicate_local_record"}}

    record = store.create_knowledge(payload.model_dump())
    hindsight_result: dict[str, Any]
    try:
        memory.ensure_bank()
        hindsight_result = {"ok": True, "retain": memory.retain_knowledge(record)}
    except Exception as e:
        logger.exception("Failed to retain knowledge in Hindsight")
        err = describe_exception(e)
        hindsight_result = {"ok": False, "error": err.get("message") or str(e), "error_detail": err}
    return {"knowledge": record, "deduped": False, "hindsight": hindsight_result}


@app.get("/api/knowledge")
def list_knowledge() -> dict[str, Any]:
    return {"knowledge": store.list_knowledge()}


@app.post("/api/knowledge/ask")
def ask_knowledge(payload: KnowledgeAskRequest) -> dict[str, Any]:
    if not memory.configured:
        raise HTTPException(status_code=503, detail={"error": "Hindsight is not configured; cannot answer from organizational memory.", "hindsight_error": "HINDSIGHT_API_URL/HINDSIGHT_API_KEY missing"})
    try:
        memory.ensure_bank()
        recall_payload = memory.recall_memory(payload.question, budget=payload.budget, max_tokens=payload.max_tokens)
    except Exception as e:
        err = describe_exception(e)
        logger.exception("Hindsight recall failed for knowledge ask")
        raise HTTPException(status_code=503, detail={"error": "Hindsight recall failed; cannot answer from memory.", "hindsight_error": err.get("message") or str(e), "hindsight_error_detail": err})

    recalled = recall_payload.get("results", [])
    try:
        answer = llm.answer_knowledge_question(question=payload.question, recalled_memories=recalled, evidence_summary=recall_payload.get("evidence_summary"))
    except Exception as e:
        err = describe_exception(e)
        logger.error("Groq knowledge answer failed: %s | %s", err.get("type"), err.get("detail") or err.get("message"))
        raise HTTPException(status_code=503, detail={"error": "Groq analysis failed", "groq_error": err, "model": settings.groq_model})

    return {
        "question": payload.question,
        "answer": answer,
        "recalled_memories": recalled,
        "recall_meta": {k: v for k, v in recall_payload.items() if k != "results"},
    }


# ---------- Meetings (Phase 2) ----------
@app.post("/api/meetings", status_code=201)
def create_meeting(payload: MeetingCreate) -> dict[str, Any]:
    meeting = store.create_meeting(payload.model_dump())
    return {"meeting": meeting}


@app.get("/api/meetings")
def list_meetings() -> dict[str, Any]:
    return {"meetings": store.list_meetings()}


@app.get("/api/meetings/{meeting_id}")
def get_meeting(meeting_id: str) -> dict[str, Any]:
    meeting = store.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="Meeting not found")
    return {"meeting": meeting}


@app.post("/api/meetings/{meeting_id}/analyze")
def analyze_meeting(meeting_id: str, req: MeetingAnalyzeRequest) -> dict[str, Any]:
    meeting = store.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="Meeting not found")
    try:
        analysis = llm.analyze_meeting(meeting=meeting)
    except Exception as e:
        err = describe_exception(e)
        logger.error("Groq meeting analysis failed: %s | %s", err.get("type"), err.get("detail") or err.get("message"))
        raise HTTPException(status_code=503, detail={"error": "Groq analysis failed", "groq_error": err, "model": settings.groq_model})

    saved = store.save_meeting_analysis(meeting_id, analysis) or meeting
    hindsight_result = None
    if req.retain:
        try:
            memory.ensure_bank()
            hindsight_result = {"ok": True, "retain": memory.retain_meeting(saved, analysis)}
        except Exception as e:
            err = describe_exception(e)
            logger.exception("Failed to retain meeting in Hindsight")
            hindsight_result = {"ok": False, "error": err.get("message") or str(e), "error_detail": err}
    return {"meeting": saved, "analysis": analysis, "hindsight": hindsight_result}


# ---------- Projects (Phase 3) ----------
@app.post("/api/projects", status_code=201)
def create_project(payload: ProjectCreate) -> dict[str, Any]:
    project = store.create_project(payload.model_dump())
    return {"project": project}


@app.get("/api/projects")
def list_projects() -> dict[str, Any]:
    projects = store.list_projects()
    # attach counts
    for p in projects:
        p["update_count"] = len(store.list_project_updates(p["project_id"]))
    return {"projects": projects}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict[str, Any]:
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"project": project, "updates": store.list_project_updates(project_id)}


@app.post("/api/projects/{project_id}/updates", status_code=201)
def add_project_update(project_id: str, payload: ProjectUpdateCreate) -> dict[str, Any]:
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    update = store.add_project_update(project_id, payload.model_dump())
    if not update:
        raise HTTPException(status_code=404, detail="Project not found")
    hindsight_result: dict[str, Any]
    try:
        memory.ensure_bank()
        hindsight_result = {"ok": True, "retain": memory.retain_project_update(store.get_project(project_id) or project, update)}
    except Exception as e:
        err = describe_exception(e)
        logger.exception("Failed to retain project update in Hindsight")
        hindsight_result = {"ok": False, "error": err.get("message") or str(e), "error_detail": err}
    return {"project": store.get_project(project_id), "update": update, "hindsight": hindsight_result}


@app.post("/api/projects/{project_id}/ask")
def ask_project(project_id: str, payload: ProjectAskRequest) -> dict[str, Any]:
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    updates = store.list_project_updates(project_id)
    if not memory.configured:
        raise HTTPException(status_code=503, detail={"error": "Hindsight is not configured; cannot answer project question from memory.", "hindsight_error": "HINDSIGHT_API_URL/HINDSIGHT_API_KEY missing"})
    try:
        memory.ensure_bank()
        query = f"Project {project.get('name','')} ({project_id}): {payload.question}\nContext: {project.get('description','')}"
        recall_payload = memory.recall_memory(query, budget=payload.budget, max_tokens=payload.max_tokens)
    except Exception as e:
        err = describe_exception(e)
        logger.exception("Hindsight recall failed for project ask")
        raise HTTPException(status_code=503, detail={"error": "Hindsight recall failed; cannot answer project question from memory.", "hindsight_error": err.get("message") or str(e), "hindsight_error_detail": err})
    recalled = recall_payload.get("results", [])
    try:
        answer = llm.answer_project_question(project=project, updates=updates, question=payload.question, recalled_memories=recalled, evidence_summary=recall_payload.get("evidence_summary"))
    except Exception as e:
        err = describe_exception(e)
        logger.error("Groq project answer failed: %s | %s", err.get("type"), err.get("detail") or err.get("message"))
        raise HTTPException(status_code=503, detail={"error": "Groq analysis failed", "groq_error": err, "model": settings.groq_model})
    return {
        "project": project,
        "question": payload.question,
        "answer": answer,
        "recalled_memories": recalled,
        "recall_meta": {k: v for k, v in recall_payload.items() if k != "results"},
    }


# ---------- Proactive Intelligence (Phase 4) ----------
@app.get("/api/proactive")
def proactive_intelligence() -> dict[str, Any]:
    incidents = store.list_incidents_compact()
    meetings = store.list_meetings()
    projects = store.list_projects()
    updates = store.list_project_updates()

    signals: list[dict[str, Any]] = []

    # recurring incident titles/services/root causes (actual records)
    by_service: dict[str, list[dict[str, Any]]] = {}
    for inc in incidents:
        by_service.setdefault(inc.get("affected_service") or "unknown", []).append(inc)
    for svc, items in by_service.items():
        if len(items) >= 2:
            signals.append({
                "signal_id": f"sig-service-{svc}",
                "type": "recurring_incident_service",
                "severity": "medium",
                "title": f"Recurring incidents for service: {svc}",
                "explanation": f"{len(items)} incidents recorded for {svc}. Review repeated failure modes and verified fixes.",
                "evidence": [{"source_type": "incident", "source_id": i.get("incident_id"), "label": i.get("title")} for i in items[:5]],
                "recommended_action": "Inspect common root causes and verify whether prior fixes were effective.",
            })

    # repeated verified root causes
    rc_map: dict[str, list[str]] = {}
    for inc in incidents:
        rc = (inc.get("verified_root_cause") or "").strip()
        if rc:
            rc_map.setdefault(rc.lower(), []).append(inc.get("incident_id"))
    for rc, ids in rc_map.items():
        if len(ids) >= 2:
            signals.append({
                "signal_id": f"sig-rc-{abs(hash(rc)) % 100000}",
                "type": "recurring_root_cause",
                "severity": "high",
                "title": "Recurring verified root cause",
                "explanation": f"The same verified root cause appears in {len(ids)} incidents.",
                "evidence": [{"source_type": "incident", "source_id": iid, "label": rc} for iid in ids[:5]],
                "recommended_action": "Prioritize a permanent fix and add a runbook/checklist entry.",
            })

    # unresolved meeting action items
    for m in meetings:
        analysis = m.get("analysis") or {}
        for idx, action in enumerate(analysis.get("action_items") or []):
            if not isinstance(action, dict):
                continue
            status = str(action.get("status") or "open").lower()
            if status in {"done", "completed", "closed"}:
                continue
            signals.append({
                "signal_id": f"sig-action-{m.get('meeting_id')}-{idx}",
                "type": "unresolved_action_item",
                "severity": "medium",
                "title": "Unresolved meeting action item",
                "explanation": "Action item from meeting notes has no completed status recorded.",
                "evidence": [{"source_type": "meeting", "source_id": m.get("meeting_id"), "label": action.get("action") or "Action item", "owner": action.get("owner") or "", "due_date": action.get("due_date") or "", "quote": action.get("evidence_quote") or ""}],
                "recommended_action": "Assign owner/due date and update status when completed.",
            })

    # blocked projects / stale updates
    updates_by_project: dict[str, list[dict[str, Any]]] = {}
    for u in updates:
        updates_by_project.setdefault(u.get("project_id"), []).append(u)
    for p in projects:
        pid = p.get("project_id")
        p_updates = updates_by_project.get(pid, [])
        if p.get("status") == "blocked":
            blockers = [u for u in p_updates if u.get("kind") == "blocker"]
            evidence = [{"source_type": "project", "source_id": pid, "label": p.get("name")}] + [
                {"source_type": "project_update", "source_id": b.get("update_id"), "label": b.get("title"), "detail": b.get("content", "")[:240]} for b in blockers[:3]
            ]
            signals.append({
                "signal_id": f"sig-project-blocked-{pid}",
                "type": "blocked_project",
                "severity": "high",
                "title": f"Project blocked: {p.get('name')}",
                "explanation": "Project status is blocked based on recorded project updates.",
                "evidence": evidence,
                "recommended_action": "Review blocker updates and record an unblocking decision or mitigation.",
            })
        if not p_updates:
            signals.append({
                "signal_id": f"sig-project-no-updates-{pid}",
                "type": "project_missing_updates",
                "severity": "low",
                "title": f"Project has no updates: {p.get('name')}",
                "explanation": "Project exists but has no recorded milestones/decisions/blockers/status updates.",
                "evidence": [{"source_type": "project", "source_id": pid, "label": p.get("name")}],
                "recommended_action": "Add an initial status update or milestone for traceability.",
            })

    # sort by severity
    sev_rank = {"high": 0, "medium": 1, "low": 2}
    signals.sort(key=lambda s: (sev_rank.get(s.get("severity"), 9), s.get("type", ""), s.get("title", "")))
    return {
        "generated_at": __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
        "signal_count": len(signals),
        "signals": signals,
        "summary": store.platform_summary(),
    }


@app.get("/api/summary")
def platform_summary() -> dict[str, Any]:
    return {"summary": store.platform_summary(), "analytics": store.analytics()}


@app.post("/api/demo/seed")
def seed_demo() -> dict[str, Any]:
    """Seed synthetic demo incidents (local + Hindsight retain).

    Idempotent by stable demo_key: repeated calls do not create duplicate demo incidents.
    """
    from .seed_data import SYNTHETIC_INCIDENTS, SYNTHETIC_FEEDBACK

    if not memory.configured:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Hindsight is not configured. Cannot seed demo memories into Hindsight.",
                "hint": "Set HINDSIGHT_API_URL and HINDSIGHT_API_KEY in .env, then retry.",
            },
        )

    created_ids: list[str] = []
    existing_ids: list[str] = []
    added = 0
    skipped = 0
    retained = 0
    errors: list[dict[str, Any]] = []

    for item in SYNTHETIC_INCIDENTS:
        demo_key = item.get("demo_key")
        existing = store.find_incident_by_demo_key(demo_key) if demo_key else None
        if existing:
            skipped += 1
            existing_ids.append(existing["incident_id"])
            continue

        incident = store.create_incident({**item, "synthetic": True, "source": "demo_seed"})
        created_ids.append(incident["incident_id"])
        added += 1
        try:
            memory.ensure_bank()
            memory.retain_incident(incident)
            retained += 1
        except Exception as e:
            err = describe_exception(e)
            logger.error(
                "Demo seed retain_incident failed (demo_key=%s incident_id=%s): %s | %s",
                demo_key,
                incident.get("incident_id"),
                err.get("type"),
                err.get("detail") or err.get("message"),
            )
            errors.append({"incident_id": incident["incident_id"], "demo_key": demo_key, "stage": "retain_incident", **err})

        # attach feedback if defined (only for newly created demo incidents)
        fb_spec = SYNTHETIC_FEEDBACK.get(item["title"])
        if fb_spec:
            fb = store.add_feedback(incident["incident_id"], {**fb_spec})
            if fb:
                try:
                    memory.retain_feedback(store.get_incident(incident["incident_id"]) or incident, fb)
                except Exception as e:
                    err = describe_exception(e)
                    logger.error(
                        "Demo seed retain_feedback failed (demo_key=%s incident_id=%s): %s | %s",
                        demo_key,
                        incident.get("incident_id"),
                        err.get("type"),
                        err.get("detail") or err.get("message"),
                    )
                    errors.append({"incident_id": incident["incident_id"], "demo_key": demo_key, "stage": "retain_feedback", **err})

    return {
        "seeded": True,
        "synthetic": True,
        "idempotent": True,
        "added_count": added,
        "skipped_count": skipped,
        "created_incident_ids": created_ids,
        "existing_incident_ids": existing_ids,
        "hindsight_retained_incidents": retained,
        "errors": errors,
        "note": "Synthetic demo incidents are identified by stable demo_key (source=demo_seed). Re-running seed skips existing demo records without deleting user incidents.",
    }


def _build_recall_query(incident: dict[str, Any]) -> str:
    parts = [
        f"Service: {incident.get('affected_service','')}",
        f"Severity: {incident.get('severity','')}",
        f"Title: {incident.get('title','')}",
        f"Description: {incident.get('description','')}",
        "Error logs:",
        (incident.get("error_logs") or "")[:1500],
        "Find similar past incidents, root causes, investigation steps, and which fixes worked or failed.",
    ]
    return "\n".join(parts)


def _comparison_notes(with_memory: dict[str, Any], without_memory: dict[str, Any]) -> list[str]:
    notes = []
    wm_ids = set(with_memory.get("similar_incident_ids") or [])
    wom_ids = set(without_memory.get("similar_incident_ids") or [])
    if wm_ids:
        notes.append(f"Memory-enabled run cited historical incident IDs: {', '.join(sorted(wm_ids))}.")
    else:
        notes.append("Memory-enabled run cited no historical incident IDs (no matching evidence or insufficient retrieval).")
    if not wom_ids:
        notes.append("Memory-disabled run cited no historical incident IDs, as expected.")
    if with_memory.get("confidence") != without_memory.get("confidence"):
        notes.append(f"Confidence changed from {without_memory.get('confidence')} (no memory) to {with_memory.get('confidence')} (with memory).")
    wm_fixes = with_memory.get("recommended_fixes") or []
    hist = [f for f in wm_fixes if f.get("evidence_type") in {"historical_verified", "historical_failed"}]
    if hist:
        notes.append(f"Memory-enabled run included {len(hist)} fix recommendation(s) grounded in historical evidence.")
    else:
        notes.append("Memory-enabled run did not produce historically grounded fix recommendations; it may lack relevant memories.")
    return notes


# Static frontend (served last so /api routes take precedence)
if (ROOT_DIR / "docs").exists():
    app.mount("/docs", StaticFiles(directory=str(ROOT_DIR / "docs")), name="docs")

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def index():
    root_index = ROOT_DIR / "index.html"
    if root_index.exists():
        return FileResponse(str(root_index))
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        return {"message": "CIPHER API is running. Frontend not found."}
    return FileResponse(str(index_file))


@app.get("/legacy")
def legacy_index():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Legacy frontend not found")
    return FileResponse(str(index_file))


@app.get("/{asset_name}")
def root_ui_asset(asset_name: str):
    if asset_name in _ROOT_STATIC_FILES:
        asset_path = ROOT_DIR / asset_name
        if asset_path.exists():
            return FileResponse(str(asset_path))
    raise HTTPException(status_code=404, detail="Not found")
