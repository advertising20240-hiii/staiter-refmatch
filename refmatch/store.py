"""SQLite persistence: reference books, imports and results, decisions, aliases, dictionaries, settings, audit log."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS reference_records (
  entity_type TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (entity_type, id));
CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT NOT NULL, source TEXT, filename TEXT,
  created_at TEXT NOT NULL, created_by TEXT, n_records INTEGER, stats TEXT, duration_ms REAL, columns TEXT, warnings TEXT);
CREATE TABLE IF NOT EXISTS import_results (
  import_id INTEGER NOT NULL, row_no INTEGER NOT NULL, incoming_id TEXT NOT NULL, id_key TEXT NOT NULL,
  content_key TEXT NOT NULL, record TEXT NOT NULL, status TEXT NOT NULL, origin TEXT NOT NULL,
  score REAL, best_id TEXT, target_id TEXT, unit_factor REAL, decision_id INTEGER, candidates TEXT, reasons TEXT,
  PRIMARY KEY (import_id, row_no));
CREATE INDEX IF NOT EXISTS ix_results_status ON import_results(import_id, status);
CREATE INDEX IF NOT EXISTS ix_results_content ON import_results(content_key);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT NOT NULL, id_key TEXT NOT NULL, content_key TEXT NOT NULL,
  action TEXT NOT NULL, target_id TEXT, rejected_id TEXT, unit_factor REAL, record TEXT NOT NULL,
  created_at TEXT NOT NULL, created_by TEXT NOT NULL, comment TEXT, import_id INTEGER,
  revoked_at TEXT, revoked_by TEXT, revoke_comment TEXT);
CREATE INDEX IF NOT EXISTS ix_decisions_content ON decisions(content_key);
CREATE INDEX IF NOT EXISTS ix_decisions_idkey ON decisions(id_key);
CREATE TABLE IF NOT EXISTS dictionary_entries (
  kind TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT,
  PRIMARY KEY (kind, key));
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, user TEXT NOT NULL, action TEXT NOT NULL,
  entity_type TEXT, object TEXT, details TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    # -- helpers --------------------------------------------------------------------------
    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            return cur.lastrowid

    def tx(self):
        return _Tx(self)

    def audit(self, user: str, action: str, entity_type: str | None = None, obj: str | None = None,
              details: dict | None = None) -> None:
        self.x("INSERT INTO audit_log(ts,user,action,entity_type,object,details) VALUES (?,?,?,?,?,?)",
               (now(), user, action, entity_type, obj, json.dumps(details or {}, ensure_ascii=False)))

    # -- settings ---------------------------------------------------------------------------
    def get_setting(self, key: str, default=None):
        r = self.q("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set_setting(self, key: str, value) -> None:
        self.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))


class _Tx:
    def __init__(self, store: Store):
        self.s = store

    def __enter__(self):
        self.s.lock.acquire()
        self.s.db.execute("BEGIN")
        return self.s.db

    def __exit__(self, et, ev, tb):
        try:
            self.s.db.execute("COMMIT" if et is None else "ROLLBACK")
        finally:
            self.s.lock.release()
        return False
