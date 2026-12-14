"""The gate's own state: full-text bindings and the PI queue. SQLite, standard library.

The file lives on a volume that only the gate's containers mount; nothing in the
workbench can read or write it. The gate writes it when it registers a full text,
queues a decision, sees an agent change a paper's identifiers, or sees the PI
answer a checkpoint on the PI listener.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS fulltext (
  project TEXT NOT NULL, lit_id TEXT NOT NULL,
  sha256 TEXT NOT NULL, text_sha256 TEXT, source_id TEXT, origin TEXT, filename TEXT,
  text TEXT, abstract TEXT, needs_confirmation TEXT, confirm_checkpoint TEXT, registered_at TEXT,
  PRIMARY KEY (project, lit_id));
CREATE TABLE IF NOT EXISTS confirmations (
  checkpoint_id TEXT PRIMARY KEY, project TEXT NOT NULL, lit_id TEXT NOT NULL, sha256 TEXT NOT NULL,
  verdict TEXT, resolution TEXT);
CREATE TABLE IF NOT EXISTS requests (
  checkpoint_id TEXT PRIMARY KEY, project TEXT NOT NULL, lit_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', waived INTEGER NOT NULL DEFAULT 0, resolution TEXT);
CREATE TABLE IF NOT EXISTS ident_edits (
  project TEXT NOT NULL, lit_id TEXT NOT NULL, at TEXT, PRIMARY KEY (project, lit_id));
CREATE TABLE IF NOT EXISTS queue (
  checkpoint_id TEXT PRIMARY KEY, project TEXT NOT NULL, decision_id TEXT NOT NULL, decision_key TEXT NOT NULL,
  question TEXT, options TEXT, recommended TEXT, why TEXT, claims TEXT, parks TEXT, created_at TEXT,
  answer TEXT, seen INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS queue_decision ON queue (project, decision_key);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def key(ident) -> str:
    """Ids as compared by the gate: stripped and lower-cased."""
    return str(ident or "").strip().lower()


class Store:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def _q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _x(self, sql: str, args=()) -> None:
        with self.lock:
            self.db.execute(sql, args)

    # -- full texts --
    def binding(self, project: str, lit_id: str) -> dict | None:
        rows = self._q("SELECT f.*, c.verdict, c.resolution FROM fulltext f LEFT JOIN confirmations c "
                       "ON c.checkpoint_id = f.confirm_checkpoint WHERE f.project = ? AND f.lit_id = ?",
                       (project, key(lit_id)))
        return rows[0] if rows else None

    def bind(self, project: str, lit_id: str, **f) -> None:
        cols = ["sha256", "text_sha256", "source_id", "origin", "filename", "text", "abstract",
                "needs_confirmation", "confirm_checkpoint"]
        self._x(f"INSERT OR REPLACE INTO fulltext (project, lit_id, {', '.join(cols)}, registered_at) "
                f"VALUES (?, ?, {', '.join('?' * len(cols))}, ?)",
                (project, key(lit_id), *[f.get(c) for c in cols], _now()))

    def set_confirmation_request(self, project: str, lit_id: str, sha: str, checkpoint_id: str) -> None:
        self._x("INSERT OR IGNORE INTO confirmations (checkpoint_id, project, lit_id, sha256) VALUES (?, ?, ?, ?)",
                (checkpoint_id, project, key(lit_id), sha))
        self._x("UPDATE fulltext SET confirm_checkpoint = ? WHERE project = ? AND lit_id = ? AND sha256 = ?",
                (checkpoint_id, project, key(lit_id), sha))

    def confirmation(self, checkpoint_id: str) -> dict | None:
        rows = self._q("SELECT * FROM confirmations WHERE checkpoint_id = ?", (checkpoint_id,))
        return rows[0] if rows else None

    def answer_confirmation(self, checkpoint_id: str, verdict: str, resolution: str) -> None:
        self._x("UPDATE confirmations SET verdict = ?, resolution = ? WHERE checkpoint_id = ?",
                (verdict, resolution, checkpoint_id))

    def identifiers_changed(self, project: str, lit_id: str) -> None:
        """An agent changed the title, DOI or URL: the bound file needs the PI again, and so
        does any file registered for this entry from now on."""
        self._x("INSERT OR IGNORE INTO ident_edits (project, lit_id, at) VALUES (?, ?, ?)",
                (project, key(lit_id), _now()))
        self._x("UPDATE fulltext SET needs_confirmation = 'the title, DOI or URL changed after registration', "
                "confirm_checkpoint = NULL WHERE project = ? AND lit_id = ?", (project, key(lit_id)))

    def identifiers_edited(self, project: str, lit_id: str) -> bool:
        return bool(self._q("SELECT 1 FROM ident_edits WHERE project = ? AND lit_id = ?", (project, key(lit_id))))

    # -- full-text requests --
    def add_request(self, project: str, lit_id: str, checkpoint_id: str, status: str = "open",
                    waived: bool = False, resolution: str | None = None) -> None:
        self._x("INSERT OR IGNORE INTO requests (checkpoint_id, project, lit_id, status, waived, resolution) "
                "VALUES (?, ?, ?, ?, ?, ?)", (checkpoint_id, project, key(lit_id), status, int(waived), resolution))

    def requests(self, project: str, lit_id: str) -> list[dict]:
        return self._q("SELECT * FROM requests WHERE project = ? AND lit_id = ?", (project, key(lit_id)))

    def request(self, checkpoint_id: str) -> dict | None:
        rows = self._q("SELECT * FROM requests WHERE checkpoint_id = ?", (checkpoint_id,))
        return rows[0] if rows else None

    def close_request(self, checkpoint_id: str, waived: bool, resolution: str) -> None:
        self._x("UPDATE requests SET status = 'resolved', waived = ?, resolution = ? WHERE checkpoint_id = ?",
                (int(waived), resolution, checkpoint_id))

    # -- queue --
    def queue_add(self, project: str, checkpoint_id: str, decision_id: str, question: str, options: list,
                  recommended: str, why: str, claims: list, parks: str | None, answer: str | None = None,
                  seen: bool = False) -> None:
        self._x("INSERT OR IGNORE INTO queue (checkpoint_id, project, decision_id, decision_key, question, options, "
                "recommended, why, claims, parks, created_at, answer, seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkpoint_id, project, decision_id.strip(), key(decision_id), question, json.dumps(options), recommended, why,
                 json.dumps(claims or []), parks, _now(), answer, int(seen)))

    def _entry(self, row: dict) -> dict:
        return {**row, "options": json.loads(row["options"] or "[]"), "claims": json.loads(row["claims"] or "[]")}

    def queue_entry(self, checkpoint_id: str) -> dict | None:
        rows = self._q("SELECT * FROM queue WHERE checkpoint_id = ?", (checkpoint_id,))
        return self._entry(rows[0]) if rows else None

    def queued_decision(self, project: str, decision_id) -> dict | None:
        rows = self._q("SELECT * FROM queue WHERE project = ? AND decision_key = ?", (project, key(decision_id)))
        return self._entry(rows[0]) if rows else None

    def queue(self, project: str) -> list[dict]:
        return [self._entry(r) for r in
                self._q("SELECT * FROM queue WHERE project = ? ORDER BY created_at, checkpoint_id", (project,))]

    def answer(self, checkpoint_id: str, answer: str) -> None:
        self._x("UPDATE queue SET answer = ? WHERE checkpoint_id = ? AND answer IS NULL", (answer, checkpoint_id))

    def mark_seen(self, checkpoint_ids: list[str]) -> None:
        for c in checkpoint_ids:
            self._x("UPDATE queue SET seen = 1 WHERE checkpoint_id = ?", (c,))
