from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator

Severity = Literal["critical", "high", "medium", "low"]
Outcome = Literal["worked", "failed", "partial"]


class IncidentCreate(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=10, max_length=8000)
    affected_service: str = Field(..., min_length=2, max_length=120)
    severity: Severity
    error_logs: str = Field("", max_length=20000)
    synthetic: bool = False

    @field_validator("title", "description", "affected_service", "error_logs")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class InvestigationRequest(BaseModel):
    use_memory: bool = True
    budget: Literal["low", "mid", "high"] = "mid"
    max_tokens: int = Field(2048, ge=256, le=8192)


class FeedbackCreate(BaseModel):
    outcome: Outcome
    root_cause: str = Field(..., min_length=3, max_length=2000)
    fix_applied: str = Field(..., min_length=3, max_length=4000)
    investigation_steps: str = Field("", max_length=8000)
    notes: str = Field("", max_length=8000)
    investigation_id: Optional[str] = None

    @field_validator("root_cause", "fix_applied", "investigation_steps", "notes")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class Incident(BaseModel):
    incident_id: str
    created_at: str
    updated_at: str
    status: str
    synthetic: bool = False
    title: str
    description: str
    affected_service: str
    severity: Severity
    error_logs: str = ""
    investigations: list[dict[str, Any]] = []
    feedback: list[dict[str, Any]] = []
    resolved_at: Optional[str] = None
    verified_root_cause: Optional[str] = None
    verified_fix: Optional[str] = None


class KnowledgeCreate(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    content: str = Field(..., min_length=10, max_length=20000)
    category: Literal["decision", "policy", "runbook", "architecture", "lesson", "other"] = "other"
    source: str = Field(..., min_length=2, max_length=200)
    tags: list[str] = Field(default_factory=list)
    synthetic: bool = False

    @field_validator("title", "content", "source")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, v: list[str]) -> list[str]:
        out = []
        for t in v or []:
            t = str(t).strip()
            if t and t not in out:
                out.append(t[:40])
        return out[:20]


class KnowledgeAskRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=4000)
    budget: Literal["low", "mid", "high"] = "mid"
    max_tokens: int = Field(2048, ge=256, le=8192)

    @field_validator("question")
    @classmethod
    def strip_q(cls, v: str) -> str:
        return v.strip()


class MeetingCreate(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    meeting_date: str = Field("", max_length=40)
    participants: list[str] = Field(default_factory=list)
    notes: str = Field(..., min_length=10, max_length=30000)
    project_id: Optional[str] = None
    source: str = Field("manual_entry", min_length=2, max_length=200)
    synthetic: bool = False

    @field_validator("title", "notes", "source", "meeting_date")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v

    @field_validator("participants")
    @classmethod
    def clean_participants(cls, v: list[str]) -> list[str]:
        return [str(p).strip() for p in (v or []) if str(p).strip()][:50]


class MeetingAnalyzeRequest(BaseModel):
    retain: bool = True


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    description: str = Field("", max_length=8000)
    owner: str = Field("", max_length=120)
    status: Literal["planned", "active", "blocked", "completed"] = "active"
    synthetic: bool = False

    @field_validator("name", "description", "owner")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class ProjectUpdateCreate(BaseModel):
    kind: Literal["milestone", "decision", "blocker", "status_update", "note"] = "note"
    title: str = Field(..., min_length=3, max_length=200)
    content: str = Field(..., min_length=3, max_length=8000)
    source: str = Field("manual_entry", min_length=2, max_length=200)
    synthetic: bool = False

    @field_validator("title", "content", "source")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class ProjectAskRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=4000)
    budget: Literal["low", "mid", "high"] = "mid"
    max_tokens: int = Field(2048, ge=256, le=8192)

    @field_validator("question")
    @classmethod
    def strip_q(cls, v: str) -> str:
        return v.strip()
