from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .memory import classify_verification_scope, normalize_synthetic_flag

SCHEMA_VERSION = "2"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
    synthetic_provenance_known INTEGER NOT NULL DEFAULT 0 CHECK (synthetic_provenance_known IN (0, 1)),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    affected_service TEXT NOT NULL,
    severity TEXT NOT NULL,
    error_logs TEXT NOT NULL DEFAULT '',
    source TEXT,
    demo_key TEXT,
    resolved_at TEXT,
    verified_root_cause TEXT,
    verified_fix TEXT,
    extra_json TEXT
);

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    kind TEXT,
    status TEXT,
    memory_enabled INTEGER CHECK (memory_enabled IN (0, 1) OR memory_enabled IS NULL),
    payload_json TEXT NOT NULL,
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS feedback (
    feedback_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    fix_applied TEXT NOT NULL,
    investigation_steps TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    investigation_id TEXT,
    extra_json TEXT,
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge (
    knowledge_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    record_type TEXT NOT NULL DEFAULT 'knowledge',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    source TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
    provenance_json TEXT NOT NULL,
    title_norm TEXT NOT NULL,
    source_norm TEXT NOT NULL,
    content_norm TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meetings (
    meeting_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    record_type TEXT NOT NULL DEFAULT 'meeting',
    title TEXT NOT NULL,
    meeting_date TEXT NOT NULL DEFAULT '',
    participants_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    project_id TEXT,
    source TEXT NOT NULL DEFAULT 'manual_entry',
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
    analysis_json TEXT,
    provenance_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    record_type TEXT NOT NULL DEFAULT 'project',
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1))
);

CREATE TABLE IF NOT EXISTS project_updates (
    update_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    record_type TEXT NOT NULL DEFAULT 'project_update',
    kind TEXT NOT NULL DEFAULT 'note',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual_entry',
    synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
    provenance_json TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(project_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_incidents_created_at ON incidents(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_affected_service ON incidents(affected_service);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);
CREATE INDEX IF NOT EXISTS idx_incidents_demo_key_source ON incidents(demo_key, source);

CREATE INDEX IF NOT EXISTS idx_investigations_incident_seq ON investigations(incident_id, seq);
CREATE INDEX IF NOT EXISTS idx_investigations_created_at ON investigations(created_at DESC);

CREATE INDEX IF NOT EXISTS idx_feedback_incident_seq ON feedback(incident_id, seq);
CREATE INDEX IF NOT EXISTS idx_feedback_outcome ON feedback(outcome);

CREATE INDEX IF NOT EXISTS idx_knowledge_created_at ON knowledge(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_knowledge_dedupe ON knowledge(title_norm, source_norm);

CREATE INDEX IF NOT EXISTS idx_meetings_created_at ON meetings(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_meetings_project_id ON meetings(project_id);

CREATE INDEX IF NOT EXISTS idx_projects_created_at ON projects(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);

CREATE INDEX IF NOT EXISTS idx_project_updates_project_created ON project_updates(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_project_updates_created_at ON project_updates(created_at DESC);
"""

_INCIDENT_CORE_KEYS = frozenset({
    "incident_id",
    "created_at",
    "updated_at",
    "status",
    "synthetic",
    "synthetic_provenance_known",
    "verification_classification",
    "title",
    "description",
    "affected_service",
    "severity",
    "error_logs",
    "source",
    "demo_key",
    "resolved_at",
    "verified_root_cause",
    "verified_fix",
    "investigations",
    "feedback",
})

_FEEDBACK_CORE_KEYS = frozenset({
    "feedback_id",
    "created_at",
    "outcome",
    "root_cause",
    "fix_applied",
    "investigation_steps",
    "notes",
    "investigation_id",
})


def resolve_db_path(path: str | Path) -> Path:
    """Resolve a configured storage path to a SQLite database path.

    If a legacy `.json` path is supplied (e.g. by existing tests or legacy config),
    map it to a sibling `.db` file so JSON source files are never overwritten.
    """
    p = Path(path)
    if p.suffix.lower() == ".json":
        return p.with_suffix(".db")
    return p


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def connect_sqlite(db_path: str | Path, *, timeout: float = 30.0) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(db_path),
        timeout=timeout,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
    try:
        yield conn
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    else:
        if conn.in_transaction:
            conn.execute("COMMIT;")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.executescript(SCHEMA_SQL)
    incident_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(incidents)").fetchall()
    }
    with transaction(conn):
        if "synthetic_provenance_known" not in incident_columns:
            conn.execute(
                """
                ALTER TABLE incidents
                ADD COLUMN synthetic_provenance_known INTEGER NOT NULL DEFAULT 0
                CHECK (synthetic_provenance_known IN (0, 1))
                """
            )
        conn.execute(
            "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,),
        )


def check_integrity(conn: sqlite3.Connection) -> dict[str, Any]:
    integrity_rows = [row[0] for row in conn.execute("PRAGMA integrity_check;").fetchall()]
    fk_rows = [dict(row) for row in conn.execute("PRAGMA foreign_key_check;").fetchall()]
    ok = (integrity_rows == ["ok"]) and (len(fk_rows) == 0)
    return {
        "ok": ok,
        "integrity_check": integrity_rows,
        "foreign_key_violations": fk_rows,
    }


def insert_incident_record(conn: sqlite3.Connection, incident: dict[str, Any]) -> None:
    extra = {k: v for k, v in incident.items() if k not in _INCIDENT_CORE_KEYS}
    synthetic = normalize_synthetic_flag(incident.get("synthetic"))
    synthetic_known = False
    conn.execute(
        """
        INSERT INTO incidents (
            incident_id, created_at, updated_at, status, synthetic,
            synthetic_provenance_known,
            title, description, affected_service, severity, error_logs,
            source, demo_key, resolved_at, verified_root_cause, verified_fix, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            incident["incident_id"],
            incident.get("created_at", ""),
            incident.get("updated_at", ""),
            incident.get("status", "open"),
            1 if synthetic is True else 0,
            1 if synthetic_known else 0,
            incident.get("title", ""),
            incident.get("description", ""),
            incident.get("affected_service", ""),
            incident.get("severity", ""),
            incident.get("error_logs", "") or "",
            incident.get("source"),
            incident.get("demo_key"),
            incident.get("resolved_at"),
            incident.get("verified_root_cause"),
            incident.get("verified_fix"),
            json_dumps(extra) if extra else None,
        ),
    )

    for seq, inv in enumerate(incident.get("investigations") or []):
        insert_investigation_record(conn, incident["incident_id"], inv, seq=seq)

    for seq, fb in enumerate(incident.get("feedback") or []):
        insert_feedback_record(conn, incident["incident_id"], fb, seq=seq)


def insert_investigation_record(
    conn: sqlite3.Connection,
    incident_id: str,
    investigation: dict[str, Any],
    *,
    seq: int,
) -> None:
    mem_enabled = investigation.get("memory_enabled")
    mem_int = None if mem_enabled is None else (1 if mem_enabled else 0)
    conn.execute(
        """
        INSERT INTO investigations (
            investigation_id, incident_id, seq, created_at, kind, status, memory_enabled, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            investigation["investigation_id"],
            incident_id,
            seq,
            investigation.get("created_at", ""),
            investigation.get("kind"),
            investigation.get("status"),
            mem_int,
            json_dumps(investigation),
        ),
    )


def insert_feedback_record(
    conn: sqlite3.Connection,
    incident_id: str,
    feedback: dict[str, Any],
    *,
    seq: int,
) -> None:
    extra = {k: v for k, v in feedback.items() if k not in _FEEDBACK_CORE_KEYS}
    conn.execute(
        """
        INSERT INTO feedback (
            feedback_id, incident_id, seq, created_at, outcome, root_cause,
            fix_applied, investigation_steps, notes, investigation_id, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            feedback["feedback_id"],
            incident_id,
            seq,
            feedback.get("created_at", ""),
            feedback.get("outcome", ""),
            feedback.get("root_cause", ""),
            feedback.get("fix_applied", ""),
            feedback.get("investigation_steps", "") or "",
            feedback.get("notes", "") or "",
            feedback.get("investigation_id"),
            json_dumps(extra) if extra else None,
        ),
    )


def insert_knowledge_record(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    title = rec.get("title", "")
    source = rec.get("source", "")
    content = rec.get("content", "")
    conn.execute(
        """
        INSERT INTO knowledge (
            knowledge_id, created_at, updated_at, record_type, title, content,
            category, source, tags_json, synthetic, provenance_json,
            title_norm, source_norm, content_norm
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rec["knowledge_id"],
            rec.get("created_at", ""),
            rec.get("updated_at", ""),
            rec.get("record_type", "knowledge"),
            title,
            content,
            rec.get("category", "other"),
            source,
            json_dumps(rec.get("tags") or []),
            1 if rec.get("synthetic") else 0,
            json_dumps(rec.get("provenance") or {}),
            (title or "").strip().lower(),
            (source or "").strip().lower(),
            (content or "").strip().lower(),
        ),
    )


def insert_meeting_record(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    analysis = rec.get("analysis")
    conn.execute(
        """
        INSERT INTO meetings (
            meeting_id, created_at, updated_at, record_type, title, meeting_date,
            participants_json, notes, project_id, source, synthetic, analysis_json, provenance_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rec["meeting_id"],
            rec.get("created_at", ""),
            rec.get("updated_at", ""),
            rec.get("record_type", "meeting"),
            rec.get("title", ""),
            rec.get("meeting_date") or "",
            json_dumps(rec.get("participants") or []),
            rec.get("notes", ""),
            rec.get("project_id"),
            rec.get("source", "manual_entry"),
            1 if rec.get("synthetic") else 0,
            json_dumps(analysis) if analysis is not None else None,
            json_dumps(rec.get("provenance") or {}),
        ),
    )


def insert_project_record(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO projects (
            project_id, created_at, updated_at, record_type, name, description, owner, status, synthetic
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rec["project_id"],
            rec.get("created_at", ""),
            rec.get("updated_at", ""),
            rec.get("record_type", "project"),
            rec.get("name", ""),
            rec.get("description", ""),
            rec.get("owner", ""),
            rec.get("status", "active"),
            1 if rec.get("synthetic") else 0,
        ),
    )


def insert_project_update_record(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO project_updates (
            update_id, project_id, created_at, record_type, kind, title, content,
            source, synthetic, provenance_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rec["update_id"],
            rec["project_id"],
            rec.get("created_at", ""),
            rec.get("record_type", "project_update"),
            rec.get("kind", "note"),
            rec.get("title", ""),
            rec.get("content", ""),
            rec.get("source", "manual_entry"),
            1 if rec.get("synthetic") else 0,
            json_dumps(rec.get("provenance") or {}),
        ),
    )


def row_to_feedback(row: sqlite3.Row) -> dict[str, Any]:
    fb: dict[str, Any] = {
        "feedback_id": row["feedback_id"],
        "created_at": row["created_at"],
        "outcome": row["outcome"],
        "root_cause": row["root_cause"],
        "fix_applied": row["fix_applied"],
        "investigation_steps": row["investigation_steps"],
        "notes": row["notes"],
    }
    if row["investigation_id"] is not None:
        fb["investigation_id"] = row["investigation_id"]
    if row["extra_json"]:
        extra = json.loads(row["extra_json"])
        if isinstance(extra, dict):
            fb.update(extra)
    for source, target in (
        ("verified_root_cause", "reported_root_cause_verification_claim"),
        ("verified_fix", "reported_fix_verification_claim"),
    ):
        value = fb.pop(source, None)
        if isinstance(value, str) and value.strip():
            fb.setdefault(target, value.strip())
    for field in (
        "verification_authority",
        "verification_attestation",
        "verified",
        "evidence_class",
        "evidence_classes",
    ):
        fb.pop(field, None)
    fb["verification_classification"] = "unverified_observation"
    return fb


def row_to_incident(
    row: sqlite3.Row,
    investigations: list[dict[str, Any]],
    feedback: list[dict[str, Any]],
) -> dict[str, Any]:
    synthetic = bool(row["synthetic"])
    # Provenance was supplied through an unauthenticated API in previous versions.
    # Keep the submitted label for context, but do not treat it as authoritative.
    synthetic_provenance_known = False
    legacy_resolution_claim = (
        row["status"] == "resolved"
        and isinstance(row["verified_fix"], str)
        and bool(row["verified_fix"].strip())
    )
    incident_status = "open" if legacy_resolution_claim else row["status"]
    feedback = [
        {
            **item,
            "synthetic": synthetic,
            "synthetic_provenance_known": synthetic_provenance_known,
            "verification_classification": classify_verification_scope({
                **item,
                "synthetic": synthetic,
                "synthetic_provenance_known": synthetic_provenance_known,
            }),
        }
        for item in feedback
    ]
    inc: dict[str, Any] = {
        "incident_id": row["incident_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "status": incident_status,
        "synthetic": synthetic,
        "synthetic_provenance_known": synthetic_provenance_known,
        "title": row["title"],
        "description": row["description"],
        "affected_service": row["affected_service"],
        "severity": row["severity"],
        "error_logs": row["error_logs"],
    }
    for opt in ("source", "demo_key"):
        val = row[opt]
        if val is not None:
            inc[opt] = val
    if not legacy_resolution_claim and row["resolved_at"] is not None:
        inc["resolved_at"] = row["resolved_at"]

    legacy_claims: list[str] = []
    for field, claim_field in (
        ("verified_root_cause", "root_cause"),
        ("verified_fix", "fix_applied"),
    ):
        value = row[field]
        if value is None:
            continue
        normalized_value = str(value).strip()
        if not normalized_value:
            continue
        reported_field = (
            "reported_root_cause_claim"
            if field == "verified_root_cause"
            else "reported_fix_applied_claim"
        )
        inc[reported_field] = normalized_value
        legacy_claims.append(field)
    if legacy_claims:
        inc["verification_warnings"] = [
            "Legacy verification fields are exposed as reported claims because no authorized "
            "verification attestation exists."
        ]
    if legacy_resolution_claim:
        inc.setdefault("verification_warnings", []).append(
            "Legacy resolved status depended on an unauthenticated verification claim; it is "
            "reported as open until an authorized verification workflow exists."
        )

    if row["extra_json"]:
        extra = json.loads(row["extra_json"])
        if isinstance(extra, dict):
            inc.update(extra)
    for field, reported_field in (
        ("verified_root_cause", "reported_root_cause_claim"),
        ("verified_fix", "reported_fix_applied_claim"),
    ):
        value = inc.pop(field, None)
        if isinstance(value, str) and value.strip():
            inc.setdefault(reported_field, value.strip())
    for field in (
        "verification_authority",
        "verification_attestation",
        "verified",
        "evidence_class",
        "evidence_classes",
    ):
        inc.pop(field, None)
    inc["synthetic"] = synthetic
    inc["synthetic_provenance_known"] = synthetic_provenance_known
    inc["status"] = incident_status
    inc["verification_classification"] = "unverified_observation"
    inc["investigations"] = investigations
    inc["feedback"] = feedback
    return inc


def row_to_knowledge(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "knowledge_id": row["knowledge_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "record_type": row["record_type"],
        "title": row["title"],
        "content": row["content"],
        "category": row["category"],
        "source": row["source"],
        "tags": json.loads(row["tags_json"]),
        "synthetic": bool(row["synthetic"]),
        "provenance": json.loads(row["provenance_json"]),
    }


def row_to_meeting(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "meeting_id": row["meeting_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "record_type": row["record_type"],
        "title": row["title"],
        "meeting_date": row["meeting_date"],
        "participants": json.loads(row["participants_json"]),
        "notes": row["notes"],
        "project_id": row["project_id"],
        "source": row["source"],
        "synthetic": bool(row["synthetic"]),
        "analysis": json.loads(row["analysis_json"]) if row["analysis_json"] is not None else None,
        "provenance": json.loads(row["provenance_json"]),
    }


def row_to_project(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "project_id": row["project_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "record_type": row["record_type"],
        "name": row["name"],
        "description": row["description"],
        "owner": row["owner"],
        "status": row["status"],
        "synthetic": bool(row["synthetic"]),
    }


def row_to_project_update(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "update_id": row["update_id"],
        "project_id": row["project_id"],
        "created_at": row["created_at"],
        "record_type": row["record_type"],
        "kind": row["kind"],
        "title": row["title"],
        "content": row["content"],
        "source": row["source"],
        "synthetic": bool(row["synthetic"]),
        "provenance": json.loads(row["provenance_json"]),
    }
