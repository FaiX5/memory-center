"""Incremental vault -> local_rag indexer.

This is a lightweight adapter around :mod:`batch_c_localrag_vault`'s job: it
keeps the same per-file SHA-256 ledger and the same local_rag store/embedder
calls, but only writes files whose content (or scrubbed content) changed.  It
also handles renames without re-embedding (store.move_source) and archival
(deletes the source rows).

Design notes
------------
* The manifest is the single source of truth for what is indexed.  It is
  written atomically and guarded by an flock so a hook, a dashboard request and
  the background worker cannot interleave.
* ``index_after_write`` is honoured by the caller: when it is false no job is
  queued and no index write happens.  The indexer itself also refuses to run
  when resources are over the configured gate; in that case the job is left in
  the manifest queue for a later drain.
* Text is scrubbed before it reaches the embedder.  The manifest records both
  the on-disk hash and the hash of the scrubbed text, so a change that only
  touches a secret does not cause a needless re-embed (the indexed text did
  not change).
"""

from __future__ import annotations

import fnmatch
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import Config
from .redaction import scrub

MANIFEST_VERSION = 2
SOURCE_PREFIX = "vault:"
RUNS_KEEP = 50
QUEUE_KEEP = 500
DEFAULT_EXCLUDES = [
    "**/.obsidian/**",
    "**/Sessions/**",
    "**/_backup_stubs/**",
    "**/_memory_center/**",
    "**/quarantine/**",
    "**/transcripts/**",
    "**/stubs/**",
    # Version snapshots are audit/rollback data. They must not be returned as
    # current context by semantic search: the current note for an ID wins.
    "**/versions/**",
    "**/*.bak",
    "**/*.tmp",
]


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _rss_mb() -> float:
    try:
        with open("/proc/self/statm", "r", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        return pages * (os.sysconf("SC_PAGE_SIZE") / 1024 / 1024)
    except (OSError, ValueError, IndexError):
        return 0.0


def _meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0])  # kB
    except (OSError, ValueError, IndexError):
        pass
    return info


def resource_gate(cfg: Config) -> dict[str, Any]:
    """Return {"ok": bool, "reasons": [...], "metrics": {...}}.

    The gate is deliberately conservative: when memory or load is at/above the
    configured limit the indexer refuses to start and leaves the job queued.
    """
    perf = cfg.performance
    mem = _meminfo()
    total_kb = mem.get("MemTotal", 0)
    avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
    used_pct = ((total_kb - avail_kb) / total_kb * 100.0) if total_kb else 0.0
    load1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    rss = _rss_mb()
    budget_mb = float(perf.get("index_memory_mb", 1024)) + float(perf.get("model_memory_mb", 1536))
    reasons: list[str] = []
    if total_kb and used_pct >= float(perf.get("max_memory_pct", 75)):
        reasons.append(f"memory_used={used_pct:.1f}% >= max_memory_pct={perf.get('max_memory_pct')}")
    if float(perf.get("pause_on_high_load", True)) and load1 >= float(perf.get("max_loadavg", 1.5)):
        reasons.append(f"loadavg={load1:.2f} >= max_loadavg={perf.get('max_loadavg')}")
    avail_mb = avail_kb / 1024.0
    if avail_mb > 0 and rss + budget_mb > avail_mb:
        reasons.append(
            f"rss={rss:.0f}MiB + budget={budget_mb:.0f}MiB > available={avail_mb:.0f}MiB"
        )
    return {
        "ok": not reasons,
        "reasons": reasons,
        "metrics": {
            "mem_total_mb": round(total_kb / 1024.0, 1),
            "mem_available_mb": round(avail_mb, 1),
            "mem_used_pct": round(used_pct, 2),
            "load1": round(load1, 2),
            "process_rss_mb": round(rss, 1),
            "index_budget_mb": round(budget_mb, 1),
        },
    }


class CountingEmbedder:
    """Delegates to the real embedder and counts embedding calls (for tests/telemetry)."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.documents = 0
        self.queries = 0

    def embed_document(self, text: str, *, title: str = "none") -> list[float]:
        self.documents += 1
        return self.inner.embed_document(text, title=title)

    def embed_query(self, text: str) -> list[float]:
        self.queries += 1
        return self.inner.embed_query(text)


class _Busy(RuntimeError):
    pass


@contextmanager
def _manifest_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    with lock.open("a+") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _Busy(str(path)) from exc
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _note_status(text: str) -> str:
    """Read the frontmatter status without requiring YAML libs."""
    match = re.match(r"\s*---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not match:
        return "active"
    for line in match.group(1).splitlines():
        if re.match(r"\s*status\s*:", line, re.I):
            value = line.split(":", 1)[1].strip().strip("\"'")
            return value.lower()
    return "active"


def _glob_match(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def _default_frontmatter(text: str) -> str:
    return text


# ---------------------------------------------------------------------------
# Embedding backend / dimension separation
# ---------------------------------------------------------------------------
#
# The legacy local_rag memory.db holds 512-d LiteRT/Gemma vectors.  The HTTP
# backend (nomic-embed-text-v1.5) produces 768-d vectors and must be routed to
# a separate index (memory-semantic.db or an equivalent 768 target).  Mixing
# the two in one table silently corrupts both search and dimension checks, so
# the target is resolved from the configuration and any mismatch raises
# instead of falling back.
CACHE_FINGERPRINT_VERSION = "mc-cache-v1"
LEGACY_DIMENSIONS = 512
SEMANTIC_DIMENSIONS = 768
DEFAULT_EMBEDDER_MODEL = "nomic-embed-text-v1.5"
DEFAULT_EMBEDDER_URL = "http://10.10.10.11:8082"
DEFAULT_SEMANTIC_DB_PATH = "/home/admin/.hermes/local-rag/memory-semantic.db"

_FINGERPRINT_KEYS = (
    "embedding_backend",
    "embedder_url",
    "model",
    "dimensions",
    "target_mode",
    "target_db",
    "chunk_settings",
    "retrieval_settings",
)


class DimensionBackendMismatch(RuntimeError):
    """Raised when an embedding backend/dimension cannot be used safely."""


def _indexer_value(cfg: Config, key: str, default: Any = None) -> Any:
    value = (cfg.indexer or {}).get(key, default)
    return default if value is None else value


def _semantic_db_path(cfg: Config) -> str:
    indexer = cfg.indexer or {}
    path = str(indexer.get("semantic_db_path") or "").strip()
    if path:
        return str(Path(path).expanduser())
    fallback = ((cfg.pre_llm or {}).get("semantic_fallback") or {})
    path = str(fallback.get("index_path") or "").strip()
    if path:
        return str(Path(path).expanduser())
    return DEFAULT_SEMANTIC_DB_PATH


def resolve_index_target(cfg: Config, *, target: str | None = None) -> dict[str, Any]:
    """Resolve the index target, its backend/dimensions/model and refuse mixes.

    ``indexer.target`` may be ``"semantic"`` (default for HTTP embeddings) or
    ``"local_rag"`` (default for the 512-d LiteRT backend).  An HTTP embedder
    with ``dimensions != 768`` or a 768-d HTTP embedder pointed at the 512-d
    local_rag DB raises :class:`DimensionBackendMismatch` instead of writing
    incompatible vectors.
    """
    indexer = cfg.indexer or {}
    backend = str(indexer.get("embedding_backend") or "litert").strip().lower()
    dims = int(indexer.get("dimensions") or 0)
    model = str(indexer.get("model") or "").strip()
    url = str(indexer.get("embedder_url") or "").strip()
    if backend == "http":
        if not model:
            model = DEFAULT_EMBEDDER_MODEL
        if not url:
            url = DEFAULT_EMBEDDER_URL
        if dims != SEMANTIC_DIMENSIONS:
            raise DimensionBackendMismatch(
                f"embedding_backend=http requires dimensions={SEMANTIC_DIMENSIONS}, got {dims}; "
                "refusing to mix 512-d legacy vectors with 768-d HTTP embeddings"
            )
        chosen = (target or str(indexer.get("target") or "")).strip().lower()
        if chosen in ("", "semantic"):
            return {
                "mode": "semantic",
                "db": _semantic_db_path(cfg),
                "dimensions": dims,
                "model": model,
                "backend": "http",
                "url": url,
                "document_prefix": str(indexer.get("document_prefix") or ""),
                "query_prefix": str(indexer.get("query_prefix") or ""),
            }
        if chosen == "local_rag":
            raise DimensionBackendMismatch(
                "embedding_backend=http with 768-d vectors cannot target the 512-d local_rag DB; "
                "set indexer.target=semantic or use the 512-d LiteRT backend for local_rag"
            )
        raise DimensionBackendMismatch(f"unknown indexer.target={chosen!r}")
    # LiteRT: the legacy 512-d path, always the local_rag memory DB.
    if dims != LEGACY_DIMENSIONS:
        raise DimensionBackendMismatch(
            f"LiteRT embedding backend is 512-d only, but indexer.dimensions={dims}; "
            "use embedding_backend=http (768-d) with indexer.target=semantic for the semantic index"
        )
    if (target or str(indexer.get("target") or "")).strip().lower() == "semantic":
        raise DimensionBackendMismatch(
            "indexer.target=semantic requires embedding_backend=http (768-d); "
            "LiteRT produces 512-d vectors and must use local_rag"
        )
    return {
        "mode": "local_rag",
        "db": str(cfg.local_rag_db),
        "dimensions": dims,
        "model": str(indexer.get("model") or f"litert-embedding-gemma-{dims}"),
        "backend": "litert",
        "url": "",
        "document_prefix": "",
        "query_prefix": "",
    }


def cache_fingerprint(cfg: Config, *, target: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fingerprint every setting that defines the vector space/index.

    Includes embedding backend, endpoint/URL, model identity, dimensions and
    the chunk/retrieval settings that change what text is embedded.  A manifest
    carrying an older fingerprint can no longer silently drive a new backend.
    """
    target = target or resolve_index_target(cfg)
    indexer = dict(cfg.indexer or {})
    dims = int(target.get("dimensions") or 0)
    chunk_settings = {
        "max_file_mb": float(indexer.get("max_file_mb", 5)),
        "max_chunk_tokens": int(indexer.get("max_chunk_tokens", 1000)),
        "batch_size": int(indexer.get("batch_size", 8)),
        "max_batch_tokens": int(indexer.get("max_batch_tokens", 2500)),
        "timeout_seconds": float(indexer.get("timeout_seconds", 30)),
    }
    retrieval_settings = {
        "namespace": str(cfg.namespace),
        "delete_missing": bool(indexer.get("delete_missing", True)),
        "move_on_rename": bool(indexer.get("move_on_rename", True)),
        "allow_proposed": bool(indexer.get("allow_proposed", False)),
        "exclude_globs": list(indexer.get("exclude_globs") or []),
        "manifest_path": str(indexer.get("manifest_path") or ""),
        "target_db": str(target.get("db") or ""),
    }
    payload = {
        "algorithm": CACHE_FINGERPRINT_VERSION,
        "embedding_backend": str(target.get("backend") or indexer.get("embedding_backend") or "litert"),
        "embedder_url": str(target.get("url") or ""),
        "model": str(target.get("model") or ""),
        "dimensions": dims,
        "target_mode": str(target.get("mode") or ""),
        "target_db": str(target.get("db") or ""),
        "chunk_settings": chunk_settings,
        "retrieval_settings": retrieval_settings,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return {"ok": True, "digest": digest, **payload}


def _semantic_store(index: Any, namespace: str) -> Any:
    """Expose the small store surface Indexer expects on top of SemanticIndex."""

    class _Store:
        def delete_source(self, ns: str, source: str) -> int:
            return int(index.delete_source(namespace=ns, source=source))

        def count(self, ns: str) -> int:
            return int(index.count(ns))

        def count_source(self, ns: str, source: str) -> int:
            return int(index.count_source(ns, source))

    return _Store()


class _SemanticService:
    """Indexing service adapter over SemanticIndex (768-d HTTP backend)."""

    def __init__(self, index: Any, namespace: str):
        self.index = index
        self.namespace = namespace
        self.store = _semantic_store(index, namespace)

    def index_text(
        self,
        text: str,
        *,
        source: str,
        kind: str,
        project: str,
        metadata: dict[str, Any],
    ) -> int:
        result = self.index.index_source(
            namespace=self.namespace,
            source=source,
            text=text,
            metadata=metadata or {},
        )
        if isinstance(result, dict):
            return int(result.get("chunks") or 0)
        return int(result or 0)


class Indexer:
    """Incremental, resource-aware syncer from a vault into local_rag."""

    def __init__(
        self,
        cfg: Config,
        *,
        store: Any | None = None,
        embedder: Any | None = None,
        service: Any | None = None,
        manifest_path: str | os.PathLike[str] | None = None,
        clock: Any = None,
    ):
        self.cfg = cfg
        self.manifest_path = Path(manifest_path or cfg.indexer["manifest_path"]).expanduser()
        self._store = store
        self._embedder = embedder
        self._service = service
        self._counting: CountingEmbedder | None = None
        self._clock = clock or time.time
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._local = threading.local()
        self._last_run_ts = 0.0
        self.target: dict[str, Any] | None = None
        self.target_error: Exception | None = None
        try:
            self.target = resolve_index_target(cfg)
        except DimensionBackendMismatch as exc:
            # Construction must not silently fall back to the legacy backend;
            # every job fails closed with this reason.
            self.target_error = exc
            self.target = None
        try:
            self.fingerprint = cache_fingerprint(cfg, target=self.target) if self.target else {"ok": False, "error": str(self.target_error)}
        except DimensionBackendMismatch as exc:
            self.fingerprint = {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------ setup
    def _resources(self) -> tuple[Any, CountingEmbedder | None]:
        if self._service is not None:
            return self._service, self._counting  # type: ignore[return-value]
        target = self.target
        if self.target_error is not None:
            raise self.target_error
        if target is not None and target.get("mode") == "semantic":
            # 768-d HTTP backend: index into the semantic database (or an
            # equivalent 768 target).  Never construct a MemoryStore here.
            from .semantic_index import SemanticIndex

            index = SemanticIndex(
                target["db"],
                dimensions=int(target["dimensions"]),
                model=target["model"],
                base_url=target["url"],
                batch_size=int(self.cfg.indexer.get("batch_size", 8)),
                max_batch_tokens=int(self.cfg.indexer.get("max_batch_tokens", 1500)),
                timeout=float(self.cfg.indexer.get("timeout_seconds", 120)),
                retries=int(self.cfg.indexer.get("max_retries", 5)),
                max_chunk_tokens=int(self.cfg.indexer.get("max_chunk_tokens", 1000)),
                document_prefix=target.get("document_prefix") or "",
                query_prefix=target.get("query_prefix") or "",
            )
            self._service = _SemanticService(index, self.cfg.namespace)
            if self._store is None:
                self._store = index
            return self._service, self._counting
        from ._local_rag import classes

        MemoryStore, LiteRTEmbeddingGemma, LocalRagService = classes()
        if self._store is None:
            dims = int(self.cfg.indexer["dimensions"])
            if dims != LEGACY_DIMENSIONS:
                raise DimensionBackendMismatch(
                    f"local_rag target requires 512-d LiteRT vectors, got {dims}; "
                    "set indexer.target=semantic with embedding_backend=http for 768-d"
                )
            self._store = MemoryStore(self.cfg.local_rag_db, dimensions=dims)
        if self._embedder is None:
            backend = str(self.cfg.indexer.get("embedding_backend") or "litert").strip().lower()
            if backend == "http":
                from .http_embedder import HttpEmbedder

                url = str(self.cfg.indexer.get("embedder_url") or "").strip()
                if not url:
                    raise RuntimeError("indexer.embedding_backend=http requires embedder_url")
                self._embedder = HttpEmbedder(
                    base_url=url,
                    dimensions=int(self.cfg.indexer["dimensions"]),
                    timeout=float(self.cfg.indexer.get("timeout_seconds", 120.0)),
                    batch_size=4,
                    max_batch_tokens=1500,
                    document_prefix=str(self.cfg.indexer.get("document_prefix") or ""),
                    query_prefix=str(self.cfg.indexer.get("query_prefix") or ""),
                    retries=int(self.cfg.indexer.get("max_retries", 5)),
                    max_chunk_tokens=1000,
                )
            else:
                self._embedder = LiteRTEmbeddingGemma(
                    dimensions=int(self.cfg.indexer["dimensions"]),
                    num_threads=int(self.cfg.performance["max_threads"]),
                )
        if self._counting is None:
            self._counting = CountingEmbedder(self._embedder)
        service = self._service or LocalRagService(
            store=self._store,
            embedder=self._counting,
            namespace=self.cfg.namespace,
            allowed_roots=[Path(self.cfg.vault_root).expanduser()],
        )
        self._service = service
        return service, self._counting

    # ---------------------------------------------------------------- manifest
    def _new_manifest(self) -> dict[str, Any]:
        return {
            "version": MANIFEST_VERSION,
            "namespace": self.cfg.namespace,
            "db": str(self.cfg.local_rag_db),
            "target_db": (self.target or {}).get("db"),
            "profile": self.cfg.profile,
            "cache_fingerprint": self.fingerprint if self.fingerprint.get("ok") else None,
            "vault_root": str(self.cfg.vault_root),
            "created_utc": utcnow(),
            "updated_utc": utcnow(),
            "status": "idle",
            "run_id": None,
            "last_run": None,
            "files": {},
            "queue": [],
            "runs": [],
        }

    def _load(self) -> dict[str, Any]:
        if not self.manifest_path.exists():
            return self._new_manifest()
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._new_manifest()
        if not isinstance(data, dict):
            return self._new_manifest()
        data.setdefault("version", MANIFEST_VERSION)
        data.setdefault("namespace", self.cfg.namespace)
        data.setdefault("db", str(self.cfg.local_rag_db))
        data.setdefault("target_db", (self.target or {}).get("db"))
        data.setdefault("profile", self.cfg.profile)
        data.setdefault("cache_fingerprint", self.fingerprint if self.fingerprint.get("ok") else None)
        data.setdefault("vault_root", str(self.cfg.vault_root))
        data.setdefault("created_utc", utcnow())
        data.setdefault("updated_utc", utcnow())
        data.setdefault("status", "idle")
        data.setdefault("run_id", None)
        data.setdefault("last_run", None)
        data.setdefault("files", {})
        data.setdefault("queue", [])
        data.setdefault("runs", [])
        if not isinstance(data["files"], dict):
            data["files"] = {}
        if not isinstance(data["queue"], list):
            data["queue"] = []
        if not isinstance(data["runs"], list):
            data["runs"] = []
        return data

    def _save(self, manifest: dict[str, Any]) -> None:
        manifest["updated_utc"] = utcnow()
        _atomic_write_json(self.manifest_path, manifest)

    # ----------------------------------------------------------------- scanning
    def _candidates(self, include_all: bool = False) -> dict[str, dict[str, Any]]:
        root = Path(self.cfg.vault_root).expanduser()
        # Exclusions are always applied.  include_all only means "re-plan every
        # file", never "ignore the transcript/archive policy".
        excludes = list(DEFAULT_EXCLUDES) + list(self.cfg.indexer.get("exclude_globs") or [])
        max_bytes = int(float(self.cfg.indexer.get("max_file_mb", 5)) * 1024 * 1024)
        out: dict[str, dict[str, Any]] = {}
        if not root.is_dir():
            return out
        for path in root.rglob("*"):
            try:
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                # Archive index cards are the semantic entry point for Hermes
                # sessions.  Transcripts and sidecars stay excluded so the same
                # conversation is not embedded twice.
                archive_card = rel.startswith("Sessions/Hermes/_index/") and rel.endswith(".md")
                if not archive_card and (
                    _glob_match(rel, excludes) or _glob_match("/" + rel, excludes)
                ):
                    continue
                size = path.stat().st_size
                if size > max_bytes:
                    out[rel] = {"path": path, "size": size, "too_large": True}
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if not text.strip():
                    out[rel] = {"path": path, "size": size, "text": "", "sha256": _sha256(text.encode("utf-8")), "indexed_sha256": _sha256(text.encode("utf-8"))}
                    continue
                indexed = scrub(text)
                out[rel] = {
                    "path": path,
                    "size": size,
                    "text": text,
                    "sha256": _sha256(text.encode("utf-8")),
                    "indexed_sha256": _sha256(indexed.encode("utf-8")),
                    "redacted": indexed != text,
                }
            except OSError:
                continue
        return out

    def _entry_is_current(self, entry: dict[str, Any], info: dict[str, Any]) -> bool:
        if entry.get("status") != "indexed":
            return False
        if entry.get("sha256") != info.get("sha256"):
            return False
        # The scrubbed content is what is actually stored.  If only the raw file
        # changed (e.g. a secret was added/removed) the indexed text is still
        # current, so skip the embedding but refresh the source hash.
        return entry.get("indexed_sha256") == info.get("indexed_sha256")

    def plan(self, include_all: bool = False, force: bool = False) -> dict[str, Any]:
        """Return the actions needed, without writing anything."""
        manifest = self._load()
        candidates = self._candidates(include_all=include_all)
        entries = manifest["files"]
        actions: list[dict[str, Any]] = []
        missing: list[str] = []
        new_or_changed: list[str] = []

        for rel, info in candidates.items():
            entry = entries.get(rel)
            if force or entry is None or not self._entry_is_current(entry, info):
                new_or_changed.append(rel)
            else:
                # refresh source hash when the raw file changed only in a way
                # that did not change the scrubbed text
                if entry.get("sha256") != info.get("sha256"):
                    entry["sha256"] = info.get("sha256")
                    entry["redacted"] = info.get("redacted", False)
                    entry["source_mtime"] = int(info["path"].stat().st_mtime)

        current_hashes: dict[str, list[str]] = {}
        for rel, info in candidates.items():
            current_hashes.setdefault(info.get("sha256"), []).append(rel)

        for rel, entry in entries.items():
            if rel in candidates:
                continue
            if entry.get("status") in ("deleted", "moved"):
                continue
            missing.append(rel)

        # Renames/moves: a missing entry whose exact bytes now live at one new
        # path with no entry is a move, not a delete + re-index.
        for old_rel in missing:
            old = entries[old_rel]
            digest = old.get("sha256")
            matches = [rel for rel in new_or_changed if rel in current_hashes.get(digest, [])]
            if len(matches) == 1:
                actions.append(
                    {
                        "action": "move",
                        "old_rel": old_rel,
                        "rel": matches[0],
                        "sha256": digest,
                        "reason": "rename",
                    }
                )
                new_or_changed.remove(matches[0])
            elif len(matches) > 1:
                actions.append(
                    {
                        "action": "delete",
                        "old_rel": old_rel,
                        "rel": None,
                        "sha256": digest,
                        "reason": "ambiguous_rename_deletes_old",
                    }
                )
            else:
                actions.append(
                    {
                        "action": "delete",
                        "old_rel": old_rel,
                        "rel": None,
                        "sha256": digest,
                        "reason": "deleted",
                    }
                )

        for rel in new_or_changed:
            info = candidates[rel]
            actions.append(
                {
                    "action": "index",
                    "rel": rel,
                    "old_rel": None,
                    "sha256": info.get("sha256"),
                    "reason": "include_all" if include_all else ("new" if rel not in entries else "changed"),
                    "too_large": bool(info.get("too_large")),
                    "redacted": bool(info.get("redacted")),
                }
            )

        actions.sort(key=lambda a: (a["action"] != "index", a.get("rel") or a.get("old_rel") or ""))
        index_actions = [a for a in actions if a["action"] == "index"]
        counts = {
            "scanned": len(candidates),
            "index": len(index_actions),
            "move": sum(1 for a in actions if a["action"] == "move"),
            "delete": sum(1 for a in actions if a["action"] == "delete"),
            "queued": sum(1 for q in manifest["queue"] if q.get("status") == "queued"),
        }
        return {
            "ok": True,
            "include_all": include_all,
            "force": force,
            "vault_root": str(self.cfg.vault_root),
            "manifest": str(self.manifest_path),
            "counts": counts,
            "actions": actions[: int(self.cfg.indexer.get("max_files_per_job", 200))],
            "total_actions": len(actions),
        }

    # ------------------------------------------------------------------- apply
    def _metadata(self, rel: str, info: dict[str, Any], run_id: str, *, redacted: bool) -> dict[str, Any]:
        target = self.target or {}
        meta = {
            "path": rel,
            "sha256": info.get("sha256"),
            "indexed_sha256": info.get("indexed_sha256"),
            "bytes": info.get("size"),
            "run_id": run_id,
            "batch": "incremental",
            "redacted": bool(redacted or info.get("redacted")),
            "profile": self.cfg.profile,
            "embedding_backend": target.get("backend"),
            "dimensions": target.get("dimensions"),
            "model": target.get("model"),
            "target_db": target.get("db"),
            "cache_fingerprint": self.fingerprint.get("digest") if self.fingerprint.get("ok") else None,
        }
        if rel.startswith("memory/"):
            meta["memory_id"] = Path(rel).stem
        return meta

    def _entry_meta(self) -> dict[str, Any]:
        """Metadata recorded with every manifest entry (profile/target audit)."""
        target = self.target or {}
        return {
            "profile": self.cfg.profile,
            "embedding_backend": target.get("backend"),
            "dimensions": target.get("dimensions"),
            "model": target.get("model"),
            "target_db": target.get("db"),
            "cache_fingerprint": self.fingerprint.get("digest") if self.fingerprint.get("ok") else None,
        }

    def _index_one(self, manifest: dict[str, Any], action: dict[str, Any], run_id: str) -> dict[str, Any]:
        rel = action["rel"]
        info = self._candidates()[rel]
        service, counting = self._resources()
        if info.get("too_large"):
            return {"status": "skipped", "rel": rel, "reason": "too_large", "error": "exceeds max_file_mb"}
        text = scrub(info["text"])
        status = _note_status(text)
        if status == "proposed" and not self.cfg.indexer.get("allow_proposed", False):
            entry = manifest["files"].get(rel, {})
            entry.update(
                {
                    "status": "deferred_proposed",
                    "sha256": info.get("sha256"),
                    "indexed_sha256": info.get("indexed_sha256"),
                    "bytes": info.get("size"),
                    "run_id": run_id,
                    "updated_at": utcnow(),
                    "error": "proposed memory; activation approval required",
                    **self._entry_meta(),
                }
            )
            return {"status": "deferred_proposed", "rel": rel, "chunks": 0}
        if status == "archived":
            return self._delete_one(manifest, rel, run_id, reason="archived note", info=info)
        chunks = service.index_text(
            text,
            source=f"{SOURCE_PREFIX}{rel}",
            kind="document",
            project=str(Path(self.cfg.vault_root).expanduser()),
            metadata=self._metadata(rel, info, run_id, redacted=info.get("redacted", False)),
        )
        entry = manifest["files"].setdefault(rel, {})
        entry.update(
            {
                "status": "indexed",
                "sha256": info.get("sha256"),
                "indexed_sha256": info.get("indexed_sha256"),
                "bytes": info.get("size"),
                "chunks": int(chunks),
                "source": f"{SOURCE_PREFIX}{rel}",
                "run_id": run_id,
                "updated_at": utcnow(),
                "error": None,
                **self._entry_meta(),
            }
        )
        if info.get("redacted"):
            entry["redacted"] = True
        return {"status": "indexed", "rel": rel, "chunks": int(chunks)}

    def _delete_one(self, manifest: dict[str, Any], rel: str, run_id: str, *, reason: str, info: dict[str, Any] | None = None) -> dict[str, Any]:
        service, _ = self._resources()
        source = f"{SOURCE_PREFIX}{rel}"
        chunks = 0
        try:
            if hasattr(service.store, "delete_source"):
                chunks = int(service.store.delete_source(self.cfg.namespace, source))
            else:
                # MemoryStore.replace_source(namespace, source, []) removes all
                # rows for the source (it deletes before inserting records).
                chunks = int(service.store.replace_source(self.cfg.namespace, source, []))
        except Exception as exc:  # noqa: BLE001 - record per-file failures and continue
            return {"status": "failed", "rel": rel, "reason": reason, "error": f"{type(exc).__name__}: {exc}"}
        entry = manifest["files"].setdefault(rel, {})
        entry.update(
            {
                "status": "deleted",
                "deleted_at": utcnow(),
                "delete_reason": reason,
                "run_id": run_id,
                "chunks": int(entry.get("chunks") or chunks or 0),
                "error": None,
            }
        )
        if info is not None:
            entry["sha256"] = info.get("sha256")
            entry["indexed_sha256"] = info.get("indexed_sha256")
        entry.update(self._entry_meta())
        return {"status": "deleted", "rel": rel, "chunks": chunks}

    def _move_one(self, manifest: dict[str, Any], action: dict[str, Any], run_id: str) -> dict[str, Any]:
        old_rel = action["old_rel"]
        new_rel = action["rel"]
        old = manifest["files"].get(old_rel, {})
        info = self._candidates().get(new_rel)
        if info is None:
            return self._delete_one(manifest, old_rel, run_id, reason="rename target missing", info=None)
        service, _ = self._resources()
        old_source = old.get("source") or f"{SOURCE_PREFIX}{old_rel}"
        new_source = f"{SOURCE_PREFIX}{new_rel}"
        store = getattr(service, "store", None)
        move_source = getattr(store, "move_source", None)
        if move_source is None:
            # Compatibility adapter: upstream store builds without move_source().
            # Delete the old chunks and index the new path so the rename is
            # still complete, just without the vector-preserving shortcut.
            self._delete_one(manifest, old_rel, run_id, reason="rename_adapter_delete_old", info=old)
            result = self._index_one(manifest, {"action": "index", "rel": new_rel}, run_id)
            result["old_rel"] = old_rel
            result["fallback"] = "delete_then_index"
            return result
        moved = 0
        try:
            moved = int(move_source(self.cfg.namespace, old_source, new_source, metadata_path=new_rel))
        except AttributeError:
            # A build that removed move_source() after this check: fall back
            # rather than leaving the old chunks orphaned.
            self._delete_one(manifest, old_rel, run_id, reason="rename_adapter_delete_old", info=old)
            result = self._index_one(manifest, {"action": "index", "rel": new_rel}, run_id)
            result["old_rel"] = old_rel
            result["fallback"] = "delete_then_index"
            return result
        except Exception as exc:  # noqa: BLE001
            return {"status": "failed", "old_rel": old_rel, "rel": new_rel, "error": f"{type(exc).__name__}: {exc}"}
        if moved == 0:
            # The old rows are gone; index the new path normally.
            result = self._index_one(manifest, {"action": "index", "rel": new_rel}, run_id)
            result["old_rel"] = old_rel
            result["fallback"] = "moved==0"
            return result
        new_entry = dict(old)
        new_entry.update(
            {
                "status": "indexed",
                "sha256": info.get("sha256"),
                "indexed_sha256": info.get("indexed_sha256"),
                "bytes": info.get("size"),
                "source": new_source,
                "run_id": run_id,
                "updated_at": utcnow(),
                "moved_from": old_rel,
                "error": None,
                **self._entry_meta(),
            }
        )
        manifest["files"][new_rel] = new_entry
        old["status"] = "moved"
        old["moved_to"] = new_rel
        old["run_id"] = run_id
        old["updated_at"] = utcnow()
        return {"status": "moved", "old_rel": old_rel, "rel": new_rel, "chunks": int(old.get("chunks") or 0)}

    def _apply_actions(self, manifest: dict[str, Any], actions: list[dict[str, Any]], run_id: str, *, limit: int | None = None) -> dict[str, Any]:
        if limit is not None:
            actions = actions[:limit]
        result = {
            "run_id": run_id,
            "indexed": 0,
            "moved": 0,
            "deleted": 0,
            "skipped": 0,
            "failed": 0,
            "deferred": 0,
            "errors": [],
            "items": [],
        }
        for action in actions:
            try:
                if action["action"] == "index":
                    if action.get("too_large"):
                        result["skipped"] += 1
                        result["items"].append({"action": "index", "rel": action["rel"], "status": "skipped", "reason": "too_large"})
                        continue
                    item = self._index_one(manifest, action, run_id)
                elif action["action"] == "move":
                    item = self._move_one(manifest, action, run_id)
                else:
                    item = self._delete_one(manifest, action["old_rel"], run_id, reason=action.get("reason", "deleted"), info=None)
                result["items"].append(item)
                status = item.get("status")
                if status == "indexed":
                    result["indexed"] += 1
                elif status == "moved":
                    result["moved"] += 1
                elif status == "deleted":
                    result["deleted"] += 1
                elif status in ("deferred_proposed", "skipped"):
                    result["skipped" if status == "skipped" else "deferred"] += 1
                else:
                    result["failed"] += 1
                    result["errors"].append({"rel": item.get("rel"), "error": item.get("error")})
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the job
                result["failed"] += 1
                result["errors"].append({"rel": action.get("rel") or action.get("old_rel"), "error": f"{type(exc).__name__}: {exc}"})
        return result

    # --------------------------------------------------------------------- run
    def _filter_actions(self, actions: list[dict[str, Any]], *, allow_deletes: bool, allow_moves: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        kept: list[dict[str, Any]] = []
        deferred: list[dict[str, Any]] = []
        for action in actions:
            if action["action"] == "delete" and not allow_deletes:
                deferred.append({**action, "status": "deferred", "reason": "delete_not_allowed"})
                continue
            if action["action"] == "move" and not allow_moves:
                if allow_deletes:
                    kept.append({**action, "action": "index"})
                    kept.append({**action, "action": "delete", "old_rel": action["old_rel"], "rel": None, "reason": "rename_without_move"})
                else:
                    deferred.append({**action, "status": "deferred", "reason": "move_and_delete_not_allowed"})
                continue
            kept.append(action)
        return kept, deferred

    def _run_locked(self, manifest: dict[str, Any], *, include_all: bool, force: bool, limit: int | None, reason: str, allow_deletes: bool, allow_moves: bool) -> dict[str, Any]:
        plan = self.plan(include_all=include_all, force=force)
        actions, deferred = self._filter_actions(plan["actions"], allow_deletes=allow_deletes, allow_moves=allow_moves)
        if limit is not None:
            actions = actions[:limit]
        if not actions and not deferred:
            manifest["status"] = "idle"
            manifest["last_run"] = {
                "run_id": None,
                "started_at": utcnow(),
                "finished_at": utcnow(),
                "status": "idle",
                "reason": reason,
                "counts": {"scanned": plan["counts"]["scanned"], "actions": 0},
            }
            self._save(manifest)
            return {"ok": True, "status": "idle", "plan": plan, "result": None}
        run_id = f"idx_{int(self._clock())}_{len(manifest['runs'])}"
        manifest["status"] = "running"
        manifest["run_id"] = run_id
        manifest["last_run"] = {
            "run_id": run_id,
            "started_at": utcnow(),
            "finished_at": None,
            "status": "running",
            "reason": reason,
            "counts": plan["counts"],
        }
        self._save(manifest)
        result = self._apply_actions(manifest, actions, run_id, limit=limit)
        for action in deferred:
            result.setdefault("deferred_actions", []).append(action)
            result["deferred"] = result.get("deferred", 0) + 1
        finished = utcnow()
        summary = {
            "run_id": run_id,
            "started_at": manifest["last_run"]["started_at"],
            "finished_at": finished,
            "status": "complete_with_errors" if (result["failed"] or deferred) else "complete",
            "reason": reason,
            "counts": {
                "scanned": plan["counts"]["scanned"],
                "actions": len(actions),
                "indexed": result["indexed"],
                "moved": result["moved"],
                "deleted": result["deleted"],
                "skipped": result["skipped"],
                "deferred": result["deferred"],
                "failed": result["failed"],
                "queue": sum(1 for q in manifest["queue"] if q.get("status") == "queued"),
            },
            "errors": result["errors"],
            "deferred_actions": deferred,
        }
        manifest["last_run"] = summary
        manifest["runs"] = (manifest["runs"] + [summary])[-RUNS_KEEP:]
        manifest["status"] = "complete" if summary["status"] == "complete" else "complete_with_errors"
        manifest["run_id"] = None
        self._save(manifest)
        return {
            "ok": summary["status"] == "complete",
            "status": manifest["status"],
            "plan": plan,
            "result": result,
            "summary": summary,
        }

    def run_job(
        self,
        *,
        include_all: bool = False,
        force: bool = False,
        limit: int | None = None,
        reason: str = "manual",
        allow_deletes: bool | None = None,
        allow_moves: bool | None = None,
    ) -> dict[str, Any]:
        cfg = self.cfg
        if allow_deletes is None:
            allow_deletes = bool(cfg.indexer.get("delete_missing", True))
        if allow_moves is None:
            allow_moves = bool(cfg.indexer.get("move_on_rename", True))
        gate = resource_gate(cfg)
        if not gate["ok"]:
            # Queue every pending change so a later drain can finish the work.
            try:
                plan = self.plan()
                queued = 0
                for action in plan.get("actions", []):
                    ref = action.get("rel") or action.get("old_rel")
                    if not ref:
                        continue
                    q = self.enqueue(ref, reason=f"deferred:{reason}")
                    if q.get("status") == "queued":
                        queued += 1
            except Exception:  # noqa: BLE001 - reporting the gate is the priority
                queued = 0
            return {"ok": False, "status": "blocked", "reason": "; ".join(gate["reasons"]), "queued": queued, "gate": gate}
        try:
            with _manifest_lock(self.manifest_path):
                manifest = self._load()
                gate = self._fingerprint_gate(manifest, upgrade_legacy=True)
                if gate and not gate.get("ok"):
                    return gate
                result = self._run_locked(
                    manifest,
                    include_all=include_all,
                    force=force,
                    limit=limit,
                    reason=reason,
                    allow_deletes=allow_deletes,
                    allow_moves=allow_moves,
                )
                self._last_run_ts = float(self._clock())
                return result
        except _Busy:
            return {"ok": False, "status": "busy", "reason": "another indexer holds the manifest lock"}

    # ------------------------------------------------------------------ queue
    def _fingerprint_gate(
        self, manifest: dict[str, Any], *, upgrade_legacy: bool
    ) -> dict[str, Any] | None:
        """Fail closed when the manifest belongs to a different vector space."""
        fp = self.fingerprint_state(manifest)
        if fp["ok"]:
            return None
        if upgrade_legacy and fp.get("legacy") and self.cfg.indexer.get("allow_legacy_manifest"):
            # Explicit operator migration: re-plan onto the new target.  Existing
            # rows are not deleted and the old index is left untouched.
            manifest["cache_fingerprint"] = cache_fingerprint(self.cfg, target=self.target)
            manifest["fingerprint_upgraded_at"] = utcnow()
            manifest["legacy_manifest_upgraded"] = True
            self._save(manifest)
            return {"ok": True, "upgraded": True, "reason": "allow_legacy_manifest"}
        return {
            "ok": False,
            "status": "blocked",
            "reason": "cache_fingerprint_mismatch",
            "fingerprint": fp,
            "hint": (
                "set indexer.allow_legacy_manifest=true to re-plan onto the new target "
                "without deleting the old index (or fix the backend/dimensions first)"
            ),
        }

    def enqueue(self, rel: str, *, reason: str = "memory_write") -> dict[str, Any]:
        """Queue one vault path for the next drain.  Idempotent per ref."""
        try:
            with _manifest_lock(self.manifest_path):
                manifest = self._load()
                for item in manifest["queue"]:
                    if item.get("ref") == rel and item.get("status") in ("queued", "running"):
                        item["updated_at"] = utcnow()
                        item["reason"] = reason
                        self._save(manifest)
                        return {"ok": True, "status": "queued", "id": item.get("id"), "ref": rel, "deduplicated": True}
                item = {
                    "id": f"q_{int(self._clock())}_{len(manifest['queue'])}",
                    "kind": "note",
                    "ref": rel,
                    "status": "queued",
                    "attempts": 0,
                    "created_at": utcnow(),
                    "updated_at": utcnow(),
                    "reason": reason,
                }
                manifest["queue"] = (manifest["queue"] + [item])[-QUEUE_KEEP:]
                self._save(manifest)
                return {"ok": True, "status": "queued", "id": item["id"], "ref": rel, "deduplicated": False}
        except _Busy:
            return {"ok": False, "status": "busy", "ref": rel}

    def _queue_item_sync(self, manifest: dict[str, Any], item: dict[str, Any], run_id: str) -> dict[str, Any]:
        rel = item.get("ref")
        if not rel:
            return {"status": "failed", "rel": rel, "error": "queue item has no ref"}
        candidates = self._candidates()
        info = candidates.get(rel)
        if info is None:
            # Deleted or moved out of the indexed set; remove the source rows.
            return self._delete_one(manifest, rel, run_id, reason="queue item vanished")
        entry = manifest["files"].get(rel)
        if entry and entry.get("status") == "indexed" and entry.get("sha256") == info.get("sha256") and entry.get("indexed_sha256") == info.get("indexed_sha256"):
            return {"status": "skipped", "rel": rel, "reason": "unchanged"}
        # Rename through the queue: find a missing entry with the same bytes.
        if entry is None:
            digest = info.get("sha256")
            matches = [old for old, old_entry in manifest["files"].items() if old not in candidates and old_entry.get("sha256") == digest and old_entry.get("status") == "indexed"]
            if len(matches) == 1:
                return self._move_one(manifest, {"action": "move", "old_rel": matches[0], "rel": rel, "sha256": digest}, run_id)
        action = {"action": "index", "rel": rel, "old_rel": None, "sha256": info.get("sha256"), "reason": "queue"}
        return self._index_one(manifest, action, run_id)

    @staticmethod
    def _is_transient_error(error: str) -> bool:
        """True when a failure is likely to recover on a later attempt."""
        low = (error or "").lower()
        markers = (
            "embedunavailable",
            "embedding request failed",
            "timed out",
            "timeout",
            "connection reset",
            "connection refused",
            "temporarily unavailable",
            "another indexer holds the manifest lock",
            "manifest lock",
            "busy",
        )
        return any(marker in low for marker in markers)

    def _drain_locked(self, manifest: dict[str, Any], *, max_items: int | None, reason: str, scan: bool) -> dict[str, Any]:
        run_id = f"drain_{int(self._clock())}_{len(manifest['runs'])}"
        # Reconcile stale failures for files that are already indexed; the scan
        # still picks up content changes.  This keeps old failed entries from
        # blocking an otherwise healthy run.
        for item in manifest["queue"]:
            if item.get("status") not in ("failed", "pending_repair", "dead"):
                continue
            entry = manifest["files"].get(item.get("ref"), {})
            if entry.get("status") in ("indexed", "missing", "keep_missing", "deleted"):
                # The file is indexed or intentionally gone: the queue entry is
                # history, not real work.  Clear it so it cannot keep the
                # manifest in complete_with_errors / complete_with_pending.
                item["status"] = "done"
                item["last_status"] = entry.get("status")
                item["error"] = None
                item["attempts"] = 0
                item["reason"] = f"reconciled:{entry.get('status')}"
                item["updated_at"] = utcnow()
            elif not entry:
                ref = item.get("ref")
                # An orphan queue ref with no manifest entry and no target rows
                # is provably stale; clear it.  A ref that is a live candidate
                # is real work and must stay pending/dead for the repair/scan.
                if (item.get("status") in ("dead", "pending_repair") and ref
                        and ref not in self._candidates()
                        and self._count_source(ref) == 0):
                    item["status"] = "done"
                    item["last_status"] = "missing"
                    item["error"] = None
                    item["attempts"] = 0
                    item["reason"] = "reconciled:stale_no_target_rows"
                    item["updated_at"] = utcnow()
                elif item.get("status") == "failed":
                    # A failed entry for a file the repair has not reached yet,
                    # or an orphan queue entry.  Pending repair work, not a
                    # permanent failure; the repair/scan will index it and this
                    # clears.
                    item["status"] = "pending_repair"
                    item["last_status"] = "pending_repair"
                    item["reason"] = "pending_repair:not_in_manifest"
                    item["error"] = None
                    item["attempts"] = 0
                    item["updated_at"] = utcnow()
                # pending_repair/dead with a live candidate stay as they are;
                # the repair/stale-ref logic decides whether they are real.
        items = [
            q for q in manifest["queue"]
            if q.get("status") in ("queued", "deferred")
            and int(q.get("attempts") or 0) < int(self.cfg.indexer.get("max_retries", 5))
        ]
        if max_items is not None:
            items = items[:max_items]
        in_run = {id(q) for q in items}
        processed: list[dict[str, Any]] = []
        for item in items:
            item["status"] = "running"
            item["updated_at"] = utcnow()
            result: dict[str, Any] | None = None
            try:
                result = self._queue_item_sync(manifest, item, run_id)
                item["status"] = "done" if result.get("status") in ("indexed", "moved", "deleted", "skipped", "deferred_proposed") else "failed"
                item["last_status"] = result.get("status")
                item["error"] = result.get("error")
                item["updated_at"] = utcnow()
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
                if self._is_transient_error(error) and int(item.get("attempts") or 0) < int(self.cfg.indexer.get("max_retries", 5)):
                    item["status"] = "deferred"
                    item["last_status"] = "deferred"
                    item["reason"] = "deferred:transient"
                else:
                    item["status"] = "failed"
                    item["last_status"] = "failed"
                item["error"] = error
                item["updated_at"] = utcnow()
                result = {"status": item["status"], "error": error}
            processed.append(result)
        # Cap attempts; retry later rather than loop forever.
        for item in manifest["queue"]:
            if id(item) in in_run and item.get("status") in ("failed", "deferred"):
                item["attempts"] = int(item.get("attempts") or 0) + 1
                if int(item.get("attempts") or 0) > int(self.cfg.indexer.get("max_retries", 5)):
                    item["status"] = "dead"
        done = [q for q in manifest["queue"] if q.get("status") == "done"]
        keep = [q for q in manifest["queue"] if q.get("status") in ("queued", "running", "failed", "deferred", "dead", "pending_repair")]
        manifest["queue"] = (keep + done[-QUEUE_KEEP:])[-QUEUE_KEEP:]
        if not scan:
            failed = sum(1 for q in manifest["queue"] if q.get("status") == "failed")
            deferred = sum(1 for q in manifest["queue"] if q.get("status") == "deferred")
            dead = sum(1 for q in manifest["queue"] if q.get("status") == "dead")
            pending = sum(1 for q in manifest["queue"] if q.get("status") == "pending_repair")
            if failed or dead:
                status = "complete_with_errors"
            elif pending:
                status = "complete_with_pending"
            elif deferred:
                status = "deferred"
            else:
                status = "complete"
            summary = {
                "run_id": run_id,
                "started_at": utcnow(),
                "finished_at": utcnow(),
                "status": status,
                "reason": reason,
                "counts": {
                    "queued": len(items),
                    "processed": len(processed),
                    "failed": failed,
                    "deferred": deferred,
                    "dead": dead,
                    "pending_repair": pending,
                    "processed_failed": sum(1 for p in processed if p.get("status") == "failed"),
                    "processed_deferred": sum(1 for p in processed if p.get("status") == "deferred"),
                },
                "items": processed,
            }
            manifest["last_run"] = summary
            manifest["runs"] = (manifest["runs"] + [summary])[-RUNS_KEEP:]
            manifest["status"] = "idle" if status == "complete" else status
            manifest["run_id"] = None
            self._save(manifest)
            return {"ok": status in ("complete", "complete_with_pending"), "status": status, "summary": summary, "processed": processed}

        # run_job cannot be called while the lock is held; run the scan inline.
        scan_result = self._run_locked(
            manifest,
            include_all=False,
            force=False,
            limit=int(self.cfg.indexer.get("max_files_per_job", 200)),
            reason=f"{reason}:scan",
            allow_deletes=bool(self.cfg.indexer.get("delete_missing", True)),
            allow_moves=bool(self.cfg.indexer.get("move_on_rename", True)),
        )
        failed = sum(1 for q in manifest["queue"] if q.get("status") == "failed")
        deferred = sum(1 for q in manifest["queue"] if q.get("status") == "deferred")
        dead = sum(1 for q in manifest["queue"] if q.get("status") == "dead")
        pending = sum(1 for q in manifest["queue"] if q.get("status") == "pending_repair")
        scan_ok = bool(scan_result.get("ok", False))
        scan_status = scan_result.get("status")
        if not scan_ok and scan_status == "busy":
            status = "busy"
        elif failed or dead:
            status = "complete_with_errors"
        elif pending:
            status = "complete_with_pending"
        elif deferred:
            status = "deferred"
        elif scan_ok:
            status = "complete"
        else:
            status = "complete_with_errors"
        summary = {
            "run_id": run_id,
            "started_at": utcnow(),
            "finished_at": utcnow(),
            "status": status,
            "reason": reason,
            "counts": {
                "queued": len(items),
                "processed": len(processed),
                "failed": failed,
                "deferred": deferred,
                "dead": dead,
                "pending_repair": pending,
                "processed_failed": sum(1 for p in processed if p.get("status") == "failed"),
                "processed_deferred": sum(1 for p in processed if p.get("status") == "deferred"),
                "scan_status": scan_status,
                "scan_ok": scan_ok,
            },
            "items": processed,
            "scan": scan_result.get("summary"),
        }
        manifest["last_run"] = summary
        manifest["runs"] = (manifest["runs"] + [summary])[-RUNS_KEEP:]
        manifest["status"] = "idle" if status == "complete" else status
        manifest["run_id"] = None
        self._save(manifest)
        return {"ok": status in ("complete", "complete_with_pending"), "status": status, "summary": summary, "processed": processed, "scan": scan_result}

    def drain(self, *, max_items: int | None = None, reason: str = "queue_drain", scan: bool = True) -> dict[str, Any]:
        """Process queued notes, then run one incremental scan for external changes."""
        gate = resource_gate(self.cfg)
        if not gate["ok"]:
            return {"ok": False, "status": "blocked", "reason": "; ".join(gate["reasons"]), "gate": gate}
        try:
            with _manifest_lock(self.manifest_path):
                manifest = self._load()
                gate = self._fingerprint_gate(manifest, upgrade_legacy=True)
                if gate and not gate.get("ok"):
                    return gate
                result = self._drain_locked(manifest, max_items=max_items, reason=reason, scan=scan)
                self._last_run_ts = float(self._clock())
                return result
        except _Busy:
            return {"ok": False, "status": "busy", "reason": "another indexer holds the manifest lock"}

    # ---------------------------------------------------------- repair / inventory
    def fingerprint_state(self, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compare the manifest fingerprint with the current backend settings."""
        manifest = manifest or self._load()
        current = cache_fingerprint(self.cfg, target=self.target) if self.target else {
            "ok": False,
            "error": str(self.target_error) if self.target_error else "no target",
        }
        stored = manifest.get("cache_fingerprint") or {}
        if isinstance(stored, str):
            # Bare digest (older release): no backend metadata to trust.
            stored = {"digest": stored, "algorithm": None}
        if not stored:
            return {
                "ok": False,
                "legacy": True,
                "reason": "manifest has no cache_fingerprint (pre-fingerprint manifest)",
                "current": current.get("digest"),
                "stored": None,
                "diffs": {},
            }
        diffs = {
            key: {"stored": stored.get(key), "current": current.get(key)}
            for key in _FINGERPRINT_KEYS
            if stored.get(key) != current.get(key)
        }
        ok = not diffs and stored.get("algorithm") == CACHE_FINGERPRINT_VERSION
        return {
            "ok": ok,
            "legacy": False,
            "diffs": diffs,
            "current": current.get("digest"),
            "stored_digest": stored.get("digest"),
        }

    def _count_source(self, rel: str) -> int | None:
        """Rows for a vault source in the target index, or None if unknown.

        None must never be read as zero: callers treat unknown as
        "keep" so a broken/unreachable target cannot delete memory.
        """
        source = f"{SOURCE_PREFIX}{rel}"
        try:
            service, _ = self._resources()
            store = getattr(service, "store", None)
            count_source = getattr(store, "count_source", None)
            if count_source is not None:
                return int(count_source(self.cfg.namespace, source))
        except Exception:  # noqa: BLE001 - unknown counts are "keep", never delete
            return None
        # Legacy MemoryStore fallback: query the local_rag memories table.
        try:
            conn = sqlite3.connect(f"file:{self.cfg.local_rag_db}?mode=ro", uri=True)
            try:
                return int(
                    conn.execute(
                        "SELECT COUNT(*) FROM memories WHERE namespace=? AND source=?",
                        (self.cfg.namespace, source),
                    ).fetchone()[0]
                )
            finally:
                conn.close()
        except sqlite3.Error:
            return None

    def _target_compatible(self) -> dict[str, Any]:
        """Verify the target DB's stored dimensions/model match the target."""
        if self.target_error is not None:
            return {"ok": False, "ok_reason": "target_unresolved", "error": str(self.target_error)}
        target = self.target or {}
        db = target.get("db")
        if not db or not Path(db).exists():
            return {"ok": True, "ok_reason": "target_missing", "db": db}
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                dims_row = conn.execute(
                    "SELECT value FROM meta WHERE key='embedding_dimensions'"
                ).fetchone()
                model_row = conn.execute("SELECT value FROM meta WHERE key='model'").fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return {"ok": True, "ok_reason": "meta_unavailable", "db": db}
        dims = int(dims_row[0]) if dims_row else None
        model = str(model_row[0]) if model_row else None
        problems: list[str] = []
        if dims is not None and dims != int(target.get("dimensions") or 0):
            problems.append(f"target dimensions={dims} != indexer dimensions={target.get('dimensions')}")
        if (
            dims is not None
            and target.get("dimensions") == SEMANTIC_DIMENSIONS
            and dims == LEGACY_DIMENSIONS
        ):
            problems.append("target is the 512-d legacy index but 768-d HTTP embeddings were configured")
        return {
            "ok": not problems,
            "ok_reason": "meta_ok" if not problems else "dimension_mismatch",
            "db": db,
            "dimensions": dims,
            "model": model,
            "problems": problems,
        }

    def inventory(self) -> dict[str, Any]:
        """Read-only inventory: missing/changed/new entries, queue refs, target rows.

        Missing entries are split into ``keep_missing`` (rows still exist in the
        target index — never delete them) and ``manifest_only`` (no rows at all).
        Stale queue refs are reported only after their source rows are absent.
        """
        manifest = self._load()
        candidates = self._candidates()
        entries = manifest["files"]
        missing = sorted(rel for rel, e in entries.items() if e.get("status") == "indexed" and rel not in candidates)
        new = sorted(rel for rel in candidates if rel not in entries)
        changed = sorted(
            rel for rel, info in candidates.items() if rel in entries and not self._entry_is_current(entries[rel], info)
        )
        keep_missing: list[str] = []
        manifest_only: list[str] = []
        unknown: list[str] = []
        for rel in missing:
            rows = self._count_source(rel)
            if rows is None:
                unknown.append(rel)
                keep_missing.append(rel)
            elif rows > 0:
                keep_missing.append(rel)
            else:
                manifest_only.append(rel)
        stale_queue: list[dict[str, Any]] = []
        for q in manifest.get("queue") or []:
            ref = q.get("ref")
            if not ref or ref in candidates:
                continue
            if self._count_source(ref):
                continue
            stale_queue.append({"id": q.get("id"), "ref": ref, "status": q.get("status")})
        plan = self.plan()
        return {
            "ok": True,
            "profile": self.cfg.profile,
            "target": self.target,
            "target_compatible": self._target_compatible(),
            "fingerprint": self.fingerprint_state(manifest),
            "counts": {
                "vault_files": len(candidates),
                "manifest_entries": len(entries),
                "indexed_entries": sum(1 for e in entries.values() if e.get("status") == "indexed"),
                "missing_from_vault": len(missing),
                "changed": len(changed),
                "new": len(new),
                "manifest_only": len(manifest_only),
                "keep_missing": len(keep_missing),
                "unknown_target_counts": len(unknown),
                "queued": len(manifest.get("queue") or []),
                "stale_queue_refs": len(stale_queue),
            },
            "missing": missing,
            "changed": changed,
            "new": new,
            "manifest_only": manifest_only,
            "keep_missing": keep_missing,
            "unknown_target_counts": unknown,
            "stale_queue_refs": stale_queue,
            "actions": plan.get("actions", []),
            "last_run": manifest.get("last_run"),
        }

    def repair_plan(self) -> dict[str, Any]:
        """Plan repair: index missing/changed, keep orphaned rows, prune only
        queue refs whose source rows are provably absent.

        Returns an executable plan; it never mutates the manifest or database.
        """
        inv = self.inventory()
        actions: list[dict[str, Any]] = []
        for rel in inv["changed"] + inv["new"]:
            actions.append({"action": "index", "rel": rel, "reason": "repair"})
        for rel in inv["manifest_only"]:
            actions.append(
                {"action": "delete_stale", "rel": rel, "reason": "manifest_only_no_target_rows"}
            )
        for rel in inv["keep_missing"]:
            actions.append(
                {"action": "keep_missing", "rel": rel, "reason": "target_rows_present"}
            )
        for item in inv["stale_queue_refs"]:
            actions.append(
                {
                    "action": "requeue_or_clear",
                    "ref": item["ref"],
                    "queue_id": item["id"],
                    "reason": "stale_queue_ref",
                }
            )
        return {
            "ok": True,
            "plan": "repair",
            "profile": self.cfg.profile,
            "target": self.target,
            "counts": inv["counts"],
            "actions": actions,
            "guarded_deletes": [a for a in actions if a["action"] == "delete_stale"],
            "never_delete": inv["keep_missing"],
            "stale_queue_refs": inv["stale_queue_refs"],
            "inventory": {
                key: inv[key]
                for key in (
                    "missing",
                    "changed",
                    "new",
                    "manifest_only",
                    "keep_missing",
                    "unknown_target_counts",
                    "stale_queue_refs",
                )
            },
            "last_run": inv["last_run"],
        }

    def upgrade_legacy_manifest(self) -> dict[str, Any]:
        """Explicitly re-plan an old manifest onto the current target.

        The old index is not deleted and entries are not rewritten; only the
        manifest fingerprint/target marker is upgraded so future runs use the
        correct vector space.  Existing 512 rows stay in the legacy DB.
        """
        with _manifest_lock(self.manifest_path):
            manifest = self._load()
            fp = self.fingerprint_state(manifest)
            if fp["ok"]:
                return {"ok": True, "already_current": True, "fingerprint": fp}
            manifest["cache_fingerprint"] = cache_fingerprint(self.cfg, target=self.target)
            manifest["target_db"] = (self.target or {}).get("db")
            manifest["fingerprint_upgraded_at"] = utcnow()
            manifest["legacy_manifest_upgraded"] = True
            self._save(manifest)
        return {"ok": True, "upgraded": True, "fingerprint": self.fingerprint_state(manifest)}

    def _clear_queue_ref(self, queue_id: Any, run_id: str) -> bool:
        """Mark one queue entry done, but only after its source rows are gone.

        The entry is history for a ref that is not a candidate and has zero
        rows in the target; marking it done (rather than dead) keeps the queue
        from accumulating stale entries while the drain is gated.
        """
        rel = None
        with _manifest_lock(self.manifest_path):
            manifest = self._load()
            for item in manifest.get("queue") or []:
                if str(item.get("id")) == str(queue_id):
                    rel = item.get("ref")
                    break
            if rel is None:
                return False
            if self._count_source(str(rel)) not in (0, None):
                # Unknown/positive counts: never clear, keep the job pending.
                return False
            for item in manifest.get("queue") or []:
                if str(item.get("id")) == str(queue_id):
                    item["status"] = "done"
                    item["last_status"] = "done"
                    item["error"] = None
                    item["reason"] = "reconciled:stale_queue_ref_no_target_rows"
                    item["updated_at"] = utcnow()
                    item["run_id"] = run_id
            self._save(manifest)
        return True

    def repair(
        self,
        *,
        max_actions: int = 1000,
        max_seconds: float = 600.0,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute the guarded repair plan (dry-run callers use repair_plan()).

        Indexes missing/changed sources, keeps entries whose rows still exist in
        the target, deletes only manifest-only entries verified absent from the
        target, and clears stale queue refs only after re-verifying zero rows.
        Never deletes memory data without a target-row check.
        """
        started = float(time.time())
        run_id = run_id or f"repair-{utcnow()}"
        plan = self.repair_plan()
        actions = plan["actions"][: max(1, int(max_actions))]
        indexed: list[str] = []
        deleted: list[str] = []
        kept: list[str] = []
        cleared: list[Any] = []
        errors: list[dict[str, Any]] = []
        truncated = False
        for action in actions:
            if float(time.time()) - started >= float(max_seconds):
                truncated = True
                break
            kind = action["action"]
            with _manifest_lock(self.manifest_path):
                manifest = self._load()
            if kind == "index":
                rel = str(action["rel"])
                result = self._index_one(manifest, action, run_id)
                if result.get("status") in ("indexed", "deferred_proposed"):
                    indexed.append(rel)
                else:
                    errors.append({"rel": rel, "error": result.get("error") or result.get("status")})
            elif kind == "delete_stale":
                rel = str(action["rel"])
                if self._count_source(rel) != 0:
                    errors.append({"rel": rel, "error": "target rows present; keeping entry"})
                    kept.append(rel)
                    continue
                self._delete_one(manifest, rel, run_id, reason="manifest_only_missing_from_target")
                deleted.append(rel)
            elif kind == "requeue_or_clear":
                if self._clear_queue_ref(action.get("queue_id"), run_id):
                    cleared.append(action.get("queue_id"))
                else:
                    kept.append(str(action.get("ref")))
            else:  # keep_missing
                kept.append(str(action.get("rel")))
        with _manifest_lock(self.manifest_path):
            manifest = self._load()
            manifest["last_run"] = {
                "run_id": run_id,
                "mode": "repair",
                "started_at": started,
                "finished_at": time.time(),
                "indexed": len(indexed),
                "deleted": len(deleted),
                "kept": len(kept),
                "cleared_queue_refs": len(cleared),
                "errors": len(errors),
                "truncated": truncated,
                "actions": len(actions),
            }
            manifest["updated_utc"] = utcnow()
            self._save(manifest)
        return {
            "ok": not errors,
            "run_id": run_id,
            "mode": "repair",
            "counts": plan["counts"],
            "indexed": len(indexed),
            "deleted": len(deleted),
            "kept": len(kept),
            "cleared_queue_refs": len(cleared),
            "errors": errors,
            "truncated": truncated,
            "actions_available": len(plan["actions"]),
            "actions_applied": len(actions),
        }

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        manifest = self._load()
        indexed = [e for e in manifest["files"].values() if e.get("status") == "indexed"]
        chunks = sum(int(e.get("chunks") or 0) for e in indexed)
        queue_counts: dict[str, int] = {}
        for item in manifest["queue"]:
            queue_counts[item.get("status", "unknown")] = queue_counts.get(item.get("status", "unknown"), 0) + 1
        try:
            if self.target is not None and self.target.get("mode") == "semantic":
                service, _ = self._resources()
                db_chunks = int(service.store.count(self.cfg.namespace))
            else:
                from ._local_rag import store_class

                store = self._store or store_class()(self.cfg.local_rag_db, dimensions=int(self.cfg.indexer["dimensions"]))
                db_chunks = int(store.count(self.cfg.namespace))
        except Exception:  # noqa: BLE001 - status must work even if the DB is unavailable
            db_chunks = None
        return {
            "ok": True,
            "namespace": self.cfg.namespace,
            "db": str(self.cfg.local_rag_db),
            "target_db": (self.target or {}).get("db"),
            "dimensions": (self.target or {}).get("dimensions"),
            "embedding_backend": (self.target or {}).get("backend"),
            "model": (self.target or {}).get("model"),
            "profile": self.cfg.profile,
            "cache_fingerprint": self.fingerprint.get("digest") if self.fingerprint.get("ok") else None,
            "fingerprint_state": self.fingerprint_state(manifest),
            "target_compatible": self._target_compatible(),
            "manifest": str(self.manifest_path),
            "vault_root": str(self.cfg.vault_root),
            "counts": {
                "manifest_files": len(manifest["files"]),
                "indexed": len(indexed),
                "chunks_in_manifest": chunks,
                "chunks_in_db": db_chunks,
                "queue": sum(queue_counts.values()),
                "queue_by_status": queue_counts,
                "runs": len(manifest["runs"]),
            },
            "last_run": manifest.get("last_run"),
            "queue": [q for q in manifest["queue"] if q.get("status") in ("queued", "running", "failed", "dead")],
            "recent_runs": manifest.get("runs", [])[-10:],
            "gate": resource_gate(self.cfg),
            "worker": {"enabled": bool(self.cfg.indexer.get("worker_enabled", False)), "running": bool(self._thread and self._thread.is_alive())},
        }

    def jobs(self, limit: int = 20) -> dict[str, Any]:
        manifest = self._load()
        return {"ok": True, "runs": manifest.get("runs", [])[-int(limit):], "queue": manifest.get("queue", [])[-int(limit):]}

    # ----------------------------------------------------------------- background
    def start_worker(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        if not self.cfg.indexer.get("worker_enabled", True):
            return False
        self._stop.clear()

        def loop() -> None:
            scan_interval = int(self.cfg.indexer.get("scan_interval_seconds", 300))
            while not self._stop.is_set():
                try:
                    manifest = self._load()
                    queued = any(q.get("status") == "queued" for q in manifest["queue"])
                    if queued:
                        self.drain(max_items=int(self.cfg.indexer.get("max_queue_per_drain", 50)), reason="worker")
                    elif scan_interval > 0 and (self._clock() - self._last_run_ts) >= scan_interval:
                        # Hashing is cheap; embedding only happens for changes.
                        self.run_job(reason="worker_scan", limit=int(self.cfg.indexer.get("max_files_per_job", 200)))
                except Exception:  # noqa: BLE001 - never let the worker die
                    pass
                self._stop.wait(max(1, int(self.cfg.indexer.get("drain_interval_seconds", 30))))

        self._thread = threading.Thread(target=loop, name="memory-center-indexer", daemon=True)
        self._thread.start()
        return True

    def stop_worker(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)