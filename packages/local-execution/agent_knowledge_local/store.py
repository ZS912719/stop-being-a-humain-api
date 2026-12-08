"""Small persistence boundary with compare-and-swap updates on both backends."""

import json
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from typing import Protocol

from .errors import Conflict, KnowledgeError


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Store(Protocol):
    location: str
    def get(self, kind, key): ...
    def list(self, kind): ...
    def put(self, kind, key, value, expected=0): ...


class RecordStore:
    """Each record is an aggregate. No model/network/Git work runs in a transaction."""

    def __init__(self, location):
        self.location = str(location)
        self.postgres = self.location.startswith(("postgresql://", "postgres://"))
        if not self.postgres:
            self.location = str(Path(self.location).resolve())
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,key))")
            db.execute("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO schema_version VALUES (1) ON CONFLICT DO NOTHING")
            if [row[0] for row in db.execute("SELECT version FROM schema_version").fetchall()] != [1]:
                raise KnowledgeError("Unsupported database schema")

    @contextmanager
    def connection(self):
        if self.postgres:
            import psycopg
            db = psycopg.connect(self.location, connect_timeout=5)
        else:
            db = sqlite3.connect(self.location, timeout=10)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def sql(self, query):
        return query.replace("?", "%s") if self.postgres else query

    def get(self, kind, key):
        with self.connection() as db:
            row = db.execute(self.sql("SELECT version,body FROM records WHERE kind=? AND key=?"), (kind, key)).fetchone()
        if row is None:
            raise KnowledgeError(f"Missing {kind}: {key}")
        value = json.loads(row[1])
        value["version"] = row[0]
        return value

    def list(self, kind):
        with self.connection() as db:
            rows = db.execute(self.sql("SELECT version,body FROM records WHERE kind=? ORDER BY key"), (kind,)).fetchall()
        return [dict(json.loads(body), version=version) for version, body in rows]

    def put(self, kind, key, value, expected=0):
        import uuid
        body = encode({k: v for k, v in value.items() if k != "version"})
        with self.connection() as db:
            if expected == 0:
                cursor = db.execute(self.sql("INSERT INTO records VALUES (?,?,1,?) ON CONFLICT DO NOTHING"), (kind, key, body))
            else:
                cursor = db.execute(self.sql("UPDATE records SET version=version+1,body=? WHERE kind=? AND key=? AND version=?"), (body, kind, key, expected))
            if cursor.rowcount != 1:
                raise Conflict(f"Concurrent {kind} update: {key}; expected version {expected}")
            from datetime import datetime, timezone
            event = json.loads(body)
            event["_event_at"] = datetime.now(timezone.utc).isoformat()
            db.execute(self.sql("INSERT INTO events VALUES (?,?,?,?,?)"), (str(uuid.uuid4()), kind, key, expected + 1, encode(event)))
        return self.get(kind, key)

    def backup(self, destination):
        if self.postgres:
            raise KnowledgeError("Use pg_dump with a consistent snapshot; PostgreSQL backup is not automated")
        with sqlite3.connect(destination) as target, self.connection() as source:
            source.backup(target)
