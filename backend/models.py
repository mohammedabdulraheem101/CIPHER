from __future__ import annotations

import re
import textwrap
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
    synthetic: Optional[bool] = None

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
    verified_root_cause: Optional[str] = Field(
        None,
        max_length=2000,
        description="Untrusted verification claim; stored as a report, never as an attestation.",
    )
    verified_fix: Optional[str] = Field(
        None,
        max_length=4000,
        description="Untrusted verification claim; stored as a report, never as an attestation.",
    )
    investigation_steps: str = Field("", max_length=8000)
    notes: str = Field("", max_length=8000)
    investigation_id: Optional[str] = None

    @field_validator("root_cause", "fix_applied", "investigation_steps", "notes")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v

    @field_validator("verified_root_cause", "verified_fix")
    @classmethod
    def strip_optional_verification(cls, v: Optional[str]) -> Optional[str]:
        value = v.strip() if isinstance(v, str) else v
        return value or None

class Incident(BaseModel):
    incident_id: str
    created_at: str
    updated_at: str
    status: str
    synthetic: bool = False
    synthetic_provenance_known: bool = False
    title: str
    description: str
    affected_service: str
    severity: Severity
    error_logs: str = ""
    investigations: list[dict[str, Any]] = []
    feedback: list[dict[str, Any]] = []
    resolved_at: Optional[str] = None
    reported_root_cause_claim: Optional[str] = None
    reported_fix_applied_claim: Optional[str] = None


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


class AgentRunRequest(BaseModel):
    max_steps: int = Field(5, ge=1, le=8)


ASSISTANT_HISTORY_MESSAGE_MAX_CHARS = 4000
_IMPORTANT_HISTORY_TEXT = re.compile(
    r"\b(root cause|conclusion|summary|recommendation|recommended|fix|evidence|"
    r"verified|failed|worked|uncertain|confidence|next steps?|action item)\b",
    re.IGNORECASE,
)
_HISTORY_RECORD_ID = re.compile(r"\b(?:INC|INV|KNOW|MTG|PRJ)-[A-Z0-9-]+\b", re.IGNORECASE)


def normalize_assistant_history_content(content: str) -> str:
    """Keep history fields within the API limit while retaining useful excerpts."""
    text = content.strip()
    if len(text) <= ASSISTANT_HISTORY_MESSAGE_MAX_CHARS:
        return text

    segments: list[str] = []
    for block in re.split(r"(?:\r?\n)+|(?<=[.!?])\s+", text):
        block = block.strip()
        if not block:
            continue
        segments.extend(textwrap.wrap(
            block,
            width=700,
            break_long_words=True,
            break_on_hyphens=False,
        ) or [block])

    if not segments:
        return text[:ASSISTANT_HISTORY_MESSAGE_MAX_CHARS]

    def score(segment: str) -> int:
        return (
            4 * len(_IMPORTANT_HISTORY_TEXT.findall(segment))
            + 8 * len(_HISTORY_RECORD_ID.findall(segment))
        )

    ranked = sorted(range(len(segments)), key=lambda index: (-score(segments[index]), -index))
    selected = {0, len(segments) - 1}
    selected.update(index for index in ranked if score(segments[index]) > 0)
    header = "[Earlier message shortened; literal excerpts retained]\n"
    budget = ASSISTANT_HISTORY_MESSAGE_MAX_CHARS - len(header)
    excerpts: list[str] = []

    for index in sorted(selected):
        excerpt = segments[index]
        used = sum(len(part) for part in excerpts) + max(0, len(excerpts) - 1)
        available = budget - used - (1 if excerpts else 0)
        if available <= 0:
            break
        if len(excerpt) > available:
            if available <= 6:
                excerpt = excerpt[:available]
            else:
                side = (available - 5) // 2
                excerpt = f"{excerpt[:side]} ... {excerpt[-side:]}"
        excerpts.append(excerpt)
        if sum(len(part) for part in excerpts) + max(0, len(excerpts) - 1) >= budget:
            break

    return header + "\n".join(excerpts)


class AssistantChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=ASSISTANT_HISTORY_MESSAGE_MAX_CHARS)

    @field_validator("content", mode="before")
    @classmethod
    def normalize_content(cls, value: Any) -> Any:
        if isinstance(value, str):
            return normalize_assistant_history_content(value)
        return value


class AssistantChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[AssistantChatTurn] = Field(default_factory=list, max_length=20)
    incident_id: Optional[str] = Field(None, max_length=64)

    @field_validator("message")
    @classmethod
    def strip_message(cls, v: str) -> str:
        return v.strip()
