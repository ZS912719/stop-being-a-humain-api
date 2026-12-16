"""SQLite Call Ledger (`calls` + `meta`, schema_version=1) for v0.1 Peer-Bridge."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .errors import Conflict, KnowledgeError, ValidationError

SCHEMA_VERSION = "1"
CALL_STATUSES = frozenset(
    {"awaiting_approval", "running", "completed", "failed", "timeout", "uncertain", "rejected"}
)
TERMINAL_STATUSES = frozenset({"completed", "failed", "timeout", "uncertain", "rejected"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    peer_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('agy', 'codex')),
    mode TEXT NOT NULL CHECK (mode IN ('read_only', 'write')),
    prompt TEXT NOT NULL,
    cwd TEXT NOT NULL,
    timeout_seconds INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'awaiting_approval', 'running', 'completed', 'failed', 'timeout', 'uncertain', 'rejected'
    )),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0 AND attempt_count <= 1),
    exit_code INTEGER,
    output TEXT,
    error TEXT,
    denied_actions_json TEXT,
    created_at REAL NOT NULL,
    approved_at REAL,
    started_at REAL,
    finished_at REAL
);
"""


def _format_call_row(row):
    denied_raw = row["denied_actions_json"]
    denied_actions = json.loads(denied_raw) if denied_raw else []
    started = row["started_at"]
    finished = row["finished_at"]
    elapsed = round(max(0.0, finished - started), 3) if started is not None and finished is not None else None
    return {
        "call_id": row["call_id"],
        "peer_id": row["peer_id"],
        "kind": row["kind"],
        "mode": row["mode"],
        "prompt": row["prompt"],
        "cwd": row["cwd"],
        "timeout_seconds": row["timeout_seconds"],
        "status": row["status"],
        "attempt_count": row["attempt_count"],
        "exit_code": row["exit_code"],
        "output": row["output"],
        "error": row["error"],
        "denied_actions": denied_actions,
        "created_at": row["created_at"],
        "approved_at": row["approved_at"],
        "started_at": started,
        "finished_at": finished,
        "elapsed_seconds": elapsed,
    }


class CallLedger:
    """Thread-safe and process-safe SQLite WAL ledger enforcing attempt_count <= 1."""

    def __init__(self, location):
        text = str(location)
        if text.startswith(("postgres://", "postgresql://")):
            raise ValidationError("PostgreSQL is not supported in v0.1; provide a local SQLite file path")
        resolved = Path(text).resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self.location = str(resolved)
        self._init_schema()

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.location, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=FULL;")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self):
        with self.connection() as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO NOTHING",
                (SCHEMA_VERSION,),
            )
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None or row["value"] != SCHEMA_VERSION:
                raise KnowledgeError("Unsupported SQLite ledger schema version")

    def create_awaiting_approval(self, *, call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds, created_at):
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO calls (
                    call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds,
                    status, attempt_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'awaiting_approval', 0, ?)
                """,
                (call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds, created_at),
            )
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        return _format_call_row(row)

    def create_running(self, *, call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds, created_at, started_at):
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO calls (
                    call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds,
                    status, attempt_count, created_at, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', 1, ?, ?)
                """,
                (call_id, peer_id, kind, mode, prompt, cwd, timeout_seconds, created_at, started_at),
            )
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        return _format_call_row(row)

    def claim_for_approval(self, call_id, *, approved_at, started_at):
        with self.connection() as conn:
            existing = conn.execute("SELECT status, attempt_count FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if existing is None:
                raise KnowledgeError(f"Missing call: {call_id}")
            cursor = conn.execute(
                """
                UPDATE calls
                SET status='running', attempt_count=1, approved_at=?, started_at=?
                WHERE call_id=? AND status='awaiting_approval' AND attempt_count=0
                """,
                (approved_at, started_at, call_id),
            )
            if cursor.rowcount != 1:
                raise Conflict(
                    f"Call '{call_id}' is '{existing['status']}' (attempt_count={existing['attempt_count']}); "
                    "retries or duplicate approvals are forbidden"
                )
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        return _format_call_row(row)

    def reject_call(self, call_id, *, reason, finished_at):
        with self.connection() as conn:
            existing = conn.execute("SELECT status, attempt_count FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if existing is None:
                raise KnowledgeError(f"Missing call: {call_id}")
            cursor = conn.execute(
                """
                UPDATE calls
                SET status='rejected', error=?, finished_at=?
                WHERE call_id=? AND status='awaiting_approval' AND attempt_count=0
                """,
                (reason, finished_at, call_id),
            )
            if cursor.rowcount != 1:
                raise Conflict(f"Call '{call_id}' is '{existing['status']}' and cannot be rejected")
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        return _format_call_row(row)

    def finish_call(
        self,
        call_id,
        *,
        status,
        exit_code,
        output,
        error,
        denied_actions,
        finished_at,
    ):
        if status not in TERMINAL_STATUSES - {"rejected"}:
            raise ValidationError(f"Invalid terminal execution status: {status}")
        denied_json = json.dumps(list(denied_actions or []), ensure_ascii=False)
        with self.connection() as conn:
            existing = conn.execute("SELECT status, attempt_count FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if existing is None:
                raise KnowledgeError(f"Missing call: {call_id}")
            cursor = conn.execute(
                """
                UPDATE calls
                SET status=?, exit_code=?, output=?, error=?, denied_actions_json=?, finished_at=?
                WHERE call_id=? AND status='running' AND attempt_count=1
                """,
                (status, exit_code, output, error, denied_json, finished_at, call_id),
            )
            if cursor.rowcount != 1:
                raise Conflict(f"Call '{call_id}' cannot be finalized from status '{existing['status']}'")
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        return _format_call_row(row)

    def get_call(self, call_id):
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValidationError("call_id must be a non-empty string")
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
        if row is None:
            raise KnowledgeError(f"Missing call: {call_id}")
        return _format_call_row(row)

    def list_calls(self, *, status=None, limit=50):
        if status is not None and status not in CALL_STATUSES:
            raise ValidationError(f"Unsupported status filter: {status}")
        if type(limit) is not int or limit < 1 or limit > 1000:
            raise ValidationError("limit must be an integer between 1 and 1000")
        with self.connection() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM calls ORDER BY created_at DESC, call_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM calls WHERE status=? ORDER BY created_at DESC, call_id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
        return [_format_call_row(row) for row in rows]
