"""Lifecycle ledger: derived, rebuildable audit/index state.

The ledger is not the content store. Content lives in the Obsidian vault;
state.db is untouched. If the ledger is lost, sources and versions can be
rebuilt from the vault. Tables are deliberately small and append-only where
possible.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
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
  last_message_id INTEGER NOT NULL DEFAULT 0,
  lease_expires_at REAL,
  lease_token TEXT,
  last_attempt_at REAL,
  finished_at REAL
);
CREATE TABLE IF NOT EXISTS archive_checkpoint (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  last_session_id TEXT NOT NULL DEFAULT '',
  last_ts REAL NOT NULL DEFAULT 0,
  last_message_id INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_index (
  session_id TEXT PRIMARY KEY,
  profile TEXT NOT NULL DEFAULT 'default',
  path TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  message_count INTEGER NOT NULL DEFAULT 0,
  last_message_id INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  summary_path TEXT NOT NULL DEFAULT '',
  summary_hash TEXT NOT NULL DEFAULT '',
  index_status TEXT NOT NULL DEFAULT 'not_indexed',
  index_attempts INTEGER NOT NULL DEFAULT 0,
  indexed_at REAL,
  last_error TEXT NOT NULL DEFAULT '',
  index_path TEXT NOT NULL DEFAULT '',
  index_hash TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS hermes_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hermes_archive_fts (
  rowid INTEGER PRIMARY KEY,
  session_id TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  ts REAL NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  path TEXT NOT NULL,
  is_summary INTEGER NOT NULL DEFAULT 0,
  UNIQUE(session_id, message_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS hermes_archive_fts_fts USING fts5(
  session_id UNINDEXED,
  message_id UNINDEXED,
  role UNINDEXED,
  ts UNINDEXED,
  content,
  content_hash UNINDEXED,
  path UNINDEXED,
  is_summary UNINDEXED,
  tokenize='unicode61'
);
CREATE INDEX IF NOT EXISTS idx_archive_queue ON archive_jobs(status, run_after, id);
CREATE INDEX IF NOT EXISTS idx_archive_job_lease ON archive_jobs(status, lease_expires_at);
CREATE INDEX IF NOT EXISTS idx_extraction_queue ON extraction_jobs(status, run_after, id);
CREATE INDEX IF NOT EXISTS idx_extraction_results_job ON extraction_results(job_id);
CREATE INDEX IF NOT EXISTS idx_versions_memory ON versions(memory_id, seq);
CREATE INDEX IF NOT EXISTS idx_events_action ON events(action, ts);
CREATE INDEX IF NOT EXISTS idx_events_memory ON events(memory_id);
"""


def _fts_terms(query: str) -> list[str]:
    """Turn a user query into safe FTS5 quoted terms (bounded, lexical)."""
    tokens = [str(t).lower() for t in re.findall(r"\w+", str(query or ""), flags=re.UNICODE)]
    seen: set[str] = set()
    out: list[str] = []
    for token in tokens:
        if len(token) < 3 or token in seen:
            continue
        seen.add(token)
        out.append(token)
        if len(out) >= 12:
            break
    return out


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
        self._ensure_columns(conn)
        self._conn = conn
        return conn

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        """Add columns used by the archive queue/index to older ledgers.

        The ledger remains the only database; these are additive schema
        migrations for the same file, never a new database.
        """
        additions = {
            "jobs": {
                "profile": "TEXT NOT NULL DEFAULT 'default'",
            },
            "extraction_jobs": {
                "profile": "TEXT NOT NULL DEFAULT 'default'",
            },
            "extraction_results": {
                "profile": "TEXT NOT NULL DEFAULT 'default'",
            },
            "archive_jobs": {
                "profile": "TEXT NOT NULL DEFAULT 'default'",
                "lease_expires_at": "REAL",
                "lease_token": "TEXT",
                "last_attempt_at": "REAL",
                "finished_at": "REAL",
            },
            "archive_index": {
                "profile": "TEXT NOT NULL DEFAULT 'default'",
                "summary_path": "TEXT NOT NULL DEFAULT ''",
                "summary_hash": "TEXT NOT NULL DEFAULT ''",
                "index_status": "TEXT NOT NULL DEFAULT 'not_indexed'",
                "index_attempts": "INTEGER NOT NULL DEFAULT 0",
                "indexed_at": "REAL",
                "last_error": "TEXT NOT NULL DEFAULT ''",
                "index_path": "TEXT NOT NULL DEFAULT ''",
                "index_hash": "TEXT NOT NULL DEFAULT ''",
            },
            "archive_checkpoint": {
                "last_message_id": "INTEGER NOT NULL DEFAULT 0",
            },
        }
        for table, columns in additions.items():
            existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
            for column, ddl in columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        # archive_index.profile is new, so older ledgers carry no profile for
        # indexed sessions. Derive it from the matching archive_jobs row (one
        # per session_id), defaulting to 'default'. Only rows still on the
        # default/empty value are rewritten, so re-opening stays idempotent
        # and never overwrites a profile the index already carries.
        conn.execute(
            "UPDATE archive_index"
            " SET profile = COALESCE(("
            "   SELECT aj.profile FROM archive_jobs aj"
            "    WHERE aj.session_id = archive_index.session_id"
            "      AND aj.profile IS NOT NULL AND aj.profile <> ''),"
            "   'default')"
            " WHERE (profile IS NULL OR profile = '' OR profile = 'default')"
            "   AND EXISTS (SELECT 1 FROM archive_jobs aj"
            "                WHERE aj.session_id = archive_index.session_id"
            "                  AND aj.profile IS NOT NULL AND aj.profile <> 'default')"
        )
        conn.commit()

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
        profile: str = "default",
    ) -> int:
        conn = self.connect()
        cur = conn.execute(
            "INSERT INTO jobs(name, profile, status, total, processed, failed, started_at, finished_at, error)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (name, profile, status, int(total), int(processed), int(failed), time.time(),
             time.time() if status != "running" else None, error),
        )
        conn.commit()
        return int(cur.lastrowid)

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"status", "total", "processed", "failed", "finished_at", "error", "profile"}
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
        profile: str = "default",
    ) -> dict[str, Any]:
        conn = self.connect()
        now = time.time()
        cur = conn.execute(
            "INSERT INTO extraction_jobs(message_id, session_id, content_hash, dedupe_key, status, profile,"
            " attempts, run_after, updated_at, user_message, message_ts, source)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(dedupe_key) DO NOTHING",
            (int(message_id), session_id, content_hash, dedupe_key, "pending", profile, 0, now, now, user_message, message_ts, source),
        )
        conn.commit()
        if cur.rowcount == 0:
            row = conn.execute("SELECT * FROM extraction_jobs WHERE dedupe_key=?", (dedupe_key,)).fetchone()
            return {"ok": True, "deduplicated": True, "job": dict(row) if row else None}
        row = conn.execute("SELECT * FROM extraction_jobs WHERE id=?", (int(cur.lastrowid),)).fetchone()
        return {"ok": True, "deduplicated": False, "job": dict(row) if row else None}

    def next_extraction_job(
        self,
        worker: str,
        now: float | None = None,
        limit: int = 1,
        profile: str | None = None,
    ) -> dict[str, Any] | None:
        conn = self.connect()
        now = time.time() if now is None else float(now)
        sql = "SELECT * FROM extraction_jobs WHERE status='pending' AND run_after<=?"
        params: list[Any] = [now]
        if profile is not None:
            sql += " AND profile=?"
            params.append(profile)
        sql += " ORDER BY run_after, id LIMIT ?"
        params.append(int(limit))
        row = conn.execute(sql, params).fetchone()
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
        conn.execute(
            "UPDATE extraction_results SET profile=(SELECT profile FROM extraction_jobs WHERE id=?) WHERE job_id=?",
            (int(job_id), int(job_id)),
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
        profile: str = "default",
    ) -> dict[str, Any]:
        """Insert or refresh a per-session archive job without resetting a lease.

        A job that is currently running is left alone: the worker will see the
        newer message_count/last_message_id on its next pass.  Finished or
        queued jobs are rescheduled immediately, so duplicate calls do not
        queue duplicates.  The profile is recorded for per-profile queues;
        re-enqueueing an existing session never rewrites its historical profile.
        """
        conn = self.connect()
        now = time.time()
        conn.execute(
            "INSERT INTO archive_jobs(session_id, profile, status, attempts, run_after, updated_at, content_hash,"
            " message_count, last_message_id) VALUES(?,?,'pending',0,0,?,?,?,?)"
            " ON CONFLICT(session_id) DO UPDATE SET"
            " status=CASE WHEN archive_jobs.status='running' THEN 'running' ELSE 'pending' END,"
            " run_after=CASE WHEN archive_jobs.status='running' THEN archive_jobs.run_after ELSE 0 END,"
            " content_hash=COALESCE(NULLIF(excluded.content_hash,''), archive_jobs.content_hash),"
            " message_count=excluded.message_count, last_message_id=excluded.last_message_id,"
            " updated_at=excluded.updated_at",
            (session_id, profile, now, content_hash, int(message_count), int(last_message_id)),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM archive_jobs WHERE session_id=?", (session_id,)).fetchone()
        return {"ok": True, "job": dict(row) if row else None}

    def retry_failed_extraction_jobs(
        self,
        *,
        max_attempts: int = 3,
        profile: str | None = None,
        now: float | None = None,
    ) -> int:
        """Requeue eligible failed extraction jobs for a retry.

        Only rows in ``failed`` with ``attempts < max_attempts`` are requeued,
        immediately and with no backoff, so the extract job can recover from a
        transient failure (or a patched merge.py) without waiting for a cron.
        Running jobs, queued jobs and exhausted jobs are never touched; this is
        a retry of eligible work, not a reset of failed work.
        """
        conn = self.connect()
        now = time.time() if now is None else float(now)
        sql = (
            "UPDATE extraction_jobs SET status='pending', run_after=?, updated_at=?"
            " WHERE status='failed' AND attempts < ? AND (run_after IS NULL OR run_after<=?)"
        )
        params: list[Any] = [now, now, int(max_attempts), now]
        if profile is not None:
            sql += " AND profile=?"
            params.append(profile)
        cur = conn.execute(sql, params)
        conn.commit()
        return int(cur.rowcount)

    def reclaim_stale_archive_jobs(
        self,
        now: float | None = None,
        _lease_seconds: float = 180.0,
        profile: str | None = None,
    ) -> int:
        """Return orphaned running leases to the pending queue.

        A worker that dies between claiming and finishing leaves a running row;
        this reclaims it once its lease expiry has passed so a restart or a later
        drain can pick the session up.  Lease expiry is a recovery mechanism, not
        a reason to delete archive work.  ``_lease_seconds`` is retained for API
        compatibility; the decision uses the row's ``lease_expires_at``.
        """
        conn = self.connect()
        now = time.time() if now is None else float(now)
        cutoff = now
        sql = (
            "UPDATE archive_jobs SET status='pending', run_after=?, worker=NULL, lease_token=NULL,"
            " lease_expires_at=NULL, last_error='lease expired', updated_at=?"
            " WHERE status='running' AND (lease_expires_at IS NULL OR lease_expires_at < ?)"
        )
        params: list[Any] = [now, now, cutoff]
        if profile is not None:
            sql += " AND profile=?"
            params.append(profile)
        cur = conn.execute(sql, params)
        conn.commit()
        return int(cur.rowcount)

    def next_archive_job(
        self,
        worker: str,
        now: float | None = None,
        limit: int = 1,
        lease_seconds: float = 180.0,
        profile: str | None = None,
    ) -> dict[str, Any] | None:
        """Claim one pending job with a fresh lease token.

        The claim is conditional on the row still being pending, so two workers
        cannot take the same session.  The returned row carries the token the
        worker must present when finishing.
        """
        conn = self.connect()
        now = time.time() if now is None else float(now)
        lease_seconds = max(1.0, float(lease_seconds))
        self.reclaim_stale_archive_jobs(now, lease_seconds, profile=profile)
        sql = "SELECT * FROM archive_jobs WHERE status='pending' AND run_after<=?"
        params: list[Any] = [now]
        if profile is not None:
            sql += " AND profile=?"
            params.append(profile)
        sql += " ORDER BY run_after, id LIMIT ?"
        params.append(int(limit))
        row = conn.execute(sql, params).fetchone()
        if row is None:
            return None
        job_id = int(row["id"])
        token = uuid.uuid4().hex
        cur = conn.execute(
            "UPDATE archive_jobs SET status='running', worker=?, started_at=?, last_attempt_at=?,"
            " attempts=attempts+1, lease_token=?, lease_expires_at=?, updated_at=?"
            " WHERE id=? AND status='pending'",
            (worker, now, now, token, now + lease_seconds, now, job_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return None
        conn.commit()
        row = conn.execute("SELECT * FROM archive_jobs WHERE id=?", (job_id,)).fetchone()
        result = dict(row) if row else None
        if result is not None:
            result["lease_token"] = token
        return result

    def finish_archive_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str = "",
        lease_token: str | None = None,
        run_after: float | None = None,
    ) -> None:
        """Finish or defer a job, optionally guarded by its lease token.

        A stale worker cannot overwrite a job that another worker has reclaimed;
        if the token does not match the update is a no-op.  Deferred jobs use
        ``run_after`` for bounded retry backoff.
        """
        conn = self.connect()
        now = time.time()
        if lease_token is not None:
            cur = conn.execute(
                "UPDATE archive_jobs SET status=?, last_error=?, updated_at=?, lease_token=NULL,"
                " lease_expires_at=NULL, finished_at=?, run_after=COALESCE(?, run_after)"
                " WHERE id=? AND lease_token=?",
                (
                    status,
                    error[:1000],
                    now,
                    now if status != "pending" else None,
                    run_after,
                    int(job_id),
                    lease_token,
                ),
            )
        else:
            cur = conn.execute(
                "UPDATE archive_jobs SET status=?, last_error=?, updated_at=?, lease_token=NULL,"
                " lease_expires_at=NULL, finished_at=?, run_after=COALESCE(?, run_after)"
                " WHERE id=?",
                (
                    status,
                    error[:1000],
                    now,
                    now if status != "pending" else None,
                    run_after,
                    int(job_id),
                ),
            )
        conn.commit()
        if cur.rowcount != 1:
            # The lease was reclaimed; leave the new owner's row untouched.
            return

    def archive_checkpoint_row(self) -> dict[str, Any] | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM archive_checkpoint WHERE id=1").fetchone()
        return dict(row) if row else None

    def set_archive_checkpoint(
        self,
        last_session_id: str,
        last_ts: float,
        last_message_id: int = 0,
    ) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO archive_checkpoint(id, last_session_id, last_ts, last_message_id, updated_at)"
            " VALUES(1,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET last_session_id=excluded.last_session_id,"
            " last_ts=MAX(last_ts, excluded.last_ts),"
            " last_message_id=MAX(last_message_id, excluded.last_message_id),"
            " updated_at=excluded.updated_at",
            (last_session_id, float(last_ts), int(last_message_id), time.time()),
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
        summary_path: str | None = None,
        summary_hash: str | None = None,
        index_status: str | None = None,
        index_attempts: int | None = None,
        indexed_at: float | None = None,
        last_error: str | None = None,
        index_path: str | None = None,
        index_hash: str | None = None,
        profile: str | None = None,
    ) -> None:
        conn = self.connect()
        if not profile:
            # Omit profile on an existing row must not downgrade it to the
            # default profile; only new rows fall back to 'default'.
            existing = conn.execute(
                "SELECT profile FROM archive_index WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if existing is not None and str(existing["profile"] or ""):
                profile = str(existing["profile"])
        conn.execute(
            "INSERT INTO archive_index(session_id, profile, path, content_hash, message_count, last_message_id,"
            " updated_at, summary_path, summary_hash, index_status, index_attempts, indexed_at, last_error,"
            " index_path, index_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(session_id) DO UPDATE SET"
            " profile=COALESCE(NULLIF(excluded.profile,''), archive_index.profile),"
            " path=excluded.path, content_hash=excluded.content_hash,"
            " message_count=excluded.message_count, last_message_id=excluded.last_message_id,"
            " updated_at=excluded.updated_at,"
            " summary_path=COALESCE(excluded.summary_path, archive_index.summary_path),"
            " summary_hash=COALESCE(excluded.summary_hash, archive_index.summary_hash),"
            " index_status=COALESCE(excluded.index_status, archive_index.index_status),"
            " index_attempts=excluded.index_attempts, indexed_at=COALESCE(excluded.indexed_at, archive_index.indexed_at),"
            " last_error=COALESCE(excluded.last_error, archive_index.last_error),"
            " index_path=COALESCE(excluded.index_path, archive_index.index_path),"
            " index_hash=COALESCE(excluded.index_hash, archive_index.index_hash)",
            (
                session_id,
                profile or "default",
                path,
                content_hash,
                int(message_count),
                int(last_message_id),
                time.time(),
                summary_path or "",
                summary_hash or "",
                index_status or "not_indexed",
                int(index_attempts or 0),
                indexed_at,
                last_error or "",
                index_path or "",
                index_hash or "",
            ),
        )
        conn.commit()

    def set_index_status(
        self,
        session_id: str,
        *,
        status: str,
        attempts: int | None = None,
        indexed_at: float | None = None,
        error: str | None = None,
    ) -> None:
        conn = self.connect()
        conn.execute(
            "UPDATE archive_index SET index_status=?, index_attempts=COALESCE(?, index_attempts),"
            " indexed_at=COALESCE(?, indexed_at), last_error=COALESCE(?, last_error) WHERE session_id=?",
            (
                status,
                attempts,
                indexed_at,
                error,
                session_id,
            ),
        )
        conn.commit()

    # -- archive FTS / metadata ------------------------------------------
    def _delete_fts_rows(self, conn: sqlite3.Connection, session_id: str, message_ids: Iterable[int]) -> None:
        ids = [int(v) for v in message_ids]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        conn.execute(
            f"DELETE FROM hermes_archive_fts_fts WHERE rowid IN "
            f"(SELECT rowid FROM hermes_archive_fts WHERE session_id=? AND message_id IN ({placeholders}))",
            (session_id, *ids),
        )
        conn.execute(
            f"DELETE FROM hermes_archive_fts WHERE session_id=? AND message_id IN ({placeholders})",
            (session_id, *ids),
        )

    def archive_fts_replace_session(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        """Replace the FTS rows for one session.

        ``messages`` are the canonical transcript records with at least
        ``message_id``, ``role``, ``ts``, ``content``, ``content_hash`` and
        ``path``.  Summaries are included with ``is_summary=1`` so historical
        retrieval can see compression summaries separately.
        """
        conn = self.connect()
        try:
            conn.execute("DELETE FROM hermes_archive_fts_fts WHERE rowid IN "
                         "(SELECT rowid FROM hermes_archive_fts WHERE session_id=?)", (session_id,))
            conn.execute("DELETE FROM hermes_archive_fts WHERE session_id=?", (session_id,))
            for item in messages:
                cur = conn.execute(
                    "INSERT INTO hermes_archive_fts(session_id, message_id, role, ts, content,"
                    " content_hash, path, is_summary) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        session_id,
                        int(item["message_id"]),
                        str(item.get("role") or ""),
                        float(item.get("ts") or 0.0),
                        str(item.get("content") or ""),
                        str(item.get("content_hash") or ""),
                        str(item.get("path") or ""),
                        1 if item.get("is_summary") else 0,
                    ),
                )
                conn.execute(
                    "INSERT INTO hermes_archive_fts_fts(rowid, session_id, message_id, role, ts, content,"
                    " content_hash, path, is_summary) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        int(cur.lastrowid),
                        session_id,
                        int(item["message_id"]),
                        str(item.get("role") or ""),
                        float(item.get("ts") or 0.0),
                        str(item.get("content") or ""),
                        str(item.get("content_hash") or ""),
                        str(item.get("path") or ""),
                        1 if item.get("is_summary") else 0,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def archive_fts_upsert_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        """Insert/update FTS rows for a small batch of newly archived messages."""
        if not messages:
            return
        conn = self.connect()
        try:
            self._delete_fts_rows(conn, session_id, [int(m["message_id"]) for m in messages])
            for item in messages:
                cur = conn.execute(
                    "INSERT INTO hermes_archive_fts(session_id, message_id, role, ts, content,"
                    " content_hash, path, is_summary) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        session_id,
                        int(item["message_id"]),
                        str(item.get("role") or ""),
                        float(item.get("ts") or 0.0),
                        str(item.get("content") or ""),
                        str(item.get("content_hash") or ""),
                        str(item.get("path") or ""),
                        1 if item.get("is_summary") else 0,
                    ),
                )
                conn.execute(
                    "INSERT INTO hermes_archive_fts_fts(rowid, session_id, message_id, role, ts, content,"
                    " content_hash, path, is_summary) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        int(cur.lastrowid),
                        session_id,
                        int(item["message_id"]),
                        str(item.get("role") or ""),
                        float(item.get("ts") or 0.0),
                        str(item.get("content") or ""),
                        str(item.get("content_hash") or ""),
                        str(item.get("path") or ""),
                        1 if item.get("is_summary") else 0,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def archive_fts_search(
        self,
        query: str,
        limit: int = 20,
        *,
        max_sessions: int | None = None,
    ) -> list[dict[str, Any]]:
        """Lexical search over archived user/assistant text and summaries.

        FTS5 is the index; results are capped by session so one chatty session
        cannot fill the whole result set.  Snippets are returned, not full
        message bodies, to keep the retrieval payload small.
        """
        terms = _fts_terms(query)
        if not terms:
            return []
        conn = self.connect()
        match = " OR ".join(f'"{term}"' for term in terms[:12])
        rows = conn.execute(
            "SELECT rowid, session_id, message_id, role, ts, content_hash, path, is_summary,"
            " snippet(hermes_archive_fts_fts, 4, '', '', '…', 24) AS snippet,"
            " bm25(hermes_archive_fts_fts) AS score"
            " FROM hermes_archive_fts_fts"
            " WHERE hermes_archive_fts_fts MATCH ?"
            " ORDER BY bm25(hermes_archive_fts_fts) LIMIT ?",
            (match, max(int(limit) * 10, int(limit))),
        ).fetchall()
        seen_sessions: set[str] = set()
        out: list[dict[str, Any]] = []
        for row in rows:
            session_id = str(row["session_id"])
            if max_sessions is not None and session_id in seen_sessions:
                continue
            seen_sessions.add(session_id)
            out.append(
                {
                    "session_id": session_id,
                    "message_id": int(row["message_id"]),
                    "role": str(row["role"]),
                    "ts": float(row["ts"]),
                    "content_hash": str(row["content_hash"]),
                    "path": str(row["path"]),
                    "is_summary": bool(row["is_summary"]),
                    "snippet": str(row["snippet"] or ""),
                    "score": float(row["score"] or 0.0),
                }
            )
            if max_sessions is not None and len(seen_sessions) >= int(max_sessions):
                break
        return out

    def set_archive_meta(self, key: str, value: Any) -> None:
        conn = self.connect()
        conn.execute(
            "INSERT INTO hermes_meta(key, value, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (str(key), json.dumps(value, ensure_ascii=False, default=str), time.time()),
        )
        conn.commit()

    def get_archive_meta(self, key: str, default: Any = None) -> Any:
        conn = self.connect()
        row = conn.execute("SELECT value FROM hermes_meta WHERE key=?", (str(key),)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return row["value"]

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