"""Curation and confidence-calibration tests (no live network calls)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from backend.llm import GroqReasoningService, _sanitize_recommendation
from backend.memory import (
    HindsightMemoryService,
    _curate_recall_results,
    _format_feedback_for_memory,
    _normalize_recall_result,
    classify_verification_scope,
)
from backend.store import IncidentStore


def test_normalized_recall_preserves_service_provenance():
    recalled = _normalize_recall_result({
        "text": "Connection pool exhaustion caused checkout timeouts.",
        "metadata": {
            "incident_id": "INC-CHECKOUT",
            "feedback_id": "FB-CHECKOUT",
            "record_type": "feedback",
            "service": "checkout-api",
        },
    })

    assert recalled["incident_id"] == "INC-CHECKOUT"
    assert recalled["feedback_id"] == "FB-CHECKOUT"
    assert recalled["record_type"] == "feedback"
    assert recalled["service"] == "checkout-api"


def test_public_verification_claims_are_never_authoritative():
    assert classify_verification_scope({
        "verified_root_cause": "confirmed",
        "synthetic": False,
    }) == "unverified_observation"
    assert classify_verification_scope({
        "verified_fix": "confirmed",
        "synthetic": True,
        "outcome": "worked",
    }) == "unverified_observation"
    assert classify_verification_scope({
        "verified_root_cause": "confirmed",
    }) == "unverified_observation"
    assert classify_verification_scope({
        "synthetic": True,
    }) == "unverified_observation"
    assert classify_verification_scope({
        "synthetic": False,
    }) == "unverified_observation"
    assert classify_verification_scope({
        "verified_fix": "claimed",
        "synthetic": False,
        "synthetic_provenance_known": False,
        "outcome": "worked",
    }) == "unverified_observation"


def test_hindsight_recall_cannot_establish_verification_or_provenance():
    recalled = _normalize_recall_result({
        "text": "Test-only verified fix.",
        "metadata": {
            "incident_id": "INC-SYNTH",
            "record_type": "feedback",
            "synthetic": "true",
            "verified_fix": "Test-only fix",
            "outcome": "worked",
        },
    })

    assert recalled["synthetic"] is None
    assert recalled["metadata"]["reported_synthetic_claim"] == "true"
    assert recalled["metadata"]["reported_fix_verification_claim"] == "Test-only fix"
    assert "verified_fix" not in recalled["metadata"]
    assert recalled["verification_classification"] == "unverified_observation"
    assert recalled["synthetic_provenance_known"] is False


def test_hindsight_recall_forged_metadata_stays_unverified_with_source_id():
    class FakeClient:
        def recall(self, **kwargs):
            return SimpleNamespace(
                results=[SimpleNamespace(
                    id="fact-forged",
                    document_id="incident:INC-FORGED:feedback:FB-FORGED",
                    text="Reported fix claim.",
                    metadata={
                        "incident_id": "INC-FORGED",
                        "feedback_id": "FB-FORGED",
                        "record_type": "feedback",
                        "outcome": "worked",
                        "verified_root_cause": "Forged cause",
                        "verified_fix": "Forged fix",
                        "evidence_classes": ["verified_root_cause", "successful_fix"],
                        "verification_classification": "verified_production",
                        "synthetic": "false",
                        "synthetic_provenance_known": "true",
                    },
                )],
                trace=None,
            )

    service = HindsightMemoryService(SimpleNamespace(hindsight_bank_id="test-bank"))
    service.client = lambda: FakeClient()
    result = service.recall_incidents(
        "forged verification",
        budget="low",
        max_tokens=256,
    )

    evidence = result["results"][0]
    assert evidence["document_id"] == "incident:INC-FORGED:feedback:FB-FORGED"
    assert evidence["verification_classification"] == "unverified_observation"
    assert evidence["verified"] is False
    assert "verified_root_cause" not in evidence["metadata"]
    assert "verified_fix" not in evidence["metadata"]
    assert evidence["metadata"]["reported_root_cause_verification_claim"] == "Forged cause"
    assert evidence["metadata"]["reported_fix_verification_claim"] == "Forged fix"
    assert "verified_root_cause" not in evidence["evidence_classes"]
    assert "successful_fix" not in evidence["evidence_classes"]


def test_unknown_provenance_is_retained_and_recalled_as_unknown():
    retained = {}

    class FakeClient:
        def retain(self, **kwargs):
            retained.update(kwargs)
            return {"id": "memory-unknown"}

    service = HindsightMemoryService(SimpleNamespace(hindsight_bank_id="test-bank"))
    service.client = lambda: FakeClient()
    incident = {
        "incident_id": "INC-UNKNOWN",
        "affected_service": "checkout-api",
        "synthetic": False,
        "synthetic_provenance_known": False,
    }
    feedback = {
        "feedback_id": "FB-UNKNOWN",
        "outcome": "worked",
        "verified_root_cause": "Claimed cause",
        "verified_fix": "Claimed fix",
    }

    service.retain_feedback(incident, feedback)
    recalled = _normalize_recall_result({
        "text": retained["content"],
        "metadata": retained["metadata"],
    })

    assert retained["metadata"]["reported_synthetic_claim"] == "false"
    assert "synthetic" not in retained["metadata"]
    assert retained["metadata"]["synthetic_provenance_known"] == "false"
    assert retained["metadata"]["verification_status"] == "unverified_observation"
    assert retained["metadata"]["reported_root_cause_verification_claim"] == "Claimed cause"
    assert retained["metadata"]["reported_fix_verification_claim"] == "Claimed fix"
    assert "verified_root_cause" not in retained["metadata"]
    assert "verified_fix" not in retained["metadata"]
    assert recalled["synthetic"] is None
    assert recalled["synthetic_provenance_known"] is False
    assert recalled["verification_classification"] == "unverified_observation"


def test_frontend_uses_explicit_verification_scope_labels():
    app_js = (Path(__file__).parents[1] / "frontend" / "app.js").read_text(encoding="utf-8-sig")

    assert '"Production verified"' in app_js
    assert '"Synthetic verified"' in app_js
    assert '"Unverified"' in app_js
    assert "m.verification_classification" in app_js
    assert "item.verification_classification" in app_js


def test_feedback_memory_preserves_claims_without_granting_verification():
    retained = {}

    class FakeClient:
        def retain(self, **kwargs):
            retained.update(kwargs)
            return {"id": "memory-1"}

    service = HindsightMemoryService(SimpleNamespace(hindsight_bank_id="test-bank"))
    service.client = lambda: FakeClient()
    incident = {
        "incident_id": "INC-VERIFIED",
        "affected_service": "checkout-api",
        "synthetic": True,
    }
    feedback = {
        "feedback_id": "FB-EXACT",
        "outcome": "worked",
        "root_cause": "reported cause",
        "fix_applied": "reported fix",
        "verified_root_cause": "confirmed cause",
        "verified_fix": "confirmed fix",
    }

    service.retain_feedback(incident, feedback)
    content = _format_feedback_for_memory(incident, feedback)

    assert retained["document_id"] == "incident:INC-VERIFIED:feedback:FB-EXACT"
    assert retained["metadata"]["feedback_id"] == "FB-EXACT"
    assert retained["metadata"]["reported_root_cause_verification_claim"] == "confirmed cause"
    assert retained["metadata"]["reported_fix_verification_claim"] == "confirmed fix"
    assert retained["metadata"]["reported_synthetic_claim"] == "true"
    assert "synthetic" not in retained["metadata"]
    assert retained["metadata"]["synthetic_provenance_known"] == "false"
    assert retained["metadata"]["verification_status"] == "unverified_observation"
    assert "verified_root_cause" not in retained["metadata"]
    assert "verified_fix" not in retained["metadata"]
    assert "Root cause claim: reported cause" in content
    assert "Unverified root-cause verification claim: confirmed cause" in content
    assert "Unverified fix verification claim: confirmed fix" in content


def test_synthetic_learning_cycle_retrieves_claims_without_verification(tmp_path):
    store = IncidentStore(str(tmp_path / "learning-cycle.db"))
    prior = store.create_incident({
        "title": "Synthetic checkout timeout",
        "description": "Checkout requests timed out under connection pressure.",
        "affected_service": "checkout-api",
        "severity": "high",
        "error_logs": "Synthetic connection timeout",
        "synthetic": True,
    })
    feedback = store.add_feedback(prior["incident_id"], {
        "outcome": "worked",
        "root_cause": "Reported connection pool exhaustion",
        "fix_applied": "Reported pool cleanup change",
        "verified_root_cause": "Connection pool exhaustion",
        "verified_fix": "Pool cleanup change verified in synthetic test",
        "investigation_steps": "Synthetic load test",
        "notes": "Synthetic evidence only",
    })
    assert feedback is not None

    class FakeHindsight:
        def __init__(self):
            self.retained = []

        def retain(self, **kwargs):
            self.retained.append(kwargs)
            return {"id": "synthetic-memory-1"}

        def recall(self, **kwargs):
            document = self.retained[-1]
            return SimpleNamespace(
                results=[SimpleNamespace(
                    id="synthetic-fact-1",
                    text=document["content"],
                    document_id=document["document_id"],
                    metadata=document["metadata"],
                    score=0.95,
                )],
                trace=None,
            )

    hindsight = FakeHindsight()
    memory = HindsightMemoryService(SimpleNamespace(hindsight_bank_id="synthetic-bank"))
    memory.client = lambda: hindsight
    memory.retain_feedback(prior, feedback)

    current = store.create_incident({
        "title": "Synthetic checkout timeout follow-up",
        "description": "A later checkout incident shows connection timeout signals.",
        "affected_service": "checkout-api",
        "severity": "medium",
        "error_logs": "Synthetic connection timeout",
        "synthetic": True,
    })
    recalled = memory.recall_incidents(
        "Synthetic checkout connection timeout",
        budget="low",
        max_tokens=512,
        exclude_incident_id=current["incident_id"],
    )

    analysis_payload = {
        "summary": "A reported historical synthetic fix may be relevant.",
        "likely_root_causes": [{
            "cause": "Connection pool exhaustion",
            "confidence": "high",
            "evidence": "The prior incident contains an unverified synthetic claim.",
            "based_on_incident_ids": [prior["incident_id"]],
        }],
        "recommended_investigation_steps": [],
        "recommended_fixes": [{
            "fix": "Pool cleanup change verified in synthetic test",
            "rationale": "Reported in the prior synthetic incident.",
            "risk": "low",
            "based_on_incident_ids": [prior["incident_id"]],
            "evidence_type": "historical_verified",
        }],
        "similar_incident_ids": [prior["incident_id"]],
        "confidence": "high",
        "confidence_reason": "One similar incident was found.",
        "memory_used": True,
        "evidence_gaps": [],
        "warnings": [],
    }

    class FakeCompletions:
        def __init__(self):
            self.requests = []

        def create(self, **kwargs):
            self.requests.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(analysis_payload)),
                )],
                usage=None,
            )

    completions = FakeCompletions()
    llm = GroqReasoningService(SimpleNamespace(
        groq_api_key="not-used",
        groq_model="test-primary",
        groq_fallback_model=None,
        groq_configured=lambda: True,
    ))
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    analysis = llm.analyze_incident(
        incident=current,
        recalled_memories=recalled["results"],
        memory_enabled=True,
        evidence_summary=recalled["evidence_summary"],
    )

    assert recalled["results"][0]["feedback_id"] == feedback["feedback_id"]
    assert recalled["results"][0]["synthetic"] is None
    assert recalled["results"][0]["metadata"]["reported_synthetic_claim"] == "true"
    assert recalled["results"][0]["verification_classification"] == "unverified_observation"
    assert "verified_root_cause" not in recalled["results"][0]["evidence_classes"]
    assert "successful_fix" not in recalled["results"][0]["evidence_classes"]
    assert analysis["similar_incident_ids"] == [prior["incident_id"]]
    assert analysis["likely_root_causes"][0]["evidence_status"] == "hypothesis"
    assert analysis["likely_root_causes"][0]["verification_classification"] == "unverified_observation"
    assert analysis["recommended_fixes"][0]["evidence_type"] == "hypothesis"
    assert analysis["confidence"] == "low"
    assert any("unverified" in warning.lower() for warning in analysis["warnings"])
    assert "feedback_id: " + feedback["feedback_id"] in completions.requests[0]["messages"][-1]["content"]


def _result(
    ident: str,
    text: str,
    *,
    incident_id: str | None = None,
    document_id: str | None = None,
    record_type: str | None = None,
    outcome: str | None = None,
    verified_root_cause: str | None = None,
    verified_fix: str | None = None,
    service: str | None = None,
    synthetic: bool | None = None,
) -> dict:
    result = {
        "id": ident,
        "text": text,
        "incident_id": incident_id,
        "document_id": document_id,
        "record_type": record_type,
        "outcome": outcome,
        "metadata": {
            "incident_id": incident_id,
            "record_type": record_type,
            "outcome": outcome,
            "verified_root_cause": verified_root_cause or "",
            "verified_fix": verified_fix or "",
            "service": service,
        },
    }
    if synthetic is not None:
        result["synthetic"] = synthetic
        result["metadata"]["synthetic"] = str(synthetic).lower()
    return result


def test_curation_deduplicates_and_preserves_distinct_incident_ids():
    shared_text = "Auth-service latency caused by connection pool exhaustion."
    raw = [
        _result("1", shared_text, incident_id="INC-A", document_id="incident:INC-A", record_type="incident"),
        _result("2", shared_text, incident_id="INC-A", document_id="fact:AAA", record_type="incident"),
        _result("3", "Email worker backlog from malformed template payload.", incident_id="INC-B", document_id="incident:INC-B", record_type="incident"),
        _result("4", "Repeated observation without an incident ID."),
        _result("5", "Repeated observation without an incident ID."),
        _result("6", shared_text, incident_id="INC-A", document_id="fact:BBB", record_type="incident"),
    ]

    out = _curate_recall_results(raw)
    assert out["distinct_incident_ids"] == ["INC-A", "INC-B"]
    assert out["dropped_duplicates"] == 3
    assert len(out["results"]) == 3
    assert out["evidence_summary"]["raw_count"] == 6
    assert out["evidence_summary"]["curated_count"] == 3


def test_curation_never_promotes_reported_feedback_to_verified_evidence():
    raw = [
        _result(f"obs-{i}", "High login latency observed in auth-service.") for i in range(12)
    ] + [
        _result(
            "verified",
            "Verified root cause: HikariPool exhaustion. Fix applied: raise pool size. Learning signal: This fix WORKED and was verified by an engineer.",
            incident_id="INC-WORKED",
            document_id="incident:INC-WORKED:feedback:1",
            record_type="feedback",
            outcome="worked",
            verified_root_cause="HikariPool exhaustion",
            verified_fix="raise pool size",
            synthetic=False,
        ),
        _result(
            "failed",
            "Verified root cause: bad deploy. Fix applied: rollback. Learning signal: This fix FAILED. Do not recommend as a verified solution.",
            incident_id="INC-FAILED",
            document_id="incident:INC-FAILED:feedback:1",
            record_type="feedback",
            outcome="failed",
        ),
    ]

    out = _curate_recall_results(raw)
    summary = out["evidence_summary"]
    assert "INC-WORKED" in out["distinct_incident_ids"]
    assert "INC-FAILED" in out["distinct_incident_ids"]
    assert summary["verified_root_cause_count"] == 0
    assert summary["successful_fix_count"] == 0
    assert summary["failed_fix_count"] == 1
    verified = next(r for r in out["results"] if r["incident_id"] == "INC-WORKED")
    assert "verified_root_cause" not in verified["evidence_classes"]
    assert "successful_fix" not in verified["evidence_classes"]
    assert verified["verification_classification"] == "unverified_observation"
    assert verified["verified"] is False


def test_curation_distinguishes_failed_fix_and_risky_temporary_mitigation():
    raw = [
        _result(
            "failed",
            "Verified root cause: missing config. Fix applied: restart pods. Learning signal: This fix FAILED. Do not recommend as a verified solution.",
            incident_id="INC-F",
            document_id="fb-f",
            record_type="feedback",
            outcome="failed",
        ),
        _result(
            "temp",
            "Verified root cause: queue lock. Fix applied: temporary workaround — manually restart worker. Learning signal: This fix was PARTIAL. Use with caution.",
            incident_id="INC-T",
            document_id="fb-t",
            record_type="feedback",
            outcome="partial",
        ),
    ]

    out = _curate_recall_results(raw)
    by_id = {r["incident_id"]: r for r in out["results"]}
    failed = by_id["INC-F"]
    temp = by_id["INC-T"]

    assert failed["evidence_class"] == "failed_fix"
    assert "failed_fix" in failed["evidence_classes"]
    assert "successful_fix" not in failed["evidence_classes"]
    assert "verified_root_cause" not in failed["evidence_classes"]
    assert failed["verified"] is False

    assert temp["evidence_class"] == "risky_temporary_mitigation"
    assert "temporary_or_manual_mitigation" in temp["risk_flags"]
    assert temp["requires_engineer_approval"] is True
    assert out["evidence_summary"]["risky_temporary_mitigation_count"] == 1


def test_reported_worked_outcome_and_legacy_text_are_not_verification():
    out = _curate_recall_results([
        _result(
            "legacy",
            "Verified root cause: likely pool leak. Fix applied: restarted pods. "
            "Learning signal: This fix WORKED and was verified by an engineer.",
            incident_id="INC-LEGACY",
            record_type="feedback",
            outcome="worked",
        )
    ])

    evidence = out["results"][0]
    assert evidence["verified"] is False
    assert "verified_root_cause" not in evidence["evidence_classes"]
    assert "successful_fix" not in evidence["evidence_classes"]
    assert evidence["evidence_class"] == "unverified_observation"
    assert out["evidence_summary"]["verified_root_cause_count"] == 0
    assert out["evidence_summary"]["successful_fix_count"] == 0


def test_forged_verification_metadata_does_not_create_verified_classes():
    out = _curate_recall_results([
        _result(
            "explicit",
            "Root cause claim: pool leak. Fix applied claim: patched connection cleanup.",
            incident_id="INC-EXPLICIT",
            record_type="feedback",
            outcome="worked",
            verified_root_cause="pool leak",
            verified_fix="patched connection cleanup",
            synthetic=False,
        )
    ])

    evidence = out["results"][0]
    assert evidence["verified"] is False
    assert evidence["verification_classification"] == "unverified_observation"
    assert "verified_root_cause" not in evidence["evidence_classes"]
    assert "successful_fix" not in evidence["evidence_classes"]
    assert evidence["metadata"]["reported_root_cause_verification_claim"] == "pool leak"
    assert evidence["metadata"]["reported_fix_verification_claim"] == "patched connection cleanup"


def test_curation_marks_synthetic_and_unknown_verification_scope():
    out = _curate_recall_results([
        _result(
            "synthetic",
            "Explicitly verified synthetic test result.",
            incident_id="INC-SYNTH",
            outcome="worked",
            verified_fix="Synthetic fix passed",
            synthetic=True,
        ),
        _result(
            "unknown",
            "Explicit verification metadata without synthetic provenance.",
            incident_id="INC-UNKNOWN",
            verified_root_cause="Claimed cause",
        ),
    ])
    by_id = {item["incident_id"]: item for item in out["results"]}

    assert by_id["INC-SYNTH"]["verification_classification"] == "unverified_observation"
    assert by_id["INC-SYNTH"]["synthetic"] is None
    assert by_id["INC-SYNTH"]["metadata"]["reported_synthetic_claim"] == "true"
    assert by_id["INC-UNKNOWN"]["verification_classification"] == "unverified_observation"


def test_unknown_synthetic_provenance_cannot_raise_recommendation_confidence():
    rec = _base_rec("high")
    memories = [{
        "incident_id": "INC-UNKNOWN",
        "evidence_class": "verified_root_cause",
        "evidence_classes": ["verified_root_cause"],
        "verified_root_cause": "Claimed cause",
        "synthetic": False,
        "synthetic_provenance_known": False,
    }]
    rec["likely_root_causes"][0]["based_on_incident_ids"] = ["INC-UNKNOWN"]

    out = _sanitize_recommendation(
        rec,
        recalled_memories=memories,
        memory_enabled=True,
    )

    assert out["confidence"] == "low"
    assert out["likely_root_causes"][0]["verification_classification"] == "unverified_observation"
    assert out["likely_root_causes"][0]["evidence_status"] == "hypothesis"


def test_contradictory_outcome_text_suppresses_fix_verification():
    out = _curate_recall_results([
        _result(
            "conflict",
            "Learning signal: This fix FAILED despite the reported worked outcome.",
            incident_id="INC-CONFLICT",
            record_type="feedback",
            outcome="worked",
            verified_fix="restart the worker",
        )
    ])

    evidence = out["results"][0]
    assert "contradictory_outcome_claim" in evidence["risk_flags"]
    assert "successful_fix" not in evidence["evidence_classes"]
    assert evidence["verified"] is False


def _base_rec(confidence: str = "high") -> dict:
    return {
        "summary": "test",
        "likely_root_causes": [
            {
                "cause": "c",
                "confidence": confidence,
                "evidence": "repeated memories",
                "based_on_incident_ids": ["INC-UNVERIFIED"],
            }
        ],
        "recommended_investigation_steps": [],
        "recommended_fixes": [],
        "similar_incident_ids": ["INC-UNVERIFIED"],
        "confidence": confidence,
        "confidence_reason": "many memories",
        "memory_used": True,
        "evidence_gaps": [],
        "warnings": [],
    }


def test_duplicate_unverified_memories_cannot_produce_high_confidence():
    memories = [
        {
            "incident_id": "INC-UNVERIFIED",
            "text": "Suspected cause: cache saturates under load.",
            "evidence_class": "hypothesis",
            "evidence_classes": ["hypothesis"],
            "verified": False,
        }
        for _ in range(20)
    ]

    out = _sanitize_recommendation(
        _base_rec("high"),
        recalled_memories=memories,
        memory_enabled=True,
    )
    assert out["confidence"] != "high"
    assert out["confidence"] == "low"
    assert out["likely_root_causes"][0]["confidence"] != "high"
    assert out["likely_root_causes"][0]["evidence_status"] == "hypothesis"
    assert any("hypothesis-only" in w or "unverified" in w for w in out["warnings"])


def test_sanitize_marks_failed_fix_and_risky_mitigation():
    memories = [
        {
            "incident_id": "INC-F",
            "text": "Fix failed.",
            "outcome": "failed",
            "evidence_class": "failed_fix",
            "evidence_classes": ["failed_fix"],
            "verified": True,
        },
        {
            "incident_id": "INC-R",
            "text": "Temporary workaround: manually restart worker.",
            "outcome": "partial",
            "evidence_class": "risky_temporary_mitigation",
            "evidence_classes": ["risky_temporary_mitigation", "partial_fix"],
            "verified": True,
        },
    ]
    rec = _base_rec("medium")
    rec["recommended_fixes"] = [
        {
            "fix": "Apply the old fix",
            "rationale": "It was tried before",
            "risk": "low",
            "based_on_incident_ids": ["INC-F"],
            "evidence_type": "historical_verified",
        },
        {
            "fix": "Restart worker manually",
            "rationale": "temporary workaround until patch",
            "risk": "low",
            "based_on_incident_ids": ["INC-R"],
            "evidence_type": "historical_verified",
        },
    ]

    out = _sanitize_recommendation(rec, recalled_memories=memories, memory_enabled=True)
    failed_fix, risky_fix = out["recommended_fixes"]

    assert failed_fix["evidence_type"] == "historical_failed"
    assert failed_fix["risk"] == "high"
    assert risky_fix["evidence_type"] == "historical_partial"
    assert risky_fix["risk"] == "high"
    assert risky_fix["temporary_mitigation"] is True
    assert risky_fix["requires_engineer_approval"] is True
    assert any("engineer approval" in w for w in out["warnings"])


def test_sanitizer_does_not_infer_verified_fix_from_worked_outcome():
    rec = _base_rec("high")
    memories = [{"incident_id": "INC-UNVERIFIED", "outcome": "worked", "verified": True}]

    out = _sanitize_recommendation(
        rec,
        recalled_memories=memories,
        memory_enabled=True,
    )

    assert out["confidence"] == "low"
    assert out["likely_root_causes"][0]["evidence_status"] == "hypothesis"
    assert out["likely_root_causes"][0]["confidence"] == "low"


def test_sanitizer_excludes_other_services_from_service_specific_findings():
    rec = _base_rec("high")
    rec["recommended_fixes"] = [{
        "fix": "Increase the worker pool",
        "rationale": "A similar incident used this fix.",
        "risk": "low",
        "based_on_incident_ids": ["INC-UNVERIFIED"],
        "evidence_type": "historical_verified",
    }]
    memories = [{
        "incident_id": "INC-UNVERIFIED",
        "service": "payments",
        "evidence_classes": ["verified_root_cause", "successful_fix"],
        "verified": True,
    }]

    out = _sanitize_recommendation(
        rec,
        recalled_memories=memories,
        memory_enabled=True,
        current_service="checkout",
    )

    cause = out["likely_root_causes"][0]
    fix = out["recommended_fixes"][0]
    assert cause["based_on_incident_ids"] == []
    assert cause["cross_service_incident_ids"] == ["INC-UNVERIFIED"]
    assert cause["evidence_status"] == "hypothesis"
    assert fix["based_on_incident_ids"] == []
    assert fix["cross_service_incident_ids"] == ["INC-UNVERIFIED"]
    assert fix["evidence_type"] == "hypothesis"
    assert out["confidence"] == "low"
    assert any("other services" in warning for warning in out["warnings"])


def test_curation_excludes_the_incident_being_investigated():
    raw = [
        _result("current", "Verified root cause: pool leak. Learning signal: This fix FAILED.",
                incident_id="INC-CURRENT", record_type="feedback", outcome="failed"),
        _result("historical", "Verified root cause: pool leak. Learning signal: This fix WORKED.",
                incident_id="INC-HISTORICAL", record_type="feedback", outcome="worked"),
    ]
    out = _curate_recall_results(raw, exclude_incident_id="INC-CURRENT")
    assert out["distinct_incident_ids"] == ["INC-HISTORICAL"]
    assert all(r["incident_id"] != "INC-CURRENT" for r in out["results"])
    assert out["evidence_summary"]["excluded_current_incident_count"] == 1
    assert out["evidence_summary"]["raw_count"] == 2
    assert out["evidence_summary"]["filtered_count"] == 1
