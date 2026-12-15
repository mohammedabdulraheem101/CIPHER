from __future__ import annotations

import json
import logging
from typing import Any

from groq import Groq, APIConnectionError, APIStatusError, APIError

from .config import Settings

logger = logging.getLogger(__name__)


class GroqReasoningService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: Groq | None = None

    @property
    def configured(self) -> bool:
        return self.settings.groq_configured()

    def client(self) -> Groq:
        if not self.configured:
            raise RuntimeError("Groq is not configured. Set GROQ_API_KEY in .env.")
        if self._client is None:
            self._client = Groq(api_key=self.settings.groq_api_key)
        return self._client

    def analyze_incident(
        self,
        *,
        incident: dict[str, Any],
        recalled_memories: list[dict[str, Any]],
        memory_enabled: bool,
        evidence_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Use Groq to produce a grounded investigation recommendation.

        The prompt includes the actual incident and only the retrieved Hindsight
        memories (if any). The model is instructed not to invent incident IDs.
        """
        client = self.client()
        model = self.settings.groq_model

        summary_block = (
            json.dumps(evidence_summary, ensure_ascii=False, indent=2)
            if evidence_summary
            else "(No curated evidence summary was supplied.)"
        )
        memory_block = _format_memories_for_prompt(recalled_memories) if memory_enabled else "(Memory disabled for this investigation.)"

        system = (
            "You are CIPHER, an AI incident investigation assistant. "
            "You analyze the current incident using the provided, already-deduplicated evidence. "
            "Rules you MUST follow:\n"
            "1. Use ONLY the retrieved historical memories provided. Do NOT invent incident IDs, "
            "root causes, fixes, or outcomes that are not supported by evidence.\n"
            "2. If you reference a historical incident, cite its incident_id exactly as given.\n"
            "3. Trust the `evidence_class`/`evidence_classes` fields: verified_root_cause, successful_fix, "
            "failed_fix and partial_fix are engineer-verified feedback; hypothesis and unverified_observation "
            "are NOT verified. A historical incident report without feedback is not a verified root cause.\n"
            "4. Retrieval has already been deduplicated. The number of recalled memories is NOT independent "
            "corroboration; repeated or duplicate claims must not raise confidence.\n"
            "5. Never assign high confidence when all cited IDs are hypothesis-only or unverified observations. "
            "One verified incident is medium at most unless at least two distinct verified incidents agree.\n"
            "6. Clearly separate: (a) verified evidence, (b) hypotheses/unverified observations, (c) next steps.\n"
            "7. Prefer successful_fix evidence. Fixes backed only by failed_fix evidence MUST use evidence_type "
            "`historical_failed` and carry an explicit caution.\n"
            "8. Any memory or fix with `risky_temporary_mitigation`, temporary/workaround wording, or a partial "
            "outcome must be labeled temporary, high risk, and requiring engineer approval before application. "
            "Never present it as a verified fix.\n"
            "9. If evidence is insufficient, say so explicitly and lower confidence.\n"
            "10. Output STRICT JSON only (no markdown fences) matching the requested schema."
        )

        user = f"""
CURRENT INCIDENT (from system of record):
{json.dumps({
    "incident_id": incident.get("incident_id"),
    "title": incident.get("title"),
    "affected_service": incident.get("affected_service"),
    "severity": incident.get("severity"),
    "description": incident.get("description"),
    "error_logs": incident.get("error_logs"),
    "synthetic": incident.get("synthetic", False),
}, ensure_ascii=False, indent=2)}

CURATED EVIDENCE SUMMARY (deduplicated by incident ID and evidence class):
{summary_block}

RETRIEVED HISTORICAL MEMORIES (from Hindsight; may be empty):
{memory_block}

Return JSON with this exact schema:
{{
  "summary": "short plain-language summary",
  "likely_root_causes": [
    {{"cause": "...", "confidence": "low|medium|high", "evidence": "...", "evidence_status": "verified|failed|hypothesis|unverified", "based_on_incident_ids": ["INC-..."]}}
  ],
  "recommended_investigation_steps": [
    {{"step": "...", "rationale": "...", "priority": 1}}
  ],
  "recommended_fixes": [
    {{"fix": "...", "rationale": "...", "risk": "low|medium|high", "based_on_incident_ids": ["INC-..."], "evidence_type": "historical_verified|historical_failed|historical_partial|hypothesis|unverified_observation", "temporary_mitigation": true/false, "requires_engineer_approval": true/false}}
  ],
  "similar_incident_ids": ["INC-..."],
  "confidence": "low|medium|high",
  "confidence_reason": "...",
  "memory_used": true/false,
  "evidence_gaps": ["..."],
  "warnings": ["..."]
}}

Rules for the JSON:
- based_on_incident_ids MUST only contain IDs that appear in the retrieved memories or the current incident.
- If no relevant memories exist, similar_incident_ids must be [] and evidence_type should be "hypothesis" where appropriate.
- memory_used must be {str(memory_enabled).lower()}.
""".strip()

        try:
            completion = client.chat.completions.create(
                model=model,
                temperature=0.2,
                max_tokens=1800,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
        except APIStatusError as e:
            # Includes auth errors, invalid model/request, rate limits, server errors, etc.
            body = _safe_error_body(getattr(e, "body", None))
            logger.error(
                "Groq API status error during analysis (status=%s type=%s model=%s): %s",
                getattr(e, "status_code", None),
                type(e).__name__,
                model,
                body or str(e),
            )
            raise
        except APIConnectionError as e:
            logger.error("Groq API connection error during analysis (model=%s): %s", model, e)
            raise
        except APIError as e:
            logger.error("Groq API error during analysis (type=%s model=%s): %s", type(e).__name__, model, e)
            raise

        raw = (completion.choices[0].message.content or "").strip()
        try:
            parsed = _parse_json_object(raw)
        except Exception as e:
            logger.error("Groq response JSON parse failed (model=%s): %s; raw_prefix=%r", model, e, raw[:500])
            raise ValueError(f"Groq returned an unparseable response: {e}") from e

        parsed = _sanitize_recommendation(
            parsed,
            recalled_memories=recalled_memories,
            memory_enabled=memory_enabled,
            evidence_summary=evidence_summary,
        )
        parsed["_meta"] = {
            "model": model,
            "usage": _safe_usage(getattr(completion, "usage", None)),
            "raw_response": raw,
        }
        return parsed


def _safe_error_body(body: Any) -> str | None:
    """Extract a safe, compact error message from a Groq/HTTP error body."""
    if body is None:
        return None
    try:
        if isinstance(body, dict):
            # Common shapes: {"error": {"message": "...", "type": "...", "code": "..."}}
            err = body.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("msg") or str(err)
                etype = err.get("type")
                code = err.get("code")
                parts = [p for p in [etype, code, msg] if p]
                return " | ".join(str(p) for p in parts)[:1000]
            return json.dumps(body, ensure_ascii=False)[:1000]
        return str(body)[:1000]
    except Exception:
        return str(type(body).__name__)


def _format_memories_for_prompt(memories: list[dict[str, Any]]) -> str:
    if not memories:
        return "(No relevant historical memories were retrieved from Hindsight.)"
    lines = []
    for i, m in enumerate(memories, start=1):
        lines.append(
            "\n".join(
                [
                    f"Memory #{i}:",
                    f"  incident_id: {m.get('incident_id') or '(not present)'}",
                    f"  record_type: {m.get('record_type') or '(unknown)'}",
                    f"  evidence_class: {m.get('evidence_class') or '(unclassified)'}",
                    f"  evidence_classes: {', '.join(m.get('evidence_classes') or []) or '(none)'}",
                    f"  verified: {str(bool(m.get('verified'))).lower()}",
                    f"  outcome: {m.get('outcome') or '(n/a)'}",
                    f"  risk_flags: {', '.join(m.get('risk_flags') or []) or '(none)'}",
                    f"  requires_engineer_approval: {str(bool(m.get('requires_engineer_approval'))).lower()}",
                    f"  document_id: {m.get('document_id') or '(n/a)'}",
                    f"  score: {m.get('score') if m.get('score') is not None else '(n/a)'}",
                    f"  text: {m.get('text') or ''}",
                ]
            )
        )
    return "\n\n".join(lines)


def _parse_json_object(raw: str) -> dict[str, Any]:
    # Handle accidental fences
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        # remove possible language label
        if "\n" in text:
            text = text.split("\n", 1)[1]
    # Find first JSON object
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError(f"Groq response was not valid JSON object: {raw[:500]}")
    return json.loads(text[start : end + 1])


_CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}
_FIX_EVIDENCE_TYPES = {
    "historical_verified",
    "historical_failed",
    "historical_partial",
    "hypothesis",
    "unverified_observation",
}
_RISK_PROMPT_TERMS = (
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


def _sanitize_recommendation(
    rec: dict[str, Any],
    *,
    recalled_memories: list[dict[str, Any]],
    memory_enabled: bool,
    evidence_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    id_classes = _evidence_classes_by_incident(recalled_memories)
    allowed_ids = set(id_classes)

    verified_root_ids = {i for i, c in id_classes.items() if "verified_root_cause" in c}
    successful_ids = {i for i, c in id_classes.items() if "successful_fix" in c}
    failed_ids = {i for i, c in id_classes.items() if "failed_fix" in c}
    partial_ids = {i for i, c in id_classes.items() if "partial_fix" in c}
    risky_ids = {i for i, c in id_classes.items() if "risky_temporary_mitigation" in c}
    verified_ids = verified_root_ids | successful_ids | partial_ids
    unverified_ids = set(id_classes) - verified_ids - failed_ids

    def filter_ids(ids: Any) -> list[str]:
        if not isinstance(ids, list):
            return []
        return [x for x in ids if isinstance(x, str) and x in allowed_ids]

    warnings_added: set[str] = set()

    def add_warning(message: str) -> None:
        if not isinstance(rec.get("warnings"), list):
            rec["warnings"] = []
        if message not in warnings_added:
            warnings_added.add(message)
            rec["warnings"].append(message)

    def cap_confidence(value: str, ceiling: str, reason: str) -> str:
        if _CONFIDENCE_ORDER.get(value, 0) > _CONFIDENCE_ORDER[ceiling]:
            rec["confidence_reason"] = (
                str(rec.get("confidence_reason") or "").strip() + " " + reason
            ).strip()
            return ceiling
        return value

    rec = dict(rec or {})
    rec["memory_used"] = bool(memory_enabled)
    rec["similar_incident_ids"] = filter_ids(rec.get("similar_incident_ids"))
    if evidence_summary:
        rec["evidence_summary"] = evidence_summary

    cleaned_causes = []
    for item in rec.get("likely_root_causes", []) or []:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        ids = filter_ids(item.get("based_on_incident_ids"))
        item["based_on_incident_ids"] = ids
        if item.get("confidence") not in _CONFIDENCE_ORDER:
            item["confidence"] = "low"

        if not ids:
            status = "hypothesis"
            item["confidence"] = cap_confidence(item["confidence"], "low", "No verifiable incident ID supported this cause.")
        elif all(i in unverified_ids for i in ids):
            status = "hypothesis"
            ceiling = "medium" if len(set(ids)) >= 2 else "low"
            item["confidence"] = cap_confidence(
                item["confidence"],
                ceiling,
                "Only unverified/hypothesis memories supported this cause; repeated facts are not independent evidence.",
            )
        elif all(i in failed_ids for i in ids) and not (set(ids) & verified_ids):
            status = "failed"
            item["confidence"] = cap_confidence(item["confidence"], "medium", "Supporting feedback recorded a failed fix, not a verified success.")
        elif set(ids) & verified_ids:
            status = "verified"
        else:
            status = "hypothesis"
            item["confidence"] = cap_confidence(item["confidence"], "medium", "Evidence was weak or conflicting.")
        item["evidence_status"] = status
        cleaned_causes.append(item)
    rec["likely_root_causes"] = cleaned_causes

    cleaned_fixes = []
    for item in rec.get("recommended_fixes", []) or []:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        ids = filter_ids(item.get("based_on_incident_ids"))
        item["based_on_incident_ids"] = ids
        if item.get("risk") not in _CONFIDENCE_ORDER:
            item["risk"] = "medium"

        evidence_type = item.get("evidence_type")
        if evidence_type not in _FIX_EVIDENCE_TYPES:
            evidence_type = "hypothesis" if not ids else "historical_verified"
        if not ids:
            evidence_type = "hypothesis"
        elif evidence_type == "historical_verified" and all(i in failed_ids for i in ids):
            evidence_type = "historical_failed"
        elif evidence_type == "historical_verified" and all(i in unverified_ids for i in ids):
            evidence_type = "hypothesis"
        elif evidence_type == "historical_verified" and all(i in partial_ids for i in ids):
            evidence_type = "historical_partial"
        elif evidence_type == "historical_verified" and (set(ids) & risky_ids):
            evidence_type = "historical_partial"
        item["evidence_type"] = evidence_type

        risky_text = _has_risk_text(f"{item.get('fix') or ''} {item.get('rationale') or ''}")
        temporary = bool(item.get("temporary_mitigation")) or bool(set(ids) & risky_ids) or risky_text
        item["temporary_mitigation"] = bool(temporary)
        item["requires_engineer_approval"] = bool(temporary or evidence_type == "historical_partial")
        if temporary or evidence_type == "historical_partial":
            item["risk"] = "high"
            add_warning(
                "A recommended mitigation is temporary/risky and requires engineer approval; do not treat it as a verified fix."
            )
        if evidence_type == "historical_failed":
            item["risk"] = "high"
            add_warning("At least one recommended fix is based on a previously failed fix; treat it as a negative signal.")
        cleaned_fixes.append(item)
    rec["recommended_fixes"] = cleaned_fixes

    cleaned_steps = []
    for i, item in enumerate(rec.get("recommended_investigation_steps", []) or [], start=1):
        if not isinstance(item, dict):
            continue
        item = dict(item)
        if not isinstance(item.get("priority"), int):
            item["priority"] = i
        cleaned_steps.append(item)
    rec["recommended_investigation_steps"] = cleaned_steps

    if rec.get("confidence") not in _CONFIDENCE_ORDER:
        rec["confidence"] = "low"
    for key in ["evidence_gaps", "warnings"]:
        if not isinstance(rec.get(key), list):
            rec[key] = []
        rec[key] = [str(x) for x in rec.get(key, []) if str(x).strip()]

    # Re-append warnings that were deduplicated above after list normalization.
    for message in warnings_added:
        if message not in rec["warnings"]:
            rec["warnings"].append(message)

    if memory_enabled and not allowed_ids:
        add_warning(
            "No historical incident IDs were available from retrieved memory; recommendations are hypothesis-only."
        )
        rec["confidence"] = cap_confidence(
            rec["confidence"], "medium", "Downgraded because no verifiable historical incident IDs were retrieved."
        )
    elif memory_enabled:
        if not verified_ids and not failed_ids:
            ceiling = "medium" if len(unverified_ids) >= 2 else "low"
            rec["confidence"] = cap_confidence(
                rec["confidence"],
                ceiling,
                "Downgraded because evidence was hypothesis-only/unverified; duplicate memories do not count as independent evidence.",
            )
            add_warning("Retrieved evidence was unverified/hypothesis-only; confidence was capped.")
        elif failed_ids and not verified_ids:
            rec["confidence"] = cap_confidence(
                rec["confidence"], "medium", "Downgraded because only failed-fix feedback was verified."
            )
        elif len(verified_ids) < 2:
            rec["confidence"] = cap_confidence(
                rec["confidence"], "medium", "Only one distinct verified incident supported this recommendation."
            )

    if not memory_enabled:
        rec["similar_incident_ids"] = []
        for item in rec.get("likely_root_causes", []):
            item["based_on_incident_ids"] = []
            item["evidence_status"] = "hypothesis"
            item["confidence"] = cap_confidence(item["confidence"], "medium", "Memory was disabled for this run.")
        for item in rec.get("recommended_fixes", []):
            item["based_on_incident_ids"] = []
            item["evidence_type"] = "hypothesis"
        rec.setdefault("warnings", []).append("Memory was disabled for this run; no historical evidence was used.")

    return rec


def _evidence_classes_by_incident(memories: list[dict[str, Any]]) -> dict[str, set[str]]:
    by_incident: dict[str, set[str]] = {}
    for memory in memories or []:
        if not isinstance(memory, dict):
            continue
        incident_id = memory.get("incident_id")
        if not incident_id:
            continue
        classes = set(memory.get("evidence_classes") or [])
        if memory.get("evidence_class"):
            classes.add(str(memory["evidence_class"]))
        outcome = str(memory.get("outcome") or "").lower()
        if outcome == "worked":
            classes.add("successful_fix")
        elif outcome == "failed":
            classes.add("failed_fix")
        elif outcome == "partial":
            classes.add("partial_fix")
        if _has_risk_text(str(memory.get("text") or "")):
            classes.add("risky_temporary_mitigation")
        by_incident.setdefault(str(incident_id), set()).update(classes)
    return by_incident


def _has_risk_text(text: str) -> bool:
    lowered = text.lower()
    strong_terms = ("temporary", "workaround", "hotfix", "bypass", "force restart", "rollback")
    if any(term in lowered for term in strong_terms):
        return True
    # "manual"/"disable" are only risky when attached to a fix, not when they
    # appear in unrelated investigation notes.
    fix_part = lowered.split("fix applied:", 1)[-1] if "fix applied:" in lowered else ""
    return any(term in fix_part for term in ("manual", "disable", "disabled"))


def _safe_usage(usage: Any) -> dict[str, Any] | None:
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        try:
            return usage.model_dump()
        except Exception:
            pass
    out = {}
    for k in ["prompt_tokens", "completion_tokens", "total_tokens"]:
        if hasattr(usage, k):
            out[k] = getattr(usage, k)
    return out or None


def describe_exception(exc: Exception) -> dict[str, Any]:
    """Return a safe, user-facing error summary (no secrets/keys)."""
    info: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": str(exc)[:1000],
    }
    # Groq SDK exceptions (and other httpx-based SDKs) expose useful metadata.
    status = getattr(exc, "status_code", None)
    if status is not None:
        info["status_code"] = status
    body = getattr(exc, "body", None)
    safe_body = _safe_error_body(body)
    if safe_body:
        info["detail"] = safe_body
    # Connection errors often wrap the real cause
    cause = getattr(exc, "__cause__", None)
    if cause and not isinstance(cause, Exception):
        cause = None
    if cause:
        info["cause_type"] = type(cause).__name__
        info["cause_message"] = str(cause)[:500]
    return info

    def answer_knowledge_question(self, *, question: str, recalled_memories: list[dict[str, Any]], evidence_summary: dict[str, Any] | None = None) -> dict[str, Any]:
        client = self.client()
        model = self.settings.groq_model
        prompt = f"""
QUESTION:
{question}

CURATED EVIDENCE SUMMARY:
{json.dumps(evidence_summary or {}, ensure_ascii=False, indent=2)}

RETRIEVED MEMORIES (real Hindsight recall results):
{_format_memories_for_prompt(recalled_memories)}

Return STRICT JSON only:
{{
  "answer": "direct answer grounded in evidence",
  "confidence": "low|medium|high",
  "confidence_reason": "...",
  "supporting_evidence": [{{"source_id": "document/incident/knowledge id if present", "claim": "...", "why_relevant": "..."}}],
  "uncertainties": ["..."],
  "recommended_next_actions": ["..."],
  "memory_used": true
}}
Rules: Do not invent facts. If evidence is missing/conflicting, say so. Cite only IDs/document IDs present in memories. Distinguish verified outcomes from hypotheses.
""".strip()
        completion = client.chat.completions.create(
            model=model,
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You are CIPHER organizational knowledge assistant. Answer only from retrieved evidence. Never invent IDs or facts. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _parse_json_object(raw)
        parsed.setdefault("memory_used", True)
        parsed.setdefault("supporting_evidence", [])
        parsed.setdefault("uncertainties", [])
        parsed.setdefault("recommended_next_actions", [])
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": raw}
        return parsed

    def analyze_meeting(self, *, meeting: dict[str, Any]) -> dict[str, Any]:
        client = self.client()
        model = self.settings.groq_model
        prompt = f"""
MEETING RECORD (source of truth):
{json.dumps({
    "meeting_id": meeting.get("meeting_id"),
    "title": meeting.get("title"),
    "meeting_date": meeting.get("meeting_date"),
    "participants": meeting.get("participants"),
    "project_id": meeting.get("project_id"),
    "notes": meeting.get("notes"),
    "source": meeting.get("source"),
}, ensure_ascii=False, indent=2)}

Return STRICT JSON only:
{{
  "summary": "concise factual summary",
  "decisions": [{{"decision": "...", "owner": "", "evidence_quote": "short quote from notes"}}],
  "action_items": [{{"action": "...", "owner": "", "due_date": "", "status": "open", "evidence_quote": "short quote"}}],
  "risks": ["..."],
  "open_questions": ["..."],
  "confidence": "low|medium|high",
  "confidence_reason": "..."
}}
Rules: Use only the notes provided. Do not invent owners/dates. If missing, use empty string and list uncertainty.
""".strip()
        completion = client.chat.completions.create(
            model=model,
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You extract meeting intelligence. Use only provided notes. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _parse_json_object(raw)
        for k in ["decisions", "action_items", "risks", "open_questions"]:
            parsed.setdefault(k, [])
        parsed.setdefault("summary", "")
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": raw}
        return parsed

    def answer_project_question(self, *, project: dict[str, Any], updates: list[dict[str, Any]], question: str, recalled_memories: list[dict[str, Any]], evidence_summary: dict[str, Any] | None = None) -> dict[str, Any]:
        client = self.client()
        model = self.settings.groq_model
        prompt = f"""
PROJECT RECORD:
{json.dumps(project, ensure_ascii=False, indent=2)}

PROJECT UPDATES (local records):
{json.dumps(updates[:30], ensure_ascii=False, indent=2)}

QUESTION:
{question}

RETRIEVED MEMORIES (real Hindsight recall):
{_format_memories_for_prompt(recalled_memories)}

EVIDENCE SUMMARY:
{json.dumps(evidence_summary or {}, ensure_ascii=False, indent=2)}

Return STRICT JSON only:
{{
  "answer": "...",
  "status_assessment": "on_track|at_risk|blocked|unknown",
  "confidence": "low|medium|high",
  "confidence_reason": "...",
  "evidence": [{{"source_id": "...", "claim": "..."}}],
  "blockers": ["..."],
  "next_actions": ["..."],
  "uncertainties": ["..."]
}}
Rules: Ground answer in provided project records/updates/memories only. No invented status or facts.
""".strip()
        completion = client.chat.completions.create(
            model=model,
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You are CIPHER project intelligence assistant. Use only provided records and retrieved memories. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _parse_json_object(raw)
        for k in ["evidence", "blockers", "next_actions", "uncertainties"]:
            parsed.setdefault(k, [])
        parsed.setdefault("status_assessment", "unknown")
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": raw}
        return parsed
