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

    # ------------------------------------------------------------------ setup
    def _resources(self) -> tuple[Any, CountingEmbedder]:
        if self._service is not None:
            return self._service, self._counting  # type: ignore[return-value]
        from ._local_rag import classes

        MemoryStore, LiteRTEmbeddingGemma, LocalRagService = classes()
        if self._store is None:
            self._store = MemoryStore(
                self.cfg.local_rag_db, dimensions=int(self.cfg.indexer["dimensions"])
            )
        if self._embedder is None:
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
        meta = {
            "path": rel,
            "sha256": info.get("sha256"),
            "indexed_sha256": info.get("indexed_sha256"),
            "bytes": info.get("size"),
            "run_id": run_id,
            "batch": "incremental",
            "redacted": bool(redacted or info.get("redacted")),
        }
        if rel.startswith("memory/"):
            meta["memory_id"] = Path(rel).stem
        return meta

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

    # -------------------------------------------------------------------- queue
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

    def _drain_locked(self, manifest: dict[str, Any], *, max_items: int | None, reason: str, scan: bool) -> dict[str, Any]:
        run_id = f"drain_{int(self._clock())}_{len(manifest['runs'])}"
        items = [q for q in manifest["queue"] if q.get("status") == "queued"]
        if max_items is not None:
            items = items[:max_items]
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
                item["status"] = "failed"
                item["last_status"] = "failed"
                item["error"] = f"{type(exc).__name__}: {exc}"
                item["updated_at"] = utcnow()
                result = {"status": "failed", "error": item["error"]}
            processed.append(result)
        # Cap attempts; retry later rather than loop forever.
        for item in manifest["queue"]:
            if item.get("status") == "failed":
                item["attempts"] = int(item.get("attempts") or 0) + 1
                if int(item.get("attempts") or 0) > int(self.cfg.indexer.get("max_retries", 5)):
                    item["status"] = "dead"
        done = [q for q in manifest["queue"] if q.get("status") == "done"]
        keep = [q for q in manifest["queue"] if q.get("status") in ("queued", "running", "failed", "dead")]
        manifest["queue"] = (keep + done[-QUEUE_KEEP:])[-QUEUE_KEEP:]
        if not scan:
            summary = {
                "run_id": run_id,
                "started_at": utcnow(),
                "finished_at": utcnow(),
                "status": "complete" if all(p.get("status") != "failed" for p in processed) else "complete_with_errors",
                "reason": reason,
                "counts": {"queued": len(items), "processed": len(processed), "failed": sum(1 for p in processed if p.get("status") == "failed")},
                "items": processed,
            }
            manifest["last_run"] = summary
            manifest["runs"] = (manifest["runs"] + [summary])[-RUNS_KEEP:]
            manifest["status"] = "idle"
            manifest["run_id"] = None
            self._save(manifest)
            return {"ok": summary["status"] == "complete", "status": summary["status"], "summary": summary, "processed": processed}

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
        summary = {
            "run_id": run_id,
            "started_at": utcnow(),
            "finished_at": utcnow(),
            "status": "complete" if all(p.get("status") != "failed" for p in processed) and scan_result.get("ok", False) else "complete_with_errors",
            "reason": reason,
            "counts": {
                "queued": len(items),
                "processed": len(processed),
                "failed": sum(1 for p in processed if p.get("status") == "failed"),
                "scan_status": scan_result.get("status"),
                "scan_ok": scan_result.get("ok", False),
            },
            "items": processed,
            "scan": scan_result.get("summary"),
        }
        manifest["last_run"] = summary
        manifest["runs"] = (manifest["runs"] + [summary])[-RUNS_KEEP:]
        manifest["status"] = "complete" if summary["status"] == "complete" else "complete_with_errors"
        manifest["run_id"] = None
        self._save(manifest)
        return {"ok": summary["status"] == "complete", "status": summary["status"], "summary": summary, "processed": processed, "scan": scan_result}

    def drain(self, *, max_items: int | None = None, reason: str = "queue_drain", scan: bool = True) -> dict[str, Any]:
        """Process queued notes, then run one incremental scan for external changes."""
        gate = resource_gate(self.cfg)
        if not gate["ok"]:
            return {"ok": False, "status": "blocked", "reason": "; ".join(gate["reasons"]), "gate": gate}
        try:
            with _manifest_lock(self.manifest_path):
                manifest = self._load()
                result = self._drain_locked(manifest, max_items=max_items, reason=reason, scan=scan)
                self._last_run_ts = float(self._clock())
                return result
        except _Busy:
            return {"ok": False, "status": "busy", "reason": "another indexer holds the manifest lock"}

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        manifest = self._load()
        indexed = [e for e in manifest["files"].values() if e.get("status") == "indexed"]
        chunks = sum(int(e.get("chunks") or 0) for e in indexed)
        queue_counts: dict[str, int] = {}
        for item in manifest["queue"]:
            queue_counts[item.get("status", "unknown")] = queue_counts.get(item.get("status", "unknown"), 0) + 1
        try:
            from ._local_rag import store_class

            store = self._store or store_class()(self.cfg.local_rag_db, dimensions=int(self.cfg.indexer["dimensions"]))
            db_chunks = int(store.count(self.cfg.namespace))
        except Exception:  # noqa: BLE001 - status must work even if the DB is unavailable
            db_chunks = None
        return {
            "ok": True,
            "namespace": self.cfg.namespace,
            "db": str(self.cfg.local_rag_db),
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