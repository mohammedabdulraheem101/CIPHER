from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import ijson
from ijson.common import ObjectBuilder

from .db import (
    check_integrity,
    connect_sqlite,
    init_schema,
    insert_incident_record,
    insert_knowledge_record,
    insert_meeting_record,
    insert_project_record,
    insert_project_update_record,
    row_to_feedback,
    row_to_incident,
    row_to_knowledge,
    row_to_meeting,
    row_to_project,
    row_to_project_update,
    transaction,
)

SECTIONS = ("incidents", "knowledge", "meetings", "projects", "project_updates")


def iter_json_records(json_path: str | Path) -> Iterator[tuple[str, dict[str, Any]]]:
    """Stream top-level array records from a CIPHER JSON file in a single pass."""
    path = Path(json_path)
    section: str | None = None
    builder: ObjectBuilder | None = None

    with path.open("rb") as fh:
        for prefix, event, value in ijson.parse(fh, use_float=True):
            if prefix == "" and event == "map_key":
                section = value
                continue

            if section in SECTIONS and prefix == f"{section}.item" and event == "start_map":
                builder = ObjectBuilder()
                builder.event(event, value)
                continue

            if builder is not None:
                builder.event(event, value)
                if prefix == f"{section}.item" and event == "end_map":
                    record = builder.value
                    builder = None
                    if isinstance(record, dict):
                        yield section, record


def _load_incident_from_db(conn: sqlite3.Connection, incident_id: str) -> dict[str, Any] | None:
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
    incident = row_to_incident(row, investigations, feedback)
    # Migration parity verifies stored source values, not application-level trust labels.
    incident["status"] = row["status"]
    if row["resolved_at"] is not None:
        incident["resolved_at"] = row["resolved_at"]
    for field, claim_field in (
        ("verified_root_cause", "reported_root_cause_claim"),
        ("verified_fix", "reported_fix_applied_claim"),
    ):
        if row[field] is not None:
            incident[field] = row[field]
            incident.pop(claim_field, None)
    incident.pop("verification_warnings", None)
    return incident


def _strip_derived_verification_metadata(
    actual: dict[str, Any],
    expected: dict[str, Any],
) -> dict[str, Any]:
    """Keep migration parity focused on source fields, not computed API labels."""
    normalized = dict(actual)
    if "verification_classification" not in expected:
        normalized.pop("verification_classification", None)
    if "synthetic_provenance_known" not in expected:
        normalized.pop("synthetic_provenance_known", None)
    expected_feedback = expected.get("feedback") or []
    actual_feedback = normalized.get("feedback") or []
    normalized_feedback = []
    for index, item in enumerate(actual_feedback):
        expected_item = expected_feedback[index] if index < len(expected_feedback) else {}
        normalized_item = dict(item)
        for key in ("synthetic", "synthetic_provenance_known", "verification_classification"):
            if key not in expected_item:
                normalized_item.pop(key, None)
        normalized_feedback.append(normalized_item)
    normalized["feedback"] = normalized_feedback
    return normalized


def verify_migration(json_path: str | Path, db_path: str | Path) -> dict[str, Any]:
    """Verify SQLite integrity, foreign keys, counts, and deep record parity against JSON."""
    jpath = Path(json_path)
    dpath = Path(db_path)
    if not jpath.exists():
        raise FileNotFoundError(f"Source JSON not found: {jpath}")
    if not dpath.exists():
        raise FileNotFoundError(f"Target SQLite DB not found: {dpath}")

    conn = connect_sqlite(dpath)
    try:
        integrity = check_integrity(conn)
        if not integrity["ok"]:
            raise RuntimeError(f"SQLite integrity/FK check failed: {integrity}")

        expected_counts = {
            "incidents": 0,
            "investigations": 0,
            "feedback": 0,
            "knowledge": 0,
            "meetings": 0,
            "projects": 0,
            "project_updates": 0,
        }
        mismatches: list[str] = []

        for section, rec in iter_json_records(jpath):
            expected_counts[section] += 1
            if section == "incidents":
                iid = rec.get("incident_id")
                expected_counts["investigations"] += len(rec.get("investigations") or [])
                expected_counts["feedback"] += len(rec.get("feedback") or [])
                actual = _load_incident_from_db(conn, iid)
                if actual is not None:
                    actual = _strip_derived_verification_metadata(actual, rec)
                if actual != rec:
                    mismatches.append(f"incident:{iid}")
            elif section == "knowledge":
                kid = rec.get("knowledge_id")
                row = conn.execute("SELECT * FROM knowledge WHERE knowledge_id = ?", (kid,)).fetchone()
                actual = row_to_knowledge(row) if row is not None else None
                if actual != rec:
                    mismatches.append(f"knowledge:{kid}")
            elif section == "meetings":
                mid = rec.get("meeting_id")
                row = conn.execute("SELECT * FROM meetings WHERE meeting_id = ?", (mid,)).fetchone()
                actual = row_to_meeting(row) if row is not None else None
                if actual != rec:
                    mismatches.append(f"meeting:{mid}")
            elif section == "projects":
                pid = rec.get("project_id")
                row = conn.execute("SELECT * FROM projects WHERE project_id = ?", (pid,)).fetchone()
                actual = row_to_project(row) if row is not None else None
                if actual != rec:
                    mismatches.append(f"project:{pid}")
            elif section == "project_updates":
                uid = rec.get("update_id")
                row = conn.execute("SELECT * FROM project_updates WHERE update_id = ?", (uid,)).fetchone()
                actual = row_to_project_update(row) if row is not None else None
                if actual != rec:
                    mismatches.append(f"project_update:{uid}")

        actual_counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in expected_counts
        }

        count_diffs = {
            k: {"expected": expected_counts[k], "actual": actual_counts[k]}
            for k in expected_counts
            if expected_counts[k] != actual_counts[k]
        }

        ok = integrity["ok"] and not count_diffs and not mismatches
        report = {
            "ok": ok,
            "integrity": integrity,
            "expected_counts": expected_counts,
            "actual_counts": actual_counts,
            "count_diffs": count_diffs,
            "mismatches": mismatches,
        }
        if not ok:
            raise RuntimeError(f"Migration verification failed: {report}")
        return report
    finally:
        conn.close()


def _cleanup_sqlite_artifacts(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{path}{suffix}")
        if candidate.exists():
            candidate.unlink()


def migrate_json_to_sqlite(
    json_path: str | Path,
    db_path: str | Path,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Stream-migrate a CIPHER JSON store into a verified SQLite database atomically."""
    jpath = Path(json_path)
    dpath = Path(db_path)
    if not jpath.exists():
        raise FileNotFoundError(f"Source JSON not found: {jpath}")
    if dpath.exists() and not overwrite:
        raise FileExistsError(f"Target database already exists (use overwrite=True): {dpath}")

    dpath.parent.mkdir(parents=True, exist_ok=True)
    staging = dpath.with_name(f"{dpath.name}.staging")
    _cleanup_sqlite_artifacts(staging)

    counts = {
        "incidents": 0,
        "investigations": 0,
        "feedback": 0,
        "knowledge": 0,
        "meetings": 0,
        "projects": 0,
        "project_updates": 0,
    }

    conn = connect_sqlite(staging)
    try:
        init_schema(conn)
        with transaction(conn):
            conn.execute("PRAGMA defer_foreign_keys = ON;")

            for section, rec in iter_json_records(jpath):
                if section == "incidents":
                    insert_incident_record(conn, rec)
                    counts["incidents"] += 1
                    counts["investigations"] += len(rec.get("investigations") or [])
                    counts["feedback"] += len(rec.get("feedback") or [])
                elif section == "knowledge":
                    insert_knowledge_record(conn, rec)
                    counts["knowledge"] += 1
                elif section == "meetings":
                    insert_meeting_record(conn, rec)
                    counts["meetings"] += 1
                elif section == "projects":
                    insert_project_record(conn, rec)
                    counts["projects"] += 1
                elif section == "project_updates":
                    insert_project_update_record(conn, rec)
                    counts["project_updates"] += 1

            migrated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('migrated_from', ?)",
                (str(jpath),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('migrated_at', ?)",
                (migrated_at,),
            )

        # Consolidate WAL into main staging file before verification and atomic rename
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("PRAGMA journal_mode = DELETE;")
    except Exception:
        conn.close()
        _cleanup_sqlite_artifacts(staging)
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass

    try:
        verification = verify_migration(jpath, staging)
    except Exception:
        _cleanup_sqlite_artifacts(staging)
        raise

    # Atomically move verified staging DB into place
    if dpath.exists():
        _cleanup_sqlite_artifacts(dpath)
    os.replace(staging, dpath)
    _cleanup_sqlite_artifacts(staging)

    # Enable WAL on final DB and run final integrity check
    final_conn = connect_sqlite(dpath)
    try:
        final_conn.execute("PRAGMA journal_mode = WAL;")
        final_integrity = check_integrity(final_conn)
        if not final_integrity["ok"]:
            raise RuntimeError(f"Final SQLite integrity check failed: {final_integrity}")
    finally:
        final_conn.close()

    return {
        "ok": True,
        "source_json": str(jpath),
        "target_db": str(dpath),
        "migrated_counts": counts,
        "verification": verification,
        "final_integrity": final_integrity,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stream-migrate CIPHER JSON storage to SQLite.")
    parser.add_argument("--json", default="data/incidents.json", help="Path to source JSON file.")
    parser.add_argument("--db", default="data/incidents.db", help="Path to target SQLite DB file.")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite target DB if it exists.")
    parser.add_argument("--verify-only", action="store_true", help="Verify an existing migration without modifying files.")
    args = parser.parse_args(argv)

    if args.verify_only:
        report = verify_migration(args.json, args.db)
        print(json.dumps(report, indent=2))
        return 0

    report = migrate_json_to_sqlite(args.json, args.db, overwrite=args.overwrite)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
