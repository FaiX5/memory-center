"""Lifecycle ledger: derived, rebuildable audit/index state.

The ledger is not the content store. Content lives in the Obsidian vault;
state.db is untouched. If the ledger is lost, sources and versions can be
rebuilt from the vault. Tables are deliberately small and append-only where
possible.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sources (
  source_id TEXT PRIMARY KEY,
  path TEXT NOT NULL,
  kind TEXT NOT NULL,
  trust TEXT NOT NULL,
  status TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0,
  mtime REAL NOT NULL DEFAULT 0,
  indexed_at REAL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  memory_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  content_hash TEXT NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0,
  action TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  actor TEXT NOT NULL DEFAULT 'plugin',
  session_id TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL DEFAULT '',
  snapshot TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'current',
  created_at REAL NOT NULL,
  UNIQUE(memory_id, seq)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  action TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'plugin',
  session_id TEXT NOT NULL DEFAULT '',
  source_id TEXT NOT NULL DEFAULT '',
  memory_id TEXT NOT NULL DEFAULT '',
  project TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'ok'
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  status TEXT NOT NULL,
  total INTEGER NOT NULL DEFAULT 0,
  processed INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  started_at REAL NOT NULL,
  finished_at REAL,
  error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS quarantine (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT NOT NULL,
  reason TEXT NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS extraction_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER NOT NULL,
  session_id TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  dedupe_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  run_after REAL NOT NULL DEFAULT 0,
  worker TEXT,
  started_at REAL,
  updated_at REAL NOT NULL,
  last_error TEXT NOT NULL DEFAULT '',
  user_message TEXT NOT NULL,
  message_ts REAL,
  source TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS extraction_checkpoints (
  session_id TEXT PRIMARY KEY,
  last_message_id INTEGER NOT NULL DEFAULT 0,
  last_ts REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS extraction_results (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  predicate TEXT NOT NULL DEFAULT '',
  value TEXT NOT NULL DEFAULT '',
  fact_key TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0,
  action TEXT NOT NULL DEFAULT '',
  memory_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS extraction_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  run_after REAL NOT NULL DEFAULT 0,
  worker TEXT,
  started_at REAL,
  updated_at REAL NOT NULL,
  last_error TEXT NOT NULL DEFAULT '',
  content_hash TEXT,
  message_count INTEGER NOT NULL DEFAULT 0,
  last_message_id INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS archive_checkpoint (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  last_session_id TEXT NOT NULL DEFAULT '',
  last_ts REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_index (
  session_id TEXT PRIMARY KEY,
  path TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  message_count INTEGER NOT NULL DEFAULT 0,
  last_message_id INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_extraction_queue ON extraction_jobs(status, run_after, id);
CREATE INDEX IF NOT EXISTS idx_archive_queue ON archive_jobs(status, run_after, id);
CREATE INDEX IF NOT EXISTS idx_extraction_results_job ON extraction_results(job_id);
CREATE INDEX IF NOT EXISTS idx_versions_memory ON versions(memory_id, seq);
CREATE INDEX IF NOT EXISTS idx_events_action ON events(action, ts);
CREATE INDEX IF NOT EXISTS idx_events_memory ON events(memory_id);
"""


class Ledger:
    def __init__(self, path: str | None = None):
        self.path = str(path or "")
        if not self.path:
            raise ValueError("ledger path is required")
        self._conn: sqlite3.Connection | None = None

    # -- lifecycle ---------------------------------------------------------
    def connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        self._conn = conn
        return conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "Ledger":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- writes ------------------------------------------------------------
    def record_event(
        self,
        action: str,
        *,
        actor: str = "plugin",
        session_id: str = "",
        source_id: str = "",
        memory_id: str = "",
        project: str = "",
        detail: Any = None,
        status: str = "ok",
    ) -> int:
        conn = self.connect()
        payload = json.dumps(detail if detail is not None else {}, ensure_ascii=False, sort_keys=True, default=str)
        cur = conn.execute(
            "INSERT INTO events(ts, action, actor, session_id, source_id, memory_id, project, detail, status)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), action, actor, session_id, source_id, memory_id, project, payload, status),
        )
        conn.commit()
        return int(cur.lastrowid)

    def add_version(
        self,
        memory_id: str,
        *,
        seq: int,
        content_hash: str,
        bytes: int = 0,
        action: str,
        reason: str = "",
        actor: str = "plugin",
        session_id: str = "",
        path: str = "",
        snapshot: str = "",
        source_sync: dict[str, Any] | None = None,
    ) -> int:
        conn = self.connect()
        cur = conn.execute(
            "INSERT INTO versions(memory_id, seq, content_hash, bytes, action, reason, actor, session_id,"
            " path, snapshot, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                memory_id,
                seq,
                content_hash,
                int(bytes),
                action,
                reason,
                actor,
                session_id,
                path,
                snapshot,
                "current",
                time.time(),
            ),
        )
        version_id = int(cur.lastrowid)
        conn.execute(
            "UPDATE versions SET status='superseded' WHERE memory_id=? AND id<>? AND status='current'",
            (memory_id, version_id),
        )
        # Keep the source row in step with the version we just wrote.  Callers
        # may supply source_sync (full file bytes/mtime) for explicit control;
        # otherwise the current file is authoritative whenever a path exists.
        if source_sync is not None:
            conn.execute(
                "UPDATE sources SET content_hash=?, bytes=?, mtime=? WHERE source_id=?",
                (
                    source_sync["content_hash"],
                    int(source_sync["bytes"]),
                    float(source_sync["mtime"]),
                    memory_id,
                ),
            )
        elif path:
            try:
                stat = os.stat(path)
            except OSError:
                stat = None
            if stat is not None:
                conn.execute(
                    "UPDATE sources SET content_hash=?, bytes=?, mtime=? WHERE source_id=?",
                    (content_hash, stat.st_size, stat.st_mtime, memory_id),
                )
        conn.commit()
        return version_id

    def add_source(
        self,
        source_id: str,
        path: str,
        *,
        kind: str,
        trust: str,
        status: str,
        content_hash: str,
        bytes: int = 0,
        mtime: float = 0.0,
    ) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO sources(source_id, path, kind, trust, status, content_hash, bytes, mtime, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id) DO UPDATE SET path=excluded.path, kind=excluded.kind,"
            " trust=excluded.trust, status=excluded.status, content_hash=excluded.content_hash,"
            " bytes=excluded.bytes, mtime=excluded.mtime",
            (source_id, path, kind, trust, status, content_hash, int(bytes), float(mtime), time.time()),
        )
        conn.commit()

    def record_job(
        self,
        name: str,
        *,
        status: str = "running",
        total: int = 0,
        processed: int = 0,
        failed: int = 0,
        error: str = "",
    ) -> int:
        conn = self.connect()
        cur = conn.execute(
            "INSERT INTO jobs(name, status, total, processed, failed, started_at, finished_at, error)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (name, status, int(total), int(processed), int(failed), time.time(),
             time.time() if status != "running" else None, error),
        )
        conn.commit()
        return int(cur.lastrowid)

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"status", "total", "processed", "failed", "finished_at", "error"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"job fields not updatable: {sorted(unknown)}")
        assignments = ", ".join(f"{k}=?" for k in fields)
        conn = self.connect()
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id=?", (*fields.values(), job_id))
        conn.commit()

    def add_quarantine(self, path: str, reason: str, bytes: int = 0, sha256: str = "") -> int:
        conn = self.connect()
        cur = conn.execute(
            "INSERT INTO quarantine(path, reason, bytes, sha256, created_at) VALUES(?,?,?,?,?)",
            (path, reason, int(bytes), sha256, time.time()),
        )
        conn.commit()
        return int(cur.lastrowid)

    # -- automatic extraction queue ---------------------------------------
    def enqueue_extraction(
        self,
        *,
        message_id: int,
        session_id: str,
        content_hash: str,
        dedupe_key: str,
        user_message: str,
        message_ts: float | None = None,
        source: str = "",
    ) -> dict[str, Any]:
        conn = self.connect()
        now = time.time()
        cur = conn.execute(
            "INSERT INTO extraction_jobs(message_id, session_id, content_hash, dedupe_key, status,"
            " attempts, run_after, updated_at, user_message, message_ts, source)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(dedupe_key) DO NOTHING",
            (int(message_id), session_id, content_hash, dedupe_key, "pending", 0, now, now, user_message, message_ts, source),
        )
        conn.commit()
        if cur.rowcount == 0:
            row = conn.execute("SELECT * FROM extraction_jobs WHERE dedupe_key=?", (dedupe_key,)).fetchone()
            return {"ok": True, "deduplicated": True, "job": dict(row) if row else None}
        row = conn.execute("SELECT * FROM extraction_jobs WHERE id=?", (int(cur.lastrowid),)).fetchone()
        return {"ok": True, "deduplicated": False, "job": dict(row) if row else None}

    def next_extraction_job(self, worker: str, now: float | None = None, limit: int = 1) -> dict[str, Any] | None:
        conn = self.connect()
        now = time.time() if now is None else float(now)
        row = conn.execute(
            "SELECT * FROM extraction_jobs WHERE status='pending' AND run_after<=? "
            "ORDER BY run_after, id LIMIT ?",
            (now, int(limit)),
        ).fetchone()
        if row is None:
            return None
        job_id = int(row["id"])
        conn.execute(
            "UPDATE extraction_jobs SET status='running', worker=?, started_at=?, updated_at=? WHERE id=?",
            (worker, now, now, job_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM extraction_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def reclaim_stale_extraction_jobs(
        self,
        now: float | None = None,
        lease_seconds: float = 120,
        max_attempts: int = 5,
    ) -> int:
        """Return jobs whose worker died while holding them.

        A crash between claim and finish leaves a row in ``running``.  On the
        next worker tick those rows are requeued (or failed after the attempt
        budget) so a restart cannot silently strand extraction work.
        """
        conn = self.connect()
        now = time.time() if now is None else float(now)
        cutoff = now - float(lease_seconds)
        rows = conn.execute(
            "SELECT id, attempts FROM extraction_jobs"
            " WHERE status='running' AND started_at IS NOT NULL AND started_at<? ORDER BY id",
            (cutoff,),
        ).fetchall()
        if not rows:
            return 0
        for row in rows:
            attempts = int(row["attempts"] or 0) + 1
            status = "failed" if attempts >= int(max_attempts) else "pending"
            conn.execute(
                "UPDATE extraction_jobs SET status=?, attempts=?, worker=NULL,"
                " run_after=?, updated_at=?, last_error=? WHERE id=?",
                (
                    status,
                    attempts,
                    now if status == "pending" else now,
                    now,
                    "extraction worker restart (lease expired)" if status == "pending" else "lease expired",
                    int(row["id"]),
                ),
            )
        conn.commit()
        return len(rows)

    def finish_extraction_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str = "",
        result: list[dict[str, Any]] | None = None,
    ) -> None:
        conn = self.connect()
        conn.execute(
            "UPDATE extraction_jobs SET status=?, last_error=?, updated_at=? WHERE id=?",
            (status, error[:1000], time.time(), int(job_id)),
        )
        for item in result or []:
            conn.execute(
                "INSERT INTO extraction_results(job_id, message_id, subject, predicate, value, fact_key,"
                " confidence, action, memory_id, status, detail, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    int(job_id),
                    int(item.get("message_id") or 0),
                    str(item.get("subject") or ""),
                    str(item.get("predicate") or ""),
                    str(item.get("value") or ""),
                    str(item.get("fact_key") or ""),
                    float(item.get("confidence") or 0.0),
                    str(item.get("action") or ""),
                    str(item.get("memory_id") or ""),
                    str(item.get("status") or ""),
                    json.dumps(item.get("detail") or {}, ensure_ascii=False, sort_keys=True, default=str),
                    time.time(),
                ),
            )
        conn.commit()

    def extraction_checkpoint(self, session_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM extraction_checkpoints WHERE session_id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def set_extraction_checkpoint(self, session_id: str, message_id: int, ts: float) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO extraction_checkpoints(session_id, last_message_id, last_ts, updated_at)"
            " VALUES(?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET"
            " last_message_id=MAX(last_message_id, excluded.last_message_id),"
            " last_ts=MAX(last_ts, excluded.last_ts), updated_at=excluded.updated_at",
            (session_id, int(message_id), float(ts), time.time()),
        )
        conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        conn = self.connect()
        row = conn.execute("SELECT value FROM extraction_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: Any) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO extraction_meta(key, value, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (str(key), str(value), time.time()),
        )
        conn.commit()

    def pending_extraction_count(self) -> int:
        conn = self.connect()
        return int(conn.execute("SELECT COUNT(*) FROM extraction_jobs WHERE status='pending'").fetchone()[0])

    # -- session archive queue --------------------------------------------
    def enqueue_archive(
        self,
        session_id: str,
        *,
        content_hash: str = "",
        message_count: int = 0,
        last_message_id: int = 0,
    ) -> dict[str, Any]:
        conn = self.connect()
        now = time.time()
        conn.execute(
            "INSERT INTO archive_jobs(session_id, status, attempts, run_after, updated_at, content_hash,"
            " message_count, last_message_id) VALUES(?,'pending',0,0,?,?,?,?)"
            " ON CONFLICT(session_id) DO UPDATE SET status='pending', run_after=0,"
            " content_hash=COALESCE(NULLIF(excluded.content_hash,''), archive_jobs.content_hash),"
            " message_count=excluded.message_count, last_message_id=excluded.last_message_id",
            (session_id, now, content_hash, int(message_count), int(last_message_id)),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM archive_jobs WHERE session_id=?", (session_id,)).fetchone()
        return {"ok": True, "job": dict(row) if row else None}

    def next_archive_job(self, worker: str, now: float | None = None, limit: int = 1) -> dict[str, Any] | None:
        conn = self.connect()
        now = time.time() if now is None else float(now)
        row = conn.execute(
            "SELECT * FROM archive_jobs WHERE status='pending' AND run_after<=? "
            "ORDER BY run_after, id LIMIT ?",
            (now, int(limit)),
        ).fetchone()
        if row is None:
            return None
        job_id = int(row["id"])
        conn.execute(
            "UPDATE archive_jobs SET status='running', worker=?, started_at=?, updated_at=? WHERE id=?",
            (worker, now, now, job_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM archive_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def finish_archive_job(self, job_id: int, *, status: str, error: str = "") -> None:
        conn = self.connect()
        conn.execute(
            "UPDATE archive_jobs SET status=?, last_error=?, updated_at=? WHERE id=?",
            (status, error[:1000], time.time(), int(job_id)),
        )
        conn.commit()

    def archive_checkpoint_row(self) -> dict[str, Any] | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM archive_checkpoint WHERE id=1").fetchone()
        return dict(row) if row else None

    def set_archive_checkpoint(self, last_session_id: str, last_ts: float) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO archive_checkpoint(id, last_session_id, last_ts, updated_at) VALUES(1,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET last_session_id=excluded.last_session_id,"
            " last_ts=MAX(last_ts, excluded.last_ts), updated_at=excluded.updated_at",
            (last_session_id, float(last_ts), time.time()),
        )
        conn.commit()

    def archive_index_get(self, session_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM archive_index WHERE session_id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def archive_index_upsert(
        self,
        session_id: str,
        *,
        path: str,
        content_hash: str,
        message_count: int,
        last_message_id: int,
    ) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO archive_index(session_id, path, content_hash, message_count, last_message_id, updated_at)"
            " VALUES(?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET"
            " path=excluded.path, content_hash=excluded.content_hash,"
            " message_count=excluded.message_count, last_message_id=excluded.last_message_id,"
            " updated_at=excluded.updated_at",
            (session_id, path, content_hash, int(message_count), int(last_message_id), time.time()),
        )
        conn.commit()

    # -- reads -------------------------------------------------------------
    def latest_version(self, memory_id: str) -> dict[str, Any] | None:
        conn = self.connect()
        row = conn.execute(
            "SELECT * FROM versions WHERE memory_id=? AND status='current' ORDER BY seq DESC LIMIT 1",
            (memory_id,),
        ).fetchone()
        return dict(row) if row else None

    def version_by_content_hash(self, content_hash: str, status: str = "current") -> dict[str, Any] | None:
        """Find the current memory whose exact body hash matches.

        Versions store the body hash, so this lets writes detect a fact that
        already exists under a different title or project.
        """
        conn = self.connect()
        row = conn.execute(
            "SELECT memory_id, seq, content_hash, path, status FROM versions "
            "WHERE content_hash=? AND status=? ORDER BY seq DESC LIMIT 1",
            (content_hash, status),
        ).fetchone()
        return dict(row) if row else None

    def version_count(self, memory_id: str) -> int:
        conn = self.connect()
        return int(conn.execute("SELECT COUNT(*) FROM versions WHERE memory_id=?", (memory_id,)).fetchone()[0])

    def events(self, limit: int = 100, action: str | None = None) -> list[dict[str, Any]]:
        conn = self.connect()
        if action:
            rows = conn.execute(
                "SELECT * FROM events WHERE action=? ORDER BY id DESC LIMIT ?", (action, int(limit))
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [self._decode_event(row) for row in rows]

    def counts(self) -> dict[str, int]:
        conn = self.connect()
        out: dict[str, int] = {}
        for table in ("sources", "versions", "events", "jobs", "quarantine"):
            out[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        return out

    @staticmethod
    def _decode_event(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["detail"] = json.loads(item.get("detail") or "{}")
        except json.JSONDecodeError:
            item["detail"] = {"raw": item.get("detail", "")}
        return item

    def backfill_versions(self, memory_id: str, snapshots: Iterable[tuple[int, str, str, str]]) -> int:
        """Insert legacy versions (seq, content_hash, path, snapshot) when missing."""
        conn = self.connect()
        existing = {int(r["seq"]) for r in conn.execute("SELECT seq FROM versions WHERE memory_id=?", (memory_id,))}
        added = 0
        for seq, content_hash, path, snapshot in snapshots:
            if int(seq) in existing:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO versions(memory_id, seq, content_hash, bytes, action, reason, actor,"
                " session_id, path, snapshot, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (memory_id, int(seq), content_hash, len(snapshot.encode("utf-8")), "legacy", "", "plugin",
                 "", path, snapshot, "current", time.time()),
            )
            added += 1
        conn.commit()
        return added