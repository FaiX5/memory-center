"""Persistent session archiving for Hermes conversations.

The archive is written into the existing Obsidian vault under a dedicated
Hermes namespace (``Sessions/Hermes`` by default).  Hermes' own ``state.db`` is
opened read-only for reads; every queue, lease, checkpoint and index row lives
in the Memory Center ``ledger.sqlite3``.  Production archival stays disabled by
default (``enabled: False``), so importing this module changes nothing on disk.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import profiles
from .config import Config, load_config
from .ledger import Ledger
from .redaction import scrub

log = logging.getLogger(__name__)


class ArchiveError(RuntimeError):
    """Raised when a session cannot be archived safely."""


@dataclass
class ArchiveResult:
    session_id: str
    path: str
    summary_path: str | None
    message_count: int
    summary_count: int
    new_messages: int
    new_summaries: int
    rebuilt: bool
    changed: bool
    content_hash: str
    summary_hash: str
    index_path: str | None = None
    index_hash: str | None = None
    last_ts: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "path": self.path,
            "summary_path": self.summary_path,
            "message_count": self.message_count,
            "summary_count": self.summary_count,
            "new_messages": self.new_messages,
            "new_summaries": self.new_summaries,
            "rebuilt": self.rebuilt,
            "changed": self.changed,
            "content_hash": self.content_hash,
            "summary_hash": self.summary_hash,
            "index_path": self.index_path,
            "index_hash": self.index_hash,
            "last_ts": self.last_ts,
        }


def _expand_path(value: str | None, cfg: Config) -> Path:
    # Reuse the config resolver so @hermes@ resolves from HERMES_HOME even
    # when the Config object has no standalone hermes_root attribute.
    from .config import _expand_path as _config_expand_path

    _ = cfg  # retained for call-site compatibility
    return Path(_config_expand_path(value or ""))


def _state_db_path(cfg: Config, configured: str | None = None) -> Path:
    return Path(
        profiles.resolve_state_db(
            cfg.profile,
            cfg.state_db or cfg.session_archive.get("state_db") or configured,
        )
    )


def _vault_root(cfg: Config) -> Path:
    return _expand_path(cfg.session_archive.get("vault_root") or cfg.vault_root, cfg)


def _iso(ts: float | None) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return ""


def _read_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    text = str(value).strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _normalise_tool_calls(raw: Any) -> list[dict[str, str]]:
    calls = _read_json(raw, [])
    if not isinstance(calls, list):
        return []
    out: list[dict[str, str]] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(function.get("name") or call.get("name") or "tool")
        arguments = function.get("arguments", call.get("arguments", ""))
        if isinstance(arguments, (dict, list)):
            arguments = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        call_id = str(call.get("id") or call.get("call_id") or "")
        out.append(
            {
                "id": call_id,
                "name": name,
                "arguments": scrub(str(arguments)),
            }
        )
    return out


def _normalise_absorbed(raw: Any) -> list[str]:
    values = _read_json(raw, [])
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    return [str(v) for v in values if v not in (None, "")]
    

def _message_record(row: sqlite3.Row, *, include_tool_output: bool) -> dict[str, Any]:
    mid = int(row["id"])
    role = str(row.get("role") or "unknown")
    content = row.get("content") or ""
    if not content and role == "assistant":
        content = row.get("api_content") or ""
    tool_calls = _normalise_tool_calls(row.get("tool_calls"))
    tool_name = ""
    tool_call_id = ""
    if role == "tool":
        tool_name = str(row.get("tool_name") or "")
        tool_call_id = str(row.get("tool_call_id") or "")
    if role == "tool" and not include_tool_output:
        content = ""
    is_summary = bool(row.get("_compressed_summary"))
    return {
        "message_id": mid,
        "uid": str(row.get("message_uid") or f"m{mid}"),
        "role": role,
        "ts": float(row.get("timestamp") or 0.0),
        "content": scrub(str(content)),
        "content_hash": hashlib.sha256(
            (str(content) + "\n" + tool_name + "\n" + tool_call_id + "\n" + json.dumps(tool_calls, sort_keys=True)).encode("utf-8")
        ).hexdigest(),
        "is_summary": is_summary,
        "compacted": bool(row.get("compacted")),
        "active": bool(row.get("active")),
        "tool_calls": tool_calls,
        "tool_name": tool_name,
        "tool_call_id": tool_call_id,
        "absorbed_uids": _normalise_absorbed(row.get("absorbed_message_uids")),
        "finish_reason": str(row.get("finish_reason") or ""),
    }


def _read_state_messages(
    state_db: Path,
    session_id: str,
    *,
    include_tool_output: bool,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not state_db.exists():
        raise ArchiveError(f"Hermes state.db not found: {state_db}")
    conn = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        session_row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if session_row is None:
            raise ArchiveError(f"Hermes session not found: {session_id}")
        rows = conn.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id", (session_id,)
        ).fetchall()
    finally:
        conn.close()
    messages = [_message_record(dict(row), include_tool_output=include_tool_output) for row in rows]
    return dict(session_row), messages


def _render_message(record: dict[str, Any], *, include_tool_output: bool) -> str:
    mid = int(record["message_id"])
    role = record["role"]
    ts = _iso(record["ts"])
    flags: list[str] = []
    if record.get("is_summary"):
        flags.append("compression summary")
    if record.get("compacted"):
        flags.append("compacted")
    if role == "tool" and not include_tool_output:
        flags.append("tool output omitted by policy")
    header = f"### message {mid} · {role}" + (f" · {ts}" if ts else "")
    if flags:
        header += " — " + "; ".join(flags)
    lines = [header, ""]
    body = str(record.get("content") or "")
    if role == "tool" and not include_tool_output:
        meta = [f"tool: {record.get('tool_name') or 'tool'}"]
        if record.get("tool_call_id"):
            meta.append(f"call: {record['tool_call_id']}")
        if record.get("tool_calls"):
            meta.append(f"calls: {len(record['tool_calls'])}")
        body = "Tool output omitted by policy; metadata retained.\n\n" + "\n".join(meta)
    elif role == "assistant" and record.get("tool_calls"):
        call_lines = []
        for call in record["tool_calls"]:
            call_lines.append(
                f"- id={call.get('id') or ''} name={call.get('name') or 'tool'}"
                f" arguments={call.get('arguments') or ''}"
            )
        body = (body + "\n\n" if body else "") + "Tool calls:\n" + "\n".join(call_lines)
    lines.append(body.strip() if body.strip() else "(no visible content)")
    return "\n".join(lines)


def _frontmatter_ids(text: str, key: str) -> list[int]:
    match = re.search(rf"^{re.escape(key)}:\s*(\[[^\n]*\])\s*$", text, re.MULTILINE)
    if not match:
        return []
    try:
        values = json.loads(match.group(1))
    except ValueError:
        return []
    return [int(v) for v in values if str(v).lstrip("-").isdigit()]


def _has_section(text: str, heading: str) -> bool:
    return re.search(rf"^##\s+{re.escape(heading)}\s*$", text, re.MULTILINE) is not None


def _append_section(text: str, blocks: list[str], heading: str) -> str:
    if not blocks:
        return text
    if _has_section(text, heading):
        base = text.rstrip("\n")
        return base + "\n\n" + "\n\n".join(blocks) + "\n"
    base = text.rstrip("\n")
    return base + f"\n\n## {heading}\n\n" + "\n\n".join(blocks) + "\n"


def _refresh_frontmatter_ids(
    text: str,
    transcript_ids: list[int],
    summary_ids: list[int],
) -> str:
    """Keep the archive header IDs in sync with the appended content."""
    text = re.sub(
        r"^message_ids:.*$",
        f"message_ids: {json.dumps(transcript_ids)}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^summary_ids:.*$",
        f"summary_ids: {json.dumps(summary_ids)}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    return text


def _render_transcript(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    include_tool_output: bool,
) -> str:
    title = scrub(str(session.get("title") or "Hermes session"))
    sid = str(session.get("id") or "")
    created = _iso(session.get("created_at") or session.get("started_at"))
    updated = _iso(session.get("updated_at") or session.get("last_activity_at"))
    transcript = [m for m in messages if not m.get("is_summary")]
    lines = [
        f"# {title}",
        "",
        f"session_id: {sid}",
        f"created: {created}",
        f"updated: {updated}",
        f"message_ids: {json.dumps([m['message_id'] for m in transcript])}",
        f"summary_ids: {json.dumps([m['message_id'] for m in messages if m.get('is_summary')])}",
        "",
        "## Transcript",
        "",
    ]
    for record in transcript:
        lines.append(_render_message(record, include_tool_output=include_tool_output))
        lines.append("")
    if not transcript:
        lines.append("_No visible messages._")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_summaries(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
) -> str:
    title = scrub(str(session.get("title") or "Hermes session"))
    sid = str(session.get("id") or "")
    summaries = [m for m in messages if m.get("is_summary")]
    lines = [
        f"# Compression summaries — {title}",
        "",
        f"session_id: {sid}",
        f"summary_ids: {json.dumps([m['message_id'] for m in summaries])}",
        "Summaries are kept separate from the transcript. They are evidence of a"
        " compression event, not a replacement for the archived messages.",
        "",
    ]
    if not summaries:
        lines.append("_No compression summaries recorded._")
        lines.append("")
        return "\n".join(lines).rstrip() + "\n"
    for record in summaries:
        lines.append(f"## summary {record['message_id']} · {_iso(record['ts'])}")
        lines.append("")
        absorbed = record.get("absorbed_uids") or []
        lines.append(f"absorbed_message_uids: {json.dumps(absorbed)}")
        lines.append("")
        lines.append(str(record.get("content") or "").strip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _write_atomic(path: Path, text: str) -> bool:
    """Write ``text`` atomically; return True only when content changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def _build_index_card(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    max_summary_chars: int = 6000,
) -> str:
    title = scrub(str(session.get("title") or "Hermes session"))
    sid = str(session.get("id") or "")
    created = _iso(session.get("created_at") or session.get("started_at"))
    updated = _iso(session.get("updated_at") or session.get("last_activity_at"))
    summaries = [m for m in messages if m.get("is_summary")]
    if summaries:
        summary = summaries[-1].get("content") or ""
    else:
        visible = [m for m in messages if m["role"] in ("user", "assistant") and (m.get("content") or "")]
        summary = visible[0].get("content") if visible else ""
    summary = scrub(str(summary))
    if len(summary) > max_summary_chars:
        summary = summary[:max_summary_chars] + "\n\n[summary truncated for index card]"
    lines = [
        f"# {title}",
        "",
        f"session_id: {sid}",
        f"created: {created}",
        "",
        "## Summary",
        "",
        summary.strip() or "_No summary available._",
        "",
    ]
    return "\n".join(lines)


def archive_session(
    session_id: str,
    *,
    cfg: Config | None = None,
    ledger: Ledger | None = None,
    state_db: Path | None = None,
    vault_root: Path | None = None,
) -> dict[str, Any]:
    """Create or incrementally update one canonical archive for a session.

    The function is idempotent: a second call with unchanged state writes
    nothing and returns ``changed: False``.  Original user/assistant messages
    are preserved in the transcript; compression summaries live in a separate
    ``*.summaries.md`` sidecar and in the archive FTS table.
    """
    cfg = cfg or load_config()
    ledger = ledger or Ledger(cfg.ledger_path)
    archive_cfg = cfg.session_archive or {}
    include_tool_output = bool(archive_cfg.get("include_tool_output", False))
    state_db = state_db or _state_db_path(cfg)
    vault = vault_root or _vault_root(cfg)
    root = _expand_path(archive_cfg.get("root") or "Sessions/Hermes", cfg)
    summary_suffix = str(archive_cfg.get("summary_suffix") or ".summaries.md")
    transcript_path = vault / root / f"{session_id}.md"
    summary_path = vault / root / f"{session_id}{summary_suffix}"

    session_row, messages = _read_state_messages(
        state_db, session_id, include_tool_output=include_tool_output
    )
    transcript_records = [m for m in messages if not m.get("is_summary")]
    summary_records = [m for m in messages if m.get("is_summary")]

    existing_transcript = ""
    existing_summary = ""
    if transcript_path.exists():
        existing_transcript = transcript_path.read_text(encoding="utf-8")
    if summary_path.exists():
        existing_summary = summary_path.read_text(encoding="utf-8")

    old_ids = set(_frontmatter_ids(existing_transcript, "message_ids"))
    old_summary_ids = set(_frontmatter_ids(existing_summary, "summary_ids"))
    old_max = max(old_ids) if old_ids else None
    new_records = [
        m for m in messages
        if not m.get("is_summary") and m["message_id"] not in old_ids
    ]
    new_summaries = [m for m in summary_records if m["message_id"] not in old_summary_ids]

    rebuilt = False
    if not transcript_path.exists() or not summary_path.exists():
        transcript_text = _render_transcript(session_row, messages, include_tool_output=include_tool_output)
        summary_text = _render_summaries(session_row, messages)
        rebuilt = not transcript_path.exists()
    else:
        if old_max is not None and any(m["message_id"] < old_max for m in new_records):
            # A backfill arrived after later messages: rebuild from the full
            # canonical state so the archive cannot contain a stale gap.
            transcript_text = _render_transcript(session_row, messages, include_tool_output=include_tool_output)
            summary_text = _render_summaries(session_row, messages)
            rebuilt = True
        else:
            transcript_text = existing_transcript
            summary_text = existing_summary
            if new_records:
                blocks = [_render_message(m, include_tool_output=include_tool_output) for m in new_records]
                transcript_text = _append_section(transcript_text, blocks, "Appended messages")
            if new_summaries:
                blocks = [_render_message(m, include_tool_output=include_tool_output) for m in new_summaries]
                summary_text = _append_section(summary_text, blocks, "Appended summaries")
            if not summary_text.strip():
                summary_text = _render_summaries(session_row, messages)
                rebuilt = True

    transcript_text = _refresh_frontmatter_ids(
        transcript_text,
        [m["message_id"] for m in transcript_records],
        [m["message_id"] for m in summary_records],
    )
    summary_text = _refresh_frontmatter_ids(
        summary_text,
        [],
        [m["message_id"] for m in summary_records],
    )

    transcript_changed = _write_atomic(transcript_path, transcript_text)
    summary_changed = _write_atomic(summary_path, summary_text)
    if not summary_path.exists() and not summary_text.strip():
        summary_path.write_text("# Compression summaries\n\n_No summaries._\n", encoding="utf-8")
        summary_changed = True

    ledger.archive_index_upsert(
        session_id,
        path=str(transcript_path),
        content_hash=hashlib.sha256(transcript_text.encode("utf-8")).hexdigest(),
        message_count=len(transcript_records),
        last_message_id=max((m["message_id"] for m in messages), default=0),
        summary_path=str(summary_path),
        summary_hash=hashlib.sha256(summary_text.encode("utf-8")).hexdigest(),
        profile=str(getattr(cfg, "profile", "") or "default"),
        index_status="not_indexed",
        index_attempts=0,
    )

    fts_records = [
        {
            "message_id": m["message_id"],
            "role": m["role"],
            "ts": m["ts"],
            "content": m["content"],
            "content_hash": m["content_hash"],
            "path": str(transcript_path),
            "is_summary": bool(m.get("is_summary")),
        }
        for m in messages
        if (m.get("role") != "tool" or include_tool_output) and (m.get("content") or m.get("is_summary"))
    ]
    if rebuilt:
        ledger.archive_fts_replace_session(session_id, fts_records)
    else:
        new_fts = [r for r in fts_records if r["message_id"] in {m["message_id"] for m in new_records + new_summaries}]
        if new_fts:
            ledger.archive_fts_upsert_messages(session_id, new_fts)

    card_path = vault / root / "_index" / f"{session_id}.md"
    card_text = _build_index_card(session_row, messages)
    card_changed = _write_atomic(card_path, card_text)
    ledger.archive_index_upsert(
        session_id,
        path=str(transcript_path),
        content_hash=hashlib.sha256(transcript_text.encode("utf-8")).hexdigest(),
        message_count=len(transcript_records),
        last_message_id=max((m["message_id"] for m in messages), default=0),
        summary_path=str(summary_path),
        summary_hash=hashlib.sha256(summary_text.encode("utf-8")).hexdigest(),
        profile=str(getattr(cfg, "profile", "") or "default"),
        index_status="not_indexed",
        index_attempts=0,
        index_path=str(card_path),
        index_hash=hashlib.sha256(card_text.encode("utf-8")).hexdigest(),
    )

    # Keep the fallback lexical index in step with the archive.  Failures are
    # non-fatal: the next lookup detects the mtime/size change and indexes it.
    # Record the index outcome in archive_index so the row is not left stuck
    # at not_indexed after the index step has actually run.
    try:
        from . import transcript_index

        transcript_index.upsert_files(cfg, [transcript_path, summary_path, card_path])
    except Exception as exc:  # noqa: BLE001 - archival already committed
        log.warning("transcript index update failed for %s: %s", session_id, exc)
        ledger.set_index_status(
            session_id,
            status="not_indexed",
            attempts=1,
            indexed_at=None,
            error=str(exc),
        )
    else:
        ledger.set_index_status(
            session_id,
            status="indexed",
            attempts=1,
            indexed_at=time.time(),
            error="",
        )

    result = ArchiveResult(
        session_id=session_id,
        path=str(transcript_path),
        summary_path=str(summary_path),
        message_count=len(transcript_records),
        summary_count=len(summary_records),
        new_messages=len(new_records),
        new_summaries=len(new_summaries),
        rebuilt=rebuilt,
        changed=bool(transcript_changed or summary_changed or card_changed),
        content_hash=hashlib.sha256(transcript_text.encode("utf-8")).hexdigest(),
        summary_hash=hashlib.sha256(summary_text.encode("utf-8")).hexdigest(),
        index_path=str(card_path),
        index_hash=hashlib.sha256(card_text.encode("utf-8")).hexdigest(),
        last_ts=max((m["ts"] for m in messages), default=0.0),
    )
    return result.as_dict()


def scan_state_archives(
    cfg: Config | None = None,
    ledger: Ledger | None = None,
    *,
    max_sessions: int = 20,
    state_db: Path | None = None,
) -> dict[str, Any]:
    """Enqueue archive jobs for sessions with messages not yet archived.

    This reads only session/message metadata from the read-only Hermes state
    database; it never loads transcript bodies into the ledger or the worker.
    Bounded by ``max_sessions`` so a large backlog cannot block a drain.
    """
    cfg = cfg or load_config()
    ledger = ledger or Ledger(cfg.ledger_path)
    state_db = state_db or _state_db_path(cfg)
    if not state_db.exists():
        return {"ok": False, "error": f"Hermes state.db not found: {state_db}", "scanned": 0, "enqueued": 0}
    conn = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    enqueued: list[str] = []
    scanned = 0
    try:
        max_message_id = int(conn.execute("SELECT MAX(id) FROM messages").fetchone()[0] or 0)
        watermark = ledger.get_meta("archive_scan_watermark")
        if watermark is not None and int(watermark or 0) == max_message_id:
            try:
                pending = int(
                    ledger.connect().execute(
                        "SELECT COUNT(*) FROM archive_jobs "
                        "WHERE status IN ('pending','running','failed')"
                    ).fetchone()[0]
                    or 0
                )
            except Exception:
                pending = 0
            if pending == 0:
                return {
                    "ok": True,
                    "scanned": 0,
                    "enqueued": 0,
                    "fast_path": True,
                    "max_message_id": max_message_id,
                }
        total_sessions = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] or 0)
        target = max(1, int(max_sessions))
        pagesize = max(50, target * 10)
        offset = 0
        # Production Hermes state.db uses started_at/last_activity_at; older
        # fixtures use created_at/updated_at. Order by whichever metadata
        # columns exist instead of assuming one schema.
        session_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        order_parts = [
            f"MAX(s.{col}) DESC"
            for col in ("last_activity_at", "started_at", "updated_at", "created_at")
            if col in session_cols
        ]
        order_parts.append("MAX(s.id) DESC")
        order_by = ", ".join(order_parts)
        # The old implementation applied LIMIT max_sessions before checking
        # which sessions already had an archive index. Once the newest 20 were
        # archived, the next scan returned the same 20, skipped all of them,
        # and enqueued nothing -- the other 180 sessions were stuck behind a
        # stale window. Page past indexed sessions and enqueue up to max_sessions
        # real backlog items so bounded cycles drain the queue instead of
        # latching onto the same page.
        while len(enqueued) < target:
            page = conn.execute(
                "SELECT s.id AS session_id, s.title AS title,"
                " COUNT(m.id) AS message_count, MAX(m.id) AS last_message_id"
                " FROM sessions s LEFT JOIN messages m ON m.session_id=s.id"
                f" GROUP BY s.id ORDER BY {order_by}"
                " LIMIT ? OFFSET ?",
                (pagesize, offset),
            ).fetchall()
            if not page:
                break
            for row in page:
                scanned += 1
                if len(enqueued) >= target:
                    break
                sid = str(row["session_id"])
                last_id = int(row["last_message_id"] or 0)
                index = ledger.archive_index_get(sid)
                index_path = str((index or {}).get("path") or "")
                if index is not None and int(index.get("last_message_id") or 0) >= last_id and index_path and Path(index_path).exists():
                    continue
                # Skip sessions that are still active: either recently touched
                # (when the idle window is configured) or already leased to a
                # running archive worker.  Archiving an active session would
                # snapshot a moving transcript and can race live writes.
                idle_seconds = float((cfg.session_archive.get("worker") or {}).get("idle_after_seconds", 0) or 0)
                active = False
                if idle_seconds > 0:
                    try:
                        last_row = conn.execute(
                            "SELECT MAX(COALESCE(last_activity_at, started_at, updated_at, created_at)) AS last"
                            " FROM sessions WHERE id=?",
                            (sid,),
                        ).fetchone()
                        last_ts = float(last_row["last"] or 0) if last_row and last_row["last"] else 0.0
                        if last_ts and (time.time() - last_ts) < idle_seconds:
                            active = True
                    except Exception:  # noqa: BLE001 - metadata read failure is not fatal
                        pass
                if not active:
                    try:
                        leased = ledger.connect().execute(
                            "SELECT 1 FROM archive_jobs WHERE session_id=? AND status='running'"
                            " AND (lease_expires_at IS NULL OR lease_expires_at>?) LIMIT 1",
                            (sid, time.time()),
                        ).fetchone()
                        active = leased is not None
                    except Exception:  # noqa: BLE001 - treat lease lookup failure as inactive
                        active = False
                if active:
                    continue
                ledger.enqueue_archive(
                    sid,
                    content_hash="",
                    message_count=int(row["message_count"] or 0),
                    last_message_id=last_id,
                    profile=str(getattr(cfg, "profile", "") or "default"),
                )
                enqueued.append(sid)
            offset += len(page)
            if offset >= total_sessions:
                break
        scanned_all = offset >= total_sessions
        if not enqueued and scanned_all:
            ledger.set_meta("archive_scan_watermark", max_message_id)
    finally:
        conn.close()
    return {"ok": True, "scanned": scanned, "enqueued": len(enqueued), "session_ids": enqueued}


class ArchiveWorker:
    """Bounded background archive worker with leases and restart recovery."""

    def __init__(
        self,
        cfg: Config | None = None,
        ledger: Ledger | None = None,
        *,
        state_db: Path | None = None,
        vault_root: Path | None = None,
        clock=time.time,
    ):
        self.cfg = cfg or load_config()
        self.ledger = ledger or Ledger(cfg.ledger_path)
        self.state_db = state_db or _state_db_path(self.cfg)
        self.vault_root = vault_root or _vault_root(self.cfg)
        self.clock = clock

    def _resource_ok(self) -> dict[str, Any]:
        # Archival is I/O and SQLite work, not embedding work; use a lighter
        # gate than the embedding indexer, but still defer under pressure.
        try:
            load1 = os.getloadavg()[0]
        except OSError:
            load1 = 0.0
        try:
            free = shutil.disk_usage(str(self.vault_root)).free if self.vault_root.exists() else 0
            total = shutil.disk_usage(str(self.vault_root)).total if self.vault_root.exists() else 0
            free_pct = (free / total * 100.0) if total else 0.0
        except OSError:
            free_pct = 0.0
        reasons: list[str] = []
        if free_pct and free_pct < 5.0:
            reasons.append(f"vault_disk_free={free_pct:.1f}%")
        perf = self.cfg.performance or {}
        max_load = float(perf.get("max_loadavg", 1.5))
        max_mem = float(perf.get("max_memory_pct", 75))
        try:
            from .performance import current_usage

            usage = current_usage()
            load1 = float(usage.get("load1", load1))
            mem_used = float(usage.get("memory_used_pct", 0.0))
        except Exception:  # noqa: BLE001 - /proc is best-effort
            mem_used = 0.0
        if float(perf.get("pause_on_high_load", True)) and load1 >= max_load:
            reasons.append(f"load1={load1:.2f} >= max_loadavg={max_load:.2f}")
        if mem_used > max_mem:
            reasons.append(f"memory_used={mem_used:.1f}% > max_memory_pct={max_mem:.1f}%")
        return {
            "ok": not reasons,
            "reasons": reasons,
            "load1": load1,
            "memory_used_pct": round(mem_used, 2),
            "vault_free_pct": round(free_pct, 2),
        }

    def run_once(self, *, max_seconds: float = 20.0, limit: int = 1) -> dict[str, Any]:
        """Process at most ``limit`` queued sessions before a deadline."""
        started = float(self.clock())
        deadline = started + max(1.0, float(max_seconds))
        # Keep the queue current from the read-only state DB before claiming
        # work.  This is metadata-only and bounded; never loads transcript
        # bodies into the ledger.
        try:
            scan_state_archives(
                self.cfg,
                self.ledger,
                max_sessions=min(20, max(1, int(limit) * 5)),
                state_db=self.state_db,
            )
        except Exception:
            pass
        results: list[dict[str, Any]] = []
        processed = 0
        while processed < max(1, int(limit)) and float(self.clock()) < deadline:
            gate = self._resource_ok()
            if not gate["ok"]:
                return {"ok": False, "processed": processed, "blocked": True, "reasons": gate["reasons"], "results": results}
            job = self.ledger.next_archive_job(
                f"archive-{uuid.uuid4().hex[:8]}",
                now=float(self.clock()),
                limit=1,
                lease_seconds=float(self.cfg.session_archive.get("worker", {}).get("lease_seconds", 180)),
                profile=str(getattr(self.cfg, "profile", "") or "default"),
            )
            if job is None:
                break
            result = self._process_job(job)
            results.append(result)
            processed += 1
            if result.get("status") == "failed" and int(result.get("attempts") or 0) >= int(
                self.cfg.session_archive.get("worker", {}).get("max_retries", 3)
            ):
                continue
        return {
            "ok": not any(r.get("status") == "failed" for r in results),
            "processed": processed,
            "blocked": False,
            "results": results,
        }

    def _process_job(self, job: dict[str, Any]) -> dict[str, Any]:
        session_id = str(job["session_id"])
        attempts = int(job.get("attempts") or 0)
        started = float(self.clock())
        try:
            result = archive_session(
                session_id,
                cfg=self.cfg,
                ledger=self.ledger,
                state_db=self.state_db,
                vault_root=self.vault_root,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            attempts += 1
            if attempts >= int(self.cfg.session_archive.get("worker", {}).get("max_retries", 3)):
                status = "failed"
                run_after: float | None = None
            else:
                status = "pending"
                run_after = started + min(60.0, 5.0 * attempts)
            self.ledger.finish_archive_job(
                int(job["id"]),
                status=status,
                error=error[:1000],
                lease_token=job.get("lease_token"),
                run_after=run_after,
            )
            return {
                "ok": False,
                "session_id": session_id,
                "status": status,
                "attempts": attempts,
                "error": error,
                "seconds": round(float(self.clock()) - started, 3),
            }
        self.ledger.finish_archive_job(
            int(job["id"]),
            status="done",
            lease_token=job.get("lease_token"),
        )
        self.ledger.set_archive_checkpoint(
            session_id,
            float(result.get("last_ts") or 0.0),
            int(result.get("last_message_id") or job.get("last_message_id") or 0),
        )
        return {
            "ok": True,
            "session_id": session_id,
            "status": "done",
            "attempts": attempts,
            "archive": result,
            "seconds": round(float(self.clock()) - started, 3),
        }


_WORKER: threading.Thread | None = None
_WORKER_STOP: threading.Event | None = None
_WORKER_LOCK = threading.Lock()


def archive_worker_loop(cfg: Config, stop: threading.Event | None = None) -> None:
    """Drain archive jobs forever until the gateway stops the worker.

    The loop sleeps between polls, so an idle gateway costs one poll interval
    rather than a spinning thread.  Each pass uses the existing bounded
    scan/claim/lease machinery; no new queue, service or model dependency is
    introduced.
    """
    stop = stop or _WORKER_STOP
    worker_cfg = cfg.session_archive.get("worker", {}) or {}
    poll = max(0.5, float(worker_cfg.get("poll_seconds", 5.0)))
    max_seconds = float(worker_cfg.get("max_seconds", 20.0))
    limit = int(worker_cfg.get("max_sessions_per_run", 2))
    while not stop.is_set():
        try:
            run_archive_worker(
                cfg,
                max_seconds=max_seconds,
                limit=limit,
            )
        except Exception:  # noqa: BLE001 - never let the persistent worker die
            log.exception("archive worker iteration failed")
        stop.wait(poll)


def start_archive_worker(cfg: Config) -> bool:
    """Start one persistent archive worker for this gateway process.

    Returns True when a worker is running (including an already-running one),
    and False when archival workers are disabled.  The lock prevents duplicate
    threads from repeated post_llm_call ticks or concurrent registration.
    """
    global _WORKER, _WORKER_STOP
    worker_cfg = cfg.session_archive.get("worker", {}) or {}
    if not bool(worker_cfg.get("enabled", False)):
        return False
    with _WORKER_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return True
        _WORKER_STOP = threading.Event()
        _WORKER = threading.Thread(
            target=archive_worker_loop,
            args=(cfg, _WORKER_STOP),
            name="hermes-archive-worker",
            daemon=True,
        )
        _WORKER.start()
        return True


def stop_archive_worker(timeout: float = 5.0) -> None:
    """Signal the persistent worker and wait for a clean exit.

    If a pass is still running after ``timeout`` (a slow archive), the thread
    remains the single owner so a restart cannot create a duplicate; it exits
    as soon as the current pass finishes and observes the stop event.
    """
    global _WORKER, _WORKER_STOP
    with _WORKER_LOCK:
        stop = _WORKER_STOP
        thread = _WORKER
        _WORKER_STOP = None
    if stop is not None:
        stop.set()
    if thread is not None:
        thread.join(timeout=timeout)
    with _WORKER_LOCK:
        if _WORKER is thread and (thread is None or not thread.is_alive()):
            _WORKER = None
            _WORKER_STOP = None


def archive_worker_stats(cfg: Config | None = None) -> dict[str, Any]:
    """Return worker liveness and queue counts for diagnostics/tests."""
    cfg = cfg or load_config()
    worker_cfg = cfg.session_archive.get("worker", {}) or {}
    with _WORKER_LOCK:
        thread = _WORKER
        running = thread is not None and thread.is_alive()
        name = thread.name if running else None
    try:
        with Ledger(cfg.ledger_path) as ledger:
            conn = ledger.connect()
            counts = {
                str(row[0]): int(row[1])
                for row in conn.execute(
                    "SELECT status, COUNT(*) FROM archive_jobs GROUP BY status"
                ).fetchall()
            }
            pending = int(
                conn.execute(
                    "SELECT COUNT(*) FROM archive_jobs WHERE status='pending'"
                ).fetchone()[0]
                or 0
            )
    except Exception as exc:  # noqa: BLE001 - diagnostics must not raise
        return {
            "ok": False,
            "error": str(exc),
            "enabled": bool(worker_cfg.get("enabled", False)),
            "running": running,
            "thread": name,
        }
    return {
        "ok": True,
        "enabled": bool(worker_cfg.get("enabled", False)),
        "running": running,
        "thread": name,
        "counts": counts,
        "pending": pending,
    }


def run_archive_worker(
    cfg: Config | None = None,
    ledger: Ledger | None = None,
    *,
    max_seconds: float | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Run one bounded archival drain.

    Callers should invoke this from a background thread or timer.  Production
    workers stay disabled unless ``session_archive.worker.enabled`` is true.
    """
    cfg = cfg or load_config()
    worker_cfg = cfg.session_archive.get("worker", {}) or {}
    if not bool(worker_cfg.get("enabled", False)):
        return {"ok": False, "enabled": False, "processed": 0, "results": []}
    if ledger is None:
        ledger = Ledger(cfg.ledger_path)
    worker = ArchiveWorker(cfg, ledger)
    max_seconds = float(max_seconds if max_seconds is not None else worker_cfg.get("max_seconds", 20.0))
    limit = int(limit if limit is not None else worker_cfg.get("max_sessions_per_run", 2))
    return worker.run_once(max_seconds=max_seconds, limit=limit)
