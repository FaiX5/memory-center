"""Mirror the builtin native memory files into Obsidian memory notes.

The builtin memory provider is the only writer for native MEMORY.md / USER.md.
Memory Center cannot intercept that tool, so this module keeps the vault in
sync: every native entry becomes one vault note (controlled mirror, not a second
store), with a manifest mapping native hash -> note so edits update the existing
note instead of creating duplicates.

The sync is cheap when nothing changed (two small file fingerprints). It is
fail-open and time-boxed by the caller so a slow disk can never block a turn.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from . import vault
from .ledger import Ledger

MANIFEST_VERSION = 1
_SECTION = "§"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm(entry: str) -> str:
    """Whitespace-normalised key used for identity, not for stored text."""
    return " ".join(entry.split())


def _split_entries(text: str) -> list[str]:
    """Split the builtin memory format: paragraphs separated by a lone '§' line."""
    parts = []
    current: list[str] = []
    for line in text.splitlines():
        if line.strip() == _SECTION:
            chunk = "\n".join(current).strip()
            if chunk:
                parts.append(chunk)
            current = []
        else:
            current.append(line)
    chunk = "\n".join(current).strip()
    if chunk:
        parts.append(chunk)
    return parts


def _read_native(native_dir: str) -> list[dict[str, str]]:
    """Return native entries in stable order: MEMORY.md first, then USER.md."""
    entries: list[dict[str, str]] = []
    for filename, kind in (("MEMORY.md", "fact"), ("USER.md", "preference")):
        path = os.path.join(native_dir, filename)
        try:
            text = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError(f"cannot read {path}: {exc}") from exc
        for idx, body in enumerate(_split_entries(text)):
            entries.append(
                {
                    "source_file": filename,
                    "kind": kind,
                    "index": str(idx),
                    "body": body,
                    "path": path,
                }
            )
    return entries


def _manifest_path(cfg: Any) -> str:
    return os.path.join(os.path.dirname(cfg.ledger_path), "native-sync.json")


def _load_manifest(cfg: Any) -> dict[str, Any]:
    path = _manifest_path(cfg)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and data.get("version") == MANIFEST_VERSION:
            return data
    except (OSError, ValueError):
        pass
    return {"version": MANIFEST_VERSION, "files": {}, "entries": []}


def _save_manifest(cfg: Any, manifest: dict[str, Any]) -> None:
    path = _manifest_path(cfg)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=1, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _file_fingerprint(path: str) -> dict[str, Any]:
    st = os.stat(path)
    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    return {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}


def _title_for(body: str) -> str:
    first = body.strip().splitlines()[0] if body.strip() else "Native memory entry"
    first = " ".join(first.split())
    return first[:70] + ("…" if len(first) > 70 else "")


def _note_text(
    *,
    memory_id: str,
    kind: str,
    title: str,
    body: str,
    source_file: str,
    entry_index: int,
    content_hash: str,
    created_at: str,
) -> str:
    meta = {
        "id": memory_id,
        "type": "fact" if kind == "fact" else "preference",
        "title": title,
        "status": "active",
        "project": "",
        "created_at": created_at,
        "updated_at": _now(),
        "source": f"native:{source_file}:{entry_index}",
        "content_hash": content_hash,
        "confidence": 0.8,
        "trust": "active",
        "native": True,
        "native_source": source_file,
        "native_entry": int(entry_index),
        "tags": ["native-memory"],
        "retention": "permanent",
    }
    return vault.build_note(meta, body.strip())


def _ledger_record(
    cfg: Any,
    *,
    memory_id: str,
    path: str,
    content_hash: str,
    action: str,
    body: str,
    reason: str,
) -> None:
    with Ledger(cfg.ledger_path) as ledger:
        ledger.add_source(
            memory_id,
            path,
            kind="native-mirror",
            trust="active",
            status="active",
            content_hash=content_hash,
            bytes=len(body.encode("utf-8")),
            mtime=os.path.getmtime(path),
        )
        latest = ledger.latest_version(memory_id)
        seq = int(latest["seq"]) + 1 if latest else 1
        ledger.add_version(
            memory_id,
            seq=seq,
            content_hash=content_hash,
            bytes=len(body.encode("utf-8")),
            action=action,
            reason=reason,
            path=path,
            snapshot=body,
        )
        ledger.record_event(
            action,
            actor="plugin",
            source_id=memory_id,
            memory_id=memory_id,
            detail={"path": path, "content_hash": content_hash, "reason": reason},
        )


def _write_or_update(
    cfg: Any,
    *,
    memory_id: str,
    body: str,
    kind: str,
    title: str,
    source_file: str,
    entry_index: int,
    content_hash: str,
    created_at: str,
    reason: str,
) -> dict[str, Any]:
    path = cfg.note_path(memory_id)
    text = _note_text(
        memory_id=memory_id,
        kind=kind,
        title=title,
        body=body,
        source_file=source_file,
        entry_index=entry_index,
        content_hash=content_hash,
        created_at=created_at,
    )
    existed = os.path.exists(path)
    vault.write_note(path, text)
    action = "update" if existed else "create"
    _ledger_record(
        cfg,
        memory_id=memory_id,
        path=path,
        content_hash=content_hash,
        action=action,
        body=body,
        reason=reason,
    )
    index_status = {"status": "skipped", "reason": "index_after_write=false"}
    if cfg.write.get("index_after_write", False):
        try:
            from .tools import _get_indexer

            indexer = _get_indexer(cfg)
            rel = os.path.relpath(path, cfg.vault_root).replace(os.sep, "/")
            queued = indexer.enqueue(rel, reason=reason)
            if queued.get("status") == "queued":
                drained = indexer.drain(
                    max_items=int(cfg.indexer.get("max_queue_per_drain", 50)),
                    reason=f"native_sync:{reason}",
                    scan=False,
                )
                item = next((p for p in drained.get("processed", []) if p.get("rel") == rel), {})
                index_status = {"status": item.get("status") or drained.get("status") or "unknown", "ref": rel}
        except Exception as exc:  # indexing must never fail the mirror
            index_status = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    return {"memory_id": memory_id, "path": path, "action": action, "index": index_status}


def sync_native(cfg: Any, *, force: bool = False, deadline: float | None = None) -> dict[str, Any]:
    """Mirror native MEMORY.md/USER.md into the vault.

    Returns a summary dict. Never raises; the caller decides whether a failure
    is acceptable for the current turn.
    """
    started = time.monotonic()
    result: dict[str, Any] = {
        "status": "ok",
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "errors": [],
        "duration_ms": 0,
    }
    try:
        if not getattr(cfg, "native_sync", {}).get("enabled", True):
            result["status"] = "disabled"
            return result
        native_dir = str(getattr(cfg, "native_memory_dir", "") or "")
        if not native_dir or not os.path.isdir(native_dir):
            result["status"] = "skipped"
            result["reason"] = f"native memory dir not found: {native_dir}"
            return result

        entries = _read_native(native_dir)
        manifest = _load_manifest(cfg)
        fingerprints = {
            "MEMORY.md": _file_fingerprint(os.path.join(native_dir, "MEMORY.md"))
            if os.path.exists(os.path.join(native_dir, "MEMORY.md"))
            else None,
            "USER.md": _file_fingerprint(os.path.join(native_dir, "USER.md"))
            if os.path.exists(os.path.join(native_dir, "USER.md"))
            else None,
        }
        old_files = manifest.get("files") or {}
        if (
            not force
            and old_files.get("MEMORY.md") == fingerprints["MEMORY.md"]
            and old_files.get("USER.md") == fingerprints["USER.md"]
            and len(manifest.get("entries") or []) == len(entries)
        ):
            result["unchanged"] = len(entries)
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            return result

        by_hash: dict[str, dict[str, Any]] = {}
        by_source_index: dict[tuple[str, str], dict[str, Any]] = {}
        for item in manifest.get("entries") or []:
            by_hash[item.get("hash", "")] = item
            by_source_index[(str(item.get("source_file")), str(item.get("index")))] = item

        max_entries = int(getattr(cfg, "native_sync", {}).get("max_entries", 200))
        for pos, entry in enumerate(entries[:max_entries]):
            if deadline is not None and time.monotonic() - started > deadline:
                result["status"] = "timeout"
                break
            body = entry["body"]
            content_hash = vault.content_hash(body)
            digest_key = _sha256_text(_norm(body))
            existing_by_hash = by_hash.get(digest_key)
            if existing_by_hash and os.path.exists(existing_by_hash.get("path", "")):
                # Same content at a different position (insert/delete above it).
                item = existing_by_hash
                item["index"] = entry["index"]
                item["source_file"] = entry["source_file"]
                result["unchanged"] += 1
                continue

            existing = by_source_index.get((entry["source_file"], entry["index"]))
            if existing and os.path.exists(existing.get("path", "")):
                # In-place edit at the same slot: update the same note, don't duplicate.
                updated = _write_or_update(
                    cfg,
                    memory_id=str(existing["memory_id"]),
                    body=body,
                    kind=entry["kind"],
                    title=_title_for(body),
                    source_file=entry["source_file"],
                    entry_index=entry["index"],
                    content_hash=content_hash,
                    created_at=str(existing.get("created_at") or _now()),
                    reason="native-edit",
                )
                existing.update(
                    {
                        "hash": digest_key,
                        "memory_id": str(existing["memory_id"]),
                        "path": updated["path"],
                        "created_at": existing.get("created_at") or _now(),
                    }
                )
                by_hash[digest_key] = existing
                by_source_index[(entry["source_file"], entry["index"])] = existing
                result["updated"] += 1
            else:
                memory_id = "mc_" + digest_key[:16]
                created = _write_or_update(
                    cfg,
                    memory_id=memory_id,
                    body=body,
                    kind=entry["kind"],
                    title=_title_for(body),
                    source_file=entry["source_file"],
                    entry_index=entry["index"],
                    content_hash=content_hash,
                    created_at=_now(),
                    reason="native-sync",
                )
                item = {
                    "hash": digest_key,
                    "memory_id": memory_id,
                    "path": created["path"],
                    "source_file": entry["source_file"],
                    "index": entry["index"],
                    "created_at": _now(),
                }
                by_hash[digest_key] = item
                by_source_index[(entry["source_file"], entry["index"])] = item
                result["created"] += 1

        # Mark manifest slots that no longer exist; keep the notes (no deletion).
        live = {(e["source_file"], e["index"]) for e in entries[:max_entries]}
        for item in manifest.get("entries") or []:
            key = (str(item.get("source_file")), str(item.get("index")))
            if key not in live:
                item["orphaned"] = True

        manifest["files"] = fingerprints
        manifest["entries"] = list(by_hash.values())
        _save_manifest(cfg, manifest)
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result
    except Exception as exc:  # fail-open: memory retrieval must never block a turn
        result["status"] = "error"
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result