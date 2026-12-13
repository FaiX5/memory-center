"""Vault Markdown reading/writing and frontmatter handling.

The vault is authoritative for memory content. This module never rewrites
transcripts, stubs or INDEX.md; writes are limited to memory notes created by
the tools and to version snapshots under _memory_center/versions.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

from .types import Note

_WRITE_TYPES = {"fact", "preference", "project", "reference", "decision"}
_ARCHIVE_MARKERS = ("/Sessions/", "/_backup_stubs/", "/_memory_center/")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(body: str) -> str:
    """Hash the normalized note body (not frontmatter)."""
    normalized = body.replace("\r\n", "\n").strip() + "\n"
    return sha256_text(normalized)


def _scalar(raw: str) -> Any:
    value = raw.strip()
    if value == "":
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        try:
            return json.loads(value) if value.startswith('"') else ast_unquote(value)
        except Exception:
            return value[1:-1]
    if value == "[]":
        return []
    if value == "{}":
        return {}
    low = value.lower()
    if low in {"true", "false"}:
        return low == "true"
    if low in {"null", "~"}:
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if re.fullmatch(r"-?\d+\.\d+", value):
        return float(value)
    return value


def ast_unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return inner.replace("\\'", "'").replace('\\"', '"') if value[0] == "'" else inner
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Return (metadata, body) for a note with a --- delimited frontmatter block."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    block = text[3:end]
    body = text[end + 4:].strip("\n")
    meta: dict[str, Any] = {}
    key: str | None = None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") and key is not None:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_scalar(line[4:]))
            continue
        if ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            meta[key] = [] if value.strip() == "" else _scalar(value)
    return meta, body


def render_frontmatter(meta: dict[str, Any]) -> str:
    order = [
        "id", "type", "title", "status", "project", "created_at", "updated_at", "source",
        "source_id", "content_hash", "confidence", "trust", "native", "tags", "retention",
        "supersedes", "related", "reason", "note",
    ]
    lines: list[str] = []
    keys = [k for k in order if k in meta] + [k for k in meta if k not in order]
    for key in keys:
        value = meta[key]
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {json.dumps(str(item), ensure_ascii=False)}")
        elif isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif value is None:
            lines.append(f"{key}: ''")
        elif isinstance(value, (int, float)):
            lines.append(f"{key}: {value}")
        else:
            lines.append(f"{key}: {json.dumps(str(value), ensure_ascii=False)}")
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def build_note(meta: dict[str, Any], body: str) -> str:
    return render_frontmatter(meta) + body.strip("\n") + "\n"


def write_note(path: str, text: str) -> None:
    """Atomic write: temp file in the same directory, then os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mc-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_note(path: str) -> Note:
    text = Path(path).read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)
    memory_id = str(meta.get("id") or Path(path).stem)
    return Note(
        memory_id=memory_id,
        path=path,
        type=str(meta.get("type", "fact")),
        title=str(meta.get("title", "")),
        status=str(meta.get("status", "active")),
        content_hash=str(meta.get("content_hash") or content_hash(body)),
        body=body,
        meta=meta,
    )


def iter_notes(memory_root: str, exclude_globs: Iterable[str] = ()) -> Iterable[Note]:
    root = Path(memory_root)
    if not root.is_dir():
        return
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if any(fnmatch_matches(rel, pattern) for pattern in exclude_globs):
            continue
        if any(marker in path.as_posix() for marker in _ARCHIVE_MARKERS):
            continue
        try:
            yield read_note(str(path))
        except (OSError, UnicodeDecodeError):
            continue


def trust_for_path(path: str, vault_root: str) -> str:
    rel = os.path.relpath(path, vault_root).replace(os.sep, "/")
    if rel.startswith("Sessions/") or "/_backup_stubs/" in rel or "/_memory_center/" in rel:
        return "archive"
    return "active"


def is_excluded(rel_path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch_matches(rel_path.replace("\\", "/"), pattern) for pattern in patterns)


def fnmatch_matches(path: str, pattern: str) -> bool:
    import fnmatch

    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, pattern.replace("**/", ""))

@contextlib.contextmanager
def note_lock(memory_root: str, memory_id: str):
    """Exclusive advisory lock for one memory note (POSIX, cross-process).

    The vault has no transaction around read-modify-write, so merges and
    hash-checked updates must serialize per note.  Two processes (extraction
    worker and an explicit tool call) can otherwise both read the same hash and
    last-writer-wins, dropping a fact.  Lock files live in the memory directory
    and never match *.md note globs.
    """
    safe = str(memory_id).replace("/", "_").replace("\\", "_")
    lock_dir = os.path.join(memory_root, ".locks")
    os.makedirs(lock_dir, exist_ok=True)
    path = os.path.join(lock_dir, safe + ".lock")
    with open(path, "a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
