"""SQLite run store shared by every process that touches runs: connection, schema, transactions."""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

try:
    from . import paths
except ImportError:
    import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, factory TEXT, board TEXT, request TEXT, status TEXT, entry_stage TEXT,
  workdir TEXT, frames TEXT, pause_reason TEXT, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, kind TEXT, worker TEXT, scope TEXT, stage TEXT,
  attempt INTEGER DEFAULT 1, state TEXT, task_id TEXT UNIQUE, after_task TEXT, note TEXT,
  final INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS visits (
  id INTEGER PRIMARY KEY, run_id TEXT, assignment_id INTEGER, scope TEXT, stage TEXT, worker TEXT,
  state TEXT, outputs TEXT, draft_outputs TEXT, draft_to TEXT, draft_reason TEXT, chosen_to TEXT,
  reason TEXT, started_at REAL, ended_at REAL);
CREATE TABLE IF NOT EXISTS gates (
  id INTEGER PRIMARY KEY, run_id TEXT, visit_id INTEGER, name TEXT, state TEXT, holds INTEGER,
  holds_reason TEXT, question TEXT, answer TEXT, opened_at REAL, answered_at REAL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, run_id TEXT, at REAL, kind TEXT, detail TEXT);
"""

SCHEMA_2 = """
CREATE TABLE IF NOT EXISTS scores (
  id INTEGER PRIMARY KEY, run_id TEXT, factory TEXT, scorer TEXT, subject_kind TEXT, subject_id TEXT,
  worker TEXT, stage TEXT, state TEXT, attempts INTEGER DEFAULT 0, label TEXT, score REAL,
  passing_score REAL, passed INTEGER, reason TEXT, model TEXT, error TEXT,
  created_at REAL, tried_at REAL, scored_at REAL,
  UNIQUE (scorer, subject_kind, subject_id));
"""

SCHEMA_3 = """
ALTER TABLE runs ADD COLUMN automation TEXT;
ALTER TABLE runs ADD COLUMN overrides TEXT;
"""

SCHEMA_4 = """
CREATE INDEX IF NOT EXISTS events_run_kind ON events(run_id, kind);
"""

SCHEMA_5 = """
CREATE TABLE IF NOT EXISTS publishes (
  id INTEGER PRIMARY KEY, run_id TEXT, repo TEXT, path TEXT, worktree TEXT, branch TEXT, base TEXT,
  base_sha TEXT, state TEXT, url TEXT, error TEXT, dirty INTEGER DEFAULT 0, created_at REAL, updated_at REAL,
  UNIQUE (run_id, repo));
"""

SCHEMAS = [(1, SCHEMA), (2, SCHEMA_2), (3, SCHEMA_3), (4, SCHEMA_4), (5, SCHEMA_5)]   # (version, statements): each applied while user_version is below it


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as c:
            current = c.execute("PRAGMA user_version").fetchone()[0]
            for version, statements in SCHEMAS:
                if current < version:
                    for statement in statements.split(";"):
                        if statement.strip():
                            c.execute(statement)
                    c.execute(f"PRAGMA user_version = {version}")

    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        return c

    @contextmanager
    def tx(self):
        c = self._connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        finally:
            c.close()

    @contextmanager
    def read(self):
        """A read-only connection: plain SELECTs, no write lock, so it never waits for a writer (WAL)."""
        c = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()


def insert(c, table: str, **fields) -> int:
    marks = ", ".join("?" * len(fields))
    cur = c.execute(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({marks})", list(fields.values()))
    return cur.lastrowid


def update(c, table: str, row_id, **fields) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    c.execute(f"UPDATE {table} SET {sets} WHERE id=?", [*fields.values(), row_id])


def one(c, sql: str, *params):
    return c.execute(sql, params).fetchone()


def rows(c, sql: str, *params) -> list:
    return c.execute(sql, params).fetchall()


def event(c, run_id: str, kind: str, **detail) -> None:
    insert(c, "events", run_id=run_id, at=time.time(), kind=kind, detail=json.dumps(detail))
