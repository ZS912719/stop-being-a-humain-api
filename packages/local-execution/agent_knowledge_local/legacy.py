"""Read-only inspection and explicit human-invoked migration for legacy .local SQLite state."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .coordinator import write_json
from .errors import Conflict, KnowledgeError
from .scheduler import TERMINAL_OUTCOMES


def _connect_readonly(path):
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise KnowledgeError(f"Legacy state file does not exist: {resolved}")
    uri = resolved.as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5)


def inspect_legacy_state(state_path):
    """Inspect an existing .local SQLite database strictly read-only without mutating bytes or WAL."""
    resolved = Path(state_path).resolve()
    with closing(_connect_readonly(resolved)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not {"records", "events", "schema_version"} <= tables:
            raise KnowledgeError("Database is not a compatible Agent Knowledge v1 state file")
        versions = [row[0] for row in db.execute("SELECT version FROM schema_version").fetchall()]
        rows = db.execute("SELECT kind, key, version, body FROM records ORDER BY kind, key").fetchall()
        event_count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    counts = {}
    active_mailbox_runs = []
    running_team_works = []
    uncertain_host_runs = []
    reconciled_receipt_ids = set()
    receipts = []

    for kind, key, _version, raw_body in rows:
        counts[kind] = counts.get(kind, 0) + 1
        body = json.loads(raw_body)
        if kind == "reconciliation_record":
            reconciled_receipt_ids.add(key)
        elif kind == "execution_receipt":
            receipts.append(body)
        elif kind == "mailbox_run":
            status = body.get("state", {}).get("status")
            active_msgs = [
                m["message_id"]
                for m in body.get("messages", [])
                if m.get("status") in {"pending", "retry_wait", "claimed", "running", "uncertain"}
            ]
            if status not in TERMINAL_OUTCOMES or active_msgs or not body.get("cancelled", False):
                if status not in TERMINAL_OUTCOMES or active_msgs:
                    active_mailbox_runs.append(
                        {
                            "run_id": key,
                            "task_id": body.get("task_id"),
                            "status": status,
                            "phase": body.get("state", {}).get("phase"),
                            "active_messages": active_msgs,
                        }
                    )
        elif kind == "team":
            for work_id, work in body.get("works", {}).items():
                if work.get("status") == "running":
                    running_team_works.append(
                        {
                            "space_id": key,
                            "work_id": work_id,
                            "agent_id": work.get("agent_id"),
                            "feature_key": work.get("feature_key"),
                        }
                    )
        elif kind == "host_run" and body.get("state") == "delivery_unknown":
            uncertain_host_runs.append({"run_id": key, "task_id": body.get("task_id"), "error": body.get("error")})

    pending_reconciliations = [
        {"receipt_id": item["receipt_id"], "request_id": item["request_id"], "status": item["status"]}
        for item in receipts
        if item.get("requires_human_reconciliation") and item["receipt_id"] not in reconciled_receipt_ids
    ]

    return {
        "source_name": resolved.name,
        "schema_versions": versions,
        "record_counts": counts,
        "event_count": event_count,
        "active_mailbox_runs": active_mailbox_runs,
        "running_team_works": running_team_works,
        "uncertain_host_runs": uncertain_host_runs,
        "pending_reconciliations": pending_reconciliations,
        "read_only": True,
    }


def migrate_legacy_state(source_path, destination_path):
    """Copy legacy records and events verbatim to a new SQLite file without altering or restarting runs."""
    source = Path(source_path).resolve()
    destination = Path(destination_path).resolve()
    if source == destination:
        raise Conflict("Destination must differ from legacy source path")
    if destination.exists():
        raise Conflict(f"Destination already exists; refusing to overwrite: {destination.name}")

    inspection = inspect_legacy_state(source)
    with closing(_connect_readonly(source)) as src_db:
        records = src_db.execute("SELECT kind, key, version, body FROM records ORDER BY kind, key").fetchall()
        events = src_db.execute("SELECT id, kind, key, version, body FROM events ORDER BY rowid").fetchall()
        versions = src_db.execute("SELECT version FROM schema_version ORDER BY version").fetchall()

    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(destination), timeout=10)) as dst_db:
        dst_db.execute("PRAGMA journal_mode=WAL")
        dst_db.execute("PRAGMA synchronous=FULL")
        dst_db.execute(
            "CREATE TABLE records (kind TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,key))"
        )
        dst_db.execute(
            "CREATE TABLE events (id TEXT PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL)"
        )
        dst_db.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
        dst_db.executemany("INSERT INTO schema_version VALUES (?)", versions)
        dst_db.executemany("INSERT INTO records VALUES (?,?,?,?)", records)
        dst_db.executemany("INSERT INTO events VALUES (?,?,?,?,?)", events)
        dst_db.commit()

    manifest_path = Path(str(destination) + ".migration-manifest.json")
    manifest = {
        "schema_version": "1.0",
        "migrated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_name": source.name,
        "destination_name": destination.name,
        "record_counts": inspection["record_counts"],
        "event_count": inspection["event_count"],
        "preserved_unfinished": {
            "active_mailbox_runs": inspection["active_mailbox_runs"],
            "running_team_works": inspection["running_team_works"],
            "uncertain_host_runs": inspection["uncertain_host_runs"],
            "pending_reconciliations": inspection["pending_reconciliations"],
        },
        "policy": "Verbatim read-only copy; unfinished runs preserved without automatic restart or mutation.",
    }
    write_json(manifest_path, manifest)
    return {
        "destination": str(destination),
        "manifest": str(manifest_path),
        "record_counts": inspection["record_counts"],
        "event_count": inspection["event_count"],
        "preserved_unfinished": manifest["preserved_unfinished"],
    }
