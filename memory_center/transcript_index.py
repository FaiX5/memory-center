"""Incremental lexical index for Hermes transcripts and archive markdown.

The automatic history fallback used to walk every ``.md`` file under
``Sessions/`` and ``Archive/`` on every query.  On a ~79 MB vault that is a
repeated full read plus Python string scanning (several seconds per query when
the answer is late in the archive).  This module keeps a persistent SQLite/FTS5
index of that text and updates it as archival writes files.

Lookup flow:
  * ``ensure()`` stats the vault and reads only files whose mtime/size changed
    (or that are new/removed).  A cold index backfills once; afterwards a warm
    lookup stats a few hundred files and reads nothing.
  * ``search()`` asks FTS5 for candidate paths, then reads only those files to
    build the same snippets the legacy scanner produced.

The legacy full walk remains as a correctness fallback if the index cannot be
opened or cannot complete a backfill.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Iterator

INDEX_FILENAME = "transcript_index.sqlite3"
MAX_FILE_BYTES = 2_000_000
EXCLUDE_DIRS = {".obsidian", "_memory_center", "_backup_stubs", "quarantine"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  path TEXT PRIMARY KEY,
  fts_rowid INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  size INTEGER NOT NULL,
  indexed_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  path UNINDEXED,
  text,
  tokenize='unicode61'
);
"""


def index_path(cfg) -> Path:
    """Dedicated index inside the vault's private _memory_center store.

    A relative versions_dir is resolved against the vault root, never the
    process cwd: several test/fixture vaults share a cwd, and a cwd-relative
    index would silently mix documents from every vault it has ever seen.
    """
    versions = getattr(cfg, "versions_dir", "") or ""
    if versions:
        path = Path(versions)
        if not path.is_absolute():
            path = Path(getattr(cfg, "vault_root", "") or ".") / path
        return path.parent / INDEX_FILENAME
    return Path(cfg.memory_root()).parent / "_memory_center" / INDEX_FILENAME


class TranscriptIndex:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30.0)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
            if cols and "fts_rowid" not in cols:
                # Migration from the pre-rowid schema: rebuild the index.
                conn.execute("DROP TABLE IF EXISTS fts")
                conn.execute("DROP TABLE IF EXISTS documents")
                conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # -- discovery ---------------------------------------------------------
    def _roots(self, vault_root: str) -> list[str]:
        roots = [os.path.join(vault_root, "Sessions"), os.path.join(vault_root, "Archive")]
        # Preserve the legacy behaviour of picking up loose Archive/transcripts
        # directories outside those two roots.
        for dirpath, dirnames, _ in os.walk(vault_root):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
            if os.path.basename(dirpath) in {"Archive", "transcripts"} and dirpath not in roots:
                roots.append(dirpath)
        return roots

    def _iter_markdown(self, vault_root: str) -> Iterator[str]:
        seen: set[str] = set()
        for root in self._roots(vault_root):
            if not os.path.isdir(root):
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
                for name in filenames:
                    if not name.endswith(".md"):
                        continue
                    path = os.path.join(dirpath, name)
                    try:
                        if os.path.getsize(path) > MAX_FILE_BYTES:
                            continue
                    except OSError:
                        continue
                    rel = os.path.relpath(path, vault_root).replace(os.sep, "/")
                    if rel in seen:
                        continue
                    seen.add(rel)
                    yield path

    # -- indexing -----------------------------------------------------------
    def _index_one(self, conn: sqlite3.Connection, vault_root: str, abs_path: str) -> bool:
        try:
            st = os.stat(abs_path)
            with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            return False
        rel = os.path.relpath(abs_path, vault_root).replace(os.sep, "/")
        existing = conn.execute("SELECT fts_rowid FROM documents WHERE path=?", (rel,)).fetchone()
        if not text.strip():
            if existing is not None:
                conn.execute("DELETE FROM fts WHERE rowid=?", (int(existing[0]),))
                conn.execute("DELETE FROM documents WHERE path=?", (rel,))
            return True
        if existing is None:
            cur = conn.execute("INSERT INTO fts(path, text) VALUES (?, ?)", (rel, text))
            rowid = cur.lastrowid
            if rowid is None:
                return False
            rowid = int(rowid)
        else:
            rowid = int(existing[0])
            conn.execute("DELETE FROM fts WHERE rowid=?", (rowid,))
            conn.execute("INSERT INTO fts(rowid, path, text) VALUES (?, ?, ?)", (rowid, rel, text))
        conn.execute(
            "INSERT INTO documents(path, fts_rowid, mtime_ns, size, indexed_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET "
            "fts_rowid=excluded.fts_rowid, mtime_ns=excluded.mtime_ns, "
            "size=excluded.size, indexed_at=excluded.indexed_at",
            (rel, rowid, st.st_mtime_ns, st.st_size, time.time()),
        )
        return True

    def ensure(self, vault_root: str, *, timeout_s: float | None = None) -> dict[str, object]:
        """Index new/changed files and forget deleted ones.

        Returns ``ok=False`` only when the supplied timeout expires before the
        batch finishes; the caller can then fall back to the legacy scanner.
        """
        deadline = time.monotonic() + float(timeout_s) if timeout_s is not None else None
        conn = self._connect()
        known = {
            row[0]: (int(row[1]), int(row[2]))
            for row in conn.execute("SELECT path, mtime_ns, size FROM documents")
        }
        current: dict[str, tuple[int, int]] = {}
        changed: list[str] = []
        for abs_path in self._iter_markdown(vault_root):
            rel = os.path.relpath(abs_path, vault_root).replace(os.sep, "/")
            try:
                st = os.stat(abs_path)
            except OSError:
                continue
            current[rel] = (st.st_mtime_ns, st.st_size)
            if known.get(rel) != (st.st_mtime_ns, st.st_size):
                changed.append(abs_path)

        missing = [rel for rel in known if rel not in current]
        if deadline is not None and time.monotonic() > deadline:
            return {
                "ok": False,
                "reason": "deadline",
                "changed": len(changed),
                "indexed": 0,
                "removed": len(missing),
                "total": len(current),
            }

        indexed = 0
        batch: list[str] = []
        with conn:
            for abs_path in changed:
                if deadline is not None and time.monotonic() > deadline:
                    break
                batch.append(abs_path)
                if len(batch) >= 100:
                    for path in batch:
                        if self._index_one(conn, vault_root, path):
                            indexed += 1
                    batch.clear()
            for path in batch:
                if self._index_one(conn, vault_root, path):
                    indexed += 1
            for rel in missing:
                row = conn.execute("SELECT fts_rowid FROM documents WHERE path=?", (rel,)).fetchone()
                if row is not None:
                    conn.execute("DELETE FROM fts WHERE rowid=?", (int(row[0]),))
                conn.execute("DELETE FROM documents WHERE path=?", (rel,))
        complete = indexed == len(changed) and not missing
        return {
            "ok": complete,
            "reason": "" if complete else "deadline",
            "changed": len(changed),
            "indexed": indexed,
            "removed": len(missing),
            "total": len(current),
        }

    # -- lookup -------------------------------------------------------------
    @staticmethod
    def _snippet(text: str, terms: list[str]) -> tuple[str, int]:
        haystack = " ".join(text.split()).lower()
        if not haystack:
            return "", 0
        counts = [haystack.count(t.lower()) for t in terms]
        if not counts or any(c == 0 for c in counts):
            return "", 0
        pos = haystack.find(terms[0].lower())
        start = max(0, pos - 200)
        end = min(len(haystack), pos + len(terms[0]) + 600)
        snippet = haystack[start:end] + ("..." if end < len(haystack) else "")
        return snippet, sum(counts)

    def search(self, terms: list[str], limit: int, vault_root: str) -> tuple[list[dict[str, object]], str]:
        if not terms:
            return [], "no transcripts"
        match = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms[:16])
        try:
            rows = self._connect().execute(
                "SELECT path FROM fts WHERE fts MATCH ? ORDER BY rowid LIMIT ?",
                (match, max(limit * 100, 500)),
            ).fetchall()
        except sqlite3.Error:
            return [], "index error"
        out: list[dict[str, object]] = []
        for (rel,) in rows:
            abs_path = os.path.join(vault_root, rel)
            try:
                with open(abs_path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            snippet, matches = self._snippet(text, terms)
            if not snippet:
                continue
            out.append(
                {
                    "id": f"transcript:{rel}",
                    "source": f"transcript:{rel}",
                    "path": abs_path,
                    "matches": matches,
                    "snippet": snippet,
                    "trust": "archive",
                }
            )
            if len(out) >= limit:
                break
        return out, "ok"


def get_index(cfg) -> TranscriptIndex:
    # Per-call instance.  A process-wide cache keyed only by path would keep a
    # connection to the old inode alive when a caller recreates that path (as
    # isolated tests and repeated fixtures do), silently indexing the stale
    # database instead of the new vault.  Opening SQLite is cheap; the index
    # itself remains persistent on disk.
    return TranscriptIndex(index_path(cfg))


def upsert_files(cfg, paths: list[str | os.PathLike[str]]) -> int:
    """Best-effort index update after archival writes transcripts/cards."""
    idx = get_index(cfg)
    conn = idx._connect()
    vault_root = str(getattr(cfg, "vault_root", ""))
    written = 0
    try:
        with conn:
            for raw in paths:
                abs_path = os.path.abspath(str(raw))
                if not abs_path.startswith(vault_root + os.sep) and abs_path != vault_root:
                    continue
                if not os.path.isfile(abs_path):
                    continue
                if idx._index_one(conn, vault_root, abs_path):
                    written += 1
    finally:
        idx.close()
    return written