from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ISO = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(ISO)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


class IncidentStore:
    """Small JSON-backed store for incidents and organizational knowledge records.

    Hindsight Cloud remains the source of truth for memory retrieval/learning.
    This local store preserves records for UI/history/analytics and provenance.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        if not self.path.exists():
            self._write(self._empty())

    def _empty(self) -> dict[str, Any]:
        return {
            "incidents": [],
            "knowledge": [],
            "meetings": [],
            "projects": [],
            "project_updates": [],
        }

    def _read(self) -> dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                return self._empty()
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                backup = self.path.with_suffix(".corrupt.json")
                self.path.replace(backup)
                data = self._empty()
                self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                return data
            # backward-compatible normalization
            base = self._empty()
            if isinstance(data, dict):
                base.update({k: v for k, v in data.items() if k in base})
                # preserve any unknown top-level keys
                for k, v in data.items():
                    if k not in base:
                        base[k] = v
            for k in ["incidents", "knowledge", "meetings", "projects", "project_updates"]:
                if not isinstance(base.get(k), list):
                    base[k] = []
            return base

    def _write(self, data: dict[str, Any]) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)

    # ---------- Incidents (existing) ----------
    def list_incidents(self) -> list[dict[str, Any]]:
        data = self._read()
        incidents = data.get("incidents", [])
        return sorted(incidents, key=lambda x: x.get("created_at", ""), reverse=True)

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        for inc in self._read().get("incidents", []):
            if inc.get("incident_id") == incident_id:
                return inc
        return None

    def create_incident(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        incident = {
            "incident_id": _new_id("INC"),
            "created_at": now,
            "updated_at": now,
            "status": "open",
            "synthetic": bool(payload.get("synthetic", False)),
            **payload,
            "investigations": [],
            "feedback": [],
        }
        if "source" in payload and payload.get("source"):
            incident["source"] = payload["source"]
        if "demo_key" in payload and payload.get("demo_key"):
            incident["demo_key"] = payload["demo_key"]
        data = self._read()
        data.setdefault("incidents", []).append(incident)
        self._write(data)
        return incident

    def find_incident_by_demo_key(self, demo_key: str) -> dict[str, Any] | None:
        if not demo_key:
            return None
        for inc in self._read().get("incidents", []):
            if inc.get("demo_key") == demo_key and inc.get("source") == "demo_seed":
                return inc
        return None

    def add_investigation(self, incident_id: str, investigation: dict[str, Any]) -> dict[str, Any] | None:
        data = self._read()
        for inc in data.get("incidents", []):
            if inc.get("incident_id") == incident_id:
                investigation = {"investigation_id": _new_id("INV"), "created_at": utc_now(), **investigation}
                inc.setdefault("investigations", []).append(investigation)
                inc["updated_at"] = utc_now()
                self._write(data)
                return investigation
        return None

    def add_feedback(self, incident_id: str, feedback: dict[str, Any]) -> dict[str, Any] | None:
        data = self._read()
        for inc in data.get("incidents", []):
            if inc.get("incident_id") == incident_id:
                record = {"feedback_id": _new_id("FB"), "created_at": utc_now(), **feedback}
                inc.setdefault("feedback", []).append(record)
                inc["updated_at"] = utc_now()
                if feedback.get("outcome") == "worked":
                    inc["status"] = "resolved"
                    inc["resolved_at"] = utc_now()
                    inc["verified_root_cause"] = feedback.get("root_cause") or inc.get("verified_root_cause")
                    inc["verified_fix"] = feedback.get("fix_applied") or inc.get("verified_fix")
                elif feedback.get("outcome") == "failed":
                    inc["status"] = "open"
                self._write(data)
                return record
        return None

    def analytics(self) -> dict[str, Any]:
        incidents = self.list_incidents()
        total = len(incidents)
        resolved = sum(1 for i in incidents if i.get("status") == "resolved")
        synthetic = sum(1 for i in incidents if i.get("synthetic"))
        services: dict[str, int] = {}
        severities: dict[str, int] = {}
        root_causes: dict[str, int] = {}
        fix_outcomes = {"worked": 0, "failed": 0, "partial": 0}
        for inc in incidents:
            services[inc.get("affected_service", "unknown")] = services.get(inc.get("affected_service", "unknown"), 0) + 1
            severities[inc.get("severity", "unknown")] = severities.get(inc.get("severity", "unknown"), 0) + 1
            rc = inc.get("verified_root_cause")
            if rc:
                key = rc.strip().lower()
                root_causes[key] = root_causes.get(key, 0) + 1
            for fb in inc.get("feedback", []):
                outcome = fb.get("outcome")
                if outcome in fix_outcomes:
                    fix_outcomes[outcome] += 1
        top_root_causes = sorted(
            [{"root_cause": k, "count": v} for k, v in root_causes.items()],
            key=lambda x: x["count"],
            reverse=True,
        )[:10]
        return {
            "total_incidents": total,
            "resolved_incidents": resolved,
            "open_incidents": total - resolved,
            "synthetic_incidents": synthetic,
            "by_service": services,
            "by_severity": severities,
            "top_recurring_root_causes": top_root_causes,
            "fix_outcomes": fix_outcomes,
        }

    # ---------- Knowledge ----------
    def list_knowledge(self) -> list[dict[str, Any]]:
        items = self._read().get("knowledge", [])
        return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)

    def get_knowledge(self, knowledge_id: str) -> dict[str, Any] | None:
        for item in self._read().get("knowledge", []):
            if item.get("knowledge_id") == knowledge_id:
                return item
        return None

    def find_knowledge_by_dedupe(self, *, title: str, source: str, content: str) -> dict[str, Any] | None:
        t = (title or "").strip().lower()
        s = (source or "").strip().lower()
        c = (content or "").strip().lower()
        for item in self._read().get("knowledge", []):
            if (item.get("title", "").strip().lower() == t and
                    item.get("source", "").strip().lower() == s and
                    item.get("content", "").strip().lower() == c):
                return item
        return None

    def create_knowledge(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        rec = {
            "knowledge_id": _new_id("KNOW"),
            "created_at": now,
            "updated_at": now,
            "record_type": "knowledge",
            "title": payload.get("title", ""),
            "content": payload.get("content", ""),
            "category": payload.get("category", "other"),
            "source": payload.get("source", ""),
            "tags": payload.get("tags") or [],
            "synthetic": bool(payload.get("synthetic", False)),
            "provenance": {
                "source": payload.get("source", ""),
                "category": payload.get("category", "other"),
                "captured_at": now,
                "record_type": "knowledge",
            },
        }
        data = self._read()
        data.setdefault("knowledge", []).append(rec)
        self._write(data)
        return rec

    # ---------- Meetings ----------
    def list_meetings(self) -> list[dict[str, Any]]:
        items = self._read().get("meetings", [])
        return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)

    def get_meeting(self, meeting_id: str) -> dict[str, Any] | None:
        for item in self._read().get("meetings", []):
            if item.get("meeting_id") == meeting_id:
                return item
        return None

    def create_meeting(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        rec = {
            "meeting_id": _new_id("MTG"),
            "created_at": now,
            "updated_at": now,
            "record_type": "meeting",
            "title": payload.get("title", ""),
            "meeting_date": payload.get("meeting_date") or "",
            "participants": payload.get("participants") or [],
            "notes": payload.get("notes", ""),
            "project_id": payload.get("project_id"),
            "source": payload.get("source", "manual_entry"),
            "synthetic": bool(payload.get("synthetic", False)),
            "analysis": None,
            "provenance": {
                "source": payload.get("source", "manual_entry"),
                "captured_at": now,
                "record_type": "meeting_notes",
            },
        }
        data = self._read()
        data.setdefault("meetings", []).append(rec)
        self._write(data)
        return rec

    def save_meeting_analysis(self, meeting_id: str, analysis: dict[str, Any]) -> dict[str, Any] | None:
        data = self._read()
        for item in data.get("meetings", []):
            if item.get("meeting_id") == meeting_id:
                item["analysis"] = analysis
                item["updated_at"] = utc_now()
                self._write(data)
                return item
        return None

    # ---------- Projects ----------
    def list_projects(self) -> list[dict[str, Any]]:
        items = self._read().get("projects", [])
        return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        for item in self._read().get("projects", []):
            if item.get("project_id") == project_id:
                return item
        return None

    def create_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        rec = {
            "project_id": _new_id("PRJ"),
            "created_at": now,
            "updated_at": now,
            "record_type": "project",
            "name": payload.get("name", ""),
            "description": payload.get("description", ""),
            "owner": payload.get("owner", ""),
            "status": payload.get("status", "active"),
            "synthetic": bool(payload.get("synthetic", False)),
        }
        data = self._read()
        data.setdefault("projects", []).append(rec)
        self._write(data)
        return rec

    def list_project_updates(self, project_id: str | None = None) -> list[dict[str, Any]]:
        items = self._read().get("project_updates", [])
        if project_id:
            items = [i for i in items if i.get("project_id") == project_id]
        return sorted(items, key=lambda x: x.get("created_at", ""), reverse=True)

    def add_project_update(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        data = self._read()
        project = None
        for p in data.get("projects", []):
            if p.get("project_id") == project_id:
                project = p
                break
        if not project:
            return None
        now = utc_now()
        rec = {
            "update_id": _new_id("PUP"),
            "project_id": project_id,
            "created_at": now,
            "record_type": "project_update",
            "kind": payload.get("kind", "note"),
            "title": payload.get("title", ""),
            "content": payload.get("content", ""),
            "source": payload.get("source", "manual_entry"),
            "synthetic": bool(payload.get("synthetic", False)),
            "provenance": {
                "source": payload.get("source", "manual_entry"),
                "captured_at": now,
                "project_id": project_id,
                "record_type": "project_update",
            },
        }
        data.setdefault("project_updates", []).append(rec)
        project["updated_at"] = now
        if payload.get("kind") == "status_update" and payload.get("content"):
            # keep project status as-is unless content contains a known status marker? no guessing
            pass
        if payload.get("kind") == "blocker":
            project["status"] = "blocked"
        self._write(data)
        return rec

    # ---------- Summary for UI ----------
    def platform_summary(self) -> dict[str, Any]:
        data = self._read()
        incidents = data.get("incidents", [])
        unresolved_actions = []
        for m in data.get("meetings", []):
            analysis = m.get("analysis") or {}
            for a in analysis.get("action_items", []) or []:
                if isinstance(a, dict):
                    status = str(a.get("status") or "open").lower()
                    if status not in {"done", "completed", "closed"}:
                        unresolved_actions.append({
                            "source_type": "meeting",
                            "source_id": m.get("meeting_id"),
                            "title": a.get("action") or a.get("title") or "Action item",
                            "owner": a.get("owner") or "",
                            "due_date": a.get("due_date") or "",
                        })
        blocked_projects = [p for p in data.get("projects", []) if p.get("status") == "blocked"]
        return {
            "incidents": len(incidents),
            "knowledge": len(data.get("knowledge", [])),
            "meetings": len(data.get("meetings", [])),
            "projects": len(data.get("projects", [])),
            "project_updates": len(data.get("project_updates", [])),
            "blocked_projects": len(blocked_projects),
            "unresolved_actions": len(unresolved_actions),
        }
