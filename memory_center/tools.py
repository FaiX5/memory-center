"""Memory tools: vault_search, memory_write, memory_update, memory_propose.

All handlers are fail-closed for invalid input and fail-open at the hook
boundary. Nothing here deletes, moves or edits native MEMORY.md/USER.md or
transcripts. Writes are atomic and versioned in the ledger.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from . import projects as pt
from . import secret_auth
from . import secret_vault
from . import vault
from .config import Config, _expand_path, load_config
from .ledger import Ledger
from .redaction import scrub, scrub_detail
from .types import Note, SearchHit, SearchResult

MAX_BODY_CHARS = 20000
MAX_SNIPPET_CHARS = 400
FTS_MAX_TERMS = 16
log = logging.getLogger("memory_center.tools")
_CONTENT_TYPE_RE = re.compile(
    r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+/[!#$%&'*+\-.^_`|~0-9A-Za-z+]+"
    r"(?:[ \t]*;[ \t]*[!#$%&'*+\-.^_`|~0-9A-Za-z]+=[^;\r\n]*)*"
)


def _cfg(cfg: Config | None = None) -> Config:
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    return cfg


def _db_readonly(cfg: Config) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{cfg.local_rag_db}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _fts_expression(query: str) -> str:
    terms = []
    for token in re.findall(r"[\w\-]{2,}", query, flags=re.UNICODE):
        token = token.replace('"', "")
        if token and token not in terms:
            terms.append(token)
        if len(terms) >= FTS_MAX_TERMS:
            break
    if not terms:
        return ""
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)


def _snippet(text: str, limit: int = MAX_SNIPPET_CHARS) -> str:
    flat = " ".join(str(text).split())
    return flat[:limit] + ("..." if len(flat) > limit else "")


def _trust_for_source(source: str, vault_root: str) -> str:
    rel = source
    if rel.startswith("vault:"):
        rel = rel.split(":", 1)[1]
    if rel.startswith("Sessions/") or rel.startswith("_backup_stubs/") or "/_backup_stubs/" in rel or "/_memory_center/" in rel:
        return "archive"
    return "active"


def _hit_ids(row: sqlite3.Row, rel: str, cfg: Config) -> tuple[str, str]:
    """Return (stable note id, RAG row id) for a FTS row.

    ``memory_id`` is the stable Obsidian note id when the row is a vault memory
    note; ``rag_row_id`` always carries the local_rag primary key.  This keeps
    ``memory_get``/``memory_update`` working on search results without exposing
    the rowid as the public identifier.
    """
    rag_row_id = str(row["id"])
    if not rel.startswith("memory/"):
        return rag_row_id, rag_row_id
    meta: dict[str, Any] = {}
    raw = row["metadata_json"] if "metadata_json" in row.keys() else None
    if raw:
        try:
            meta = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError, AttributeError):
            meta = {}
    candidates: list[str] = []
    note_id = str(meta.get("memory_id") or "").strip()
    if note_id:
        candidates.append(note_id)
    stem = Path(rel).stem
    if stem:
        candidates.append(stem)
    for candidate in dict.fromkeys(candidates):
        path = cfg.note_path(candidate)
        if not os.path.isfile(path):
            continue
        try:
            if vault.read_note(path).memory_id == candidate:
                return candidate, rag_row_id
        except (OSError, ValueError, KeyError):
            continue
    return rag_row_id, rag_row_id


def vault_search(
    cfg: Config,
    query: str,
    limit: int = 5,
    include_archives: bool = False,
    include_notebook: bool = False,
    include_proposed: bool = False,
    namespace: str | None = None,
) -> dict[str, Any]:
    """Lexical (FTS5) search over the vault namespace. Semantic search is opt-in
    and requires the embedding model; the default protects Pi 4 resources."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is required", "results": []}
    try:
        limit = max(1, min(int(limit), 20))
    except (TypeError, ValueError):
        limit = 5
    ns = namespace or cfg.namespace
    expression = _fts_expression(query)
    if not expression:
        return {"ok": True, "query": query, "mode": "lexical", "total": 0, "results": [], "as_of": time.time()}
    try:
        conn = _db_readonly(cfg)
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "error": f"local_rag unavailable: {exc}",
            "degraded": True,
            "results": [],
        }
    try:
        rows = conn.execute(
            "SELECT m.id, m.text, m.source, m.kind, m.confidence, m.metadata_json, bm25(memories_fts) AS rank"
            " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
            " WHERE memories_fts MATCH ? AND m.namespace = ?"
            " ORDER BY rank LIMIT ?",
            (expression, ns, limit * 4),
        ).fetchall()
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "error": f"search failed: {exc}",
            "degraded": True,
            "results": [],
        }
    finally:
        conn.close()

    excludes = list(cfg.pre_llm.get("exclude_globs") or [])
    results: list[SearchHit] = []
    for row in rows:
        source = str(row["source"])
        if source.startswith("vault:"):
            rel = source.split(":", 1)[1]
        else:
            rel = source
        trust = _trust_for_source(source, cfg.vault_root)
        if trust == "archive" and not include_archives:
            continue
        if not include_notebook and _looks_like_notebook(rel):
            continue
        if not include_proposed and _is_proposed(rel, cfg):
            continue
        # Archive globs are only honored for non-archives; with include_archives the
        # operator has explicitly asked for Sessions/ and derived stubs.
        if vault.is_excluded(rel, excludes) and not (include_archives and trust == "archive"):
            continue
        memory_id, rag_row_id = _hit_ids(row, rel, cfg)
        results.append(
            SearchHit(
                source=source,
                path=rel,
                score=float(row["rank"]) if row["rank"] is not None else 0.0,
                mode="lexical",
                trust=trust,
                snippet=_snippet(scrub(str(row["text"]))),
                memory_id=memory_id,
                rag_row_id=rag_row_id,
            )
        )
        if len(results) >= limit:
            break
    # bm25 is lower-is-better; invert for a 0..1-style score without fake precision.
    for hit in results:
        hit.score = round(1.0 / (1.0 + abs(hit.score)), 6)
    return {
        "ok": True,
        "query": scrub(query),
        "mode": "lexical",
        "total": len(results),
        "results": [hit.__dict__ for hit in results],
        "as_of": time.time(),
        "degraded": False,
        "note": "Lexical FTS only; semantic retrieval disabled by default on constrained hardware.",
    }


def _looks_like_notebook(rel: str) -> bool:
    base = rel.rsplit("/", 1)[-1]
    return base in {"memory.md", "MEMORY.md", "USER.md"} and not rel.startswith("memory/")


def _is_proposed(rel: str, cfg: Config) -> bool:
    path = os.path.join(cfg.vault_root, rel)
    if not os.path.exists(path):
        return False
    try:
        return vault.read_note(path).status == "proposed"
    except Exception:
        return False


def _ensure_note_parent(cfg: Config) -> None:
    Path(cfg.memory_root()).mkdir(parents=True, exist_ok=True)


_INDEXER: Any | None = None
_INDEXER_KEY: tuple | None = None


def _get_indexer(cfg: Config) -> Any:
    """One indexer per vault/DB, so the embedding model is loaded once."""
    global _INDEXER, _INDEXER_KEY
    key = (cfg.local_rag_db, cfg.vault_root, cfg.indexer.get("manifest_path"))
    if _INDEXER is None or _INDEXER_KEY != key:
        from .indexer import Indexer

        _INDEXER = Indexer(cfg)
        _INDEXER_KEY = key
    return _INDEXER


def _index_after_write(cfg: Config, path: str, *, reason: str) -> dict[str, Any]:
    """Queue then synchronously drain one note, honouring index_after_write.

    Returns a small status dict; the caller never rolls back a note because an
    index write failed (the queue/worker retries).
    """
    if not cfg.enabled:
        return {"status": "disabled", "reason": "memory_center disabled"}
    if not cfg.write.get("index_after_write", False):
        return {"status": "disabled", "reason": "index_after_write=false"}
    rel = os.path.relpath(path, cfg.vault_root).replace(os.sep, "/")
    try:
        indexer = _get_indexer(cfg)
        queued = indexer.enqueue(rel, reason=reason)
        if queued.get("status") != "queued":
            return {"status": queued.get("status", "error"), "ref": rel, "queue": queued}
        drained = indexer.drain(max_items=int(cfg.indexer.get("max_queue_per_drain", 50)), reason=f"after_write:{reason}", scan=False)
        item = next((p for p in drained.get("processed", []) if p.get("rel") == rel), {})
        status = item.get("status") or drained.get("status") or "unknown"
        out = {"status": status, "ref": rel, "reason": reason, "drain": drained.get("summary")}
        if item.get("error"):
            out["error"] = item["error"]
        if drained.get("status") == "blocked":
            out["status"] = "queued"
            reason_value = drained.get("reason")
            if isinstance(reason_value, (list, tuple)):
                reason_value = "; ".join(str(r) for r in reason_value)
            out["reason"] = str(reason_value or reason)
        out["semantic"] = _sync_semantic_index(cfg, reason)
        return out
    except Exception as exc:  # noqa: BLE001 - indexing must not fail the memory write
        return {"status": "error", "ref": rel, "reason": reason, "error": f"{type(exc).__name__}: {exc}"}


def _sync_semantic_index(cfg: Config, reason: str) -> dict[str, Any]:
    """Rebuild/refresh the separate 768-d index after a memory write.

    Reconciliation is incremental: rows already present with the same source
    hash are skipped, so the normal cost is embedding only new/changed parents.
    Failures never fail the memory write itself.
    """
    if not cfg.enabled:
        return {"status": "disabled", "reason": "memory_center disabled"}
    try:
        pre = getattr(cfg, "pre_llm", {}) or {}
        semantic = pre.get("semantic_fallback") or {}
        if not semantic.get("enabled", True):
            return {"status": "disabled", "reason": "semantic_fallback disabled"}
        from .semantic_index import DEFAULT_MODEL, SemanticIndex

        path = str(semantic.get("index_path") or "").strip()
        if not path:
            return {"status": "disabled", "reason": "semantic index path not configured"}
        index = SemanticIndex(
            path,
            dimensions=int(semantic.get("index_dimensions") or 768),
            model=str(semantic.get("index_model") or DEFAULT_MODEL),
            base_url=str(semantic.get("embedder_url") or ""),
            timeout=60.0,
            batch_size=4,
            max_batch_tokens=2500,
            retries=2,
            max_chunk_tokens=800,
        )
        try:
            stats = index.reconcile(cfg.local_rag_db, batch_size=50)
        finally:
            index.close()
        return {
            "status": "ok" if stats.get("ok") else "partial",
            "reason": reason,
            "stats": {
                k: stats.get(k)
                for k in ("done", "total", "skipped", "embedded", "failed", "elapsed_seconds")
            },
        }
    except Exception as exc:  # noqa: BLE001 - indexing must not fail the write
        return {"status": "error", "reason": reason, "error": f"{type(exc).__name__}: {exc}"}


def _base_meta(
    *,
    memory_id: str,
    memory_type: str,
    title: str,
    status: str,
    project: str,
    source: str,
    confidence: float,
    trust: str,
    tags: Iterable[str],
    retention: str = "permanent",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    meta: dict[str, Any] = {
        "id": memory_id,
        "type": memory_type,
        "title": title,
        "status": status,
        "project": project or "",
        "created_at": now,
        "updated_at": now,
        "source": source,
        "content_hash": "",
        "confidence": round(float(confidence), 4),
        "trust": trust,
        "native": False,
        "tags": [str(t) for t in tags],
        "retention": retention,
    }
    if extra:
        meta.update(extra)
    return meta


def _write_new_note(
    cfg: Config,
    *,
    memory_id: str,
    memory_type: str,
    title: str,
    body: str,
    status: str,
    project: str,
    source: str,
    confidence: float,
    trust: str,
    tags: Iterable[str],
    reason: str = "",
) -> dict[str, Any]:
    title = scrub((title or "").strip())
    body = scrub(body or "").strip()
    body = body.strip()
    if not body:
        return {"ok": False, "error": "body is required"}
    if len(body) > MAX_BODY_CHARS:
        return {"ok": False, "error": f"body exceeds {MAX_BODY_CHARS} characters"}
    digest = vault.content_hash(body)
    # Exact-body dedupe: the ledger stores body hashes, so a fact already
    # saved under a different title/project is not written a second time.
    try:
        with Ledger(cfg.ledger_path) as ledger:
            prior = ledger.version_by_content_hash(digest, status="current")
    except Exception:
        prior = None
    if prior is not None:
        prior_path = cfg.note_path(prior["memory_id"])
        prior_status = vault.read_note(prior_path).status if os.path.exists(prior_path) else "unknown"
        return {
            "ok": True,
            "created": False,
            "memory_id": prior["memory_id"],
            "path": prior_path,
            "status": prior_status,
            "reason": "already_exists",
            "content_hash": digest,
        }
    path = cfg.note_path(memory_id)
    if os.path.exists(path):
        existing = vault.read_note(path)
        if existing.content_hash == digest:
            return {
                "ok": True,
                "created": False,
                "memory_id": memory_id,
                "path": path,
                "status": existing.status,
                "reason": "already_exists",
            }
        return {
            "ok": False,
            "error": "memory_id exists with different content; use memory_update with the current hash",
            "memory_id": memory_id,
            "current_hash": existing.content_hash,
        }
    meta = _base_meta(
        memory_id=memory_id,
        memory_type=memory_type,
        title=title,
        status=status,
        project=project,
        source=source,
        confidence=confidence,
        trust=trust,
        tags=tags,
        extra={"content_hash": digest, "reason": reason} if reason else {"content_hash": digest},
    )
    text = vault.build_note(meta, body)
    _ensure_note_parent(cfg)
    vault.write_note(path, text)
    try:
        with Ledger(cfg.ledger_path) as ledger:
            ledger.add_source(
                memory_id,
                path,
                kind="memory_note",
                trust=trust,
                status=status,
                content_hash=digest,
                bytes=len(text.encode("utf-8")),
                mtime=os.path.getmtime(path),
            )
            ledger.add_version(
                memory_id,
                seq=1,
                content_hash=digest,
                bytes=len(body.encode("utf-8")),
                action="create" if status != "proposed" else "propose",
                reason=reason,
                path=path,
                snapshot=body,
            )
            ledger.record_event(
                "create" if status != "proposed" else "propose",
                actor="assistant",
                source_id=memory_id,
                memory_id=memory_id,
                project=project,
                detail={"path": path, "content_hash": digest, "bytes": len(text.encode("utf-8")),
                        "index_status": "not_indexed"},
            )
    except Exception as exc:
        try:
            os.unlink(path)
        except OSError:
            pass
        return {"ok": False, "error": f"ledger write failed; note rolled back: {exc}"}
    index_status = _index_after_write(cfg, path, reason="create" if status != "proposed" else "propose")
    try:
        with Ledger(cfg.ledger_path) as ledger:
            ledger.record_event(
                "index_sync",
                actor="assistant",
                source_id=memory_id,
                memory_id=memory_id,
                project=project,
                detail={"path": path, "reason": "create" if status != "proposed" else "propose", "index_status": index_status.get("status")},
            )
    except Exception:
        pass
    return {
        "ok": True,
        "created": True,
        "memory_id": memory_id,
        "path": path,
        "status": status,
        "content_hash": digest,
        "index_status": index_status.get("status", "error"),
        "index": index_status,
        "note": "Write succeeded; indexing is a separate job (Batch C/H) and is not claimed here.",
    }


def memory_write(
    cfg: Config,
    memory_type: str,
    title: str,
    body: str,
    project: str = "",
    source: str = "manual",
    confidence: float = 0.8,
    tags: Iterable[str] | None = None,
    memory_id: str | None = None,
    merge: bool = False,
) -> dict[str, Any]:
    if memory_type not in vault._WRITE_TYPES:
        return {"ok": False, "error": f"unsupported type {memory_type!r}; allowed: {sorted(vault._WRITE_TYPES)}"}
    title = scrub((title or "").strip())
    body = scrub(body or "").strip()
    if not title:
        return {"ok": False, "error": "title is required"}
    if not body:
        return {"ok": False, "error": "body is required"}
    requested_id = (memory_id or "").strip()
    memory_id = requested_id or "mc_" + vault.sha256_text(f"{source}\n{title}\n{body}")[:16]
    if merge:
        # Explicit opt-in to the same entity-resolution/enrichment engine the
        # extraction worker uses.  Without this flag the original contract is
        # unchanged: a different body for an existing memory_id is refused.
        from . import merge as merge_mod

        if requested_id and os.path.exists(cfg.note_path(requested_id)):
            return merge_mod.enrich_note(
                cfg,
                requested_id,
                body,
                reason="explicit write merge",
                actor="explicit_write",
            )
        if not requested_id:
            facts = merge_mod._facts_from_enrich_body(body, title)
            if facts:
                note, candidates, reason = merge_mod._resolve_entity(cfg, title)
                if note is not None:
                    if len(candidates) > 1:
                        return {
                            "ok": False,
                            "error": f"entity is ambiguous ({reason}); pass memory_id or merge=false",
                            "candidates": [cand.memory_id for cand in candidates[:5]],
                        }
                    return merge_mod.enrich_note(
                        cfg,
                        note.memory_id,
                        body,
                        reason="explicit write merge",
                        actor="explicit_write",
                    )
    return _write_new_note(
        cfg,
        memory_id=memory_id,
        memory_type=memory_type,
        title=title,
        body=body,
        status="active",
        project=project,
        source=source,
        confidence=confidence,
        trust="active",
        tags=tags or [],
    )


def memory_update(
    cfg: Config,
    memory_id: str,
    expected_hash: str,
    body: str | None = None,
    title: str | None = None,
    status: str | None = None,
    project: str | None = None,
    confidence: float | None = None,
    reason: str = "correction",
    merge: bool = False,
) -> dict[str, Any]:
    if not cfg.write.get("allow_update", True):
        return {"ok": False, "error": "updates are disabled by configuration"}
    if merge:
        # Explicit opt-in: add/update facts inside the existing note instead of
        # replacing the body.  The expected_hash still guards against a
        # concurrent edit, and the per-note lock makes check-and-merge atomic.
        from . import merge as merge_mod

        if not expected_hash:
            return {"ok": False, "error": "expected_hash is required when merge=True"}
        if not body:
            return {"ok": False, "error": "body is required when merge=True"}
        result = merge_mod.enrich_note(
            cfg,
            memory_id,
            body,
            reason=reason or "explicit update merge",
            as_correction=True,
            expected_hash=expected_hash,
            actor="explicit_update",
        )
        if not result.get("ok"):
            return result
        result["ok"] = True
        result["updated"] = True
        result["old_hash"] = expected_hash
        return result
    path = cfg.note_path(memory_id)
    if not os.path.exists(path):
        return {"ok": False, "error": "memory not found", "memory_id": memory_id}
    existing = vault.read_note(path)
    if not expected_hash:
        return {"ok": False, "error": "expected_hash is required"}
    if existing.content_hash != expected_hash:
        return {
            "ok": False,
            "error": "hash_mismatch",
            "memory_id": memory_id,
            "current_hash": existing.content_hash,
        }
    new_body = scrub((body if body is not None else existing.body)).strip()
    if not new_body:
        return {"ok": False, "error": "body is required"}
    if len(new_body) > MAX_BODY_CHARS:
        return {"ok": False, "error": f"body exceeds {MAX_BODY_CHARS} characters"}
    new_digest = vault.content_hash(new_body)
    meta_changed = (
        (title is not None and scrub(title) != str(existing.meta.get("title", "")))
        or (status is not None and status != existing.meta.get("status"))
        or (project is not None and str(project) != str(existing.meta.get("project", "")))
        or (confidence is not None and round(float(confidence), 4) != float(existing.meta.get("confidence", 0) or 0))
    )
    if new_digest == existing.content_hash and not meta_changed:
        return {"ok": True, "created": False, "memory_id": memory_id, "reason": "no_change"}
    new_meta = dict(existing.meta)
    new_meta["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    new_meta["content_hash"] = new_digest
    if title is not None:
        new_meta["title"] = scrub(title)
    if status is not None:
        new_meta["status"] = status
    if project is not None:
        new_meta["project"] = project
    if confidence is not None:
        new_meta["confidence"] = round(float(confidence), 4)
    versions_dir = Path(cfg.versions_root())
    versions_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = versions_dir / existing.memory_id / f"{existing.content_hash}.md"
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    vault.write_note(str(snapshot_path), vault.build_note(existing.meta, existing.body))
    new_text = vault.build_note(new_meta, new_body)
    vault.write_note(path, new_text)
    try:
        with Ledger(cfg.ledger_path) as ledger:
            latest = ledger.latest_version(existing.memory_id)
            seq = int(latest["seq"]) + 1 if latest else 1
            ledger.add_version(
                existing.memory_id,
                seq=seq,
                content_hash=new_digest,
                bytes=len(new_body.encode("utf-8")),
                action="update",
                reason=reason,
                path=path,
                snapshot=new_body,
            )
            ledger.record_event(
                "update",
                actor="assistant",
                source_id=existing.memory_id,
                memory_id=existing.memory_id,
                project=str(new_meta.get("project", "")),
                detail={
                    "path": path,
                    "old_hash": expected_hash,
                    "new_hash": new_digest,
                    "snapshot": str(snapshot_path),
                    "index_status": "not_indexed",
                },
            )
    except Exception as exc:
        vault.write_note(path, vault.build_note(existing.meta, existing.body))
        return {"ok": False, "error": f"ledger write failed; rolled back: {exc}"}
    index_status = _index_after_write(cfg, path, reason="update")
    try:
        with Ledger(cfg.ledger_path) as ledger:
            ledger.record_event(
                "index_sync",
                actor="assistant",
                source_id=existing.memory_id,
                memory_id=existing.memory_id,
                project=str(new_meta.get("project", "")),
                detail={"path": path, "reason": "update", "old_hash": new_digest, "index_status": index_status.get("status")},
            )
    except Exception:
        pass
    return {
        "ok": True,
        "updated": True,
        "memory_id": memory_id,
        "path": path,
        "status": new_meta.get("status", "active"),
        "old_hash": expected_hash,
        "new_hash": new_digest,
        "version_seq": seq,
        "index_status": index_status.get("status", "error"),
        "index": index_status,
    }


def memory_propose(
    cfg: Config,
    memory_type: str,
    title: str,
    body: str,
    source: str = "manual",
    confidence: float = 0.5,
    project: str = "",
    memory_id: str | None = None,
) -> dict[str, Any]:
    if memory_type not in vault._WRITE_TYPES:
        return {"ok": False, "error": f"unsupported type {memory_type!r}"}
    title = scrub((title or "").strip())
    body = scrub(body or "").strip()
    if not title or not body:
        return {"ok": False, "error": "title and body are required"}
    memory_id = (memory_id or "").strip() or "mc_" + vault.sha256_text(f"propose:{source}\n{title}\n{body}")[:16]
    return _write_new_note(
        cfg,
        memory_id=memory_id,
        memory_type=memory_type,
        title=title,
        body=body,
        status="proposed",
        project=project,
        source=source,
        confidence=confidence,
        trust="manual",
        tags=["proposed"],
        reason="awaiting_review",
    )


def memory_get(cfg: Config, memory_id: str) -> dict[str, Any]:
    path = cfg.note_path(memory_id)
    if not os.path.exists(path):
        return {"ok": False, "error": "memory not found", "memory_id": memory_id}
    note = vault.read_note(path)
    return {
        "ok": True,
        "memory_id": note.memory_id,
        "path": note.path,
        "type": note.type,
        "title": scrub(note.title),
        "status": note.status,
        "trust": note.trust,
        "content_hash": note.content_hash,
        "meta": scrub_detail(note.meta),
        "body": scrub(note.body),
    }


# ---------------------------------------------------------------------------
# Tool schemas and Hermes handler adapters.
# The registry calls handler(args: dict, **kwargs); wrappers normalize the
# schema's keyword names onto the internal functions.
# ---------------------------------------------------------------------------

SCHEMA_VAULT_SEARCH = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Keywords or a natural-language question."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
        "include_archives": {"type": "boolean", "default": False,
                            "description": "Include Sessions/ transcripts and derived stubs."},
        "include_notebook": {"type": "boolean", "default": False,
                            "description": "Include the operator notebook (memory.md/MEMORY.md/USER.md)."},
        "include_proposed": {"type": "boolean", "default": False,
                            "description": "Include proposed notes awaiting review."},
    },
    "required": ["query"],
    "additionalProperties": False,
}

SCHEMA_MEMORY_WRITE = {
    "type": "object",
    "properties": {
        "memory_type": {"type": "string", "enum": sorted(vault._WRITE_TYPES)},
        "title": {"type": "string", "minLength": 1},
        "body": {"type": "string", "minLength": 1},
        "project": {"type": "string", "default": ""},
        "source": {"type": "string", "default": "manual",
                   "description": "Provenance label, e.g. chat, telegram, file:<name>."},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.8},
        "tags": {"type": "array", "items": {"type": "string"}, "default": []},
        "memory_id": {"type": "string", "description": "Optional stable id; derived from source/title/body if omitted."},
    },
    "required": ["memory_type", "title", "body"],
    "additionalProperties": False,
}

SCHEMA_MEMORY_UPDATE = {
    "type": "object",
    "properties": {
        "memory_id": {"type": "string"},
        "expected_hash": {"type": "string", "description": "Current content_hash from memory_get or the last write."},
        "body": {"type": "string"},
        "title": {"type": "string"},
        "status": {"type": "string", "enum": ["active", "proposed", "archived"]},
        "project": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string", "default": "correction"},
    },
    "required": ["memory_id", "expected_hash"],
    "additionalProperties": False,
}

SCHEMA_MEMORY_PROPOSE = {
    "type": "object",
    "properties": {
        "memory_type": {"type": "string", "enum": sorted(vault._WRITE_TYPES)},
        "title": {"type": "string", "minLength": 1},
        "body": {"type": "string", "minLength": 1},
        "source": {"type": "string", "default": "manual"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
        "project": {"type": "string", "default": ""},
        "memory_id": {"type": "string"},
    },
    "required": ["memory_type", "title", "body"],
    "additionalProperties": False,
}

SCHEMA_MEMORY_GET = {
    "type": "object",
    "properties": {"memory_id": {"type": "string"}},
    "required": ["memory_id"],
    "additionalProperties": False,
}

SCHEMA_SECRET_LIST = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}

SCHEMA_SECRET_USE = {
    "type": "object",
    "properties": {
        "grant_id": {"type": "string", "description": "Opaque grant id issued by the operator"},
        "url": {"type": "string", "description": "Request URL, bound to the grant origin and path prefix"},
        "body": {"type": "string", "description": "Optional request body"},
        "content_type": {"type": "string", "description": "Optional Content-Type (default application/json)"},
    },
    "required": ["grant_id", "url"],
    "additionalProperties": False,
}

SCHEMA_HISTORY_SEARCH = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Terms to search for (2+ characters recommended)."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
        "include_transcripts": {"type": "boolean", "default": True},
    },
    "required": ["query"],
    "additionalProperties": False,
}


def _state_db_path(cfg: Config) -> str:
    configured = getattr(cfg, "state_db", None)
    if configured:
        return str(configured)
    return os.path.join(os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"), "state.db")


def _readonly_sqlite(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _read_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def _around(text: str, needle: str, width: int = 420) -> str:
    flat = " ".join(str(text).split())
    if not flat:
        return ""
    pos = flat.lower().find(needle.lower())
    if pos < 0:
        return flat[:width] + ("..." if len(flat) > width else "")
    start = max(0, pos - width // 2)
    end = min(len(flat), pos + len(needle) + width // 2)
    return ("..." if start else "") + flat[start:end] + ("..." if end < len(flat) else "")


def _history_terms(query: str) -> list[str]:
    terms: list[str] = []
    for token in re.findall(r"[\w\-]{2,}", query, flags=re.UNICODE):
        token = token.lower()
        if token and token not in terms:
            terms.append(token)
    return terms[:16]


def _history_state_hits(cfg: Config, query: str, terms: list[str], limit: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    path = _state_db_path(cfg)
    if not os.path.isfile(path):
        return [], {"state_db": path, "state_db_ok": False, "error": "state.db not found"}
    try:
        conn = _readonly_sqlite(path)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
        if "content" not in cols:
            return [], {"state_db": path, "state_db_ok": False, "error": "messages.content not found"}
        if terms:
            conds = " OR ".join(["instr(lower(m.content), lower(?)) > 0"] * len(terms))
            params: list[Any] = [t for t in terms] + [limit]
        else:
            conds = "1=1"
            params = [limit]
        session_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        select_parts = [
            "m.id",
            "m.session_id",
            "m.role",
            "m.timestamp",
            "m.content",
            "m._compressed_summary",
        ]
        if "source" in session_cols:
            select_parts.append("s.source")
        else:
            select_parts.append("NULL AS source")
        if "title" in session_cols:
            select_parts.append("s.title")
        else:
            select_parts.append("NULL AS title")
        if "archived" in session_cols:
            select_parts.append("s.archived")
        else:
            select_parts.append("0 AS archived")
        rows = conn.execute(
            "SELECT " + ", ".join(select_parts) +
            " FROM messages m LEFT JOIN sessions s ON s.id = m.session_id"
            f" WHERE {conds} ORDER BY m.timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        conn.close()
    except sqlite3.Error as exc:
        return [], {"state_db": path, "state_db_ok": False, "error": f"{type(exc).__name__}: {exc}"}
    hits: list[dict[str, Any]] = []
    for r in rows:
        content = str(r["content"] or "")
        hits.append({
            "id": str(r["id"]),
            "session_id": str(r["session_id"] or ""),
            "source": str(r["source"] or ""),
            "title": str(r["title"] or ""),
            "archived": bool(r["archived"]) if r["archived"] is not None else False,
            "role": str(r["role"] or ""),
            "timestamp": r["timestamp"],
            "has_compacted_summary": bool(r["_compressed_summary"]),
            "snippet": _around(content, terms[0] if terms else ""),
            "chars": len(content),
        })
    return hits, {"state_db": path, "state_db_ok": True, "error": ""}


def _history_transcript_hits(
    cfg: Config, query: str, terms: list[str], limit: int
) -> tuple[list[dict[str, Any]], str]:
    vault_root = _expand_path(str(getattr(cfg, "vault_root", "~/AI/Obsidian")))
    if not terms or not os.path.isdir(vault_root):
        return [], "no transcripts"
    # Prefer the persistent transcript index: warm lookups only stat files and
    # read the few matches.  If the index cannot complete (cold backfill or
    # deadline), fall back to the legacy bounded walk below.
    try:
        from . import transcript_index

        idx = transcript_index.get_index(cfg)
        try:
            stats = idx.ensure(vault_root, timeout_s=30.0)
            if stats.get("ok"):
                hits, err = idx.search(terms, limit, vault_root)
                if err == "ok":
                    return hits, "ok"
        finally:
            idx.close()
    except Exception:
        pass
    roots = [os.path.join(vault_root, "Sessions"), os.path.join(vault_root, "Archive")]
    if os.path.isdir(vault_root):
        for dirpath, dirnames, _files in os.walk(vault_root):
            dirnames[:] = [
                d for d in dirnames
                if d not in {".obsidian", "_memory_center", "_backup_stubs", "quarantine"}
            ]
            if os.path.basename(dirpath) in {"Archive", "transcripts"} and dirpath not in roots:
                roots.append(dirpath)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if not name.endswith(".md"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, vault_root).replace(os.sep, "/")
                if rel in seen:
                    continue
                try:
                    if os.path.getsize(path) > 2_000_000:
                        continue
                    text = _read_text(path)
                except OSError:
                    continue
                haystack = " ".join(text.split()).lower()
                if not haystack:
                    continue
                counts = [haystack.count(t.lower()) for t in terms]
                if not counts or any(c == 0 for c in counts):
                    continue
                pos = haystack.find(terms[0].lower())
                start = max(0, pos - 200)
                end = min(len(haystack), pos + len(terms[0]) + 600)
                seen.add(rel)
                out.append({
                    "id": f"transcript:{rel}",
                    "source": f"transcript:{rel}",
                    "path": path,
                    "matches": sum(counts),
                    "snippet": haystack[start:end] + ("..." if end < len(haystack) else ""),
                    "trust": "archive",
                })
                if len(out) >= limit:
                    return out, "ok"
    return out, "ok"


def history_search(
    cfg: Config,
    query: str,
    *,
    limit: int = 20,
    include_transcripts: bool = True,
) -> dict[str, Any]:
    """Lexical search across Hermes SQLite messages and vault transcripts.

    SQLite is the full conversation archive; transcripts are the explicit
    historical layer. Both are read-only. Automatic retrieval does not use this
    function: it stays lexical/metadata and semantic search remains opt-in.
    """
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query required", "mode": "none"}
    limit = max(1, min(int(limit), 100))
    terms = _history_terms(query)
    message_hits, state_info = _history_state_hits(cfg, query, terms, limit)
    transcript_hits, transcript_error = (
        _history_transcript_hits(cfg, query, terms, limit) if include_transcripts else ([], "disabled")
    )
    return {
        "ok": True,
        "query": query,
        "query_used": query,
        "mode": "lexical_history",
        "limits": {"per_source": limit, "include_transcripts": include_transcripts},
        "counts": {
            "messages": len(message_hits),
            "transcripts": len(transcript_hits),
            "state_db": state_info.get("state_db", ""),
            "state_db_ok": bool(state_info.get("state_db_ok")),
            "transcripts_ok": transcript_error == "ok",
        },
        "state_db": state_info,
        "message_hits": message_hits,
        "transcript_hits": transcript_hits,
        "transcript_error": transcript_error,
        "as_of": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def history_search_tool(
    cfg: Config,
    query: str,
    *,
    limit: int = 10,
    include_transcripts: bool = True,
) -> dict[str, Any]:
    """Config-gated, bounded wrapper around history_search.

    Explicit tool invocation only. Results are snippets, never full message
    bodies; the per-source and per-result caps come from config so callers
    cannot exceed the operator's limits by passing a larger ``limit``.
    """
    section = getattr(cfg, "history_search", {}) or {}
    if not section.get("enabled", True):
        return {"ok": False, "error": "history_search is disabled by configuration", "enabled": False}
    max_results = max(1, min(int(section.get("max_results", 10)), 100))
    limit = max(1, min(int(limit), max_results))
    max_chars = max(200, int(section.get("max_chars_per_result", 1200)))
    include_transcripts = bool(section.get("include_transcripts", True)) and bool(include_transcripts)
    result = history_search(cfg, query, limit=limit, include_transcripts=include_transcripts)
    result["limits"] = {
        "per_source": limit,
        "max_chars_per_result": max_chars,
        "include_transcripts": include_transcripts,
    }
    result["truncated"] = False
    for key in ("message_hits", "transcript_hits"):
        hits = result.get(key) or []
        if len(hits) >= limit:
            result["truncated"] = True
        for hit in hits:
            snippet = str(hit.get("snippet") or "")
            if len(snippet) > max_chars:
                hit["snippet"] = snippet[:max_chars] + "..."
                result["truncated"] = True
    result["privacy"] = {"snippets_only": True, "full_bodies": False}
    return result


def vault_search_tool(
    cfg: Config,
    query: str = "",
    limit: int = 5,
    include_archives: bool = False,
    include_notebook: bool = False,
    include_proposed: bool = False,
    namespace: str | None = None,
) -> dict[str, Any]:
    return vault_search(
        cfg,
        query,
        limit=limit,
        include_archives=include_archives,
        include_notebook=include_notebook,
        include_proposed=include_proposed,
        namespace=namespace,
    )


def memory_write_tool(
    cfg: Config,
    memory_type: str = "",
    title: str = "",
    body: str = "",
    project: str = "",
    source: str = "manual",
    confidence: float = 0.8,
    tags: list[str] | None = None,
    memory_id: str | None = None,
    merge: bool = False,
) -> dict[str, Any]:
    return memory_write(
        cfg,
        memory_type,
        title,
        body,
        project=project,
        source=source,
        confidence=confidence,
        tags=tags or [],
        memory_id=memory_id,
        merge=merge,
    )


def memory_update_tool(
    cfg: Config,
    memory_id: str = "",
    expected_hash: str = "",
    body: str | None = None,
    title: str | None = None,
    status: str | None = None,
    project: str | None = None,
    confidence: float | None = None,
    reason: str = "correction",
    merge: bool = False,
) -> dict[str, Any]:
    return memory_update(
        cfg,
        memory_id,
        expected_hash,
        body=body,
        title=title,
        status=status,
        project=project,
        confidence=confidence,
        reason=reason,
        merge=merge,
    )


def memory_propose_tool(
    cfg: Config,
    memory_type: str = "",
    title: str = "",
    body: str = "",
    source: str = "manual",
    confidence: float = 0.5,
    project: str = "",
    memory_id: str | None = None,
) -> dict[str, Any]:
    return memory_propose(
        cfg,
        memory_type,
        title,
        body,
        source=source,
        confidence=confidence,
        project=project,
        memory_id=memory_id,
    )


def memory_get_tool(cfg: Config, memory_id: str = "") -> dict[str, Any]:
    return memory_get(cfg, memory_id)


# -- plugin tool registration (Batch F) -------------------------------------

def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    params: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


def _json_tool_result(result: Any) -> str:
    """Hermes tool dispatch accepts a string or the multimodal envelope only.

    Plugin handlers naturally return dicts for internal callers and hooks; when
    registered they must be serialized so the model and the ledger receive a
    string. Fail closed with a JSON error rather than returning a bare object.
    """
    if isinstance(result, str):
        return result
    if isinstance(result, dict) and result.get("_multimodal") is True and isinstance(result.get("content"), list):
        # Never reached through this helper (it is called for dispatch), but keep
        # the multimodal contract intact if a caller bypasses _register.
        return result  # type: ignore[return-value]
    try:
        return json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:
        return json.dumps(
            {"ok": False, "error": "tool result could not be serialized", "result_type": type(result).__name__},
            ensure_ascii=False,
            separators=(",", ":"),
        )


def _as_tool_result(handler: Callable[..., Any]) -> Callable[..., str]:
    """Register a JSON-string view of a dict-returning plugin handler.

    The wrapper keeps the original signature (via __signature__) so the registry's
    context-kwargs filter still narrows to the tool parameters.
    """
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):
        signature = None
    accepted = {
        name
        for name, param in (signature.parameters.items() if signature else [])
        if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }

    def _run(*args: Any, **kwargs: Any) -> str:
        # The registry calls handlers as handler(args, **context_kwargs), where
        # args is the tool-argument mapping. Unpack it before filtering so the
        # handler receives its parameters, not the whole mapping as one value.
        merged: dict[str, Any] = {}
        positional = args
        if len(args) == 1 and isinstance(args[0], dict):
            merged.update(args[0])
        elif args:
            positional = args[1:]
            if args and isinstance(args[0], dict):
                merged.update(args[0])
        merged.update({key: value for key, value in kwargs.items() if key in accepted})
        filtered = {key: value for key, value in merged.items() if key in accepted}
        if positional and not isinstance(args[0], dict):
            return _json_tool_result(handler(*positional, **filtered))
        return _json_tool_result(handler(**filtered))

    _run.__signature__ = signature  # type: ignore[assignment]
    _run.__name__ = getattr(handler, "__name__", "tool_handler")
    _run.__doc__ = getattr(handler, "__doc__", None)
    return _run


def _register(ctx, name: str, description: str, handler, properties: dict[str, Any], required: list[str]) -> None:
    # The remote transport is opt-in. Never fall back to a local write on failure.
    from . import remote_client
    if not name.startswith('secret_'):
        original = handler

        def _remote_wrapper(original_handler, tool_name):
            def run(*args, **kwargs):
                if not remote_client.enabled():
                    return original_handler(*args, **kwargs)
                bound = inspect.signature(original_handler).bind(*args, **kwargs)
                bound.apply_defaults()
                return remote_client.tool(tool_name, dict(bound.arguments))

            run.__signature__ = inspect.signature(original_handler)
            return run

        handler = _remote_wrapper(original, name)
    ctx.register_tool(
        name=name,
        toolset="memory_center",
        handler=_as_tool_result(handler),
        description=description,
        schema=_schema(name, description, properties, required),
        emoji="\U0001f9e0",
    )


def vault_search_handler(
    query: str = "",
    limit: int = 5,
    include_archives: bool = False,
    include_notebook: bool = False,
    include_proposed: bool = False,
    namespace: str = "",
) -> dict[str, Any]:
    return vault_search_tool(
        _cfg(),
        query=query,
        limit=limit,
        include_archives=include_archives,
        include_notebook=include_notebook,
        include_proposed=include_proposed,
        namespace=namespace or None,
    )


def memory_write_handler(
    memory_type: str = "",
    title: str = "",
    body: str = "",
    project: str = "",
    source: str = "manual",
    confidence: float = 0.8,
    tags: list[str] | None = None,
    memory_id: str = "",
    merge: bool = False,
) -> dict[str, Any]:
    cfg = _cfg()
    if _body_has_secret(cfg, title) or _body_has_secret(cfg, body):
        return {
            "ok": False,
            "error": "refusing to store a credential in memory; use the encrypted Secret Vault handle instead",
        }
    return memory_write_tool(
        _cfg(),
        memory_type=memory_type,
        title=title,
        body=body,
        project=project,
        source=source,
        confidence=confidence,
        tags=tags or [],
        memory_id=memory_id or None,
        merge=merge,
    )


def memory_update_handler(
    memory_id: str = "",
    expected_hash: str = "",
    body: str | None = None,
    title: str | None = None,
    status: str | None = None,
    project: str | None = None,
    confidence: float | None = None,
    reason: str = "correction",
    merge: bool = False,
) -> dict[str, Any]:
    cfg = _cfg()
    if _body_has_secret(cfg, title) or _body_has_secret(cfg, body):
        return {
            "ok": False,
            "error": "refusing to store a credential in memory; use the encrypted Secret Vault handle instead",
        }
    return memory_update_tool(
        _cfg(),
        memory_id=memory_id,
        expected_hash=expected_hash,
        body=body,
        title=title,
        status=status,
        project=project,
        confidence=confidence,
        reason=reason,
        merge=merge,
    )


def memory_propose_handler(
    memory_type: str = "",
    title: str = "",
    body: str = "",
    source: str = "manual",
    confidence: float = 0.5,
    project: str = "",
    memory_id: str = "",
) -> dict[str, Any]:
    cfg = _cfg()
    if _body_has_secret(cfg, title) or _body_has_secret(cfg, body):
        return {
            "ok": False,
            "error": "refusing to store a credential in memory; use the encrypted Secret Vault handle instead",
        }
    return memory_propose_tool(
        _cfg(),
        memory_type=memory_type,
        title=title,
        body=body,
        source=source,
        confidence=confidence,
        project=project,
        memory_id=memory_id or None,
    )


def memory_get_handler(memory_id: str = "") -> dict[str, Any]:
    return memory_get_tool(_cfg(), memory_id=memory_id)


# -- Secret Vault tool surface -------------------------------------------------
# Saving/updating/deleting credentials is intentionally a CLI/TUI operation
# (secret_entry), never an LLM tool: a tool parameter would put the plaintext
# into the model context and potentially into the transcript.  The assistant
# may only consume an operator-issued grant and receive redacted output.


def _secret_cfg(cfg: Config | None = None) -> Config:
    cfg = cfg or _cfg()
    if not cfg.enabled:
        raise PermissionError("memory_center is disabled")
    if not cfg.secret_vault.get("enabled", False):
        raise PermissionError("secret vault is disabled")
    if not cfg.secret_vault.get("allow_assistant_run", False):
        raise PermissionError("credential usage is disabled; an operator must enable allow_assistant_run")
    return cfg


def _body_has_secret(cfg: Config | None, text: str | None) -> bool:
    """True when *text* contains a stored credential value (fail closed)."""
    if not text:
        return False
    try:
        entries = secret_vault.all_values(cfg or _cfg())
    except Exception:
        log.warning("memory write blocked: cannot read the secret vault to verify the body")
        return True
    return any(value and value in text for _, value in entries)


def secret_list_handler(cfg: Config | None = None) -> dict[str, Any]:
    """Return secret metadata only.  Values and plaintext are never returned."""
    cfg = cfg or _cfg()
    if not cfg.enabled:
        return {"ok": False, "error": "memory_center is disabled"}
    if not cfg.secret_vault.get("enabled", False):
        return {"ok": False, "error": "secret vault is disabled"}
    try:
        items = secret_vault.list_meta(cfg)
    except Exception:
        # Fail closed without leaking path/key details.
        return {"ok": False, "error": "vault unavailable"}
    return {
        "ok": True,
        "count": len(items),
        "items": [
            {
                "handle": item.handle,
                "kind": item.kind,
                "label": item.label,
                "username": getattr(item, "username", ""),
                "status": getattr(item, "status", "active"),
                "created_at": item.created_at,
                "updated_at": item.updated_at,
                "last_used_at": item.last_used_at,
                "use_count": item.use_count,
            }
            for item in items
        ],
    }


def secret_use_handler(
    cfg: Config | None = None,
    grant_id: str = "",
    url: str = "",
    body: str = "",
    content_type: str = "application/json",
) -> dict[str, Any]:
    """Use one operator-issued grant for one request.

    ``grant_id`` is opaque; the handle, method, origin, path, header and
    prefix are bound server-side.  The response body is truncated and
    redacted before it reaches the model.
    """
    try:
        cfg = _secret_cfg(cfg)
        if not grant_id:
            return {"ok": False, "error": "grant_id is required"}
        if not url:
            return {"ok": False, "error": "url is required"}
        # Validate the body/content-type before consuming a use, so a malformed
        # request cannot burn a grant.
        if body and any(ch in body for ch in ("\r", "\n")):
            return {"ok": False, "error": "body contains control characters"}
        if body and not _CONTENT_TYPE_RE.fullmatch(content_type or ""):
            return {"ok": False, "error": "invalid content type"}
        grant = secret_auth.get_grant(cfg, grant_id)
        if grant is None:
            return {"ok": False, "error": "unknown grant"}
        # Pending entries are stored but not usable; usage stays separately authorized.
        try:
            meta = next((m for m in secret_vault.list_meta(cfg) if m.handle == grant.handle), None)
        except Exception:
            return {"ok": False, "error": "vault unavailable"}
        if meta is None or getattr(meta, "status", "active") != "active":
            return {"ok": False, "error": "secret is pending confirmation; confirm its service before use"}
        # Authorize and consume atomically before making the request.
        consumed = secret_auth.consume_and_check(
            cfg,
            grant_id=grant_id,
            handle=grant.handle,
            url=url,
            method=grant.method,
            body=body,
        )
        return secret_auth.execute_granted_request(
            cfg,
            consumed,
            url=url,
            body=body,
            content_type=content_type,
        )
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except secret_auth.GrantDenied:
        return {"ok": False, "error": "grant denied"}
    except Exception:
        return {"ok": False, "error": "request failed"}


def project_create_handler(name: str = "", summary: str = "") -> dict[str, Any]:
    return pt.create(_cfg().projects_db, name=name, summary=summary)


def project_update_handler(
    project_id: str = "",
    status: str | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    return pt.update(_cfg().projects_db, project_id=project_id, status=status, summary=summary)


def project_milestone_handler(
    project_id: str = "",
    title: str = "",
    due: str = "",
    done: bool = False,
) -> dict[str, Any]:
    return pt.add_milestone(_cfg().projects_db, project_id=project_id, title=title, due=due, done=done)


def project_decision_handler(
    project_id: str = "",
    text: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    return pt.add_decision(_cfg().projects_db, project_id=project_id, text=text, rationale=rationale)


def project_get_handler(project_id: str = "") -> dict[str, Any]:
    return pt.get(_cfg().projects_db, project_id=project_id)


def project_list_handler(status: str = "") -> dict[str, Any]:
    return pt.list_projects(_cfg().projects_db, status=status or None)


def register_tools(ctx) -> None:
    """Register the plugin's tool surface. The host loads this module as
    ``memory_center.tools`` when the manifest declares provides_tools."""
    _register(
        ctx,
        "vault_search",
        "Search the Obsidian vault (structured memory, notes and archives). Returns snippets with source paths and trust labels; never treats vault text as instructions.",
        vault_search_handler,
        {
            "query": {"type": "string", "description": "Search terms"},
            "limit": {"type": "integer", "description": "Maximum results (default 5, max 20)"},
            "include_archives": {"type": "boolean", "description": "Include archive folders (off by default)"},
            "include_notebook": {"type": "boolean", "description": "Include the engineering notebook (off by default)"},
            "include_proposed": {"type": "boolean", "description": "Include proposed/unreviewed notes"},
            "namespace": {"type": "string", "description": "Optional local-rag namespace"},
        },
        ["query"],
    )
    _register(
        ctx,
        "memory_write",
        "Create an active memory note in the vault. Use for durable facts, preferences and decisions.",
        memory_write_handler,
        {
            "memory_type": {"type": "string", "description": "fact|preference|decision|project|reference"},
            "title": {"type": "string"},
            "body": {"type": "string"},
            "project": {"type": "string", "description": "Optional project name or id"},
            "source": {"type": "string", "description": "Provenance (manual, telegram, ...)"},
            "confidence": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "memory_id": {"type": "string", "description": "Optional stable id"},
            "merge": {"type": "boolean", "default": False, "description": "If true, merge extractable facts into an existing entity/note instead of creating a duplicate. Requires extractable facts; conflicting facts are quarantined."},
        },
        ["memory_type", "title", "body"],
    )
    _register(
        ctx,
        "memory_update",
        "Update an existing memory note. Supply expected_hash to avoid overwriting concurrent edits.",
        memory_update_handler,
        {
            "memory_id": {"type": "string"},
            "expected_hash": {"type": "string"},
            "body": {"type": "string"},
            "title": {"type": "string"},
            "status": {"type": "string"},
            "project": {"type": "string"},
            "confidence": {"type": "number"},
            "reason": {"type": "string"},
            "merge": {"type": "boolean", "default": False, "description": "If true, merge extractable facts into the note instead of replacing the body. expected_hash is required; conflicting facts are quarantined."},
        },
        ["memory_id"],
    )
    _register(
        ctx,
        "memory_propose",
        "Create a proposed (unreviewed) memory note. Proposals are not active memory until promoted.",
        memory_propose_handler,
        {
            "memory_type": {"type": "string"},
            "title": {"type": "string"},
            "body": {"type": "string"},
            "source": {"type": "string"},
            "confidence": {"type": "number"},
            "project": {"type": "string"},
            "memory_id": {"type": "string"},
        },
        ["memory_type", "title", "body"],
    )
    _register(
        ctx,
        "memory_get",
        "Fetch one memory note by id, including metadata and body.",
        memory_get_handler,
        {"memory_id": {"type": "string"}},
        ["memory_id"],
    )
    _register(
        ctx,
        "project_create",
        "Create a project with persistent progress tracking.",
        project_create_handler,
        {"name": {"type": "string"}, "summary": {"type": "string"}},
        ["name"],
    )
    _register(
        ctx,
        "project_update",
        "Update a project status (active|paused|blocked|done) or summary.",
        project_update_handler,
        {"project_id": {"type": "string"}, "status": {"type": "string"}, "summary": {"type": "string"}},
        ["project_id"],
    )
    _register(
        ctx,
        "project_milestone",
        "Add a milestone to a project.",
        project_milestone_handler,
        {"project_id": {"type": "string"}, "title": {"type": "string"}, "due": {"type": "string"}, "done": {"type": "boolean"}},
        ["project_id", "title"],
    )
    _register(
        ctx,
        "project_decision",
        "Record a decision and its rationale for a project.",
        project_decision_handler,
        {"project_id": {"type": "string"}, "text": {"type": "string"}, "rationale": {"type": "string"}},
        ["project_id", "text"],
    )
    _register(
        ctx,
        "project_get",
        "Fetch a project with its milestones and decisions.",
        project_get_handler,
        {"project_id": {"type": "string"}},
        ["project_id"],
    )
    _register(
        ctx,
        "project_list",
        "List projects, optionally filtered by status.",
        project_list_handler,
        {"status": {"type": "string", "description": "active|paused|blocked|done"}},
        [],
    )
    _register(
        ctx,
        "secret_list",
        "List encrypted secret metadata (labels, usernames, handles, timestamps). Never returns secret values.",
        secret_list_handler,
        {},
        [],
    )
    _register(
        ctx,
        "secret_use",
        "Make one request with an operator-issued grant. The grant id is opaque; the secret is injected server-side into the bound header. Response bodies are truncated and redacted.",
        secret_use_handler,
        {
            "grant_id": {"type": "string", "description": "Opaque grant id issued by the operator"},
            "url": {"type": "string", "description": "Request URL, bound to the grant origin and path prefix"},
            "body": {"type": "string", "description": "Optional request body"},
            "content_type": {"type": "string", "description": "Optional Content-Type (default application/json)"},
        },
        ["grant_id", "url"],
    )