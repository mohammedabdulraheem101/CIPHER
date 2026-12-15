"""Tests for Groq reasoning sanitizer (no network)."""
from backend.llm import _sanitize_recommendation


def test_sanitize_filters_unknown_incident_ids():
    rec = {
        "summary": "test",
        "likely_root_causes": [
            {"cause": "c", "confidence": "high", "evidence": "e", "based_on_incident_ids": ["INC-REAL", "INC-FAKE"]}
        ],
        "recommended_investigation_steps": [{"step": "s", "rationale": "r", "priority": 1}],
        "recommended_fixes": [
            {"fix": "f", "rationale": "r", "risk": "low", "based_on_incident_ids": ["INC-FAKE"], "evidence_type": "historical_verified"}
        ],
        "similar_incident_ids": ["INC-REAL", "INC-FAKE"],
        "confidence": "high",
        "confidence_reason": "ok",
        "memory_used": True,
        "evidence_gaps": [],
        "warnings": [],
    }
    memories = [{"incident_id": "INC-REAL", "text": "x"}]
    out = _sanitize_recommendation(rec, recalled_memories=memories, memory_enabled=True)
    assert out["similar_incident_ids"] == ["INC-REAL"]
    assert out["likely_root_causes"][0]["based_on_incident_ids"] == ["INC-REAL"]
    # fix had only fake id -> must become hypothesis with no ids
    assert out["recommended_fixes"][0]["based_on_incident_ids"] == []
    assert out["recommended_fixes"][0]["evidence_type"] == "hypothesis"


def test_sanitize_memory_disabled_forces_hypothesis():
    rec = {
        "summary": "t",
        "likely_root_causes": [{"cause": "c", "confidence": "medium", "evidence": "e", "based_on_incident_ids": ["INC-REAL"]}],
        "recommended_investigation_steps": [],
        "recommended_fixes": [{"fix": "f", "rationale": "r", "risk": "high", "based_on_incident_ids": ["INC-REAL"], "evidence_type": "historical_verified"}],
        "similar_incident_ids": ["INC-REAL"],
        "confidence": "medium",
        "confidence_reason": "",
        "memory_used": True,
        "evidence_gaps": [],
        "warnings": [],
    }
    out = _sanitize_recommendation(rec, recalled_memories=[{"incident_id": "INC-REAL"}], memory_enabled=False)
    assert out["memory_used"] is False
    assert out["similar_incident_ids"] == []
    assert out["recommended_fixes"][0]["evidence_type"] == "hypothesis"
    assert out["recommended_fixes"][0]["based_on_incident_ids"] == []
    assert any("Memory was disabled" in w for w in out["warnings"])
