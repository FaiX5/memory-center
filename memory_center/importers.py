"""Reusable ChatGPT/DeepSeek import and Obsidian session-note helpers.

This module consolidates the conversion and note-generation logic that was
previously maintained outside the plugin. It is data-in/data-out: it never
re-imported or re-indexed the historical archives by itself, and its CLIs
default to a dry run. Writing requires ``--apply``.

Formats
-------
ChatGPT export zip: ``conversations-*.json`` with a ``mapping`` tree. Only
visible user/assistant text is kept; reasoning nodes and null synthetic nodes
are skipped, image assets become placeholders.

Per-session JSON (DeepSeek export and converted ChatGPT output)::

    {"id": ..., "title": ..., "pinned": bool, "inserted_at": iso,
     "messages": [{"id", "role", "inserted_at",
                  "fragments": [{"type": "REQUEST|RESPONSE", "content": ...}]}]}

Vault notes use YAML frontmatter with ``id``, ``title``, ``date``, ``pinned``,
``message_count`` and ``tags``, followed by a transcript body.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

CONV_RE = re.compile(r"^conversations-\d+\.json$")


# ---------------------------------------------------------------------------
# ChatGPT export conversion
# ---------------------------------------------------------------------------


def iso(ts: Any) -> str:
    if ts is None:
        return ""
    if isinstance(ts, (int, float)):
        value = dt.datetime.fromtimestamp(float(ts), dt.timezone.utc)
    else:
        text = str(ts)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        value = dt.datetime.fromisoformat(text)
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        value = value.astimezone(dt.timezone.utc)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def role_of(message: Mapping[str, Any]) -> str | None:
    author = message.get("author")
    if isinstance(author, Mapping):
        return str(author.get("role") or "")
    if isinstance(author, str):
        return author
    return None


def content_of(message: Mapping[str, Any]) -> Any:
    return message.get("content")


def content_type(message: Mapping[str, Any]) -> str | None:
    content = content_of(message)
    if isinstance(content, Mapping):
        return str(content.get("content_type") or "")
    return None


def asset_name(pointer: Any, asset_names: Mapping[str, Any]) -> str | None:
    if isinstance(pointer, Mapping):
        pointer = pointer.get("asset_pointer") or pointer.get("file_id")
    if not isinstance(pointer, str):
        return None
    match = re.search(r"(file-[A-Za-z0-9_-]+)", pointer)
    if not match:
        return None
    return str(asset_names.get(match.group(1)) or match.group(1))


def text_from_content(content: Any, asset_names: Mapping[str, Any]) -> str:
    if not isinstance(content, Mapping):
        return ""
    kind = content.get("content_type")
    parts = content.get("parts") or []
    if kind == "text":
        return "\n".join(part for part in parts if isinstance(part, str))
    if kind == "multimodal_text":
        out: list[str] = []
        for part in parts:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, Mapping):
                if part.get("text"):
                    out.append(str(part["text"]))
                elif part.get("content_type") == "image_asset_pointer":
                    name = asset_name(part.get("asset_pointer"), asset_names)
                    out.append(f"[image attachment: {name}]" if name else "[image attachment]")
        return "\n".join(out)
    if kind == "reasoning_recap":
        value = content.get("content")
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return "\n".join(str(item) for item in value)
        return str(value) if value is not None else ""
    return ""


def visible_text(content: Any, asset_names: Mapping[str, Any]) -> str:
    text = text_from_content(content, asset_names)
    # Strip private-use image placeholders emitted by the ChatGPT renderer.
    text = re.sub(r"[\ue000-\uf8ff]", "", text)
    # Strip web-search citation artifacts such as citeturn0reddit14turn0search8.
    text = re.sub(r"citeturn\d+\w*?\d*", "", text)
    text = re.sub(r"turn\d+\w*?\d*turn\d+\w*?\d*", "", text)
    return text.strip()


def build_messages(conversation: Mapping[str, Any], asset_names: Mapping[str, Any]) -> list[dict[str, Any]]:
    mapping = conversation.get("mapping") or {}
    current = conversation.get("current_node")
    path: list[Any] = []
    seen: set[str] = set()
    while current and current in mapping and current not in seen:
        seen.add(current)
        node = mapping[current]
        if not isinstance(node, Mapping):
            break
        path.append(node)
        message_node = node.get("message") or {}
        current = message_node.get("parent") if isinstance(message_node, Mapping) else node.get("parent")
    path.reverse()

    fallback_ts = conversation.get("create_time")
    messages: list[dict[str, Any]] = []
    for position, node in enumerate(path, start=1):
        message = node.get("message")
        if not isinstance(message, Mapping):
            continue
        role = role_of(message)
        if role not in ("user", "assistant"):
            continue
        kind = content_type(message)
        # Internal reasoning steps carry no visible text; the answer follows them.
        if kind in ("thoughts", "reasoning_recap"):
            continue
        text = visible_text(content_of(message), asset_names)
        if not text:
            text = f"[{kind or 'non-text'} content omitted]"
        created = message.get("create_time", fallback_ts)
        messages.append(
            {
                "id": str(message.get("id") or node.get("id") or f"m{position}"),
                "role": "USER" if role == "user" else "ASSISTANT",
                "inserted_at": iso(created),
                "fragments": [
                    {
                        "type": "REQUEST" if role == "user" else "RESPONSE",
                        "content": text,
                    }
                ],
            }
        )
    return messages


def conversations_from_zip(zip_path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Parse a ChatGPT export zip into normalized sessions (read-only)."""
    path = Path(zip_path)
    sessions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    duplicates = 0
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        asset_names: dict[str, Any] = {}
        if "conversation_asset_file_names.json" in names:
            try:
                asset_names = json.loads(archive.read("conversation_asset_file_names.json"))
            except (ValueError, OSError):
                asset_names = {}
        conversation_files = sorted(name for name in names if CONV_RE.match(name))
        if not conversation_files:
            raise ValueError("no conversations-*.json entries found in zip")
        for filename in conversation_files:
            data = json.loads(archive.read(filename))
            if isinstance(data, dict):
                data = [data]
            for conversation in data or []:
                if not isinstance(conversation, Mapping):
                    continue
                cid = conversation.get("id") or conversation.get("conversation_id")
                if not cid:
                    continue
                cid = str(cid)
                if cid in seen_ids:
                    duplicates += 1
                    continue
                seen_ids.add(cid)
                title = str(conversation.get("title") or "").strip() or "Untitled conversation"
                sessions.append(
                    {
                        "id": cid,
                        "title": title,
                        "pinned": bool(conversation.get("is_starred"))
                        or conversation.get("pinned_time") is not None,
                        "inserted_at": iso(conversation.get("create_time")),
                        "_ts": conversation.get("create_time") or 0,
                        "messages": build_messages(conversation, asset_names),
                        "_source": "ChatGPT",
                    }
                )
    sessions.sort(key=lambda item: (item.get("_ts") or 0, item["id"]))
    return sessions


def load_sessions(directory: str | os.PathLike[str], index_path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Load per-session JSON files in index order (or filename order)."""
    root = Path(directory)
    sessions: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for path in sorted(root.glob("*.json")):
        if index_path is not None and path.name == Path(index_path).name:
            continue
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot read {path}: {exc}") from exc
        if not isinstance(session, Mapping):
            raise ValueError(f"session is not an object: {path}")
        sid = session.get("id")
        if not sid:
            raise ValueError(f"missing id in {path}")
        sid = str(sid)
        if sid in by_id:
            raise ValueError(f"duplicate session id {sid}")
        by_id[sid] = dict(session)
        sessions.append(by_id[sid])

    order: dict[str, int] = {}
    if index_path is not None:
        index = Path(index_path)
        if index.exists():
            try:
                entries = json.loads(index.read_text(encoding="utf-8"))
            except ValueError:
                entries = []
            for position, entry in enumerate(entries or []):
                if isinstance(entry, Mapping) and entry.get("id"):
                    order[str(entry["id"])] = position
    sessions.sort(key=lambda item: (order.get(str(item["id"]), 10**9), str(item["id"])))
    return sessions


def merge_sessions(
    groups: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], int]:
    """Merge source groups, de-duplicating by id, newest group wins on conflicts."""
    merged: dict[str, dict[str, Any]] = {}
    duplicates = 0
    for source, sessions in groups.items():
        for raw in sessions:
            session = dict(raw)
            sid = session.get("id")
            if not sid:
                continue
            sid = str(sid)
            if sid in merged:
                duplicates += 1
                # Later source wins for conflicting fields; label shows all
                # sources that contributed this session.
                previous = merged[sid]
                sources = {
                    part.strip()
                    for part in str(previous.get("_source") or "").split("+")
                    if part.strip()
                }
                sources.add(source)
                previous["_source"] = " + ".join(sorted(sources, key=str.lower))
                for key, value in session.items():
                    if key in {"id", "_source"}:
                        continue
                    if value not in (None, "", [], {}):
                        previous[key] = value
                previous["_source"] = previous.get("_source") or source
            else:
                session["_source"] = source
                if "_ts" not in session:
                    inserted = str(session.get("inserted_at") or "")
                    try:
                        session["_ts"] = dt.datetime.fromisoformat(
                            inserted.replace("Z", "+00:00")
                        ).timestamp()
                    except ValueError:
                        session["_ts"] = 0
                merged[sid] = session
    return sorted(merged.values(), key=lambda item: (item.get("_ts") or 0, item["id"])), duplicates


# ---------------------------------------------------------------------------
# Obsidian note generation
# ---------------------------------------------------------------------------


def yaml_scalar(value: Any) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def slugify(title: str, session_id: str) -> str:
    slug = str(title).lower()
    slug = re.sub(r"[^a-z0-9\u0080-\uffff]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    if not slug:
        slug = "session"
    return f"{str(session_id)[:8]}-{slug[:120]}"


def message_text(message: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for fragment in message.get("fragments") or []:
        content = fragment.get("content")
        if isinstance(content, str) and content.strip():
            parts.append(content)
    return "\n\n".join(parts).strip()


def note_body(session: Mapping[str, Any]) -> str:
    messages = session.get("messages") or []
    lines = [f"## Transcript ({len(messages)} messages)", ""]
    for position, message in enumerate(messages, start=1):
        role = str(message.get("role") or "USER").upper()
        text = message_text(message)
        if not text:
            text = "_(no text — attachment only)_"
        lines.extend([f"### {position}. {role}", "", text, ""])
    return "\n".join(lines).rstrip() + "\n"


def note_content(session: Mapping[str, Any]) -> str:
    messages = session.get("messages") or []
    inserted = str(session.get("inserted_at") or "")
    date = inserted[:10]
    pinned = bool(session.get("pinned"))
    tags = ["  - session"]
    if pinned:
        tags.append("  - pinned")
    frontmatter = "\n".join(
        [
            "---",
            f"id: {session['id']}",
            f"title: {yaml_scalar(session.get('title') or 'Untitled')}",
            f"date: {date}",
            f"pinned: {'true' if pinned else 'false'}",
            f"message_count: {len(messages)}",
            "tags:",
            *tags,
            "---",
            "",
        ]
    )
    return frontmatter + "\n" + note_body(session)


def parse_frontmatter(text: str) -> dict[str, str] | None:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None
    data: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            data[key] = value
    return data


def header_count(text: str) -> int:
    return len(re.findall(r"^### \d+\. (?:USER|ASSISTANT|SYSTEM|TOOL|MESSAGE)\s*$", text, re.M))


def table_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def build_index(sessions: Sequence[Mapping[str, Any]], filenames: Mapping[str, str]) -> str:
    total_messages = sum(len(session.get("messages") or []) for session in sessions)
    pinned = [session for session in sessions if session.get("pinned")]
    lines = [
        "# Session Index",
        "",
        f"Unified index of {len(sessions)} sessions from multiple exports:",
        "",
        f"- **Sessions:** {len(sessions)}",
        f"- **Messages:** {total_messages:,}",
        f"- **Pinned:** {len(pinned)}",
        "> Derived metadata: all rows in this table are generated index entries (`derived: true`); transcripts are the originals.",
        "",
    ]

    def rows(items: Sequence[Mapping[str, Any]]) -> list[str]:
        out = [
            "| # | Source | Session | Messages | Date | Pinned | Note |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for position, session in enumerate(items, start=1):
            filename = filenames[str(session["id"])]
            out.append(
                f"| {position} | {session.get('_source', '')} | "
                f"{table_cell(session.get('title') or 'Untitled')} | "
                f"{len(session.get('messages') or [])} | "
                f"{str(session.get('inserted_at') or '')[:10]} | "
                f"{'yes' if session.get('pinned') else ''} | "
                f"[{filename}](Sessions/{filename}) |"
            )
        return out

    if pinned:
        lines.extend(["## Pinned", ""])
        lines.extend(rows(pinned))
        lines.append("")
    lines.extend(["## All sessions", ""])
    lines.extend(rows(sessions))
    lines.append("")
    return "\n".join(lines)


def build_readme(session_count: int, message_count: int, pinned_count: int) -> str:
    return f"""# Obsidian Vault — AI Session Library

This vault holds all **{session_count} chat sessions** from imported exports.

Totals: {message_count:,} messages, {pinned_count} pinned.

## How to use

1. Install **Obsidian** (desktop or mobile).
2. Open this folder as a vault from Obsidian's **Settings → Files & Links → Open folder as vault**.
3. Search using Obsidian's full-text search (Ctrl+P / Cmd+P).

## Contents

- **Sessions/** — {session_count} session notes, one `.md` each, with YAML frontmatter (`id`, `title`, `date`, `pinned`, `message_count`, `tags`).
- **INDEX.md** — unified index of every session, pinned first, with a Source column.
- **README.md** — this file.

## Frontmatter

- `id` — stable session id, preserved verbatim from the export.
- `title` — session title, preserved verbatim.
- `date` — session `inserted_at` date (YYYY-MM-DD).
- `pinned` — `true` when the export marked the session starred.
- `message_count` — number of messages in the note.
- `tags` — always `session`; `pinned` when starred.

## Search tips

- `pinned:true` — shows starred sessions
- `date:YYYY-MM` — filter by month
- Use Obsidian's search or just type keywords. For source-specific results, use the Source column in INDEX.md.

## Notes

- Each note body is the transcript, copied as-is from the per-session JSON.
- DeepSeek tool fragments with no visible text are omitted; visible response text is kept in order.
- ChatGPT internal reasoning nodes (`thoughts`, `reasoning_recap`) and null synthetic nodes are omitted; the visible user/assistant text is kept.
- All imported sessions are indexed in the local RAG `vault` namespace.
"""


def write_sessions(
    sessions: Sequence[Mapping[str, Any]],
    vault_root: str | os.PathLike[str],
    *,
    backup: bool = True,
) -> dict[str, Any]:
    """Write one note per session plus INDEX.md and README.md.

    Existing session notes are copied to ``_backup_stubs/unified-<utc date>``
    before overwriting. Pass ``backup=False`` to skip backups (tests only).
    """
    root = Path(vault_root).expanduser()
    sessions_dir = root / "Sessions"
    filenames: dict[str, str] = {}
    for session in sessions:
        filename = slugify(str(session.get("title") or "Untitled"), str(session["id"])) + ".md"
        if filename in filenames:
            raise ValueError(f"duplicate filename: {filename}")
        filenames[str(session["id"])] = filename

    total_messages = sum(len(session.get("messages") or []) for session in sessions)
    pinned = sum(1 for session in sessions if session.get("pinned"))
    result = {
        "vault": str(root),
        "sessions": len(sessions),
        "messages": total_messages,
        "pinned": pinned,
        "notes": len(filenames),
        "dry_run": False,
    }

    if backup and sessions_dir.exists() and any(sessions_dir.glob("*.md")):
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
        backup_dir = root / "_backup_stubs" / f"unified-{stamp}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / "Sessions").mkdir(parents=True, exist_ok=True)
        for path in sessions_dir.glob("*.md"):
            shutil.copy2(path, backup_dir / "Sessions" / path.name)
        result["backup"] = str(backup_dir)

    sessions_dir.mkdir(parents=True, exist_ok=True)
    for session in sessions:
        path = sessions_dir / filenames[str(session["id"])]
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text(note_content(session), encoding="utf-8")
        os.replace(tmp, path)

    index_path = root / "INDEX.md"
    tmp = index_path.with_suffix(".md.tmp")
    tmp.write_text(build_index(sessions, filenames), encoding="utf-8")
    os.replace(tmp, index_path)

    readme_path = root / "README.md"
    tmp = readme_path.with_suffix(".md.tmp")
    tmp.write_text(build_readme(len(sessions), total_messages, pinned), encoding="utf-8")
    os.replace(tmp, readme_path)
    return result


def write_chatgpt_export(
    zip_path: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
) -> dict[str, Any]:
    """Convert a ChatGPT export zip into chat_sessions/*.json + an index."""
    root = Path(out_dir).expanduser()
    sessions = conversations_from_zip(zip_path)
    sessions_dir = root / "chat_sessions"
    index_path = root / "chat_session_index.json"
    index = [
        {
            "id": session["id"],
            "title": session["title"],
            "pinned": session["pinned"],
            "message_count": len(session["messages"]),
            "inserted_at": session["inserted_at"],
        }
        for session in sessions
    ]
    result = {
        "zip": str(zip_path),
        "sessions": len(sessions),
        "messages": sum(len(session["messages"]) for session in sessions),
        "pinned": sum(1 for session in sessions if session["pinned"]),
        "output": str(root),
        "dry_run": False,
    }
    sessions_dir.mkdir(parents=True, exist_ok=True)
    for session in sessions:
        payload = {key: value for key, value in session.items() if key not in {"_ts", "_source"}}
        path = sessions_dir / f"{session['id']}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    index_path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import ChatGPT/DeepSeek exports and generate Obsidian session notes (dry run by default)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    chat = sub.add_parser("chatgpt-zip", help="convert a ChatGPT export zip into per-session JSON")
    chat.add_argument("--zip", required=True)
    chat.add_argument("--out", required=True)
    chat.add_argument("--apply", action="store_true", help="write files (default: dry run)")

    vault = sub.add_parser("vault", help="merge per-session JSON files into vault notes")
    vault.add_argument("--sessions", action="append", required=True, help="session JSON directory (repeatable)")
    vault.add_argument("--index", action="append", default=[], help="optional index JSON per --sessions entry")
    vault.add_argument("--vault", required=True)
    vault.add_argument("--apply", action="store_true", help="write notes and index (default: dry run)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "chatgpt-zip":
            if not args.apply:
                sessions = conversations_from_zip(args.zip)
                print(
                    json.dumps(
                        {
                            "zip": str(args.zip),
                            "sessions": len(sessions),
                            "messages": sum(len(session["messages"]) for session in sessions),
                            "dry_run": True,
                        },
                        indent=2,
                    )
                )
                return 0
            result = write_chatgpt_export(args.zip, args.out)
            print(json.dumps(result, indent=2))
            return 0

        groups: dict[str, list[dict[str, Any]]] = {}
        indexes = list(args.index) or [None] * len(args.sessions)
        for directory, index in zip(args.sessions, indexes):
            label = Path(directory).name
            groups[label] = load_sessions(directory, index)
        merged, duplicates = merge_sessions(groups)
        print(
            json.dumps(
                {
                    "sources": {name: len(items) for name, items in groups.items()},
                    "sessions": len(merged),
                    "duplicates_skipped": duplicates,
                    "messages": sum(len(session.get("messages") or []) for session in merged),
                    "vault": args.vault,
                    "dry_run": not args.apply,
                },
                indent=2,
            )
        )
        if not args.apply:
            return 0
        result = write_sessions(merged, args.vault)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())