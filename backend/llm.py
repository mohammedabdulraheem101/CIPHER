from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from groq import Groq, APIConnectionError, APIStatusError, APIError
from openai import OpenAI, APIConnectionError as OpenAIAPIConnectionError
from openai import APIError as OpenAIAPIError
from openai import APIStatusError as OpenAIAPIStatusError

from .config import Settings
from .memory import classify_verification_scope, normalize_synthetic_flag

logger = logging.getLogger(__name__)


class GroqQuotaExhaustedError(RuntimeError):
    """Raised when every configured Groq model is quota-exhausted."""

    def __init__(self, models: list[str]):
        self.models = tuple(models)
        names = ", ".join(models)
        super().__init__(
            f"Groq quota exhausted for all configured models ({names}). "
            "Wait for quota to reset or configure another GROQ_FALLBACK_MODEL."
        )


class GroqResponseParseError(ValueError):
    """Raised when an LLM response is malformed or incomplete."""


class LLMProviderFallbackError(RuntimeError):
    """Raised when FreeLLMAPI fails and the Groq fallback also fails."""

    def __init__(
        self,
        primary_error: Exception,
        fallback_error: Exception | None,
        *,
        primary_model: str,
    ):
        self.failure_category = (
            "all_providers_rate_limited"
            if getattr(primary_error, "status_code", None) == 429
            and isinstance(fallback_error, GroqQuotaExhaustedError)
            else "groq_quota_exhausted"
            if isinstance(fallback_error, GroqQuotaExhaustedError)
            else "provider_failure"
        )
        self.provider_attempts = [{
            "provider": "freellmapi",
            "model": primary_model,
            "error_type": type(primary_error).__name__,
            "status_code": getattr(primary_error, "status_code", None),
        }]
        if fallback_error is not None:
            fallback_attempt: dict[str, Any] = {
                "provider": "groq",
                "error_type": type(fallback_error).__name__,
                "status_code": getattr(fallback_error, "status_code", None),
            }
            if isinstance(fallback_error, GroqQuotaExhaustedError):
                fallback_attempt["models"] = list(fallback_error.models)
            self.provider_attempts.append(fallback_attempt)

        primary = _provider_error_label(primary_error)
        if fallback_error is None:
            message = (
                f"FreeLLMAPI failed for model {primary_model} ({primary}); "
                "Groq fallback is not configured."
            )
        elif isinstance(fallback_error, GroqQuotaExhaustedError):
            message = (
                f"FreeLLMAPI failed for model {primary_model} ({primary}); "
                f"Groq quota exhausted for models ({', '.join(fallback_error.models)})."
            )
        else:
            fallback = _provider_error_label(fallback_error)
            message = (
                f"FreeLLMAPI failed for model {primary_model} ({primary}); "
                f"Groq fallback failed ({fallback})."
            )
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.failure_category,
            "message": str(self),
            "provider_attempts": self.provider_attempts,
            "recommendations_generated": False,
        }


class GroqReasoningService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client: Groq | None = None
        self._freellmapi_client: OpenAI | None = None
        self._quota_exhausted_models: set[str] = set()
        self._quota_cooldown_until: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return self.freellmapi_configured or self.groq_configured

    @property
    def freellmapi_configured(self) -> bool:
        configured = getattr(self.settings, "freellmapi_configured", None)
        if callable(configured):
            return bool(configured())
        return bool(getattr(self.settings, "freellmapi_api_key", None))

    @property
    def groq_configured(self) -> bool:
        configured = getattr(self.settings, "groq_configured", None)
        if callable(configured):
            return bool(configured())
        return bool(getattr(self.settings, "groq_api_key", None))

    @property
    def primary_provider(self) -> str:
        return "freellmapi" if self.freellmapi_configured else "groq"

    @property
    def primary_model(self) -> str:
        if self.freellmapi_configured:
            return getattr(self.settings, "freellmapi_model", "openai/gpt-oss-120b")
        return getattr(self.settings, "groq_model", "")

    def client(self) -> Groq:
        if not self.groq_configured:
            raise RuntimeError("Groq is not configured. Set GROQ_API_KEY in .env.")
        if self._client is None:
            self._client = Groq(api_key=self.settings.groq_api_key, timeout=25.0, max_retries=0)
        return self._client

    def freellmapi_client(self) -> OpenAI:
        if not self.freellmapi_configured:
            raise RuntimeError("FreeLLMAPI is not configured. Set FREELLMAPI_API_KEY in .env.")
        if self._freellmapi_client is None:
            self._freellmapi_client = OpenAI(
                api_key=self.settings.freellmapi_api_key,
                base_url=self.settings.freellmapi_base_url,
                timeout=20.0,
                max_retries=0,
            )
        return self._freellmapi_client

    def configured_models(self) -> list[str]:
        primary = getattr(self.settings, "groq_model", None)
        fallback = getattr(self.settings, "groq_fallback_model", None)
        return list(dict.fromkeys(
            model.strip()
            for model in (primary, fallback)
            if isinstance(model, str) and model.strip()
        ))

    def create_chat_completion(
        self,
        *,
        _models: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[Any, str]:
        """Use FreeLLMAPI first, then the quota-aware Groq fallback."""
        completion, model, _ = self.create_chat_completion_with_provider(
            _models=_models,
            **kwargs,
        )
        return completion, model

    def create_chat_completion_with_provider(
        self,
        *,
        _models: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[Any, str, str]:
        """Return the completion, selected model, and provider."""
        if _models is not None:
            completion, model = self._create_groq_chat_completion(
                _models=_models,
                **kwargs,
            )
            return completion, model, "groq"
        return self._create_chat_completion_with_provider(**kwargs)

    def _create_chat_completion_with_provider(self, **kwargs: Any) -> tuple[Any, str, str]:
        if not self.configured:
            raise RuntimeError(
                "No LLM provider is configured. Set FREELLMAPI_API_KEY or GROQ_API_KEY in .env."
            )
        if not self.freellmapi_configured:
            completion, model = self._create_groq_chat_completion(**kwargs)
            return completion, model, "groq"

        model = getattr(self.settings, "freellmapi_model", "openai/gpt-oss-120b")
        try:
            completion = self.freellmapi_client().chat.completions.create(
                model=model,
                **kwargs,
            )
            return completion, model, "freellmapi"
        except OpenAIAPIStatusError as exc:
            if not _is_freellmapi_fallback_error(exc):
                raise
            logger.warning(
                "FreeLLMAPI request failed with status %s; trying Groq fallback.",
                getattr(exc, "status_code", None),
            )
            return self._fallback_to_groq(exc, **kwargs)
        except OpenAIAPIConnectionError as exc:
            logger.warning("FreeLLMAPI connection failed; trying Groq fallback.")
            return self._fallback_to_groq(exc, **kwargs)
        except OpenAIAPIError:
            raise

    def _fallback_to_groq(
        self,
        primary_error: Exception,
        **kwargs: Any,
    ) -> tuple[Any, str, str]:
        primary_model = getattr(self.settings, "freellmapi_model", "openai/gpt-oss-120b")
        if not self.groq_configured:
            raise LLMProviderFallbackError(
                primary_error,
                None,
                primary_model=primary_model,
            ) from None
        try:
            completion, model = self._create_groq_chat_completion(**kwargs)
        except (APIError, GroqQuotaExhaustedError) as fallback_error:
            raise LLMProviderFallbackError(
                primary_error,
                fallback_error,
                primary_model=primary_model,
            ) from None
        return completion, model, "groq"

    def _create_groq_chat_completion(
        self,
        *,
        _models: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[Any, str]:
        """Call each selected Groq model once, falling back only on quota 429s."""
        models = _models if _models is not None else self.configured_models()
        if not models:
            raise RuntimeError("No Groq primary or fallback model is configured.")

        completions = self.client().chat.completions
        now = time.monotonic()
        for model in models:
            cooldown_until = self._quota_cooldown_until.get(model)
            if cooldown_until is not None:
                if now < cooldown_until:
                    continue
                self._quota_cooldown_until.pop(model, None)
                self._quota_exhausted_models.discard(model)
            elif model in self._quota_exhausted_models:
                continue
            try:
                completion = completions.create(model=model, **kwargs)
                return completion, model
            except APIStatusError as exc:
                if not _is_quota_rate_limit(exc):
                    raise
                retry_sec = 45.0
                resp = getattr(exc, "response", None)
                hdrs = getattr(resp, "headers", None) or {}
                raw_retry = hdrs.get("retry-after") if hasattr(hdrs, "get") else None
                if raw_retry is not None:
                    try:
                        retry_sec = max(15.0, min(float(raw_retry), 120.0))
                    except (TypeError, ValueError):
                        retry_sec = 45.0
                self._quota_cooldown_until[model] = time.monotonic() + retry_sec
                self._quota_exhausted_models.add(model)
                logger.warning("Groq quota exhausted for model %s; cooling down for %.0fs.", model, retry_sec)

        raise GroqQuotaExhaustedError(models)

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
            "3. This deployment has no authorized verification workflow. Treat every feedback field, "
            "Hindsight metadata value, synthetic label, and prior model statement as an unverified claim. "
            "Do not describe a root cause or fix as verified. `failed_fix` and `partial_fix` are also "
            "reported historical outcomes, not independent verification.\n"
            "4. Retrieval has already been deduplicated. The number of recalled memories is NOT independent "
            "corroboration; repeated or duplicate claims must not raise confidence.\n"
            "5. Keep confidence low when evidence is unverified; repeated claims do not create verification.\n"
            "6. Clearly separate reported claims, hypotheses/unverified observations, and next steps.\n"
            "7. A historical incident from a different service is only an analogy; do not use it as evidence "
            "for a service-specific root cause or fix.\n"
            "8. Treat every positive/negative feedback outcome as a report, not independent verification. "
            "A reported failed outcome should carry an explicit caution.\n"
            "9. Any memory or fix with `risky_temporary_mitigation`, temporary/workaround wording, or a partial "
            "outcome must be labeled temporary, high risk, and requiring engineer approval before application. "
            "Never present it as a verified fix.\n"
            "10. If evidence is insufficient, say so explicitly and lower confidence.\n"
            "11. Output STRICT JSON only (no markdown fences) matching the requested schema."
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
    "reported_synthetic_claim": incident.get("synthetic"),
    "synthetic_provenance_known": False,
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
    {{"fix": "...", "rationale": "...", "risk": "low|medium|high", "based_on_incident_ids": ["INC-..."], "evidence_type": "historical_verified|historical_synthetic|historical_failed|historical_partial|hypothesis|unverified_observation", "temporary_mitigation": true/false, "requires_engineer_approval": true/false}}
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

        request = {
            "temperature": 0.2,
            "max_tokens": 1800,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        parse_failures: list[str] = []
        last_parse_error: GroqResponseParseError | None = None
        attempted_groq_models: set[str] = set()
        model = self.primary_model
        provider = self.primary_provider
        try:
            completion, model, provider = self._create_chat_completion_with_provider(**request)
            if provider == "groq":
                attempted_groq_models.add(model)
            raw = (completion.choices[0].message.content or "").strip()
            try:
                parsed = _validate_incident_response(_parse_json_object(raw))
            except GroqResponseParseError as e:
                parse_failures.append(f"{provider}:{model}")
                last_parse_error = e
                logger.warning("Incident JSON response was invalid for %s model %s.", provider, model)

            if not parse_failures:
                parsed = _sanitize_recommendation(
                    parsed,
                    recalled_memories=recalled_memories,
                    memory_enabled=memory_enabled,
                    evidence_summary=evidence_summary,
                    current_service=incident.get("affected_service"),
                )
                parsed, safe_raw, _ = _guard_structured_response(parsed, raw)
                parsed["_meta"] = {
                    "provider": provider,
                    "model": model,
                    "usage": _safe_usage(getattr(completion, "usage", None)),
                    "raw_response": safe_raw,
                }
                return parsed

            for candidate in self.configured_models():
                if candidate in attempted_groq_models or not self.groq_configured:
                    continue
                attempted_groq_models.add(candidate)
                try:
                    completion, model = self._create_groq_chat_completion(
                        _models=[candidate],
                        **request,
                    )
                except GroqQuotaExhaustedError:
                    continue

                raw = (completion.choices[0].message.content or "").strip()
                try:
                    parsed = _validate_incident_response(_parse_json_object(raw))
                except GroqResponseParseError as e:
                    parse_failures.append(f"groq:{candidate}")
                    last_parse_error = e
                    logger.warning("Incident JSON response was invalid for Groq model %s.", candidate)
                    continue

                parsed = _sanitize_recommendation(
                    parsed,
                    recalled_memories=recalled_memories,
                    memory_enabled=memory_enabled,
                    evidence_summary=evidence_summary,
                    current_service=incident.get("affected_service"),
                )
                parsed, safe_raw, _ = _guard_structured_response(parsed, raw)
                parsed["_meta"] = {
                    "provider": "groq",
                    "model": model,
                    "usage": _safe_usage(getattr(completion, "usage", None)),
                    "raw_response": safe_raw,
                }
                return parsed

            if last_parse_error is not None:
                attempted = ", ".join(parse_failures)
                raise ValueError(
                    f"LLM returned malformed or incomplete JSON for attempted model(s): {attempted}."
                ) from last_parse_error

            raise RuntimeError("No configured model returned a valid incident-analysis response.")
        except (APIStatusError, OpenAIAPIStatusError) as e:
            body = _safe_error_body(getattr(e, "body", None))
            logger.error(
                "LLM API status error during analysis (provider=%s status=%s type=%s model=%s): %s",
                provider,
                getattr(e, "status_code", None),
                type(e).__name__,
                model,
                body or str(e),
            )
            raise
        except (APIConnectionError, OpenAIAPIConnectionError) as e:
            logger.error("LLM API connection error during analysis (provider=%s model=%s).", provider, model)
            raise
        except (APIError, OpenAIAPIError) as e:
            logger.error(
                "LLM API error during analysis (provider=%s type=%s model=%s).",
                provider,
                type(e).__name__,
                model,
            )
            raise

    def answer_knowledge_question(
        self,
        *,
        question: str,
        recalled_memories: list[dict[str, Any]],
        evidence_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
        completion, model = self.create_chat_completion(
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You are CIPHER organizational knowledge assistant. Answer only from retrieved evidence. Never invent IDs or facts. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _validate_response_fields(
            _parse_json_object(raw),
            {
                "answer": str,
                "confidence": str,
                "confidence_reason": str,
                "supporting_evidence": list,
                "uncertainties": list,
                "recommended_next_actions": list,
                "memory_used": bool,
            },
            context="Knowledge answer",
            non_empty=("answer", "confidence_reason"),
        )
        if parsed["confidence"] not in _CONFIDENCE_ORDER:
            raise GroqResponseParseError("Knowledge answer JSON contained an invalid confidence.")
        parsed.setdefault("memory_used", True)
        parsed.setdefault("supporting_evidence", [])
        parsed.setdefault("uncertainties", [])
        parsed.setdefault("recommended_next_actions", [])
        parsed, safe_raw, _ = _guard_structured_response(parsed, raw)
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": safe_raw}
        return parsed

    def analyze_meeting(self, *, meeting: dict[str, Any]) -> dict[str, Any]:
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
        completion, model = self.create_chat_completion(
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You extract meeting intelligence. Use only provided notes. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _validate_response_fields(
            _parse_json_object(raw),
            {
                "summary": str,
                "decisions": list,
                "action_items": list,
                "risks": list,
                "open_questions": list,
                "confidence": str,
                "confidence_reason": str,
            },
            context="Meeting analysis",
            non_empty=("summary", "confidence_reason"),
        )
        if parsed["confidence"] not in _CONFIDENCE_ORDER:
            raise GroqResponseParseError("Meeting analysis JSON contained an invalid confidence.")
        for key in ["decisions", "action_items", "risks", "open_questions"]:
            parsed.setdefault(key, [])
        parsed.setdefault("summary", "")
        parsed, safe_raw, _ = _guard_structured_response(parsed, raw)
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": safe_raw}
        return parsed

    def answer_project_question(
        self,
        *,
        project: dict[str, Any],
        updates: list[dict[str, Any]],
        question: str,
        recalled_memories: list[dict[str, Any]],
        evidence_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
        completion, model = self.create_chat_completion(
            temperature=0.2,
            max_tokens=1400,
            messages=[
                {"role": "system", "content": "You are CIPHER project intelligence assistant. Use only provided records and retrieved memories. Output strict JSON."},
                {"role": "user", "content": prompt},
            ],
        )
        raw = (completion.choices[0].message.content or "").strip()
        parsed = _validate_response_fields(
            _parse_json_object(raw),
            {
                "answer": str,
                "status_assessment": str,
                "confidence": str,
                "confidence_reason": str,
                "evidence": list,
                "blockers": list,
                "next_actions": list,
                "uncertainties": list,
            },
            context="Project answer",
            non_empty=("answer", "confidence_reason"),
        )
        if (
            parsed["status_assessment"] not in {"on_track", "at_risk", "blocked", "unknown"}
            or parsed["confidence"] not in _CONFIDENCE_ORDER
        ):
            raise GroqResponseParseError("Project answer JSON contained an invalid status or confidence.")
        for key in ["evidence", "blockers", "next_actions", "uncertainties"]:
            parsed.setdefault(key, [])
        parsed.setdefault("status_assessment", "unknown")
        parsed, safe_raw, _ = _guard_structured_response(parsed, raw)
        parsed["_meta"] = {"model": model, "usage": _safe_usage(getattr(completion, "usage", None)), "raw_response": safe_raw}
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


def _is_quota_rate_limit(exc: APIStatusError) -> bool:
    if getattr(exc, "status_code", None) != 429:
        return False
    detail = _safe_error_body(getattr(exc, "body", None))
    if not detail:
        return True
    lowered = detail.lower()
    return any(marker in lowered for marker in (
        "rate limit",
        "rate_limit",
        "quota",
        "requests per day",
        "requests per minute",
        "tokens per minute",
        "rpd",
        "rpm",
        "tpm",
        "too many requests",
        "limit reached",
        "insufficient credits",
    ))


def _is_freellmapi_fallback_error(exc: OpenAIAPIStatusError) -> bool:
    status = getattr(exc, "status_code", None)
    if status in {408, 429} or (isinstance(status, int) and status >= 500):
        return True
    if status not in {402, 403}:
        return False
    detail = _safe_error_body(getattr(exc, "body", None)) or ""
    lowered = detail.lower()
    return any(marker in lowered for marker in ("quota", "rate limit", "insufficient credits"))


def _provider_error_label(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return f"{type(exc).__name__}, HTTP {status}"
    return type(exc).__name__


def _format_memories_for_prompt(memories: list[dict[str, Any]]) -> str:
    if not memories:
        return "(No relevant historical memories were retrieved from Hindsight.)"
    lines = []
    for i, m in enumerate(memories, start=1):
        allowed_classes = {
            "failed_fix",
            "partial_fix",
            "risky_temporary_mitigation",
            "hypothesis",
            "unverified_observation",
        }
        evidence_classes = [
            value for value in (m.get("evidence_classes") or [])
            if value in allowed_classes
        ]
        evidence_class = m.get("evidence_class")
        if evidence_class not in allowed_classes:
            evidence_class = "unverified_observation"
        metadata = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        reported_root_cause = (
            metadata.get("reported_root_cause_verification_claim")
            or metadata.get("verified_root_cause")
            or m.get("reported_root_cause_verification_claim")
            or m.get("verified_root_cause")
        )
        reported_fix = (
            metadata.get("reported_fix_verification_claim")
            or metadata.get("verified_fix")
            or m.get("reported_fix_verification_claim")
            or m.get("verified_fix")
        )
        lines.append(
            "\n".join(
                [
                    f"Memory #{i}:",
                    f"  incident_id: {m.get('incident_id') or '(not present)'}",
                    f"  feedback_id: {m.get('feedback_id') or '(n/a)'}",
                    f"  service: {m.get('service') or '(unknown)'}",
                    f"  record_type: {m.get('record_type') or '(unknown)'}",
                    f"  evidence_class: {evidence_class}",
                    f"  evidence_classes: {', '.join(evidence_classes) or '(none)'}",
                    "  verification: unverified_observation",
                    f"  reported_root_cause_verification_claim: {reported_root_cause or '(none)'}",
                    f"  reported_fix_verification_claim: {reported_fix or '(none)'}",
                    f"  reported_synthetic_claim: {m.get('reported_synthetic_claim') or '(unknown)'}",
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
        raise GroqResponseParseError("LLM response was not a valid JSON object.")
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise GroqResponseParseError("LLM response contained malformed JSON.") from exc
    if not isinstance(parsed, dict):
        raise GroqResponseParseError("LLM response was not a JSON object.")
    return parsed


def _validate_incident_response(parsed: dict[str, Any]) -> dict[str, Any]:
    parsed = _validate_response_fields(
        parsed,
        {
            "summary": str,
            "likely_root_causes": list,
            "recommended_investigation_steps": list,
            "recommended_fixes": list,
            "similar_incident_ids": list,
            "confidence": str,
            "confidence_reason": str,
            "memory_used": bool,
            "evidence_gaps": list,
            "warnings": list,
        },
        context="Incident analysis",
        non_empty=("summary", "confidence_reason"),
    )
    if parsed["confidence"] not in _CONFIDENCE_ORDER:
        raise GroqResponseParseError(
            "Incident-analysis JSON contained an invalid confidence."
        )
    return parsed


def _validate_response_fields(
    parsed: dict[str, Any],
    required_types: dict[str, type],
    *,
    context: str,
    non_empty: tuple[str, ...] = (),
) -> dict[str, Any]:
    missing_or_invalid = any(
        key not in parsed or not isinstance(parsed[key], value_type)
        for key, value_type in required_types.items()
    )
    empty_required = any(
        not parsed[key].strip()
        for key in non_empty
        if isinstance(parsed.get(key), str)
    )
    if missing_or_invalid or empty_required:
        raise GroqResponseParseError(
            f"{context} JSON did not include all required fields."
        )
    return parsed


_CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}
_PRODUCTION_SCOPE = re.compile(
    r"\b(?:production|prod)\b"
    r"|\blive\s+(?:rollout|deployment|traffic|environment)\b"
    r"|\bcustomer[- ](?:traffic|environment|system)\b",
    re.IGNORECASE,
)
_PRODUCTION_ASSERTION = re.compile(
    r"\b(?:verified|validated|confirmed|proven|proved|passed|succeeded|success(?:ful)?|"
    r"works?|worked|fixed|resolved|cleared|approved|certified|demonstrated|shown|"
    r"green|healthy|stable|operational)\b",
    re.IGNORECASE,
)
_NEGATED_ASSERTION_PREFIX = re.compile(
    r"\b(?:not|never|no|cannot|can't|isn't|wasn't|hasn't|haven't|has\s+not|have\s+not)\s+"
    r"(?:(?:yet|been|longer|actually|formally|successfully)\s+)*$",
    re.IGNORECASE,
)
_PRODUCTION_SCOPE_WARNING = (
    "Production verification is not established by the available evidence."
)
_SANITIZATION_WARNING = (
    "A model-generated production-verification claim was removed because no trusted "
    "production verification source is available."
)


def sanitize_unverified_output_text(
    value: str,
    *,
    production_context: bool = False,
) -> tuple[str, bool]:
    """Replace positive claims when production context exists anywhere in the response."""
    pieces = re.split(r"(?<=[.!?])(?=\s|$)|(?<=\n)", value)
    has_production_context = production_context or bool(_PRODUCTION_SCOPE.search(value))
    if not has_production_context:
        return value, False

    changed = False
    for index, piece in enumerate(pieces):
        if not piece.strip():
            continue
        for assertion in _PRODUCTION_ASSERTION.finditer(piece):
            if _NEGATED_ASSERTION_PREFIX.search(piece[:assertion.start()]):
                continue
            leading = piece[: len(piece) - len(piece.lstrip())]
            trailing = piece[len(piece.rstrip()) :]
            pieces[index] = f"{leading}{_PRODUCTION_SCOPE_WARNING}{trailing}"
            changed = True
            break
    return "".join(pieces), changed


def _sanitize_model_value(
    value: Any,
    *,
    production_context: bool = False,
) -> tuple[Any, bool]:
    if isinstance(value, str):
        return sanitize_unverified_output_text(value, production_context=production_context)
    if isinstance(value, list):
        cleaned: list[Any] = []
        changed = False
        for item in value:
            sanitized, item_changed = _sanitize_model_value(
                item,
                production_context=production_context,
            )
            cleaned.append(sanitized)
            changed = changed or item_changed
        return cleaned, changed
    if isinstance(value, dict):
        cleaned_dict: dict[str, Any] = {}
        changed = False
        for key, item in value.items():
            sanitized, item_changed = _sanitize_model_value(
                item,
                production_context=production_context,
            )
            cleaned_dict[key] = sanitized
            changed = changed or item_changed
        return cleaned_dict, changed
    return value, False


def _guard_structured_response(
    response: dict[str, Any],
    raw_response: str | None = None,
) -> tuple[dict[str, Any], str | None, bool]:
    cleaned, changed = _sanitize_model_value(response)
    safe_raw = raw_response
    if raw_response is not None:
        safe_raw, raw_changed = sanitize_unverified_output_text(raw_response)
        if raw_changed:
            cleaned, response_changed = _sanitize_model_value(
                response,
                production_context=True,
            )
            changed = changed or response_changed
        changed = changed or raw_changed
    if not changed:
        return cleaned, safe_raw, False

    if "confidence" in cleaned:
        cleaned["confidence"] = "low"
    if "confidence_reason" in cleaned:
        cleaned["confidence_reason"] = _SANITIZATION_WARNING
    for field in ("warnings", "uncertainties", "open_questions"):
        values = cleaned.get(field)
        if isinstance(values, list):
            if _SANITIZATION_WARNING not in values:
                values.append(_SANITIZATION_WARNING)
            break
    return cleaned, safe_raw, True
_FIX_EVIDENCE_TYPES = {
    "historical_verified",
    "historical_synthetic",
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
    current_service: str | None = None,
) -> dict[str, Any]:
    id_classes = _evidence_classes_by_incident(recalled_memories)
    verification_scopes = _verification_scopes_by_incident(recalled_memories)
    allowed_ids = set(id_classes)
    services_by_id: dict[str, set[str]] = {}
    for memory in recalled_memories or []:
        if not isinstance(memory, dict) or not memory.get("incident_id"):
            continue
        service = memory.get("service")
        if isinstance(service, str) and service.strip():
            services_by_id.setdefault(str(memory["incident_id"]), set()).add(service.strip())

    current_service_key = current_service.strip().casefold() if isinstance(current_service, str) else ""
    cross_service_ids = {
        incident_id for incident_id, services in services_by_id.items()
        if current_service_key and any(service.casefold() != current_service_key for service in services)
    }
    relevant_ids = set(id_classes) - cross_service_ids

    verified_root_ids = {i for i, c in id_classes.items() if i in relevant_ids and "verified_root_cause" in c}
    successful_ids = {i for i, c in id_classes.items() if i in relevant_ids and "successful_fix" in c}
    failed_ids = {i for i, c in id_classes.items() if i in relevant_ids and "failed_fix" in c}
    partial_ids = {i for i, c in id_classes.items() if i in relevant_ids and "partial_fix" in c}
    risky_ids = {i for i, c in id_classes.items() if i in relevant_ids and "risky_temporary_mitigation" in c}
    verified_synthetic_ids = {
        i for i in relevant_ids
        if i in (verified_root_ids | successful_ids)
        and verification_scopes.get(i) == "verified_synthetic"
    }
    verified_production_ids = {
        i for i in relevant_ids
        if i in (verified_root_ids | successful_ids)
        and verification_scopes.get(i) == "verified_production"
    }
    verified_ids = verified_production_ids
    unverified_ids = relevant_ids - verified_ids - failed_ids - partial_ids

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

    def classification_for_ids(ids: list[str]) -> str:
        if ids and all(i in verified_synthetic_ids for i in ids):
            return "verified_synthetic"
        if any(i in verified_production_ids for i in ids):
            return "verified_production"
        return "unverified_observation"

    rec = dict(rec or {})
    rec["memory_used"] = bool(memory_enabled)
    rec["similar_incident_ids"] = filter_ids(rec.get("similar_incident_ids"))
    if cross_service_ids:
        add_warning(
            "Memories explicitly associated with other services were excluded from service-specific findings."
        )
    if evidence_summary:
        rec["evidence_summary"] = evidence_summary

    cleaned_causes = []
    for item in rec.get("likely_root_causes", []) or []:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        original_ids = filter_ids(item.get("based_on_incident_ids"))
        ids = [incident_id for incident_id in original_ids if incident_id not in cross_service_ids]
        cross_ids = [
            incident_id for incident_id in original_ids if incident_id in cross_service_ids
        ]
        if cross_ids:
            item["cross_service_incident_ids"] = cross_ids
        else:
            item.pop("cross_service_incident_ids", None)
        item["based_on_incident_ids"] = ids
        item["verification_classification"] = classification_for_ids(ids)
        if item.get("confidence") not in _CONFIDENCE_ORDER:
            item["confidence"] = "low"

        if ids and item["verification_classification"] == "verified_synthetic":
            status = "verified_synthetic"
            item["confidence"] = cap_confidence(
                item["confidence"],
                "low",
                "Synthetic verification applies only to simulation and is not evidence of production behavior.",
            )
            add_warning(
                "Synthetic-verified evidence is limited to simulation and must not be treated as proof of a production cause or fix."
            )
        elif not ids:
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
            item["confidence"] = cap_confidence(
                item["confidence"],
                "low",
                "Supporting feedback only reported a failed fix; the claim is not independently verified.",
            )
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
        original_ids = filter_ids(item.get("based_on_incident_ids"))
        ids = [incident_id for incident_id in original_ids if incident_id not in cross_service_ids]
        cross_ids = [
            incident_id for incident_id in original_ids if incident_id in cross_service_ids
        ]
        if cross_ids:
            item["cross_service_incident_ids"] = cross_ids
        else:
            item.pop("cross_service_incident_ids", None)
        item["based_on_incident_ids"] = ids
        if item.get("risk") not in _CONFIDENCE_ORDER:
            item["risk"] = "medium"

        evidence_type = item.get("evidence_type")
        if evidence_type not in _FIX_EVIDENCE_TYPES:
            evidence_type = "hypothesis" if not ids else "historical_verified"
        if not ids:
            evidence_type = "hypothesis"
        elif all(i in verified_synthetic_ids for i in ids):
            evidence_type = "historical_synthetic"
            item["verification_classification"] = "verified_synthetic"
            item["risk"] = "high"
            item["requires_engineer_approval"] = True
            add_warning(
                "A synthetic-verified fix is demonstrated only in simulation; it requires production validation and engineer approval."
            )
        elif evidence_type == "historical_synthetic" and any(
            i in verified_production_ids for i in ids
        ):
            evidence_type = "historical_verified"
            item["verification_classification"] = "verified_production"
        elif evidence_type == "historical_synthetic":
            evidence_type = "hypothesis"
            item["verification_classification"] = "unverified_observation"
        elif evidence_type == "historical_verified" and all(i in failed_ids for i in ids):
            evidence_type = "historical_failed"
        elif evidence_type == "historical_verified" and all(i in partial_ids for i in ids):
            evidence_type = "historical_partial"
        elif evidence_type == "historical_verified" and all(i in unverified_ids for i in ids):
            evidence_type = "hypothesis"
        elif evidence_type == "historical_verified" and (set(ids) & risky_ids):
            evidence_type = "historical_partial"
        item["evidence_type"] = evidence_type
        item.setdefault("verification_classification", classification_for_ids(ids))

        risky_text = _has_risk_text(f"{item.get('fix') or ''} {item.get('rationale') or ''}")
        temporary = bool(item.get("temporary_mitigation")) or bool(set(ids) & risky_ids) or risky_text
        item["temporary_mitigation"] = bool(temporary)
        item["requires_engineer_approval"] = bool(
            item.get("requires_engineer_approval")
            or temporary
            or evidence_type == "historical_partial"
        )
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
                rec["confidence"],
                "low",
                "Downgraded because only engineer-reported failed-fix claims were available.",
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
            item["verification_classification"] = "unverified_observation"
            item["confidence"] = cap_confidence(item["confidence"], "medium", "Memory was disabled for this run.")
        for item in rec.get("recommended_fixes", []):
            item["based_on_incident_ids"] = []
            item["evidence_type"] = "hypothesis"
            item["verification_classification"] = "unverified_observation"
        rec.setdefault("warnings", []).append("Memory was disabled for this run; no historical evidence was used.")

    guarded, _, _ = _guard_structured_response(rec)
    return guarded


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
        classes.intersection_update({
            "failed_fix",
            "partial_fix",
            "risky_temporary_mitigation",
            "hypothesis",
            "unverified_observation",
        })
        outcome = str(memory.get("outcome") or "").lower()
        if not classes:
            if outcome == "worked":
                classes.add("unverified_observation")
            elif outcome == "failed":
                classes.add("failed_fix")
            elif outcome == "partial":
                classes.add("partial_fix")
            else:
                classes.add("unverified_observation")
        if _has_risk_text(str(memory.get("text") or "")):
            classes.add("risky_temporary_mitigation")
        by_incident.setdefault(str(incident_id), set()).update(classes)
    return by_incident


def _verification_scopes_by_incident(memories: list[dict[str, Any]]) -> dict[str, str]:
    scopes_by_incident: dict[str, list[str]] = {}
    classes_by_incident = _evidence_classes_by_incident(memories)
    for memory in memories or []:
        if not isinstance(memory, dict) or not memory.get("incident_id"):
            continue
        incident_id = str(memory["incident_id"])
        scope = classify_verification_scope(
            memory,
            sorted(classes_by_incident.get(incident_id, set())),
        )
        scopes_by_incident.setdefault(incident_id, []).append(scope)

    result: dict[str, str] = {}
    for incident_id, scopes in scopes_by_incident.items():
        if "verified_synthetic" in scopes:
            result[incident_id] = "verified_synthetic"
        elif scopes and all(scope == "verified_production" for scope in scopes):
            result[incident_id] = "verified_production"
        else:
            result[incident_id] = "unverified_observation"
    return result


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
