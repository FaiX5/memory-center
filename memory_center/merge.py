"""Entity resolution and field-level memory enrichment.

The active vault remains the content authority.  This module:
  * resolves a subject to an existing note before creating a new one;
  * appends or corrects a single field inside a structured note, leaving
    unrelated prose and facts untouched;
  * refuses to overwrite conflicting/ambiguous facts and quarantines them;
  * writes an auditable version and ledger event on every active change;
  * quarantines sensitive content without copying the secret into the vault.

All writes are atomic in the vault layer and use current content hashes for
concurrency checks.  The module never writes state.db or transcripts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from . import tools
from .config import Config
from .extraction import Fact, _iso, _norm, _slug, extract_facts
from .ledger import Ledger
from .projects import list_projects
from .types import Note
from .vault import build_note, content_hash, iter_notes, note_lock, read_note, write_note

_FACT_HEADER = "## Facts"
_SAFE_WORDS = {
    "a", "an", "the", "i", "me", "my", "we", "our", "it", "this", "that",
    "user", "thing", "something", "something else", "unknown", "none",
}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _stable_id(*parts: str) -> str:
    digest = hashlib.sha256("\n".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return "mc_" + digest[:16]


def _render_fact_line(
    key: str,
    value: str,
    *,
    source_msg_id: int = 0,
    source_ts: float | None = None,
    evidence: str = "",
    as_of: str = "",
) -> str:
    value = str(value or "").replace(" ||| ", " / ").strip()
    ev = str(evidence or "").replace('"', "'").replace(" ||| ", " / ").strip()
    meta: list[str] = []
    if as_of:
        meta.append(f"as_of={as_of}")
    if source_msg_id:
        meta.append(f"source=msg:{int(source_msg_id)}")
    if source_ts:
        meta.append(f"ts={_iso(source_ts)}")
    if ev:
        meta.append(f'evidence="{ev}"')
    line = f"- {key} ||| {value}"
    if meta:
        line += " ||| " + " ||| ".join(meta)
    return line


def _parse_fact_line(line: str) -> dict[str, str] | None:
    text = line.strip()
    if not text.startswith("- "):
        return None
    parts = text[2:].split(" ||| ")
    if len(parts) < 2:
        return None
    key = parts[0].strip()
    value = parts[1].strip()
    meta: dict[str, str] = {}
    for raw in parts[2:]:
        if "=" not in raw:
            continue
        k, _, v = raw.partition("=")
        meta[k.strip()] = v.strip().strip('"')
    return {"key": key, "value": value, "meta": meta}


def _has_facts_header(body: str) -> bool:
    for line in (body or "").splitlines():
        if line.strip().lower() == _FACT_HEADER.lower():
            return True
    return False


def _split_facts(body: str) -> tuple[str, list[str], str]:
    """Return (before, fact lines, after) for a note with a Facts section."""
    lines = (body or "").splitlines()
    header_idx: int | None = None
    for i, line in enumerate(lines):
        if line.strip().lower() == _FACT_HEADER.lower():
            header_idx = i
            break
    if header_idx is None:
        return (body or "").rstrip(), [], ""
    end_idx = len(lines)
    for j in range(header_idx + 1, len(lines)):
        if lines[j].startswith("## ") and lines[j].strip().lower() != _FACT_HEADER.lower():
            end_idx = j
            break
    before = "\n".join(lines[:header_idx]).strip()
    fact_lines = [line for line in lines[header_idx + 1 : end_idx] if line.strip()]
    after = "\n".join(lines[end_idx:]).strip()
    return before, fact_lines, after


def _join_facts(before: str, fact_lines: list[str], after: str) -> str:
    parts: list[str] = []
    if before:
        parts.append(before.strip())
    parts.append(_FACT_HEADER)
    parts.extend(fact_lines)
    if after:
        parts.append(after.strip())
    return "\n\n".join(parts).strip() + "\n"


def _append_facts_to_plain_body(body: str, fact_lines: list[str]) -> str:
    base = (body or "").rstrip()
    if not base:
        return _join_facts("", list(fact_lines), "")
    return base + "\n\n" + _join_facts("", list(fact_lines), "")


def _existing_facts(body: str) -> list[dict[str, str]]:
    _, lines, _ = _split_facts(body)
    parsed: list[dict[str, str]] = []
    for line in lines:
        item = _parse_fact_line(line)
        if item:
            parsed.append(item)
    return parsed


def _as_of(meta: dict[str, str]) -> float:
    raw = meta.get("as_of", "")
    if not raw:
        return 0.0
    try:
        return time.mktime(time.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return 0.0


def _entity_tokens(note: Note) -> set[str]:
    text = f"{note.title} {note.body} {json.dumps(note.meta, ensure_ascii=False)}".lower()
    return set(re.findall(r"[a-z0-9]+", text))


def _load_entities(cfg: Config) -> list[Note]:
    notes: list[Note] = []
    try:
        notes.extend(note for note in iter_notes(cfg.memory_root()) if note.status != "archived")
    except Exception:
        pass
    # Project rows are first-class entities for project/technical facts.
    # A note with the same title is the content authority and wins: a stale
    # project row must not create a second, ambiguous candidate.
    note_titles = {_norm(note.title) for note in notes}
    try:
        data = list_projects(cfg.projects_db)
        for project in data.get("projects", []) or []:
            title = str(project.get("name") or "")
            if not title:
                continue
            if _norm(title) in note_titles:
                continue
            summary = str(project.get("summary") or "")
            body = f"Project: {title}\n\n{summary}".strip()
            notes.append(
                Note(
                    memory_id=str(project.get("id") or _stable_id("project", title)),
                    path="",
                    type="project",
                    title=title,
                    status="active",
                    content_hash="",
                    body=body,
                    meta=dict(project),
                )
            )
    except Exception:
        pass
    return notes


def _resolve_entity(
    cfg: Config,
    subject: str,
) -> tuple[Note | None, list[Note], str]:
    """Resolve a subject to one note, or return ambiguous candidates.

    Returns (note, candidates, reason).  A single candidate must score clearly
    above the rest; otherwise the fact is quarantined rather than guessed.
    """
    subject = _norm(subject)
    if not subject or subject in _SAFE_WORDS:
        return None, [], "no entity subject"
    subject_tokens = set(re.findall(r"[a-z0-9]+", subject))
    if not subject_tokens:
        return None, [], "no entity subject"

    candidates: list[tuple[float, Note]] = []
    for note in _load_entities(cfg):
        title = _norm(note.title)
        body = _norm(note.body)
        title_tokens = set(re.findall(r"[a-z0-9]+", title))
        note_tokens = _entity_tokens(note)
        if not title_tokens and not note_tokens:
            continue
        score = 0.0
        if subject == title:
            score = 1.0
        elif subject_tokens and subject_tokens <= title_tokens:
            score = 0.95
        elif subject_tokens and subject_tokens <= note_tokens:
            score = 0.8
        elif subject_tokens & note_tokens:
            overlap = len(subject_tokens & note_tokens) / len(subject_tokens)
            if overlap >= 0.8:
                score = 0.7
            elif overlap >= 0.5:
                score = 0.5
        # Strong title signal is enough even when the body is short.
        if title and subject == title:
            score = max(score, 1.0)
        if score >= 0.5:
            candidates.append((score, note))

    if not candidates:
        return None, [], "no matching entity"
    candidates.sort(key=lambda item: (-item[0], item[1].memory_id))
    best_score, best = candidates[0]
    # An exact title match is decisive: "Taurus" must not be quarantined just
    # because a similar "Taurus Jr" also exists.  Partial names still require a
    # clear margin, so two genuinely similar entities stay ambiguous.
    exact = [note for score, note in candidates if score >= 1.0]
    if len(exact) == 1:
        return exact[0], [exact[0]], "resolved"
    if len(exact) > 1:
        return None, exact[:5], "ambiguous entity"
    second_score = candidates[1][0] if len(candidates) > 1 else 0.0
    if best_score - second_score < 0.25:
        return None, candidates[:5], "ambiguous entity"
    if best_score < 0.7:
        return None, [best], "weak entity match"
    return best, [best], "resolved"


def _dedicated_note(cfg: Config, fact: Fact) -> Note | None:
    """Find an existing preference/decision note with the same stable key."""
    prefix = f"{fact.key} ||| "
    for note in iter_notes(cfg.memory_root()):
        if note.status == "archived":
            continue
        for item in _existing_facts(note.body):
            if _norm(item["key"]) == _norm(fact.key) and _norm(item["value"]) == _norm(fact.value):
                return note
        # Also match a note whose title/body records the stable key.
        if prefix.strip() in _norm(note.body) or _norm(fact.key) in _norm(note.body):
            return note
    return None


def _candidate_notes(candidates: Iterable[Any]) -> list[Note]:
    """Normalize entity-resolution candidates to Note objects.

    ``_resolve_entity`` returns ``(score, Note)`` tuples; callers may also pass
    bare Notes or ``(Note, score)`` pairs.  Quarantine must never iterate a
    tuple as if it were a Note, which previously raised
    ``AttributeError: 'tuple' object has no attribute 'memory_id'`` and left
    the ambiguous fact unrecorded.
    """
    notes: list[Note] = []
    for item in candidates or []:
        if isinstance(item, Note):
            notes.append(item)
            continue
        if isinstance(item, (tuple, list)) and len(item) == 2:
            first, second = item
            if isinstance(first, Note):
                notes.append(first)
            elif isinstance(second, Note):
                notes.append(second)
            continue
    return notes[:5]


def _quarantine(
    cfg: Config,
    fact: Fact,
    *,
    reason: str,
    candidates: Iterable[Note] | None = None,
) -> dict[str, Any]:
    digest = _stable_id("quarantine", fact.subject, fact.key, fact.value, reason)
    path = os.path.join(cfg.vault_root, "quarantine", digest[:16] + ".md")
    candidate_text = ""
    if candidates:
        # Tolerate both (score, Note) and (Note, score) tuple shapes.
        normalized = _candidate_notes(candidates)
        candidate_text = "\n".join(
            f"- {note.memory_id} — {note.title}" for note in normalized[:5]
        )
    body = (
        "## Quarantine\n\n"
        f"Reason: {reason}\n\n"
        f"Fact: {_norm(fact.subject) or '(sensitive)'} / {_norm(fact.key)}\n\n"
        f"Value: {[sensitive_placeholder(fact)]}\n\n"
        f"Source message: msg:{fact.source_msg_id or 'unknown'}\n"
        f"Observed at: {_iso(fact.source_ts) or 'unknown'}\n\n"
    )
    if candidate_text:
        body += "Existing candidates:\n" + candidate_text + "\n\n"
    body += (
        "Review the source in state.db and either merge this fact into the existing "
        "note or discard it. This note is not indexed for retrieval.\n"
    )
    meta = {
        "id": digest[:16],
        "type": "fact",
        "title": f"Quarantined: {fact.subject or 'sensitive'} / {fact.key}",
        "status": "quarantined",
        "trust": "manual",
        "source": "automatic_extraction",
        "confidence": round(float(fact.confidence), 4),
        "content_hash": content_hash(body),
        "tags": ["quarantine", "automatic_extraction"],
        "retention": "permanent",
        "reason": reason[:500],
    }
    text = build_note(meta, body)
    try:
        write_note(path, text)
        with Ledger(cfg.ledger_path) as ledger:
            ledger.add_quarantine(
                path,
                reason,
                bytes=len(text.encode("utf-8")),
                sha256=content_hash(text),
            )
            ledger.record_event(
                "quarantine",
                actor="extraction",
                memory_id=meta["id"],
                detail={"reason": reason, "fact": fact.as_dict(), "candidates": [n.memory_id for n in _candidate_notes(candidates)]},
            )
        return {
            "action": "quarantined",
            "status": "quarantined",
            "memory_id": meta["id"],
            "path": path,
            "reason": reason,
        }
    except Exception as exc:  # noqa: BLE001
        return {"action": "quarantine_failed", "status": "error", "error": str(exc)}


def sensitive_placeholder(fact: Fact) -> str:
    return "[sensitive]" if fact.sensitive else fact.value


def _archive_snapshot(cfg: Config, note: Note, new_body: str, reason: str) -> str:
    """Persist the old body as a version snapshot before overwriting it."""
    versions_dir = Path(cfg.versions_root()) / note.memory_id
    versions_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = versions_dir / f"{note.content_hash}.md"
    write_note(str(snapshot_path), build_note(note.meta, note.body))
    return str(snapshot_path)


def _write_merged(
    cfg: Config,
    note: Note,
    new_body: str,
    *,
    reason: str,
    actor: str = "extraction",
) -> dict[str, Any]:
    existing = read_note(note.path)
    if existing.content_hash != note.content_hash:
        return {"action": "conflict_quarantined", "status": "error", "error": "note changed concurrently; re-run merge"}
    new_body = new_body.strip()
    if not new_body:
        return {"action": "skipped", "status": "skipped", "error": "empty body"}
    new_digest = content_hash(new_body)
    if new_digest == existing.content_hash:
        return {"action": "no_change", "status": existing.status, "memory_id": existing.memory_id}
    snapshot_path = _archive_snapshot(cfg, existing, new_body, reason)
    new_meta = dict(existing.meta)
    new_meta["updated_at"] = _now_iso()
    new_meta["content_hash"] = new_digest
    new_text = build_note(new_meta, new_body)
    write_note(note.path, new_text)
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
                path=note.path,
                snapshot=new_body,
            )
            ledger.record_event(
                "update",
                actor=actor,
                source_id=existing.memory_id,
                memory_id=existing.memory_id,
                project=str(new_meta.get("project", "")),
                detail={
                    "path": note.path,
                    "old_hash": existing.content_hash,
                    "new_hash": new_digest,
                    "snapshot": snapshot_path,
                    "reason": reason,
                },
            )
    except Exception as exc:  # noqa: BLE001
        try:
            write_note(note.path, build_note(existing.meta, existing.body))
        except Exception:
            pass
        return {"action": "write_failed", "status": "error", "error": f"ledger write failed; rolled back: {exc}"}
    index_status = tools._index_after_write(cfg, note.path, reason="update")
    return {
        "action": "updated",
        "status": new_meta.get("status", "active"),
        "memory_id": existing.memory_id,
        "path": note.path,
        "old_hash": existing.content_hash,
        "new_hash": new_digest,
        "version_seq": seq,
        "index_status": index_status.get("status", "error"),
    }


def _age_years(value: str) -> int | None:
    match = re.search(r"(\d+)\s*(?:year|years|yr|yrs)", _norm(value))
    return int(match.group(1)) if match else None


def _merge_into_note(
    cfg: Config,
    note: Note,
    fact: Fact,
) -> dict[str, Any]:
    before, fact_lines, after = _split_facts(note.body)
    parsed = [_parse_fact_line(line) for line in fact_lines]
    parsed = [item for item in parsed if item]
    by_key: dict[str, int] = {}
    for index, item in enumerate(parsed):
        by_key.setdefault(_norm(item["key"]), index)

    key = _norm(fact.key)
    value = _norm(fact.value)
    if key in by_key:
        item = parsed[by_key[key]]
        if _norm(item["value"]) == value:
            return {"action": "no_change", "status": note.status, "memory_id": note.memory_id, "path": note.path}
        if key == "age" and not fact.correction:
            old_age = _age_years(item["value"])
            new_age = _age_years(fact.value)
            if old_age is not None and new_age is not None and new_age <= old_age:
                # An age observation that does not advance is ambiguous, not a
                # safe automatic correction.
                return _quarantine(
                    cfg,
                    fact,
                    reason="age does not advance (ambiguous or conflicting)",
                    candidates=[note],
                )
        if not fact.correction and not fact.time_dependent:
            # Do not silently overwrite a conflicting fact.
            return _quarantine(
                cfg,
                fact,
                reason="conflicting existing value",
                candidates=[note],
            )
        if fact.correction and fact.old_value and _norm(fact.old_value) != _norm(item["value"]):
            # Explicit correction names a different old value; treat it as
            # ambiguous rather than guessing.
            return _quarantine(
                cfg,
                fact,
                reason="correction old value does not match existing",
                candidates=[note],
            )
        rebuilt = list(fact_lines)
        rebuilt[by_key[key]] = _render_fact_line(
            fact.key,
            fact.value,
            source_msg_id=fact.source_msg_id,
            source_ts=fact.source_ts,
            evidence=fact.evidence,
            as_of=_iso(fact.source_ts) if fact.time_dependent else "",
        )
        new_body = _join_facts(before, rebuilt, after)
        return _write_merged(cfg, note, new_body, reason="explicit correction" if fact.correction else "time-dependent update")
    # New key: append.  This is the common enrichment path and preserves
    # every existing fact/prose block.
    new_line = _render_fact_line(
        fact.key,
        fact.value,
        source_msg_id=fact.source_msg_id,
        source_ts=fact.source_ts,
        evidence=fact.evidence,
        as_of=_iso(fact.source_ts) if fact.time_dependent else "",
    )
    if _has_facts_header(note.body):
        new_body = _join_facts(before, fact_lines + [new_line], after)
    else:
        new_body = _append_facts_to_plain_body(note.body, [new_line])
    return _write_merged(cfg, note, new_body, reason="new fact")


def _new_note(
    cfg: Config,
    fact: Fact,
    *,
    note_type: str | None = None,
) -> dict[str, Any]:
    if fact.key.startswith("preference:") or fact.kind == "preference":
        title = f"User preference: {fact.value}"
        note_type = "preference"
    elif fact.kind == "decision" or fact.key.startswith("decision:"):
        title = f"Decision: {fact.value}"
        note_type = "decision"
    else:
        title = fact.subject or "Unknown"
        note_type = note_type or ("project" if fact.kind == "project" else "fact")
    line = _render_fact_line(
        fact.key,
        fact.value,
        source_msg_id=fact.source_msg_id,
        source_ts=fact.source_ts,
        evidence=fact.evidence,
        as_of=_iso(fact.source_ts) if fact.time_dependent else "",
    )
    body = _join_facts("", [line], "")
    memory_id = _stable_id(fact.kind, fact.subject, fact.key, fact.value)
    # If the stable ID already exists with different content, merge into it.
    path = cfg.note_path(memory_id)
    if os.path.exists(path):
        existing = read_note(path)
        if existing.content_hash != content_hash(body):
            return _merge_into_note(cfg, existing, fact)
        return {"action": "no_change", "status": existing.status, "memory_id": memory_id, "path": path}
    try:
        result = tools.memory_write(
            cfg,
            note_type,
            title,
            body,
            source="automatic_extraction",
            confidence=float(fact.confidence),
            memory_id=memory_id,
        )
    except Exception as exc:  # noqa: BLE001
        return {"action": "write_failed", "status": "error", "error": str(exc)}
    if not result.get("ok"):
        if "exists with different content" in str(result.get("error", "")):
            # Lost the creation race: the stable id now exists.  Merge into it
            # instead of failing the extraction.
            return _merge_into_note(cfg, read_note(path), fact)
        return {"action": "write_failed", "status": "error", "error": result.get("error", "memory_write failed")}
    if result.get("created"):
        return {"action": "created", "status": result.get("status", "active"), "memory_id": memory_id, "path": result.get("path")}
    # Exact-body dedupe under another ID: nothing to do.
    return {
        "action": "no_change",
        "status": result.get("status", "active"),
        "memory_id": result.get("memory_id", memory_id),
        "path": result.get("path"),
        "reason": result.get("reason", "already_exists"),
    }


def _facts_from_enrich_body(body: str, subject: str) -> list[Fact]:
    """Parse a body supplied for an explicit merge into facts.

    Either a natural-language message or a pre-formatted ``## Facts`` block is
    accepted.  Fact lines are used as-is so an explicit update cannot drift
    through the sentence parser; prose-only bodies fall back to extraction.
    """
    body = (body or "").strip()
    if not body:
        return []
    if _has_facts_header(body):
        _, lines, _ = _split_facts(body)
        facts: list[Fact] = []
        for line in lines:
            item = _parse_fact_line(line)
            if not item:
                continue
            facts.append(
                Fact(
                    subject=subject,
                    predicate="is",
                    value=item["value"],
                    key=item["key"],
                    confidence=0.9,
                    time_dependent=(_norm(item["key"]) == "age"),
                    source_msg_id=0,
                    source_ts=None,
                    evidence="explicit merge body",
                )
            )
        return facts
    return extract_facts(body, message_id=0, session_id="explicit_merge", max_facts=20)


def enrich_note(
    cfg: Config,
    memory_id: str,
    body: str,
    *,
    reason: str = "explicit merge",
    as_correction: bool = False,
    expected_hash: str | None = None,
    actor: str = "explicit",
) -> dict[str, Any]:
    """Merge facts from *body* into an existing note without replacing it.

    The stable id, unrelated facts, prose and metadata are preserved; new keys
    are appended and conflicting keys are quarantined.  ``expected_hash`` is
    checked inside the per-note lock so a concurrent edit cannot be silently
    overtaken.  Returns a merge result (action/old_hash/new_hash/version_seq).
    """
    path = cfg.note_path(memory_id)
    if not os.path.exists(path):
        return {"ok": False, "error": "memory not found", "memory_id": memory_id}
    subject = _norm(read_note(path).title) or memory_id
    facts = _facts_from_enrich_body(body, subject)
    if not facts:
        return {
            "ok": False,
            "error": "body contains no extractable facts; use memory_update without merge to replace the body",
            "memory_id": memory_id,
        }
    sensitive = [fact for fact in facts if fact.sensitive]
    if sensitive:
        # Never copy the secret into an existing note; quarantine the redacted
        # fact and leave the note untouched.
        quarantined = _quarantine(
            cfg,
            sensitive[0],
            reason="sensitive content detected in explicit merge; review in state.db",
            candidates=[read_note(path)],
        )
        return {
            "ok": True,
            "action": "quarantined",
            "status": "quarantined",
            "memory_id": memory_id,
            "reason": quarantined.get("reason", "sensitive content detected"),
            "quarantined": [quarantined],
        }
    with note_lock(cfg.memory_root(), memory_id):
        existing = read_note(path)
        if expected_hash and existing.content_hash != expected_hash:
            return {
                "ok": False,
                "error": "hash_mismatch",
                "memory_id": memory_id,
                "current_hash": existing.content_hash,
            }
        results: list[dict[str, Any]] = []
        for fact in facts:
            if as_correction:
                fact = replace(fact, correction=True, old_value=fact.old_value)
            result = _merge_into_note(cfg, existing, fact)
            results.append(result)
            if result.get("action") in {"updated", "no_change"}:
                existing = read_note(path)
            elif result.get("action") == "write_failed":
                return {"ok": False, "action": "write_failed", "memory_id": memory_id, "error": result.get("error")}
            else:
                # Quarantined: keep going so independent facts in the same body still land.
                existing = read_note(path)
        applied = [r for r in results if r.get("action") in {"updated", "no_change"}]
        quarantined = [r for r in results if r.get("action") == "quarantined"]
        if not applied and quarantined:
            return {
                "ok": False,
                "action": "quarantined",
                "memory_id": memory_id,
                "reason": quarantined[0].get("reason", "conflicting fact"),
                "quarantined": quarantined,
            }
        merged = dict(applied[-1])
        merged.update({"ok": True, "memory_id": memory_id, "reason": reason, "actor": actor})
        if quarantined:
            merged["partially_merged"] = True
            merged["quarantined"] = quarantined
        return merged


def merge_fact(cfg: Config, fact: Fact, *, worker: str = "extraction") -> dict[str, Any]:
    """Merge one extracted fact, resolving entities and applying safety rules."""
    if fact.sensitive:
        return _quarantine(
            cfg,
            fact,
            reason="sensitive content detected; review in state.db",
        )
    if not fact.subject or _norm(fact.subject) in _SAFE_WORDS:
        if fact.kind in {"preference", "decision"}:
            return _new_note(cfg, fact)
        return {"action": "skipped", "status": "skipped", "reason": "no entity subject"}

    # Preference/decision facts are dedicated notes, not fields on "User".
    if fact.kind in {"preference", "decision"} or fact.key.startswith(("preference:", "decision:")):
        existing = _dedicated_note(cfg, fact)
        if existing is not None:
            facts = _existing_facts(existing.body)
            if any(
                _norm(item["key"]) == _norm(fact.key) and _norm(item["value"]) == _norm(fact.value)
                for item in facts
            ):
                return {"action": "no_change", "status": existing.status, "memory_id": existing.memory_id, "path": existing.path}
            return _merge_into_note(cfg, existing, fact)
        return _new_note(cfg, fact)

    note, candidates, reason = _resolve_entity(cfg, fact.subject)
    if note is None:
        if candidates:
            return _quarantine(cfg, fact, reason=reason, candidates=candidates)
        return _new_note(cfg, fact)
    if note.path and os.path.exists(note.path):
        return _merge_into_note(cfg, note, fact)
    # Project pseudo-entity: create a normal project note with the same stable id.
    if not note.path:
        return _new_note(cfg, fact, note_type="project")
    return _quarantine(cfg, fact, reason="entity note is unavailable")