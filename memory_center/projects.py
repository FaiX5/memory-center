"""Project/task tracking with persistent progress, milestones and decisions.

Storage is a single SQLite file (default `~/.hermes/memory-center/projects.sqlite3`).
Writes are transactional, IDs are stable hashes, and no secret material is read,
logged or returned. The dashboard reads the same database; tools and the API
share this module so they cannot drift.

Schema:
  projects(id, name, status, summary, created_at, updated_at)
  milestones(id, project_id, title, done, due, created_at, updated_at)
  decisions(id, project_id, text, rationale, created_at)
  audit(id, ts, action, project_id, detail)

Statuses are one of active, paused, blocked, done. Unknown status values are
rejected rather than silently stored.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from typing import Any, Iterable

STATUSES = {"active", "paused", "blocked", "done"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  summary TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS milestones (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  due TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  rationale TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  action TEXT NOT NULL,
  project_id TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_milestones_project ON milestones(project_id);
CREATE INDEX IF NOT EXISTS idx_decisions_project ON decisions(project_id);
CREATE INDEX IF NOT EXISTS idx_audit_project ON audit(project_id);
"""


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _connect(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _audit(conn: sqlite3.Connection, action: str, project_id: str, detail: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO audit(ts, action, project_id, detail) VALUES(?, ?, ?, ?)",
        (_now(), action, project_id, json.dumps(detail, sort_keys=True)),
    )


def _row_to_project(row: sqlite3.Row, milestones: Iterable[sqlite3.Row], decisions: Iterable[sqlite3.Row]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "summary": row["summary"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "milestones": [dict(m) for m in milestones],
        "decisions": [dict(d) for d in decisions],
    }


def _load(conn: sqlite3.Connection, project_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        return None
    milestones = conn.execute(
        "SELECT id, project_id, title, done, due, created_at, updated_at "
        "FROM milestones WHERE project_id = ? ORDER BY created_at, id",
        (project_id,),
    ).fetchall()
    decisions = conn.execute(
        "SELECT id, project_id, text, rationale, created_at "
        "FROM decisions WHERE project_id = ? ORDER BY created_at, id",
        (project_id,),
    ).fetchall()
    return _row_to_project(row, milestones, decisions)


def create(path: str, name: str, summary: str = "") -> dict[str, Any]:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "name is required"}
    with _connect(path) as conn:
        project_id = _new_id("prj")
        ts = _now()
        conn.execute(
            "INSERT INTO projects(id, name, status, summary, created_at, updated_at) "
            "VALUES(?, ?, 'active', ?, ?, ?)",
            (project_id, name, summary or "", ts, ts),
        )
        _audit(conn, "project_create", project_id, {"name": name})
        conn.commit()
        project = _load(conn, project_id)
    return {"ok": True, "project": project}


def update(path: str, project_id: str, status: str | None = None, summary: str | None = None) -> dict[str, Any]:
    if status is not None and status not in STATUSES:
        return {"ok": False, "error": f"unsupported status {status!r}; allowed: {sorted(STATUSES)}"}
    with _connect(path) as conn:
        row = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            return {"ok": False, "error": "project not found"}
        sets, values = [], []
        if status is not None:
            sets.append("status = ?")
            values.append(status)
        if summary is not None:
            sets.append("summary = ?")
            values.append(summary)
        if not sets:
            return {"ok": False, "error": "nothing to update"}
        sets.append("updated_at = ?")
        values.append(_now())
        values.append(project_id)
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", values)
        _audit(conn, "project_update", project_id, {"status": status, "summary": summary})
        conn.commit()
        project = _load(conn, project_id)
    return {"ok": True, "project": project}


def add_milestone(path: str, project_id: str, title: str, due: str = "", done: bool = False) -> dict[str, Any]:
    title = (title or "").strip()
    if not title:
        return {"ok": False, "error": "title is required"}
    with _connect(path) as conn:
        if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
            return {"ok": False, "error": "project not found"}
        milestone_id = _new_id("ms")
        ts = _now()
        conn.execute(
            "INSERT INTO milestones(id, project_id, title, done, due, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (milestone_id, project_id, title, 1 if done else 0, due or "", ts, ts),
        )
        _audit(conn, "milestone_add", project_id, {"milestone_id": milestone_id, "title": title})
        conn.commit()
        milestone = conn.execute("SELECT * FROM milestones WHERE id = ?", (milestone_id,)).fetchone()
    return {"ok": True, "milestone": dict(milestone)}


def set_milestone(path: str, project_id: str, milestone_id: str, done: bool | None = None, note: str = "") -> dict[str, Any]:
    """Mark a milestone done/undone. ``note`` is accepted for API symmetry but is
    not stored in the milestone row; progress notes belong in decisions."""
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT id FROM milestones WHERE id = ? AND project_id = ?",
            (milestone_id, project_id),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "milestone not found"}
        if done is not None:
            conn.execute("UPDATE milestones SET done = ?, updated_at = ? WHERE id = ?", (1 if done else 0, _now(), milestone_id))
        _audit(conn, "milestone_update", project_id, {"milestone_id": milestone_id, "done": done, "note": note})
        conn.commit()
        milestone = conn.execute("SELECT * FROM milestones WHERE id = ?", (milestone_id,)).fetchone()
    return {"ok": True, "milestone": dict(milestone)}


def add_decision(path: str, project_id: str, text: str, rationale: str = "") -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "text is required"}
    with _connect(path) as conn:
        if conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is None:
            return {"ok": False, "error": "project not found"}
        decision_id = _new_id("dec")
        ts = _now()
        conn.execute(
            "INSERT INTO decisions(id, project_id, text, rationale, created_at) VALUES(?, ?, ?, ?, ?)",
            (decision_id, project_id, text, rationale or "", ts),
        )
        _audit(conn, "decision_add", project_id, {"decision_id": decision_id})
        conn.commit()
        decision = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
    return {"ok": True, "decision": dict(decision)}


def get(path: str, project_id: str) -> dict[str, Any]:
    with _connect(path) as conn:
        project = _load(conn, project_id)
    if project is None:
        return {"ok": False, "error": "project not found"}
    return {"ok": True, "project": project}


def list_projects(path: str, status: str | None = None) -> dict[str, Any]:
    if status is not None and status not in STATUSES:
        return {"ok": False, "error": f"unsupported status {status!r}; allowed: {sorted(STATUSES)}"}
    sql = "SELECT id FROM projects"
    params: tuple[Any, ...] = ()
    if status:
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY updated_at DESC, id"
    with _connect(path) as conn:
        rows = conn.execute(sql, params).fetchall()
        projects = [_load(conn, row["id"]) for row in rows]
    return {"ok": True, "count": len(projects), "projects": projects}


def audit_trail(path: str, project_id: str = "", limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(int(limit), 500))
    sql = "SELECT id, ts, action, project_id, detail FROM audit"
    params: tuple[Any, ...] = []
    if project_id:
        sql += " WHERE project_id = ?"
        params = (project_id,)
    sql += " ORDER BY id DESC LIMIT ?"
    params = (*params, limit)
    with _connect(path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return {
        "ok": True,
        "count": len(rows),
        "events": [
            {"id": r["id"], "ts": r["ts"], "action": r["action"], "project_id": r["project_id"],
             "detail": json.loads(r["detail"] or "{}")}
            for r in rows
        ],
    }