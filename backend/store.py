from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .db import (
    check_integrity,
    connect_sqlite,
    init_schema,
    insert_feedback_record,
    insert_incident_record,
    insert_investigation_record,
    insert_knowledge_record,
    insert_meeting_record,
    insert_project_record,
    insert_project_update_record,
    json_dumps,
    resolve_db_path,
    row_to_feedback,
    row_to_incident,
    row_to_knowledge,
    row_to_meeting,
    row_to_project,
    row_to_project_update,
    transaction,
)
from .memory import classify_verification_scope, normalize_synthetic_flag
from .migrate import migrate_json_to_sqlite, verify_migration

ISO = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime(ISO)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


class IncidentStore:
    """SQLite-backed store for incidents and organizational knowledge records.

    Hindsight Cloud remains the source of truth for memory retrieval/learning.
    This local store preserves records for UI/history/analytics and provenance.
    """

    def __init__(self, path: str):
        self.source_path = Path(path)
        self.path = resolve_db_path(path)
        mark_legacy_migration = self._prepare_legacy_json_store()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._session() as conn:
            init_schema(conn)
        if mark_legacy_migration:
            with self._session(write=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('migrated_from', ?)",
                    (str(self.source_path.resolve()),),
                )

    def _prepare_legacy_json_store(self) -> bool:
        if self.source_path.suffix.lower() != ".json" or not self.source_path.is_file():
            return False

        source = self.source_path.resolve()
        if not self.path.exists():
            try:
                migrate_json_to_sqlite(source, self.path)
            except Exception as exc:
                raise RuntimeError(
                    f"Legacy JSON store '{source}' could not be migrated to '{self.path}'. "
                    "Both files were preserved; resolve the migration before starting CIPHER."
                ) from exc
            return False

        conn = connect_sqlite(self.path)
        try:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "schema_meta" in tables:
                marker = conn.execute(
                    "SELECT value FROM schema_meta WHERE key = 'migrated_from'"
                ).fetchone()
                if marker is not None:
                    if Path(marker["value"]).resolve() == source:
                        return False
                    raise RuntimeError(
                        f"SQLite store '{self.path}' records a different legacy source; "
                        f"refusing to ignore '{source}'."
                    )
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(
                f"SQLite store '{self.path}' could not be checked against legacy JSON "
                f"'{source}'; refusing to start without risking hidden history."
            ) from exc
        finally:
            conn.close()

        try:
            verify_migration(source, self.path)
        except Exception as exc:
            raise RuntimeError(
                f"Legacy JSON store '{source}' exists, but SQLite store '{self.path}' "
                "is not verified against it. Refusing to start to avoid hiding incident history; "
                "preserve both files and resolve the migration."
            ) from exc
        return True

    @contextmanager
    def _session(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = connect_sqlite(self.path)
            try:
                if write:
                    with transaction(conn, immediate=True):
                        yield conn
                else:
                    yield conn
            finally:
                conn.close()

    def integrity_check(self) -> dict[str, Any]:
        with self._session() as conn:
            return check_integrity(conn)

    # ---------- Incidents (existing) ----------
    def list_incidents(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            inc_rows = conn.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC"
            ).fetchall()
            if not inc_rows:
                return []

            inv_by_inc: dict[str, list[dict[str, Any]]] = {}
            for r in conn.execute(
                "SELECT incident_id, payload_json FROM investigations ORDER BY incident_id, seq ASC"
            ).fetchall():
                inv_by_inc.setdefault(r["incident_id"], []).append(json.loads(r["payload_json"]))

            fb_by_inc: dict[str, list[dict[str, Any]]] = {}
            for r in conn.execute(
                "SELECT * FROM feedback ORDER BY incident_id, seq ASC"
            ).fetchall():
                fb_by_inc.setdefault(r["incident_id"], []).append(row_to_feedback(r))

            return [
                row_to_incident(
                    row,
                    inv_by_inc.get(row["incident_id"], []),
                    fb_by_inc.get(row["incident_id"], []),
                )
                for row in inc_rows
            ]

    def list_incidents_compact(self) -> list[dict[str, Any]]:
        """Return incidents with lightweight investigation metadata (omitting large traces)."""
        with self._session() as conn:
            inc_rows = conn.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC"
            ).fetchall()
            if not inc_rows:
                return []

            inv_by_inc: dict[str, list[dict[str, Any]]] = {}
            for r in conn.execute(
                """
                SELECT incident_id, investigation_id, created_at, kind, status, memory_enabled
                FROM investigations
                ORDER BY incident_id, seq ASC
                """
            ).fetchall():
                inv_by_inc.setdefault(r["incident_id"], []).append({
                    "investigation_id": r["investigation_id"],
                    "created_at": r["created_at"],
                    "kind": r["kind"],
                    "status": r["status"],
                    "memory_enabled": None if r["memory_enabled"] is None else bool(r["memory_enabled"]),
                })

            fb_by_inc: dict[str, list[dict[str, Any]]] = {}
            for r in conn.execute(
                "SELECT * FROM feedback ORDER BY incident_id, seq ASC"
            ).fetchall():
                fb_by_inc.setdefault(r["incident_id"], []).append(row_to_feedback(r))

            return [
                row_to_incident(
                    row,
                    inv_by_inc.get(row["incident_id"], []),
                    fb_by_inc.get(row["incident_id"], []),
                )
                for row in inc_rows
            ]

    def _get_incident_with_conn(self, conn: sqlite3.Connection, incident_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM incidents WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        if row is None:
            return None
        inv_rows = conn.execute(
            "SELECT payload_json FROM investigations WHERE incident_id = ? ORDER BY seq ASC",
            (incident_id,),
        ).fetchall()
        fb_rows = conn.execute(
            "SELECT * FROM feedback WHERE incident_id = ? ORDER BY seq ASC",
            (incident_id,),
        ).fetchall()
        investigations = [json.loads(r["payload_json"]) for r in inv_rows]
        feedback = [row_to_feedback(r) for r in fb_rows]
        return row_to_incident(row, investigations, feedback)

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._session() as conn:
            return self._get_incident_with_conn(conn, incident_id)

    def create_incident(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        payload = dict(payload)
        raw_synthetic = payload.get("synthetic")
        synthetic = normalize_synthetic_flag(raw_synthetic)
        if raw_synthetic is not None and synthetic is None:
            raise ValueError("synthetic must be true, false, or omitted.")
        reported_claims = {}
        for field, reported_field in (
            ("verified_root_cause", "reported_root_cause_verification_claim"),
            ("verified_fix", "reported_fix_verification_claim"),
        ):
            value = payload.pop(field, None)
            if isinstance(value, str) and value.strip():
                reported_claims[reported_field] = value.strip()
        incident = {
            "incident_id": _new_id("INC"),
            "created_at": now,
            "updated_at": now,
            "status": "open",
            "synthetic": bool(synthetic),
            "synthetic_provenance_known": False,
            **payload,
            **reported_claims,
            "investigations": [],
            "feedback": [],
        }
        incident["synthetic"] = bool(synthetic)
        incident["synthetic_provenance_known"] = False
        incident["verification_classification"] = classify_verification_scope(incident)
        if "source" in payload and payload.get("source"):
            incident["source"] = payload["source"]
        if "demo_key" in payload and payload.get("demo_key"):
            incident["demo_key"] = payload["demo_key"]

        with self._session(write=True) as conn:
            insert_incident_record(conn, incident)
        return incident

    def find_incident_by_demo_key(self, demo_key: str) -> dict[str, Any] | None:
        if not demo_key:
            return None
        with self._session() as conn:
            row = conn.execute(
                "SELECT incident_id FROM incidents WHERE demo_key = ? AND source = 'demo_seed' LIMIT 1",
                (demo_key,),
            ).fetchone()
            if row is None:
                return None
            return self._get_incident_with_conn(conn, row["incident_id"])

    def add_investigation(self, incident_id: str, investigation: dict[str, Any]) -> dict[str, Any] | None:
        with self._session(write=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM incidents WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()
            if exists is None:
                return None

            seq = conn.execute(
                "SELECT COALESCE(MAX(seq) + 1, 0) FROM investigations WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()[0]
            record = {"investigation_id": _new_id("INV"), "created_at": utc_now(), **investigation}
            insert_investigation_record(conn, incident_id, record, seq=seq)
            conn.execute(
                "UPDATE incidents SET updated_at = ? WHERE incident_id = ?",
                (utc_now(), incident_id),
            )
            return record

    def add_feedback(self, incident_id: str, feedback: dict[str, Any]) -> dict[str, Any] | None:
        feedback = dict(feedback)
        for field, reported_field in (
            ("verified_root_cause", "reported_root_cause_verification_claim"),
            ("verified_fix", "reported_fix_verification_claim"),
        ):
            value = feedback.get(field)
            if isinstance(value, str) and value.strip():
                feedback[reported_field] = value.strip()
            feedback.pop(field, None)
        for field in (
            "verification_classification",
            "verification_authority",
            "verification_attestation",
            "synthetic",
            "synthetic_provenance_known",
            "verified",
            "evidence_class",
            "evidence_classes",
        ):
            feedback.pop(field, None)

        with self._session(write=True) as conn:
            inc_row = conn.execute(
                """
                SELECT synthetic
                FROM incidents WHERE incident_id = ?
                """,
                (incident_id,),
            ).fetchone()
            if inc_row is None:
                return None

            seq = conn.execute(
                "SELECT COALESCE(MAX(seq) + 1, 0) FROM feedback WHERE incident_id = ?",
                (incident_id,),
            ).fetchone()[0]
            now = utc_now()
            record = {
                "feedback_id": _new_id("FB"),
                "created_at": now,
                **feedback,
                "synthetic": bool(inc_row["synthetic"]),
                "synthetic_provenance_known": False,
                "verification_classification": "unverified_observation",
            }
            insert_feedback_record(conn, incident_id, record, seq=seq)

            outcome = feedback.get("outcome")
            if outcome == "failed":
                conn.execute(
                    """
                    UPDATE incidents SET updated_at = ?, status = 'open'
                    WHERE incident_id = ?
                    """,
                    (now, incident_id),
                )
            else:
                conn.execute(
                    "UPDATE incidents SET updated_at = ? WHERE incident_id = ?",
                    (now, incident_id),
                )
            return record

    def analytics(self) -> dict[str, Any]:
        with self._session() as conn:
            fb_rows = conn.execute(
                "SELECT outcome, COUNT(*) AS cnt FROM feedback GROUP BY outcome"
            ).fetchall()

        inc_rows = self.list_incidents()
        total = len(inc_rows)
        resolved = sum(1 for r in inc_rows if r["status"] == "resolved")
        synthetic = sum(1 for r in inc_rows if r["synthetic"])
        services: dict[str, int] = {}
        severities: dict[str, int] = {}
        root_causes: dict[str, int] = {}
        fix_outcomes = {"worked": 0, "failed": 0, "partial": 0}

        total_investigations = 0
        memory_enabled_runs = 0
        feedback_recorded = 0
        resolution_durations_sec: list[float] = []

        for r in inc_rows:
            svc = r["affected_service"] if r["affected_service"] is not None else "unknown"
            sev = r["severity"] if r["severity"] is not None else "unknown"
            services[svc] = services.get(svc, 0) + 1
            severities[sev] = severities.get(sev, 0) + 1
            rc = r.get("verified_root_cause")
            if rc:
                key = rc.strip().lower()
                root_causes[key] = root_causes.get(key, 0) + 1
            invs = r.get("investigations") or []
            total_investigations += len(invs)
            for inv in invs:
                if inv.get("use_memory") is True or inv.get("memory_evidence"):
                    memory_enabled_runs += 1
            feedback_recorded += len(r.get("feedback") or [])
            if r["status"] == "resolved":
                end_ts = r.get("resolved_at") or r.get("updated_at")
                start_ts = r.get("created_at")
                if end_ts and start_ts:
                    try:
                        from datetime import datetime
                        dt_start = datetime.fromisoformat(str(start_ts).replace("Z", "+00:00"))
                        dt_end = datetime.fromisoformat(str(end_ts).replace("Z", "+00:00"))
                        diff = max(0.0, (dt_end - dt_start).total_seconds())
                        resolution_durations_sec.append(diff)
                    except ValueError:
                        pass

        for r in fb_rows:
            outcome = r["outcome"]
            if outcome in fix_outcomes:
                fix_outcomes[outcome] += int(r["cnt"])

        top_root_causes = sorted(
            [{"root_cause": k, "count": v} for k, v in root_causes.items()],
            key=lambda x: x["count"],
            reverse=True,
        )[:10]
        avg_resolution_seconds = (
            round(sum(resolution_durations_sec) / len(resolution_durations_sec), 1)
            if resolution_durations_sec
            else None
        )
        return {
            "total_incidents": total,
            "resolved_incidents": resolved,
            "open_incidents": total - resolved,
            "synthetic_incidents": synthetic,
            "by_service": services,
            "by_severity": severities,
            "top_recurring_root_causes": top_root_causes,
            "fix_outcomes": fix_outcomes,
            "avg_resolution_seconds": avg_resolution_seconds,
            "learning_metrics": {
                "total_investigations": total_investigations,
                "memory_enabled_runs": memory_enabled_runs,
                "feedback_recorded": feedback_recorded,
                "resolution_rate_pct": round((resolved / total) * 100) if total else 0,
            },
        }

    # ---------- Knowledge ----------
    def list_knowledge(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM knowledge ORDER BY created_at DESC").fetchall()
            return [row_to_knowledge(r) for r in rows]

    def get_knowledge(self, knowledge_id: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge WHERE knowledge_id = ?",
                (knowledge_id,),
            ).fetchone()
            return row_to_knowledge(row) if row is not None else None

    def find_knowledge_by_dedupe(self, *, title: str, source: str, content: str) -> dict[str, Any] | None:
        t = (title or "").strip().lower()
        s = (source or "").strip().lower()
        c = (content or "").strip().lower()
        with self._session() as conn:
            row = conn.execute(
                """
                SELECT * FROM knowledge
                WHERE title_norm = ? AND source_norm = ? AND content_norm = ?
                LIMIT 1
                """,
                (t, s, c),
            ).fetchone()
            return row_to_knowledge(row) if row is not None else None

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
        with self._session(write=True) as conn:
            insert_knowledge_record(conn, rec)
        return rec

    # ---------- Meetings ----------
    def list_meetings(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM meetings ORDER BY created_at DESC").fetchall()
            return [row_to_meeting(r) for r in rows]

    def get_meeting(self, meeting_id: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM meetings WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            return row_to_meeting(row) if row is not None else None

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
        with self._session(write=True) as conn:
            insert_meeting_record(conn, rec)
        return rec

    def save_meeting_analysis(self, meeting_id: str, analysis: dict[str, Any]) -> dict[str, Any] | None:
        with self._session(write=True) as conn:
            cur = conn.execute(
                "UPDATE meetings SET analysis_json = ?, updated_at = ? WHERE meeting_id = ?",
                (json_dumps(analysis) if analysis is not None else None, utc_now(), meeting_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM meetings WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            return row_to_meeting(row) if row is not None else None

    # ---------- Projects ----------
    def list_projects(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
            return [row_to_project(r) for r in rows]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            return row_to_project(row) if row is not None else None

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
        with self._session(write=True) as conn:
            insert_project_record(conn, rec)
        return rec

    def list_project_updates(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._session() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM project_updates WHERE project_id = ? ORDER BY created_at DESC",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM project_updates ORDER BY created_at DESC"
                ).fetchall()
            return [row_to_project_update(r) for r in rows]

    def add_project_update(self, project_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        with self._session(write=True) as conn:
            proj = conn.execute(
                "SELECT project_id FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if proj is None:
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
            insert_project_update_record(conn, rec)

            if payload.get("kind") == "blocker":
                conn.execute(
                    "UPDATE projects SET updated_at = ?, status = 'blocked' WHERE project_id = ?",
                    (now, project_id),
                )
            else:
                conn.execute(
                    "UPDATE projects SET updated_at = ? WHERE project_id = ?",
                    (now, project_id),
                )
            return rec

    # ---------- Summary for UI ----------
    def platform_summary(self) -> dict[str, Any]:
        with self._session() as conn:
            incidents_count = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
            knowledge_count = conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0]
            meetings_count = conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
            projects_count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            updates_count = conn.execute("SELECT COUNT(*) FROM project_updates").fetchone()[0]
            blocked_count = conn.execute(
                "SELECT COUNT(*) FROM projects WHERE status = 'blocked'"
            ).fetchone()[0]
            meeting_analyses = conn.execute(
                "SELECT analysis_json FROM meetings WHERE analysis_json IS NOT NULL"
            ).fetchall()

        unresolved_count = 0
        for row in meeting_analyses:
            analysis = json.loads(row["analysis_json"]) or {}
            for a in analysis.get("action_items", []) or []:
                if isinstance(a, dict):
                    status = str(a.get("status") or "open").lower()
                    if status not in {"done", "completed", "closed"}:
                        unresolved_count += 1

        return {
            "incidents": incidents_count,
            "knowledge": knowledge_count,
            "meetings": meetings_count,
            "projects": projects_count,
            "project_updates": updates_count,
            "blocked_projects": blocked_count,
            "unresolved_actions": unresolved_count,
        }
