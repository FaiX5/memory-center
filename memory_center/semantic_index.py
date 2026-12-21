"""Separate 768-d semantic index for memory_center.

The original ``local-rag/memory.db`` remains the lexical/F5 index and the
source of truth. This module builds a *separate* vector index in its own
SQLite file, so the existing 512-d vectors are never mixed with the Nomic
768-d space.

Schema notes:
* every row is a chunk with a stable ``(namespace, source, origin, chunk_index)``
  key; migration uses ``parent_id`` = the original memory row id, live indexing
  uses ``parent_id`` = 0 and chunks the full source text;
* ``sources`` stores a per-source content signature so a migration can resume
  and skip rows that are already indexed, while picking up edits/deletions;
* writes are per-parent transactions, and the vector index is never activated
  until its meta matches the configured model/dimensions and it passes
  validation.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from .http_embedder import EmbedError, EmbedUnavailable, HttpEmbedder

DEFAULT_SEMANTIC_DB = "/home/admin/.hermes/local-rag/memory-semantic.db"
DEFAULT_MODEL = "nomic-embed-text-v1.5"
DEFAULT_DIMENSIONS = 768


def _now() -> float:
    return time.time()


def _sha256(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _blob(vector: Sequence[float]) -> bytes:
    import array

    return array.array("f", vector).tobytes()


def _vector(blob: bytes, dims: int) -> list[float]:
    import array

    values = array.array("f")
    values.frombytes(blob)
    if len(values) != dims:
        raise ValueError(f"stored vector has {len(values)} dims, expected {dims}")
    return list(values)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0 or nb == 0:
        return 0.0
    return dot / math.sqrt(na * nb)


@dataclass
class MigrationProgress:
    done: int
    total: int
    last_id: int
    skipped: int
    embedded: int
    failed: int
    started_at: float
    last_update: float

    @property
    def eta_seconds(self) -> float:
        elapsed = max(0.001, self.last_update - self.started_at)
        rate = self.done / elapsed
        if rate <= 0:
            return 0.0
        return max(0.0, (self.total - self.done) / rate)


class SemanticIndex:
    """SQLite chunk index with a stateless HTTP embedder."""

    def __init__(
        self,
        db_path: str = DEFAULT_SEMANTIC_DB,
        *,
        dimensions: int = DEFAULT_DIMENSIONS,
        model: str = DEFAULT_MODEL,
        base_url: str = "http://10.10.10.11:8082",
        document_prefix: str = "search_document: ",
        query_prefix: str = "search_query: ",
        timeout: float = 120.0,
        batch_size: int = 8,
        max_batch_tokens: int = 1500,
        retries: int = 3,
        backoff: float = 0.5,
        max_chunk_tokens: int = 1600,
        logger: Any | None = None,
    ) -> None:
        self.db_path = os.path.expanduser(db_path)
        self.dimensions = int(dimensions)
        self.model = model
        self.embedder = HttpEmbedder(
            base_url,
            dimensions=self.dimensions,
            timeout=timeout,
            batch_size=batch_size,
            max_batch_tokens=max_batch_tokens,
            document_prefix=document_prefix,
            query_prefix=query_prefix,
            retries=retries,
            backoff=backoff,
            max_chunk_tokens=max_chunk_tokens,
            logger=logger,
        )
        self._logger = logger
        self._conn: sqlite3.Connection | None = None
        self._init_db()

    # -- connection / schema -------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._conn = conn
        return self._conn

    def _init_db(self) -> None:
        conn = self._connect()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sources (
                namespace TEXT NOT NULL,
                source TEXT NOT NULL,
                signature TEXT NOT NULL,
                origin TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (namespace, source, origin)
            );
            CREATE TABLE IF NOT EXISTS parents (
                namespace TEXT NOT NULL,
                source TEXT NOT NULL,
                parent_id INTEGER NOT NULL,
                parent_hash TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (namespace, source, parent_id)
            );
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                namespace TEXT NOT NULL,
                source TEXT NOT NULL,
                origin TEXT NOT NULL,
                parent_id INTEGER NOT NULL DEFAULT 0,
                chunk_index INTEGER NOT NULL,
                char_start INTEGER,
                char_end INTEGER,
                text TEXT NOT NULL,
                embedding BLOB NOT NULL,
                content_hash TEXT NOT NULL,
                parent_hash TEXT,
                title TEXT,
                kind TEXT,
                confidence REAL,
                importance REAL,
                project TEXT,
                metadata_json TEXT,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                embedded_at REAL NOT NULL,
                UNIQUE(namespace, source, origin, chunk_index)
            );
            CREATE INDEX IF NOT EXISTS idx_memories_source
                ON memories(namespace, source);
            CREATE INDEX IF NOT EXISTS idx_memories_parent
                ON memories(namespace, source, parent_id);
            CREATE TABLE IF NOT EXISTS migration_state (
                run_id TEXT PRIMARY KEY,
                last_id INTEGER NOT NULL,
                updated_at REAL NOT NULL,
                status TEXT NOT NULL
            );
            """
        )
        conn.commit()
        # Record model identity. If a different model/dimension index is found,
        # fail closed rather than mixing spaces.
        row = conn.execute("SELECT value FROM meta WHERE key='model'").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('model', ?)", (self.model,)
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('dimensions', ?)",
                (str(self.dimensions),),
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                ("2",),
            )
            conn.commit()
        else:
            stored_model = row["value"]
            stored_dims = conn.execute(
                "SELECT value FROM meta WHERE key='dimensions'"
            ).fetchone()
            if stored_model != self.model or int(stored_dims["value"]) != self.dimensions:
                raise RuntimeError(
                    "semantic index model/dimension mismatch: "
                    f"db={stored_model}/{stored_dims['value']} "
                    f"config={self.model}/{self.dimensions}"
                )

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # -- meta / validation ---------------------------------------------------

    def status(self) -> dict[str, Any]:
        conn = self._connect()
        count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        sources = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        model = conn.execute("SELECT value FROM meta WHERE key='model'").fetchone()
        dims = conn.execute(
            "SELECT value FROM meta WHERE key='dimensions'"
        ).fetchone()
        return {
            "ok": True,
            "path": self.db_path,
            "model": model["value"] if model else None,
            "dimensions": int(dims["value"]) if dims else None,
            "rows": count,
            "sources": sources,
            "updated_at": _now(),
        }

    def metadata(self) -> dict[str, str]:
        conn = self._connect()
        return {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM meta ORDER BY key")}

    def ready(self) -> bool:
        """True only when the index exists with the expected model/dims."""
        try:
            status = self.status()
            return bool(
                status.get("model") == self.model
                and status.get("dimensions") == self.dimensions
                and status.get("rows", 0) > 0
            )
        except Exception:  # noqa: BLE001
            return False

    # -- indexing ------------------------------------------------------------

    def _upsert_chunks(
        self,
        *,
        namespace: str,
        source: str,
        origin: str,
        parent_id: int,
        parent_hash: str,
        chunks: Sequence[tuple[str, list[float], int, int]],
        metadata: Mapping[str, Any],
    ) -> int:
        conn = self._connect()
        now = _now()
        title = str(metadata.get("title") or "")
        kind = str(metadata.get("kind") or "memory")
        confidence = metadata.get("confidence")
        importance = metadata.get("importance")
        project = str(metadata.get("project") or "")
        metadata_json = json.dumps(metadata, ensure_ascii=False, default=str)
        with conn:
            conn.execute(
                "DELETE FROM memories WHERE namespace=? AND source=? AND origin=?",
                (namespace, source, origin),
            )
            conn.execute(
                "DELETE FROM sources WHERE namespace=? AND source=? AND origin=?",
                (namespace, source, origin),
            )
            for index, (text, vector, char_start, char_end) in enumerate(chunks):
                if len(vector) != self.dimensions:
                    raise EmbedError(
                        f"chunk {index} has {len(vector)} dims, "
                        f"expected {self.dimensions}"
                    )
                conn.execute(
                    """
                    INSERT INTO memories(
                        namespace, source, origin, parent_id, chunk_index,
                        char_start, char_end, text, embedding, content_hash,
                        title, kind, confidence, importance, project,
                        metadata_json, model, dimensions, embedded_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        namespace,
                        source,
                        origin,
                        int(parent_id),
                        int(index),
                        int(char_start),
                        int(char_end),
                        text,
                        _blob(vector),
                        _sha256(namespace, source, text),
                        title,
                        kind,
                        None if confidence is None else float(confidence),
                        None if importance is None else float(importance),
                        project,
                        metadata_json,
                        self.model,
                        self.dimensions,
                        now,
                    ),
                )
            conn.execute(
                """
                INSERT INTO sources(namespace, source, signature, origin, updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(namespace, source, origin)
                DO UPDATE SET signature=excluded.signature,
                              updated_at=excluded.updated_at
                """,
                (namespace, source, _sha256(source), origin, now),
            )
            conn.execute(
                """
                INSERT INTO parents(namespace, source, parent_id, parent_hash, updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(namespace, source, parent_id)
                DO UPDATE SET parent_hash=excluded.parent_hash,
                              updated_at=excluded.updated_at
                """,
                (namespace, source, int(parent_id), parent_hash, now),
            )
        return len(chunks)

    def index_parent(
        self,
        *,
        namespace: str,
        source: str,
        parent_id: int,
        text: str,
        metadata: Mapping[str, Any] | None = None,
        origin: str = "migration",
        max_chars: int | None = None,
    ) -> dict[str, Any]:
        """Index one original memory row (migration) or one source (live)."""
        metadata = dict(metadata or {})
        if max_chars is None:
            max_chars = max(200, int(self.embedder.max_chunk_tokens * 4))
        pieces = _chunk_with_offsets(text, max_chars)
        vectors = self.embedder.embed_batch([piece for piece, _start, _end in pieces])
        chunks: list[tuple[str, list[float], int, int]] = []
        for (piece, start, end), vector in zip(pieces, vectors):
            chunks.append((piece, vector, start, end))
        parent_hash = str(metadata.get("content_hash") or _sha256(text))
        count = self._upsert_chunks(
            namespace=namespace,
            source=source,
            origin=origin,
            parent_id=int(parent_id),
            parent_hash=parent_hash,
            chunks=chunks,
            metadata=metadata,
        )
        return {"chunks": count, "source": source, "parent_id": int(parent_id)}

    def index_source(
        self,
        *,
        namespace: str,
        source: str,
        text: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Index a complete source, replacing all previous chunks for it."""
        metadata = dict(metadata or {})
        metadata.setdefault("title", os.path.basename(source))
        result = self.index_parent(
            namespace=namespace,
            source=source,
            parent_id=0,
            text=text,
            metadata=metadata,
            origin="live",
        )
        # Refresh the source signature from the full text.
        conn = self._connect()
        with conn:
            conn.execute(
                """
                INSERT INTO sources(namespace, source, signature, origin, updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(namespace, source, origin)
                DO UPDATE SET signature=excluded.signature,
                              updated_at=excluded.updated_at
                """,
                (namespace, source, _sha256(source, text), "live", _now()),
            )
        return result

    def delete_source(self, *, namespace: str, source: str) -> int:
        conn = self._connect()
        with conn:
            cur = conn.execute(
                "DELETE FROM memories WHERE namespace=? AND source=?",
                (namespace, source),
            )
            conn.execute(
                "DELETE FROM sources WHERE namespace=? AND source=?",
                (namespace, source),
            )
        return cur.rowcount

    # -- source signatures / reconciliation ----------------------------------

    @staticmethod
    def source_signature(rows: Iterable[sqlite3.Row | Mapping[str, Any]]) -> str:
        h = hashlib.sha256()
        for row in sorted(rows, key=lambda r: str(r["content_hash"])):
            h.update(str(row["content_hash"]).encode("utf-8"))
            h.update(b"\n")
        return h.hexdigest()

    def _source_signature_from_db(self, conn: sqlite3.Connection, namespace: str, source: str) -> str:
        rows = conn.execute(
            "SELECT content_hash FROM memories WHERE namespace=? AND source=?",
            (namespace, source),
        ).fetchall()
        return _sha256(*[str(r["content_hash"]) for r in rows])

    def _has_live_for_source(self, namespace: str, source: str) -> bool:
        conn = self._connect()
        row = conn.execute(
            "SELECT 1 FROM sources WHERE namespace=? AND source=? AND origin='live' LIMIT 1",
            (namespace, source),
        ).fetchone()
        return row is not None

    def _source_has_signature(
        self, namespace: str, source: str, signature: str
    ) -> bool:
        conn = self._connect()
        row = conn.execute(
            "SELECT 1 FROM sources WHERE namespace=? AND source=? AND signature=? LIMIT 1",
            (namespace, source, signature),
        ).fetchone()
        return row is not None

    def count(self, namespace: str) -> int:
        """Number of memories stored for ``namespace``."""
        # NOTE: use the shared connection and do not close it. The semantic
        # index keeps a long-lived connection; closing it here (as an earlier
        # revision did) left self._conn pointing at a closed handle, and the
        # next write failed with "Cannot operate on a closed database".
        conn = self._connect()
        return int(
            conn.execute("SELECT COUNT(*) FROM memories WHERE namespace=?", (namespace,)).fetchone()[0]
        )

    def count_source(self, namespace: str, source: str) -> int:
        """Number of chunks for one source (used for delete guards)."""
        conn = self._connect()
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM memories WHERE namespace=? AND source=?",
                (namespace, source),
            ).fetchone()[0]
        )

    def reconcile(
        self,
        original_db: str,
        *,
        progress: Callable[[MigrationProgress], None] | None = None,
        batch_size: int = 50,
        max_chars: int | None = None,
        stop_after: int | None = None,
    ) -> dict[str, Any]:
        """Idempotently reconcile the semantic index with the original DB.

        Handles new rows, modified rows, and deleted sources. Safe to run
        concurrently with live indexing: writes are per-parent and skip sources
        that already have a matching live index.
        """
        started = _now()
        conn = sqlite3.connect(original_db)
        conn.row_factory = sqlite3.Row
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        done = 0
        skipped = 0
        embedded = 0
        failed = 0
        errors: list[dict[str, Any]] = []
        last_id = 0
        # migration_state lives in the semantic DB; read it there.
        sem = self._connect()
        state = sem.execute(
            "SELECT last_id, status FROM migration_state WHERE run_id='reconcile'"
        ).fetchone()
        last_id = int(state["last_id"]) if state else 0

        rows = conn.execute(
            "SELECT * FROM memories ORDER BY id"
        ).fetchall()
        # Pre-load source signatures from the original DB so a modified row is
        # detected even when its id is below the checkpoint.
        by_source: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_source.setdefault(str(row["source"]), []).append(row)
        source_sigs = {
            source: self.source_signature(src_rows)
            for source, src_rows in by_source.items()
        }
        original_sources = set(by_source)

        # Remove semantic sources that no longer exist.
        semantic_sources = {
            (str(r["namespace"]), str(r["source"]))
            for r in sem.execute("SELECT namespace, source FROM sources")
        }
        for ns, source in list(semantic_sources):
            if source not in original_sources:
                self.delete_source(namespace=ns, source=source)

        for row in rows:
            row_id = int(row["id"])
            if row_id <= last_id:
                # Still verify the source signature; edits below the checkpoint
                # must be picked up.
                pass
            source = str(row["source"] or "")
            namespace = str(row["namespace"] or "vault")
            sig = source_sigs.get(source)
            if sig is None:
                continue
            if self._has_live_for_source(namespace, source):
                # Live indexing is authoritative for this source.
                skipped += 1
                done += 1
                continue
            existing = sem.execute(
                """
                SELECT 1 FROM parents
                WHERE namespace=? AND source=? AND parent_id=? AND parent_hash=?
                LIMIT 1
                """,
                (namespace, source, row_id, str(row["content_hash"] or "")),
            ).fetchone()
            if existing:
                skipped += 1
                done += 1
                continue
            try:
                self.index_parent(
                    namespace=namespace,
                    source=source,
                    parent_id=row_id,
                    text=str(row["text"]),
                    metadata={
                        "title": str(row["source"] or ""),
                        "kind": str(row["kind"] or "memory"),
                        "confidence": row["confidence"],
                        "importance": row["importance"],
                        "project": str(row["project"] or ""),
                        "content_hash": str(row["content_hash"] or ""),
                        "created_at": row["created_at"],
                        "metadata_json": str(row["metadata_json"] or "{}"),
                    },
                    max_chars=max_chars,
                )
                # Refresh the per-source signature with this row included.
                with sem:
                    sem.execute(
                        """
                        INSERT INTO sources(namespace, source, signature, origin, updated_at)
                        VALUES (?,?,?,?,?)
                        ON CONFLICT(namespace, source, origin)
                        DO UPDATE SET signature=excluded.signature,
                                      updated_at=excluded.updated_at
                        """,
                        (namespace, source, sig, "migration", _now()),
                    )
                embedded += 1
                done += 1
            except Exception as exc:  # noqa: BLE001
                failed += 1
                errors.append({"id": row_id, "source": source, "error": str(exc)})
            if progress is not None and (done % batch_size == 0 or done == total):
                progress(
                    MigrationProgress(
                        done=done,
                        total=total,
                        last_id=row_id,
                        skipped=skipped,
                        embedded=embedded,
                        failed=failed,
                        started_at=started,
                        last_update=_now(),
                    )
                )
            if stop_after is not None and done >= stop_after:
                break

        with sem:
            sem.execute(
                """
                INSERT INTO migration_state(run_id, last_id, updated_at, status)
                VALUES ('reconcile', ?, ?, 'done')
                ON CONFLICT(run_id) DO UPDATE SET
                    last_id=excluded.last_id,
                    updated_at=excluded.updated_at,
                    status='done'
                """,
                (last_id, _now()),
            )
        conn.close()
        return {
            "ok": failed == 0,
            "done": done,
            "total": total,
            "skipped": skipped,
            "embedded": embedded,
            "failed": failed,
            "errors": errors[:20],
            "elapsed_seconds": round(_now() - started, 2),
        }

    # -- migration -----------------------------------------------------------

    def migrate(
        self,
        original_db: str,
        *,
        progress: Callable[[MigrationProgress], None] | None = None,
        batch_size: int = 50,
        max_chars: int | None = None,
        stop_after: int | None = None,
        run_id: str = "migrate",
        start_id: int | None = None,
        end_id: int | None = None,
    ) -> dict[str, Any]:
        """Build the semantic index with resumable checkpoints.

        Reads the original DB, indexes each memory row (splitting rows longer
        than the model chunk limit), and records a checkpoint after each batch.
        Rows already represented with a matching source signature are skipped,
        so an interrupted job resumes instead of redoing work. New rows are
        picked up; sources deleted from the original DB are removed.

        ``start_id``/``end_id`` restrict the scan to a row range (inclusive on
        both ends) so several processes can shard one target; ``run_id`` keeps
        the checkpoint separate per shard.
        """
        started = _now()
        conn = sqlite3.connect(original_db)
        conn.row_factory = sqlite3.Row
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        sem = self._connect()
        state = sem.execute(
            "SELECT last_id, status FROM migration_state WHERE run_id=?",
            (run_id,),
        ).fetchone()
        last_id = int(state["last_id"]) if state else 0
        done = 0
        skipped = 0
        embedded = 0
        failed = 0
        errors: list[dict[str, Any]] = []

        sql = "SELECT * FROM memories"
        params: list[Any] = []
        if start_id is not None:
            sql += " WHERE id >= ?"
            params.append(start_id)
        if end_id is not None:
            sql += (" AND" if start_id is not None else " WHERE") + " id <= ?"
            params.append(end_id)
        sql += " ORDER BY id"
        rows = conn.execute(sql, params).fetchall()
        by_source: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_source.setdefault(str(row["source"]), []).append(row)
        source_sigs = {
            source: self.source_signature(src_rows)
            for source, src_rows in by_source.items()
        }
        original_sources = set(by_source)

        if start_id is None and end_id is None:
            # Delete semantic sources that no longer exist (full, unsharded
            # runs only; shards rely on the final reconcile for pruning).
            semantic_sources = {
                (str(r["namespace"]), str(r["source"]))
                for r in sem.execute("SELECT namespace, source FROM sources")
            }
            for ns, source in list(semantic_sources):
                if source not in original_sources:
                    self.delete_source(namespace=ns, source=source)

        for row in rows:
            row_id = int(row["id"])
            source = str(row["source"] or "")
            namespace = str(row["namespace"] or "vault")
            sig = source_sigs.get(source)
            if sig is None:
                continue
            if self._has_live_for_source(namespace, source):
                skipped += 1
                done += 1
                continue
            existing = sem.execute(
                """
                SELECT 1 FROM parents
                WHERE namespace=? AND source=? AND parent_id=? AND parent_hash=?
                LIMIT 1
                """,
                (namespace, source, row_id, str(row["content_hash"] or "")),
            ).fetchone()
            if existing:
                skipped += 1
                done += 1
                continue
            try:
                self.index_parent(
                    namespace=namespace,
                    source=source,
                    parent_id=row_id,
                    text=str(row["text"]),
                    metadata={
                        "title": str(row["source"] or ""),
                        "kind": str(row["kind"] or "memory"),
                        "confidence": row["confidence"],
                        "importance": row["importance"],
                        "project": str(row["project"] or ""),
                        "content_hash": str(row["content_hash"] or ""),
                        "created_at": row["created_at"],
                        "metadata_json": str(row["metadata_json"] or "{}"),
                    },
                    max_chars=max_chars,
                )
                with sem:
                    sem.execute(
                        """
                        INSERT INTO sources(namespace, source, signature, origin, updated_at)
                        VALUES (?,?,?,?,?)
                        ON CONFLICT(namespace, source, origin)
                        DO UPDATE SET signature=excluded.signature,
                                      updated_at=excluded.updated_at
                        """,
                        (namespace, source, sig, "migration", _now()),
                    )
                embedded += 1
                done += 1
            except Exception as exc:  # noqa: BLE001
                failed += 1
                errors.append({"id": row_id, "source": source, "error": str(exc)})
            if progress is not None and (done % batch_size == 0 or done == total):
                progress(
                    MigrationProgress(
                        done=done,
                        total=total,
                        last_id=row_id,
                        skipped=skipped,
                        embedded=embedded,
                        failed=failed,
                        started_at=started,
                        last_update=_now(),
                    )
                )
            if stop_after is not None and done >= stop_after:
                break

        with sem:
            sem.execute(
                """
                INSERT INTO migration_state(run_id, last_id, updated_at, status)
                VALUES (?, ?, ?, 'done')
                ON CONFLICT(run_id) DO UPDATE SET
                    last_id=excluded.last_id,
                    updated_at=excluded.updated_at,
                    status='done'
                """,
                (run_id, last_id, _now()),
            )
        conn.close()
        return {
            "ok": failed == 0,
            "done": done,
            "total": total,
            "skipped": skipped,
            "embedded": embedded,
            "failed": failed,
            "errors": errors[:20],
            "elapsed_seconds": round(_now() - started, 2),
        }

    # -- search --------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        min_score: float = 0.35,
        namespace: str | None = None,
    ) -> list[dict[str, Any]]:
        """Dense search over chunks, aggregated to one result per source/parent."""
        if not query or not query.strip():
            return []
        query_vector = self.embedder.embed_query(query)
        conn = self._connect()
        rows = conn.execute(
            "SELECT * FROM memories"
            + (" WHERE namespace=?" if namespace else "")
            + (" ORDER BY id" if namespace else " ORDER BY id"),
            (namespace,) if namespace else (),
        ).fetchall()
        scored: list[tuple[sqlite3.Row, float]] = []
        for row in rows:
            try:
                vector = _vector(bytes(row["embedding"]), self.dimensions)
            except (ValueError, TypeError):
                continue
            sim = _cosine(query_vector, vector)
            if sim < min_score:
                continue
            scored.append((row, sim))
        if not scored:
            return []
        # Prefer live chunks for a source when both live and migration rows
        # exist; then keep the best chunk per (source, parent_id).
        live_sources: set[str] = set()
        if namespace:
            for r in conn.execute(
                "SELECT DISTINCT source FROM memories WHERE namespace=? AND origin='live'",
                (namespace,),
            ):
                live_sources.add(str(r["source"]))
        else:
            for r in conn.execute(
                "SELECT DISTINCT source FROM memories WHERE origin='live'"
            ):
                live_sources.add(str(r["source"]))
        best: dict[tuple[str, int], tuple[sqlite3.Row, float]] = {}
        for row, sim in scored:
            source = str(row["source"])
            if source in live_sources and str(row["origin"]) != "live":
                continue
            key = (source, int(row["parent_id"]))
            current = best.get(key)
            if current is None or sim > current[1]:
                best[key] = (row, sim)
        results = [
            {
                "source": str(row["source"]),
                "id": f"rag:{row['id']}",
                "path": str(row["source"]),
                "title": str(row["title"] or os.path.basename(str(row["source"]))),
                "type": str(row["kind"] or "memory"),
                "status": "active",
                "trust": "active",
                "score": round(sim, 6),
                "method": "semantic_vector",
                "updated_at": _iso(float(row["embedded_at"])),
                "content_hash": str(row["content_hash"]),
                "snippet": str(row["text"])[:1200],
                "body": str(row["text"]),
                "components": {"semantic": round(sim, 6)},
                "project": str(row["project"] or ""),
                "native_entry": "",
                "rag_stale": False,
                "index_mode": "semantic_fallback",
                "parent_id": int(row["parent_id"]),
                "chunk_index": int(row["chunk_index"]),
                "char_start": int(row["char_start"] or 0),
                "char_end": int(row["char_end"] or 0),
                "aliases": [],
                "sources": [str(row["source"])],
            }
            for row, sim in best.values()
        ]
        results.sort(key=lambda item: item["score"], reverse=True)
        return results[: max(1, int(limit))]


def _iso(value: float) -> str:
    import datetime

    try:
        return datetime.datetime.fromtimestamp(value).isoformat(timespec="seconds")
    except (ValueError, OSError):
        return ""


def _chunk_with_offsets(text: str, max_chars: int) -> list[tuple[str, int, int]]:
    """Chunk with offsets, preserving all characters (no overlap)."""
    if not text:
        return []
    max_chars = max(200, int(max_chars))
    pieces: list[tuple[str, int, int]] = []
    start = 0
    import re

    boundaries = [0]
    for match in re.finditer(r"(?<=[.!?])\s+|\n{2,}", text):
        boundaries.append(match.end())
    boundaries.append(len(text))
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            candidate = end
            for boundary in reversed(boundaries):
                if start < boundary <= end:
                    candidate = boundary
                    break
            if candidate - start < max_chars // 8:
                candidate = end
            end = candidate
        pieces.append((text[start:end], start, end))
        start = end
    return pieces