"""Curation and confidence-calibration tests (no live network calls)."""
from __future__ import annotations

from backend.llm import _sanitize_recommendation
from backend.memory import _curate_recall_results


def _result(
    ident: str,
    text: str,
    *,
    incident_id: str | None = None,
    document_id: str | None = None,
    record_type: str | None = None,
    outcome: str | None = None,
) -> dict:
    return {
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
        },
    }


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


def test_curation_prioritizes_verified_feedback_over_repeated_observations():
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
    assert summary["verified_root_cause_count"] >= 1
    assert summary["successful_fix_count"] >= 1
    assert summary["failed_fix_count"] == 1
    verified = next(r for r in out["results"] if r["incident_id"] == "INC-WORKED")
    assert "verified_root_cause" in verified["evidence_classes"]
    assert "successful_fix" in verified["evidence_classes"]
    assert verified["verified"] is True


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
    assert failed["verified"] is True

    assert temp["evidence_class"] == "risky_temporary_mitigation"
    assert "temporary_or_manual_mitigation" in temp["risk_flags"]
    assert temp["requires_engineer_approval"] is True
    assert out["evidence_summary"]["risky_temporary_mitigation_count"] == 1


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
