from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from typing import Any
from threading import local

try:
    from hindsight_client import Hindsight
except ImportError:  # pragma: no cover - e.g. Python <3.10 or SDK not installed
    Hindsight = None  # type: ignore[assignment]

from .config import Settings

logger = logging.getLogger(__name__)

# Curation limits. These are deliberately conservative: verified feedback is
# selected first, then distinct incident IDs, then a small number of additional
# observations. Repeated Hindsight facts must never inflate confidence.
MAX_CURATED_RESULTS = 24
MAX_OBSERVATIONS_WITHOUT_INCIDENT_ID = 4

EVIDENCE_CLASSES = (
    "verified_root_cause",
    "successful_fix",
    "failed_fix",
    "partial_fix",
    "risky_temporary_mitigation",
    "hypothesis",
    "unverified_observation",
)

_EVIDENCE_PRIORITY = {
    "verified_root_cause": 100,
    "successful_fix": 96,
    "failed_fix": 92,
    "partial_fix": 82,
    "risky_temporary_mitigation": 76,
    "hypothesis": 40,
    "unverified_observation": 20,
}

_PER_INCIDENT_CAPS = {
    "verified_root_cause": 1,
    "successful_fix": 1,
    "failed_fix": 1,
    "partial_fix": 1,
    "risky_temporary_mitigation": 1,
    "hypothesis": 1,
    "unverified_observation": 2,
}

_RISK_TERMS = (
    "temporary",
    "workaround",
    "manual",
    "rollback",
    "bypass",
    "disabled",
    "disable",
    "hotfix",
    "force restart",
)

_SPECULATION_TERMS = (
    "likely",
    "suspected",
    "possible",
    "may be",
    "might be",
    "probably",
    "appears to",
    "could be",
    "hypothesis",
)


class HindsightMemoryService:
    """Real Hindsight Cloud integration for CIPHER incident memory.

    This wrapper uses the official hindsight-client SDK. It never fabricates
    recall results; any Hindsight error is surfaced to the caller.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.bank_id = settings.hindsight_bank_id
        self._clients = local()

    @property
    def configured(self) -> bool:
        return self.settings.hindsight_configured()

    def client(self) -> Hindsight:
        if not self.configured:
            raise RuntimeError(
                "Hindsight is not configured. Set HINDSIGHT_API_URL and HINDSIGHT_API_KEY in .env."
            )
        if Hindsight is None:
            raise RuntimeError(
                "hindsight-client SDK is not installed (requires Python 3.10+). Install Python 3.10+ and run pip install -r requirements.txt."
            )

        client = getattr(self._clients, "client", None)

        if client is None:
            client = Hindsight(
                base_url=self.settings.hindsight_api_url,
                api_key=self.settings.hindsight_api_key,
                timeout=30.0,
            )
            self._clients.client = client

        return client

    def ensure_bank(self) -> dict[str, Any]:
        """Create the CIPHER bank if needed. Safe to call repeatedly."""
        client = self.client()
        try:
            resp = client.create_bank(
                bank_id=self.bank_id,
                name="CIPHER Organizational Memory",
                mission=(
                    "Store and retrieve organizational incident and operational knowledge. "
                    "Remember incidents, decisions, meetings, project updates, root causes, "
                    "investigation steps, fixes, and verified outcomes so future work is faster and safer."
                ),
                retain_mission=(
                    "Extract identifiers, service/project names, decisions, action items, "
                    "root causes, investigation actions, fixes, and outcome verification. "
                    "Preserve provenance and whether fixes worked or failed."
                ),
                reflect_mission=(
                    "When reflecting, prefer verified outcomes and cite source IDs. "
                    "Warn when evidence is weak, conflicting, or hypothetical."
                ),
            )
            return {"status": "created", "bank_id": self.bank_id, "profile": _safe_model_dump(resp)}
        except Exception as e:
            logger.info("create_bank returned/raised %s; attempting to continue", e)
            get_bank = getattr(client, "get_bank", None)
            if callable(get_bank):
                try:
                    bank = get_bank(self.bank_id)
                    return {"status": "exists", "bank_id": self.bank_id, "profile": _safe_model_dump(bank)}
                except Exception as get_err:
                    logger.info("get_bank failed for %s: %s", self.bank_id, get_err)
            list_banks = getattr(client, "list_banks", None)
            if callable(list_banks):
                try:
                    listed = _safe_model_dump(list_banks())
                    return {"status": "unknown", "bank_id": self.bank_id, "note": str(e), "banks_probe": listed}
                except Exception:
                    pass
            return {"status": "unknown", "bank_id": self.bank_id, "note": str(e)}

    def health_check(self) -> dict[str, Any]:
        if not self.configured:
            return {
                "configured": False,
                "ok": False,
                "error": "HINDSIGHT_API_URL/HINDSIGHT_API_KEY missing",
            }
        try:
            client = self.client()
            bank_info = self.ensure_bank()
            probe = client.recall(
                bank_id=self.bank_id,
                query="health check probe for cipher memory",
                max_tokens=128,
                budget="low",
            )
            return {
                "configured": True,
                "ok": True,
                "bank": bank_info,
                "probe_result_count": len(getattr(probe, "results", []) or []),
            }
        except Exception as e:
            logger.exception("Hindsight health check failed")
            return {"configured": True, "ok": False, "error": str(e)}

    def retain_incident(self, incident: dict[str, Any]) -> dict[str, Any]:
        client = self.client()
        content = _format_incident_for_memory(incident)
        document_id = f"incident:{incident['incident_id']}"
        resp = client.retain(
            bank_id=self.bank_id,
            content=content,
            context="incident_report",
            document_id=document_id,
            metadata={
                "incident_id": incident["incident_id"],
                "service": incident.get("affected_service", ""),
                "severity": incident.get("severity", ""),
                "synthetic": str(bool(incident.get("synthetic", False))).lower(),
                "record_type": "incident",
            },
            tags=["cipher", "incident", incident.get("affected_service", "unknown-service")],
        )
        return _safe_model_dump(resp)

    def retain_feedback(self, incident: dict[str, Any], feedback: dict[str, Any]) -> dict[str, Any]:
        client = self.client()
        content = _format_feedback_for_memory(incident, feedback)
        document_id = f"incident:{incident['incident_id']}:feedback:{feedback['feedback_id']}"
        resp = client.retain(
            bank_id=self.bank_id,
            content=content,
            context="incident_resolution_feedback",
            document_id=document_id,
            metadata={
                "incident_id": incident["incident_id"],
                "feedback_id": feedback["feedback_id"],
                "outcome": feedback.get("outcome", "unknown"),
                "service": incident.get("affected_service", ""),
                "synthetic": str(bool(incident.get("synthetic", False))).lower(),
                "record_type": "feedback",
            },
            tags=[
                "cipher",
                "feedback",
                f"outcome:{feedback.get('outcome', 'unknown')}",
                incident.get("affected_service", "unknown-service"),
            ],
        )
        return _safe_model_dump(resp)

    def retain_knowledge(self, record: dict[str, Any]) -> dict[str, Any]:
        client = self.client()
        content = _format_knowledge_for_memory(record)
        document_id = f"knowledge:{record['knowledge_id']}"
        resp = client.retain(
            bank_id=self.bank_id,
            content=content,
            context="organizational_knowledge",
            document_id=document_id,
            metadata={
                "knowledge_id": record["knowledge_id"],
                "category": record.get("category", "other"),
                "source": str(record.get("source", ""))[:120],
                "synthetic": str(bool(record.get("synthetic", False))).lower(),
                "record_type": "knowledge",
            },
            tags=["cipher", "knowledge", f"category:{record.get('category', 'other')}"] + [f"tag:{t}" for t in (record.get('tags') or [])[:5]],
        )
        return _safe_model_dump(resp)

    def retain_meeting(self, meeting: dict[str, Any], analysis: dict[str, Any] | None = None) -> dict[str, Any]:
        client = self.client()
        content = _format_meeting_for_memory(meeting, analysis)
        document_id = f"meeting:{meeting['meeting_id']}"
        resp = client.retain(
            bank_id=self.bank_id,
            content=content,
            context="meeting_intelligence",
            document_id=document_id,
            metadata={
                "meeting_id": meeting["meeting_id"],
                "project_id": meeting.get("project_id") or "",
                "source": str(meeting.get("source", ""))[:120],
                "synthetic": str(bool(meeting.get("synthetic", False))).lower(),
                "record_type": "meeting",
            },
            tags=["cipher", "meeting"] + ([f"project:{meeting['project_id']}"] if meeting.get("project_id") else []),
        )
        return _safe_model_dump(resp)

    def retain_project_update(self, project: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
        client = self.client()
        content = _format_project_update_for_memory(project, update)
        document_id = f"project:{project['project_id']}:update:{update['update_id']}"
        resp = client.retain(
            bank_id=self.bank_id,
            content=content,
            context="project_intelligence",
            document_id=document_id,
            metadata={
                "project_id": project["project_id"],
                "update_id": update["update_id"],
                "kind": update.get("kind", "note"),
                "source": str(update.get("source", ""))[:120],
                "synthetic": str(bool(update.get("synthetic", False))).lower(),
                "record_type": "project_update",
            },
            tags=["cipher", "project", f"project:{project['project_id']}", f"kind:{update.get('kind','note')}"]
        )
        return _safe_model_dump(resp)

    def recall_incidents(self, query: str, *, budget: str = "mid", max_tokens: int = 2048) -> dict[str, Any]:
        client = self.client()
        resp = client.recall(
            bank_id=self.bank_id,
            query=query,
            budget=budget,
            max_tokens=max_tokens,
            include_entities=True,
            max_entity_tokens=300,
        )
        raw_results = []
        for r in getattr(resp, "results", []) or []:
            raw_results.append(_normalize_recall_result(r))

        curated = _curate_recall_results(raw_results)
        return {
            "query": query,
            "budget": budget,
            "max_tokens": max_tokens,
            "count": len(curated["results"]),
            "raw_count": len(raw_results),
            "results": curated["results"],
            "dropped_duplicates": curated["dropped_duplicates"],
            "distinct_incident_ids": curated["distinct_incident_ids"],
            "evidence_summary": curated["evidence_summary"],
            "trace": _safe_model_dump(getattr(resp, "trace", None)),
        }

    def recall_memory(self, query: str, *, budget: str = "mid", max_tokens: int = 2048) -> dict[str, Any]:
        """Generic recall for organizational memory/questions."""
        client = self.client()
        resp = client.recall(
            bank_id=self.bank_id,
            query=query,
            budget=budget,
            max_tokens=max_tokens,
            include_entities=True,
            max_entity_tokens=300,
        )
        raw_results = []
        for r in getattr(resp, "results", []) or []:
            raw_results.append(_normalize_recall_result(r))
        curated = _curate_recall_results(raw_results)
        # Also expose generic source IDs for non-incident records
        source_ids = sorted({str(r.get("document_id")) for r in curated["results"] if r.get("document_id")})
        return {
            "query": query,
            "budget": budget,
            "max_tokens": max_tokens,
            "count": len(curated["results"]),
            "raw_count": len(raw_results),
            "results": curated["results"],
            "source_document_ids": source_ids,
            "distinct_incident_ids": curated["distinct_incident_ids"],
            "evidence_summary": curated["evidence_summary"],
            "trace": _safe_model_dump(getattr(resp, "trace", None)),
        }

    def reflect(self, query: str, *, budget: str = "low") -> dict[str, Any]:
        client = self.client()
        resp = client.reflect(
            bank_id=self.bank_id,
            query=query,
            budget=budget,
            context="CIPHER organizational intelligence. Cite source IDs and distinguish verified outcomes from hypotheses.",
        )
        return _safe_model_dump(resp)

def _curate_recall_results(raw_results: list[dict[str, Any]]) -> dict[str, Any]:
    enriched: list[dict[str, Any]] = []
    for original in raw_results:
        item = dict(original or {})
        classes, risk_flags, reason = _classify_evidence(item)
        primary = _primary_evidence_class(classes)
        text = str(item.get("text") or "")
        item.update(
            {
                "evidence_class": primary,
                "evidence_classes": classes,
                "classification_reason": reason,
                "verified": "verified_root_cause" in classes
                or "successful_fix" in classes
                or "failed_fix" in classes
                or "partial_fix" in classes,
                "fix_outcome": item.get("outcome")
                if item.get("outcome") in {"worked", "failed", "partial"}
                else None,
                "risk_flags": risk_flags,
                "requires_engineer_approval": "risky_temporary_mitigation" in classes,
                "_sig": _text_signature(text),
            }
        )
        item["_rank"] = _evidence_rank(item)
        enriched.append(item)

    best_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in enriched:
        key = _dedupe_key(item)
        current = best_by_key.get(key)
        if current is None or item["_rank"] > current["_rank"]:
            best_by_key[key] = item

    unique = sorted(
        best_by_key.values(),
        key=lambda x: (-x["_rank"], str(x.get("incident_id") or ""), str(x.get("id") or "")),
    )

    selected: list[dict[str, Any]] = []
    selected_keys: set[tuple[Any, ...]] = set()
    per_incident: Counter[str] = Counter()
    no_id_count = 0

    for item in unique:
        key = _dedupe_key(item)
        incident_id = item.get("incident_id")
        if incident_id and per_incident[incident_id] == 0:
            selected.append(item)
            selected_keys.add(key)
            per_incident[incident_id] += 1
            if len(selected) >= MAX_CURATED_RESULTS:
                break

    if len(selected) < MAX_CURATED_RESULTS:
        for item in unique:
            key = _dedupe_key(item)
            if key in selected_keys:
                continue
            incident_id = item.get("incident_id")
            evidence_class = item["evidence_class"]
            cap = _PER_INCIDENT_CAPS.get(evidence_class, 1)
            if incident_id:
                if per_incident[incident_id] >= cap:
                    continue
                per_incident[incident_id] += 1
            else:
                if no_id_count >= MAX_OBSERVATIONS_WITHOUT_INCIDENT_ID:
                    continue
                no_id_count += 1
            selected.append(item)
            selected_keys.add(key)
            if len(selected) >= MAX_CURATED_RESULTS:
                break

    selected.sort(key=lambda x: (-x["_rank"], str(x.get("incident_id") or ""), str(x.get("id") or "")))
    public_results = [_public_evidence_result(x) for x in selected]
    distinct_ids = sorted({str(x["incident_id"]) for x in public_results if x.get("incident_id")})

    class_counts = Counter(x["evidence_class"] for x in public_results)
    class_members: dict[str, set[str]] = {name: set() for name in EVIDENCE_CLASSES}
    for item in public_results:
        incident_id = item.get("incident_id")
        if not incident_id:
            continue
        for class_name in item.get("evidence_classes") or []:
            if class_name in class_members:
                class_members[class_name].add(str(incident_id))

    evidence_summary = {
        "raw_count": len(raw_results),
        "curated_count": len(public_results),
        "duplicate_count": len(raw_results) - len(unique),
        "dropped_by_cap": len(unique) - len(public_results),
        "distinct_incident_ids": distinct_ids,
        "primary_class_counts": dict(class_counts),
        "verified_root_cause_count": len(class_members["verified_root_cause"]),
        "successful_fix_count": len(class_members["successful_fix"]),
        "failed_fix_count": len(class_members["failed_fix"]),
        "partial_fix_count": len(class_members["partial_fix"]),
        "risky_temporary_mitigation_count": len(class_members["risky_temporary_mitigation"]),
        "hypothesis_count": len(class_members["hypothesis"]),
        "unverified_observation_count": len(class_members["unverified_observation"]),
        "verified_root_cause_ids": sorted(class_members["verified_root_cause"]),
        "successful_fix_ids": sorted(class_members["successful_fix"]),
        "failed_fix_ids": sorted(class_members["failed_fix"]),
        "risky_temporary_mitigation_ids": sorted(class_members["risky_temporary_mitigation"]),
        "hypothesis_ids": sorted(class_members["hypothesis"]),
        "confidence_note": (
            "Counts are deduplicated by incident ID and evidence class. Repeated facts "
            "are not independent corroboration; hypothesis-only evidence cannot be high confidence."
        ),
    }

    return {
        "results": public_results,
        "dropped_duplicates": evidence_summary["duplicate_count"],
        "distinct_incident_ids": distinct_ids,
        "evidence_summary": evidence_summary,
    }


def _mitigation_text(text: str) -> str:
    lowered = text.lower()
    marker = "fix applied:"
    if marker in lowered:
        start = lowered.find(marker)
        end_candidates = [
            lowered.find(next_marker, start)
            for next_marker in ("investigation steps taken:", "learning signal:", "notes / evidence:")
            if lowered.find(next_marker, start) != -1
        ]
        end = min(end_candidates) if end_candidates else len(text)
        return text[start:end]
    if any(term in lowered for term in ("temporary", "workaround", "mitigation", "hotfix", "rollback")):
        return text
    return ""


def _classify_evidence(item: dict[str, Any]) -> tuple[list[str], list[str], str]:
    text = str(item.get("text") or "")
    lowered = text.lower()
    record_type = str(item.get("record_type") or "").lower()
    outcome = str(item.get("outcome") or "").lower()
    classes: set[str] = set()
    risk_flags: list[str] = []

    mitigation_text = _mitigation_text(text)
    if mitigation_text and any(term in mitigation_text.lower() for term in _RISK_TERMS):
        risk_flags.append("temporary_or_manual_mitigation")
    if record_type == "feedback" and outcome == "partial":
        risk_flags.append("partial_outcome")

    if outcome == "worked" or "learning signal: this fix worked" in lowered:
        classes.add("successful_fix")
    if outcome == "failed" or "learning signal: this fix failed" in lowered:
        classes.add("failed_fix")
    if outcome == "partial" or "learning signal: this fix was partial" in lowered:
        classes.add("partial_fix")

    has_root_cause = "verified root cause:" in lowered or (record_type == "feedback" and "root cause" in lowered)
    if has_root_cause and outcome in {"worked", "failed", "partial"}:
        classes.add("verified_root_cause")

    if record_type == "feedback":
        if not classes:
            classes.add("unverified_observation")
    else:
        if any(term in lowered for term in _SPECULATION_TERMS):
            classes.add("hypothesis")
        else:
            classes.add("unverified_observation")

    if risk_flags and (classes & {"successful_fix", "partial_fix", "failed_fix"}):
        classes.add("risky_temporary_mitigation")

    ordered = [name for name in EVIDENCE_CLASSES if name in classes]
    if "verified_root_cause" in classes:
        reason = "Engineer-verified root cause from resolution feedback."
    elif "failed_fix" in classes:
        reason = "Engineer-verified negative outcome: this fix failed."
    elif "successful_fix" in classes:
        reason = "Engineer-verified positive outcome: this fix worked."
    elif "risky_temporary_mitigation" in classes:
        reason = "Temporary/manual mitigation flagged as risky; requires engineer approval."
    elif "hypothesis" in classes:
        reason = "Speculative wording; not a verified outcome."
    else:
        reason = "Observation without engineer-verified outcome."
    return ordered, risk_flags, reason


def _primary_evidence_class(classes: list[str]) -> str:
    for name in (
        "failed_fix",
        "risky_temporary_mitigation",
        "verified_root_cause",
        "successful_fix",
        "partial_fix",
        "hypothesis",
        "unverified_observation",
    ):
        if name in classes:
            return name
    return "unverified_observation"


def _evidence_rank(item: dict[str, Any]) -> float:
    base = _EVIDENCE_PRIORITY.get(item["evidence_class"], 0)
    if item.get("verified"):
        base += 8
    if item.get("incident_id"):
        base += 4
    raw_score = item.get("score")
    try:
        if raw_score is not None:
            base += min(max(float(raw_score), 0.0), 1.0)
    except (TypeError, ValueError):
        pass
    base += min(len(str(item.get("text") or "")) / 1000.0, 1.0)
    return base


def _text_signature(text: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return hashlib.sha1(normalized[:800].encode("utf-8")).hexdigest()


def _dedupe_key(item: dict[str, Any]) -> tuple[Any, ...]:
    incident_id = item.get("incident_id")
    if incident_id:
        return (
            "incident_evidence",
            str(incident_id),
            item["evidence_class"],
            str(item.get("outcome") or ""),
            str(item["_sig"])[:16],
        )
    document_id = item.get("document_id")
    if document_id:
        return ("document_id", str(document_id))
    return ("observation_text", str(item["_sig"]))


def _public_evidence_result(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _safe_model_dump(obj: Any) -> Any:
    if obj is None:
        return None
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump()
        except Exception:
            pass
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:
            pass
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, list):
        return [_safe_model_dump(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _safe_model_dump(v) for k, v in obj.items()}
    if hasattr(obj, "__dict__"):
        return {k: _safe_model_dump(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def _normalize_recall_result(r: Any) -> dict[str, Any]:
    d = _safe_model_dump(r)
    metadata = d.get("metadata") or {}
    return {
        "id": d.get("id") or d.get("fact_id") or d.get("memory_id"),
        "text": d.get("text") or d.get("content") or d.get("fact") or "",
        "type": d.get("type") or d.get("fact_type"),
        "document_id": d.get("document_id"),
        "score": d.get("score") or d.get("relevance") or d.get("similarity"),
        "metadata": metadata,
        "incident_id": metadata.get("incident_id"),
        "record_type": metadata.get("record_type"),
        "outcome": metadata.get("outcome"),
        "raw": d,
    }


def _format_incident_for_memory(incident: dict[str, Any]) -> str:
    lines = [
        f"Incident ID: {incident['incident_id']}",
        f"Synthetic: {'yes' if incident.get('synthetic') else 'no'}",
        f"Title: {incident.get('title','')}",
        f"Affected service: {incident.get('affected_service','')}",
        f"Severity: {incident.get('severity','')}",
        f"Status: {incident.get('status','open')}",
        f"Created at: {incident.get('created_at','')}",
        "Description:",
        incident.get("description", ""),
        "Error logs / signals:",
        incident.get("error_logs", "") or "(none provided)",
    ]
    return "\n".join(lines)


def _format_feedback_for_memory(incident: dict[str, Any], feedback: dict[str, Any]) -> str:
    lines = [
        f"Feedback for Incident ID: {incident['incident_id']}",
        f"Feedback ID: {feedback['feedback_id']}",
        f"Synthetic: {'yes' if incident.get('synthetic') else 'no'}",
        f"Service: {incident.get('affected_service','')}",
        f"Original title: {incident.get('title','')}",
        f"Outcome: {feedback.get('outcome','unknown')}",
        f"Verified root cause: {feedback.get('root_cause','')}",
        f"Fix applied: {feedback.get('fix_applied','')}",
        "Investigation steps taken:",
        feedback.get("investigation_steps", "") or "(not provided)",
        "Notes / evidence:",
        feedback.get("notes", "") or "(none)",
        "Resolution timestamp:",
        feedback.get("created_at", ""),
    ]
    outcome = feedback.get("outcome")
    if outcome == "worked":
        lines.append("Learning signal: This fix WORKED and was verified by an engineer.")
    elif outcome == "failed":
        lines.append("Learning signal: This fix FAILED. Do not recommend as a verified solution; treat as a negative signal.")
    elif outcome == "partial":
        lines.append("Learning signal: This fix was PARTIAL. Use with caution and verify.")
    return "\n".join(lines)


def _format_knowledge_for_memory(record: dict[str, Any]) -> str:
    tags = ", ".join(record.get("tags") or []) or "(none)"
    return "\n".join([
        f"Knowledge ID: {record['knowledge_id']}",
        f"Record type: organizational_knowledge",
        f"Category: {record.get('category','other')}",
        f"Title: {record.get('title','')}",
        f"Source: {record.get('source','')}",
        f"Captured at: {record.get('created_at','')}",
        f"Synthetic: {'yes' if record.get('synthetic') else 'no'}",
        f"Tags: {tags}",
        "Content:",
        record.get("content", ""),
    ])


def _format_meeting_for_memory(meeting: dict[str, Any], analysis: dict[str, Any] | None = None) -> str:
    participants = ", ".join(meeting.get("participants") or []) or "(not specified)"
    lines = [
        f"Meeting ID: {meeting['meeting_id']}",
        "Record type: meeting",
        f"Title: {meeting.get('title','')}",
        f"Date: {meeting.get('meeting_date') or '(not specified)'}",
        f"Participants: {participants}",
        f"Project ID: {meeting.get('project_id') or '(none)'}",
        f"Source: {meeting.get('source','')}",
        f"Captured at: {meeting.get('created_at','')}",
        f"Synthetic: {'yes' if meeting.get('synthetic') else 'no'}",
        "Notes:",
        meeting.get("notes", ""),
    ]
    if analysis:
        lines += [
            "AI-generated summary (derived from notes):",
            analysis.get("summary", "") or "(none)",
            "Decisions:",
            _bullet_lines(analysis.get("decisions") or []),
            "Action items:",
            _bullet_lines(analysis.get("action_items") or []),
        ]
    return "\n".join(lines)


def _format_project_update_for_memory(project: dict[str, Any], update: dict[str, Any]) -> str:
    return "\n".join([
        f"Project ID: {project['project_id']}",
        f"Project name: {project.get('name','')}",
        f"Project status: {project.get('status','')}",
        f"Update ID: {update['update_id']}",
        "Record type: project_update",
        f"Update kind: {update.get('kind','note')}",
        f"Title: {update.get('title','')}",
        f"Source: {update.get('source','')}",
        f"Captured at: {update.get('created_at','')}",
        f"Synthetic: {'yes' if update.get('synthetic') else 'no'}",
        "Content:",
        update.get("content", ""),
    ])


def _bullet_lines(items: list[Any]) -> str:
    if not items:
        return "- (none)"
    out = []
    for item in items:
        if isinstance(item, dict):
            # prefer human-readable fields
            text = item.get("decision") or item.get("action") or item.get("title") or json_dumps_compact(item)
            owner = item.get("owner")
            due = item.get("due_date")
            extra = ", ".join([p for p in [f"owner={owner}" if owner else None, f"due={due}" if due else None] if p])
            out.append(f"- {text}" + (f" ({extra})" if extra else ""))
        else:
            out.append(f"- {item}")
    return "\n".join(out)


def json_dumps_compact(obj: Any) -> str:
    import json
    try:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return str(obj)
