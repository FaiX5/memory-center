"""Deterministic fact extraction and the persistent extraction queue.

This module deliberately uses no LLM and no network.  It reads user-authored
text only, converts clear subject-predicate-object statements into facts, and
enqueues them in the Memory Center ledger.  A single bounded worker processes
the queue; jobs are keyed by state.db message IDs where available and remain
pending across /new, compression, disconnects and restarts.

The ledger is derived processing state.  state.db remains the original
conversation source; this module never writes it.  If a message ID is missing,
the job is marked failed rather than storing a raw transcript copy in the
ledger.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .ledger import Ledger
from .redaction import scrub

log = logging.getLogger("memory_center.extraction")

_WORKER: threading.Thread | None = None
_STOP = threading.Event()
_WORKER_LOCK = threading.Lock()
_LAST_ENQUEUE_TS: dict[str, float] = {}

_RELATIONS = {
    "sister": "sister",
    "brother": "brother",
    "mother": "mother",
    "mom": "mother",
    "father": "father",
    "dad": "father",
    "friend": "friend",
    "partner": "partner",
    "wife": "wife",
    "husband": "husband",
    "son": "son",
    "daughter": "daughter",
    "neighbor": "neighbor",
    "colleague": "colleague",
}

_AGE_RE = re.compile(r"(\d+)\s*(year|years|yr|yrs)\s*(old)?", re.I)
_SPECIES_RE = re.compile(r"^(?:a|an)\s+([a-z][a-z0-9\- ]{1,40})$", re.I)
_PREF_RE = re.compile(
    r"^(?P<subject>i|my\s+(?:pet|dog|cat|fish|parrot|betta|project|setup|system))\s+"
    r"(?P<verb>prefer|prefers|like|likes|love|loves|dislike|dislikes|hate|hates|"
    r"want|wants|need|needs)\s+(?P<value>.+?)[.!?]$",
    re.I,
)
_USE_RE = re.compile(
    r"^(?P<subject>[A-Za-z][\w'’\-]*(?:\s+(?:project|system|device|bot|app|service|model)){0,2}"
    r"(?:\s+[A-Za-z0-9][\w'’.\-]*){0,5}?)\s+"
    r"(?:uses|use|is\s+built\s+with|runs\s+on|works\s+on|installed\s+with|configured\s+with)"
    r"\s+(?P<value>.+?)[.!?]$",
    re.I,
)
_ATTR_RE = re.compile(
    r"^(?P<subject>(?:(?:my|the|our)\s+)?"
    r"(?:(?:pet|dog|cat|fish|parrot|betta|bird|plant|robot|car|project|system|device)\s+)?"
    r"(?:[A-Za-z][\w'’\-]*(?:\s+[A-Za-z0-9][\w'’.\-]*){0,6}))"
    r"\s+(?P<pred>is|are|was|were|has|have|had)\s+(?P<value>.+?)[.!?]$",
    re.I,
)
_NAME_RE = re.compile(
    r"^(?P<subject>i)\s+have\s+a\s+(?P<kind>pet|dog|cat|fish|parrot|betta|bird|"
    r"plant|robot|car|project|system|device)(?:\s+named|\s+called)\s+(?P<name>[A-Za-z][\w'’\-]*)",
    re.I,
)
_REL_RE = re.compile(
    r"^my\s+(?P<relation>sister|brother|mother|mom|father|dad|friend|partner|wife|"
    r"husband|son|daughter|neighbor|colleague)\s+(?P<name>[A-Z][A-Za-z'’\-]*)"
    r"(?:\s+(?P<rest>.+))?[.!?]$",
    re.I,
)
_MY_REL_DEF_RE = re.compile(
    r"^my\s+(?P<relation>sister|brother|mother|mom|father|dad|friend|partner|wife|"
    r"husband|son|daughter|neighbor|colleague)\s+(?:is\s+)?(?:named|called)\s+"
    r"(?P<name>[A-Z][A-Za-z'’\-]*)",
    re.I,
)
_CORRECTION_RE = re.compile(
    r"^(?P<subject>[A-Za-z][\w'’\-]*)\s+(?:is|are|was|were)\s+not\s+(?P<old>.+?)"
    r"(?:\s*(?:,|;|\bby\b)\s*(?:(?:he|she|it|they)\s+)?(?:'s|is)?\s+)?"
    r"(?P<new>.+?)[.!?]$",
    re.I,
)
_CORRECTION_AGE_RE = re.compile(
    r"^(?P<subject>[A-Za-z][\w'’\-]*)\s+(?:is|are|was|were)\s+not\s+"
    r"(?P<old>\d+\s*(?:year|years|yr|yrs)\s*(?:old)?)"
    r"\s*(?:,|;|\bby\b)\s*(?:(?:he|she|it|they)\s+)?(?:'s|is)?\s+"
    r"(?P<new>.+?)[.!?]$",
    re.I,
)
_INSTEAD_RE = re.compile(
    r"^(?P<subject>[A-Za-z][\w'’\-]*)\s+(?:is|are|was|were|uses|use)\s+"
    r"(?P<old>.+?)\s+instead\s+of\s+(?P<new>.+?)[.!?]$",
    re.I,
)
_DECISION_RE = re.compile(
    r"^i\s+(?:decided|decide|chose|choose|plan(?:ned)?|will|going\s+to)\s+(?P<value>.+?)[.!?]$",
    re.I,
)
_SENSITIVE_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|"
    r"private[_-]?key|client[_-]?secret)\b\s*(?:is|are|was|were|=|:)\s*\S+"
)
_VAGUE_DESCRIPTIONS = {
    "fine",
    "good",
    "okay",
    "ok",
    "nice",
    "great",
    "well",
    "doing well",
    "fine thank you",
}


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _norm(value: str) -> str:
    return " ".join(str(value or "").lower().replace("’", "'").split())


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _norm(value)).strip("_")[:60]


def _content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _state_db_path(cfg: Config) -> str:
    from . import profiles

    return profiles.resolve_state_db(cfg.profile or profiles.DEFAULT_PROFILE, cfg.state_db)


def _readonly_state_db(cfg: Config) -> sqlite3.Connection | None:
    path = _state_db_path(cfg)
    if not path or not os.path.isfile(path):
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def resolve_message_id(
    cfg: Config,
    session_id: str,
    user_message: str,
    *,
    timestamp: float | None = None,
) -> int | None:
    """Resolve a user turn to its state.db message ID without writing state.db."""
    text = (user_message or "").strip()
    if not text:
        return None
    conn = _readonly_state_db(cfg)
    if conn is None:
        return None
    try:
        if timestamp:
            row = conn.execute(
                "SELECT id FROM messages WHERE session_id=? AND role='user' AND content=? "
                "AND timestamp<=? ORDER BY id DESC LIMIT 1",
                (session_id, text, float(timestamp) + 5.0),
            ).fetchone()
            if row:
                return int(row["id"])
        row = conn.execute(
            "SELECT id FROM messages WHERE session_id=? AND role='user' AND content=? "
            "ORDER BY id DESC LIMIT 1",
            (session_id, text),
        ).fetchone()
        if row:
            return int(row["id"])
        # Tolerate trailing/leading whitespace differences in older rows.
        row = conn.execute(
            "SELECT id FROM messages WHERE session_id=? AND role='user' "
            "AND lower(trim(content))=lower(trim(?)) ORDER BY id DESC LIMIT 1",
            (session_id, text),
        ).fetchone()
        return int(row["id"]) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _known_fact_keys(value: str) -> set[str]:
    """Return the likely attribute key for a predicate value."""
    flat = " ".join(str(value or "").lower().replace("’", "'").split())
    if not flat:
        return set()
    keys: set[str] = set()
    if _AGE_RE.search(flat):
        keys.add("age")
    if _SPECIES_RE.match(flat):
        keys.add("species")
    if re.search(r"\b(lives?|located|based)\s+in\b", flat):
        keys.add("location")
    if re.search(r"\b(works?|works? as|employed\s+as)\b", flat):
        keys.add("occupation")
    if re.search(r"\b(uses?|uses?|hardware|runs?\s+on|built\s+with)\b", flat):
        keys.add("hardware")
    if re.search(r"\b\d+\s*(cm|mm|m|km|kg|gb|tb|mb)\b", flat):
        keys.add("specification")
    if re.search(r"\b(20\d\d|19\d\d)\b", flat):
        keys.add("date")
    if re.search(r"\b\d{1,2}:\d{2}\b", flat):
        keys.add("time")
    return keys or {"description"}


def _make_fact(
    subject: str,
    predicate: str,
    value: str,
    *,
    key: str | None = None,
    confidence: float = 0.8,
    correction: bool = False,
    old_value: str | None = None,
    time_dependent: bool = False,
    sensitive: bool = False,
    kind: str = "fact",
    source_msg_id: int = 0,
    source_ts: float | None = None,
    evidence: str = "",
) -> "Fact":
    subject = (subject or "").strip()
    value = (value or "").strip()
    if key is None:
        keys = _known_fact_keys(value)
        # Predicate-specific defaults keep species/age stable across rewording.
        if predicate.lower() in {"is", "are", "was", "were"}:
            if "age" in keys:
                key = "age"
            elif "species" in keys:
                key = "species"
            else:
                key = "description"
        elif predicate.lower() in {"uses", "use"}:
            key = "hardware"
        elif predicate.lower() in {"has", "have", "had"}:
            key = "attribute"
        else:
            key = "description"
    return Fact(
        subject=subject,
        predicate=predicate,
        value=value,
        key=key,
        confidence=max(0.0, min(1.0, float(confidence))),
        correction=correction,
        old_value=old_value,
        time_dependent=bool(time_dependent or bool(_AGE_RE.search(value))),
        sensitive=bool(sensitive),
        kind=kind,
        source_msg_id=int(source_msg_id),
        source_ts=float(source_ts) if source_ts else None,
        evidence=evidence[:500],
    )


@dataclass
class Fact:
    subject: str
    predicate: str
    value: str
    key: str
    confidence: float = 0.8
    correction: bool = False
    old_value: str | None = None
    time_dependent: bool = False
    sensitive: bool = False
    kind: str = "fact"
    source_msg_id: int = 0
    source_ts: float | None = None
    evidence: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_subject(subject: str) -> str:
    text = " ".join(str(subject or "").replace("’", "'").split())
    text = re.sub(r"^(?:my|the|our)\s+", "", text, flags=re.I)
    # "my pet Taurus" / "my project Blue Falcon 830" -> entity name.
    text = re.sub(
        r"^(?:pet|dog|cat|fish|parrot|betta|bird|plant|robot|car|project|system|device)\s+",
        "",
        text,
        flags=re.I,
    )
    text = text.strip(" .,:;")
    return text


def _normalize_value(value: str) -> tuple[str, str]:
    """Normalize a value for comparison/storage; returns (value, key)."""
    text = " ".join(str(value or "").replace("’", "'").split()).strip(" .")
    age = _AGE_RE.search(text)
    if age:
        number = int(age.group(1))
        return f"{number} years" + (" old" if age.group(3) else ""), "age"
    species = _SPECIES_RE.match(_norm(text))
    if species:
        return species.group(1).strip(), "species"
    return text, "description"


def _pronoun_subject(token: str, aliases: dict[str, str]) -> str:
    token = _norm(token)
    return aliases.get(token, token)


def _is_compaction_summary(text: str) -> bool:
    """Return True for Hermes context/compaction summary blocks.

    These are internal rollups/restatements, not user-authored facts. Extracting
    them created description memories containing prompt text and marker lines.
    """
    markers = (
        "[CONTEXT COMPACTION",
        "This is a handoff from a previous context window",
        "⟪HERMES-CONTEXT-COMPRESSION",
        "⟮HERMES-CONTEXT-COMPRESSION",
        "These are the user's actual words and override any paraphrase",
        "## Context Recovery",
        "[STILL IN PROGRESS",
        "compacted message(s)",
        "[PRIOR CONTEXT",
    )
    return any(marker in text for marker in markers)


def extract_facts(
    text: str,
    *,
    message_id: int = 0,
    session_id: str = "",
    timestamp: float | None = None,
    max_facts: int = 3,
) -> list[Fact]:
    """Extract clear durable facts from a user-authored message.

    The extractor is intentionally conservative: no subject, a question, or a
    purely casual sentence produces no fact.  Pronouns are resolved against a
    name introduced earlier in the same message.
    """
    raw = " ".join((text or "").replace("’", "'").split())
    if not raw:
        return []
    if _is_compaction_summary(raw):
        return []
    if _SENSITIVE_RE.search(raw):
        # Do not copy the secret.  The merge layer quarantines a marker and
        # leaves the original in state.db for review.
        return [
            _make_fact(
                "",
                "sensitive",
                "[sensitive]",
                key="sensitive",
                confidence=1.0,
                sensitive=True,
                kind="sensitive",
                source_msg_id=message_id,
                source_ts=timestamp,
                evidence="[sensitive]",
            )
        ]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
    aliases: dict[str, str] = {}
    facts: list[Fact] = []

    def add(fact: Fact) -> None:
        if len(facts) >= max_facts:
            return
        if fact.sensitive:
            facts.append(fact)
            return
        if not fact.subject:
            return
        if fact.subject.lower() in {"i", "me", "my", "it", "this", "that"}:
            # Generic pronouns without a known antecedent are not facts.
            return
        if fact.key == "description" and _norm(fact.value) in _VAGUE_DESCRIPTIONS:
            # Vague health/status words are not durable facts.
            return
        facts.append(fact)

    for sentence in sentences:
        if not sentence or sentence.endswith("?"):
            # Questions are not assertions.  A few imperatives are handled by
            # the decision/preference patterns below.
            continue
        low = _norm(sentence)
        if re.search(r"\b(?:or|either)\b", low) or re.search(
            r"\b(?:maybe|perhaps|possibly|i think|i believe|not sure)\b", low
        ):
            # Ambiguous or hedged statements are not durable facts.
            continue
        corrected = _CORRECTION_AGE_RE.match(sentence) or _CORRECTION_RE.match(sentence)
        if corrected:
            subject = _strip_subject(corrected.group("subject"))
            old = (corrected.group("old") or "").strip()
            new = (corrected.group("new") or "").strip()
            if subject and new:
                value, key = _normalize_value(new)
                old, _ = _normalize_value(old)
                add(
                    _make_fact(
                        subject,
                        "is",
                        value,
                        key=key,
                        confidence=0.9,
                        correction=True,
                        old_value=old,
                        kind="fact",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        instead = _INSTEAD_RE.match(sentence)
        if instead:
            subject = _strip_subject(instead.group("subject"))
            old = (instead.group("old") or "").strip()
            new = (instead.group("new") or "").strip()
            if subject and new:
                add(
                    _make_fact(
                        subject,
                        "is",
                        new,
                        key="description",
                        confidence=0.85,
                        correction=True,
                        old_value=old,
                        kind="fact",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        name_match = _NAME_RE.match(sentence)
        if name_match:
            name = _strip_subject(name_match.group("name"))
            kind = _norm(name_match.group("kind"))
            if name and name not in {"i", "my"}:
                aliases.setdefault("he", name)
                aliases.setdefault("she", name)
                aliases.setdefault("it", name)
                aliases.setdefault("they", name)
                add(
                    _make_fact(
                        name,
                        "is a",
                        kind,
                        key="kind",
                        confidence=0.8,
                        kind="fact",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        rel_def = _MY_REL_DEF_RE.match(sentence)
        if rel_def:
            name = rel_def.group("name")
            relation = _RELATIONS.get(_norm(rel_def.group("relation")), _norm(rel_def.group("relation")))
            aliases.setdefault("he", name)
            aliases.setdefault("she", name)
            aliases.setdefault("it", name)
            add(
                _make_fact(
                    name,
                    "is my",
                    relation,
                    key="relation",
                    confidence=0.9,
                    kind="relationship",
                    source_msg_id=message_id,
                    source_ts=timestamp,
                    evidence=sentence,
                )
            )
            continue

        rel_match = _REL_RE.match(sentence)
        if rel_match:
            name = rel_match.group("name")
            relation = _RELATIONS.get(_norm(rel_match.group("relation")), _norm(rel_match.group("relation")))
            rest = (rel_match.group("rest") or "").strip()
            aliases.setdefault("he", name)
            aliases.setdefault("she", name)
            add(
                _make_fact(
                    name,
                    "is my",
                    relation,
                    key="relation",
                    confidence=0.9,
                    kind="relationship",
                    source_msg_id=message_id,
                    source_ts=timestamp,
                    evidence=sentence,
                )
            )
            if rest:
                # "My sister Ana lives in Lisbon" -> location fact for Ana.
                loc = re.match(r"^(?:lives?|is\s+located|is\s+based)\s+in\s+(?P<value>.+?)$", rest, re.I)
                if loc:
                    add(
                        _make_fact(
                            name,
                            "lives in",
                            loc.group("value"),
                            key="location",
                            confidence=0.85,
                            kind="personal_fact",
                            source_msg_id=message_id,
                            source_ts=timestamp,
                            evidence=sentence,
                        )
                    )
            continue

        pref = _PREF_RE.match(sentence)
        if pref:
            value = (pref.group("value") or "").strip().rstrip(".")
            if value:
                subject = "User" if _norm(pref.group("subject")) in {"i", "my pet", "my dog", "my cat", "my fish", "my parrot", "my betta", "my project", "my setup", "my system"} else _strip_subject(pref.group("subject"))
                add(
                    _make_fact(
                        subject,
                        "prefer",
                        value,
                        key=f"preference:{_slug(value)}",
                        confidence=0.82,
                        kind="preference",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        decision = _DECISION_RE.match(sentence)
        if decision:
            value = (decision.group("value") or "").strip().rstrip(".")
            if value:
                add(
                    _make_fact(
                        "User",
                        "decided",
                        value,
                        key=f"decision:{_slug(value)}",
                        confidence=0.82,
                        kind="decision",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        use = _USE_RE.match(sentence)
        if use:
            subject = _strip_subject(use.group("subject"))
            value = (use.group("value") or "").strip().rstrip(".")
            if subject and value and subject.lower() not in {"i", "my"}:
                add(
                    _make_fact(
                        subject,
                        "uses",
                        value,
                        key="hardware",
                        confidence=0.82,
                        kind="project",
                        source_msg_id=message_id,
                        source_ts=timestamp,
                        evidence=sentence,
                    )
                )
            continue

        attr = _ATTR_RE.match(sentence)
        if attr:
            subject = _strip_subject(attr.group("subject"))
            if subject.lower() in {"he", "she", "it", "they"}:
                subject = _pronoun_subject(subject, aliases)
            predicate = attr.group("pred")
            value = (attr.group("value") or "").strip().rstrip(".")
            if not subject or subject.lower() in {"i", "me", "my"}:
                continue
            # Normalize common age phrasing and species articles.
            age = _AGE_RE.search(value)
            if age:
                number = int(age.group(1))
                value = f"{number} years" + (" old" if age.group(3) else "")
                key = "age"
            else:
                key = None
                species = _SPECIES_RE.match(_norm(value))
                if species:
                    value = species.group(1).strip()
                    key = "species"
            add(
                _make_fact(
                    subject,
                    predicate,
                    value,
                    key=key,
                    confidence=0.88 if subject not in {"he", "she", "it", "they"} else 0.8,
                    time_dependent=bool(age),
                    kind="fact",
                    source_msg_id=message_id,
                    source_ts=timestamp,
                    evidence=sentence,
                )
            )
            continue

    # De-duplicate identical facts while preserving order.
    seen: set[tuple[str, str, str, bool]] = set()
    out: list[Fact] = []
    for fact in facts:
        marker = (_norm(fact.subject), _norm(fact.predicate), _norm(fact.value), bool(fact.correction))
        if marker in seen:
            continue
        seen.add(marker)
        out.append(fact)
    return out[:max_facts]


def _message_metadata_columns(conn: sqlite3.Connection) -> set[str]:
    """Return the message metadata columns this schema actually has."""
    try:
        return {str(row["name"]) for row in conn.execute("PRAGMA table_info(messages)")}
    except sqlite3.Error:
        return set()


def _select_message_payload(conn: sqlite3.Connection) -> str:
    """Select content/timestamp plus available compression metadata.

    Production Hermes carries ``_compressed_summary``/``compacted`` on the
    message row.  When those columns are absent (older or synthetic schemas)
    the text marker in extraction stays the fallback; metadata is used
    wherever the database provides it.
    """
    columns = _message_metadata_columns(conn)
    selected = ["content", "timestamp"]
    for column in ("_compressed_summary", "compacted"):
        if column in columns:
            selected.append(column)
    return ", ".join(selected)


def _is_superseded_or_compression(row: sqlite3.Row | dict) -> bool | None:
    """True for a compaction/superseded row, None when metadata is absent.

    ``_compressed_summary`` marks the generated summary itself; ``compacted``
    marks a message folded into that summary.  Either is not an authored fact.
    """
    keys = set(row.keys())
    if "_compressed_summary" not in keys and "compacted" not in keys:
        return None
    if "_compressed_summary" in keys and int(row["_compressed_summary"] or 0):
        return True
    if "compacted" in keys and int(row["compacted"] or 0):
        return True
    return False


def _job_payload(job: dict[str, Any], cfg: Config) -> tuple[str, int, float | None, bool | None]:
    """Read the user message and its metadata from state.db by message ID."""
    message_id = int(job.get("message_id") or 0)
    if message_id <= 0:
        return "", 0, None, None
    conn = _readonly_state_db(cfg)
    if conn is None:
        return "", message_id, None, None
    try:
        row = conn.execute(
            f"SELECT {_select_message_payload(conn)} FROM messages "
            "WHERE id=? AND role='user' LIMIT 1",
            (message_id,),
        ).fetchone()
        if row is None:
            return "", message_id, None, None
        return (
            str(row["content"] or ""),
            message_id,
            row["timestamp"],
            _is_superseded_or_compression(row),
        )
    finally:
        conn.close()


def _resource_deferred(cfg: Config) -> bool:
    """Conservative Pi 4 gate: defer, never permanently skip."""
    perf = cfg.performance or {}
    try:
        mem_total = mem_available = 0
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key == "MemTotal":
                    mem_total = int(rest.split()[0])
                elif key == "MemAvailable":
                    mem_available = int(rest.split()[0])
        used_pct = 100.0 * (mem_total - mem_available) / mem_total if mem_total else 0.0
        load1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
        max_mem = float(perf.get("max_memory_pct", 75))
        max_load = float(perf.get("max_loadavg", 1.5))
        return used_pct >= max_mem or load1 >= max_load
    except (OSError, ValueError, ZeroDivisionError):
        return False


def enqueue_turn(
    cfg: Config,
    *,
    session_id: str,
    user_message: str,
    message_id: int | None = None,
    timestamp: float | None = None,
    source: str = "chat",
) -> dict[str, Any]:
    """Persist a user turn for background extraction.

    The ledger stores the message ID and a content hash, not the message body.
    If the ID cannot be resolved, the caller can retry from a state.db recovery
    scan; returning ``unresolved`` is explicit rather than silently dropping the
    turn.
    """
    session_id = str(session_id or "")
    text = (user_message or "").strip()
    if not session_id or not text:
        return {"ok": False, "error": "session_id and user_message are required"}
    resolved = int(message_id) if message_id is not None else resolve_message_id(cfg, session_id, text, timestamp=timestamp)
    if resolved is None or resolved <= 0:
        return {"ok": False, "error": "unresolved message_id", "message_id": None}
    content_hash = _content_hash(text)
    dedupe = f"msg:{resolved}:{content_hash[:16]}"
    try:
        with Ledger(cfg.ledger_path) as ledger:
            result = ledger.enqueue_extraction(
                message_id=resolved,
                session_id=session_id,
                content_hash=content_hash,
                dedupe_key=dedupe,
                user_message="",  # intentionally empty: state.db is the source
                message_ts=float(timestamp) if timestamp else None,
                source=source,
            )
        job = result.get("job") or {}
        log.info("extraction queued message=%s session=%s dedup=%s", resolved, session_id, result.get("deduplicated"))
        return {"ok": True, **result, "message_id": resolved, "dedupe_key": dedupe}
    except Exception as exc:  # noqa: BLE001 - enqueue must not break the turn
        log.warning("extraction enqueue failed: %s", exc)
        return {"ok": False, "error": str(exc), "message_id": resolved}


def ensure_initialized(cfg: Config) -> None:
    """Create the extraction meta marker on first use.

    Old sessions predate automatic extraction and are intentionally skipped by
    recovery_scan; this prevents a restart from dumping months of history into
    structured memory.
    """
    with Ledger(cfg.ledger_path) as ledger:
        if ledger.get_meta("initialized_at") is None:
            ledger.set_meta("initialized_at", repr(time.time()))


def recovery_scan(cfg: Config, *, limit: int = 200) -> dict[str, Any]:
    """Enqueue unprocessed user messages from state.db.

    This is the restart/interruption sweep.  It is read-only with respect to
    state.db and idempotent through the ledger dedupe key.  Messages older than
    the plugin initialization marker, and messages at or before a session's
    checkpoint, are not re-extracted.
    """
    conn = _readonly_state_db(cfg)
    if conn is None:
        return {"ok": False, "error": "state.db not available", "queued": 0}
    queued = 0
    skipped = 0
    try:
        ensure_initialized(cfg)
        with Ledger(cfg.ledger_path) as ledger:
            acfg = cfg.automatic_extraction or {}
            ledger.reclaim_stale_extraction_jobs(
                time.time(),
                float(acfg.get("job_lease_seconds", 120)),
                int(acfg.get("max_attempts", 5)),
            )
            initialized = ledger.get_meta("initialized_at")
            initialized_at = float(initialized) if initialized else 0.0
            lconn = ledger.connect()
            try:
                job_ids = {int(row[0]) for row in lconn.execute("SELECT message_id FROM extraction_jobs")}
                checkpoints = {
                    str(row[0]): int(row[1])
                    for row in lconn.execute("SELECT session_id, last_message_id FROM extraction_checkpoints")
                }
            finally:
                lconn.close()
        payload_columns = _select_message_payload(conn)
        rows = conn.execute(
            f"SELECT m.id, m.session_id, {payload_columns} "
            "FROM messages m "
            "WHERE m.role='user' "
            "AND (? = 0 OR (m.timestamp IS NOT NULL AND m.timestamp >= ?)) "
            "ORDER BY m.id ASC LIMIT ?",
            (initialized_at, initialized_at, int(limit)),
        ).fetchall()
        for row in rows:
            message_id = int(row["id"])
            if _is_superseded_or_compression(row) is True:
                # Compaction metadata wins over any text markers.
                skipped += 1
                continue
            if message_id in job_ids:
                continue
            session_id = str(row["session_id"] or "")
            last = checkpoints.get(session_id)
            if last is not None and message_id <= last:
                continue
            result = enqueue_turn(
                cfg,
                session_id=session_id,
                user_message=str(row["content"] or ""),
                message_id=message_id,
                timestamp=float(row["timestamp"] or 0) or None,
                source="recovery",
            )
            if result.get("ok"):
                queued += 1
        return {
            "ok": True,
            "queued": queued,
            "scanned": len(rows),
            "skipped": skipped,
        }
    finally:
        conn.close()


def _process_job(cfg: Config, job: dict[str, Any]) -> dict[str, Any]:
    text, message_id, timestamp, superseded = _job_payload(job, cfg)
    if not text or message_id <= 0:
        return {
            "job_id": int(job["id"]),
            "status": "failed",
            "error": "source message unavailable in state.db",
            "results": [],
        }
    if superseded is True:
        # The row is a generated compaction summary or a folded-old copy.
        # Record the skip in the job result so the checkpoint advances and the
        # text marker below is never the only evidence.
        return {
            "job_id": int(job["id"]),
            "status": "ok",
            "message_id": int(message_id),
            "results": [],
            "skipped": "compressed_summary_or_superseded",
        }
    facts = extract_facts(
        text,
        message_id=int(message_id),
        session_id=str(job.get("session_id") or ""),
        timestamp=timestamp,
        max_facts=int((cfg.automatic_extraction or {}).get("max_facts_per_turn", 3)),
    )
    results: list[dict[str, Any]] = []
    # Imported lazily to avoid a module-level cycle during startup.
    from .merge import merge_fact

    for fact in facts:
        outcome = merge_fact(cfg, fact, worker="extraction")
        results.append(
            {
                "message_id": int(message_id),
                "subject": fact.subject,
                "predicate": fact.predicate,
                "value": "[sensitive]" if fact.sensitive else fact.value,
                "fact_key": fact.key,
                "confidence": fact.confidence,
                "action": outcome.get("action", "skipped"),
                "memory_id": outcome.get("memory_id", ""),
                "status": outcome.get("status", "skipped"),
                "detail": {**fact.as_dict(), "evidence": scrub(fact.evidence)},
            }
        )
    return {"job_id": int(job["id"]), "status": "ok", "message_id": int(message_id), "results": results}


def process_one(cfg: Config, worker_name: str = "extraction-worker") -> dict[str, Any]:
    """Claim and process one pending job.  Returns a status dict."""
    try:
        with Ledger(cfg.ledger_path) as ledger:
            job = ledger.next_extraction_job(
                worker_name,
                profile=str(getattr(cfg, "profile", "") or profiles.DEFAULT_PROFILE),
            )
            if job is None:
                return {"ok": True, "status": "idle"}
            if _resource_deferred(cfg):
                # Return the job to pending with a delay; do not mark it failed.
                ledger.finish_extraction_job(int(job["id"]), status="pending", error="resource pressure")
                # finish_* writes status pending but keeps attempts; reset explicitly.
                with Ledger(cfg.ledger_path) as l2:
                    l2.connect().execute(
                        "UPDATE extraction_jobs SET run_after=?, updated_at=? WHERE id=?",
                        (time.time() + float(cfg.automatic_extraction.get("defer_grace_seconds", 60)), time.time(), int(job["id"])),
                    )
                    l2.connect().commit()
                return {"ok": True, "status": "deferred", "job_id": int(job["id"])}
            outcome = _process_job(cfg, job)
            results = outcome.get("results") or []
            if outcome.get("status") == "failed":
                attempts = int(job.get("attempts") or 0) + 1
                status = "failed" if attempts >= int(cfg.automatic_extraction.get("max_attempts", 5)) else "pending"
                with Ledger(cfg.ledger_path) as ledger:
                    ledger.finish_extraction_job(
                        int(job["id"]),
                        status=status,
                        error=str(outcome.get("error") or "")[:1000],
                    )
                    if status == "pending":
                        ledger.connect().execute(
                            "UPDATE extraction_jobs SET attempts=?, run_after=? WHERE id=?",
                            (attempts, time.time() + 30, int(job["id"])),
                        )
                        ledger.connect().commit()
                return {"ok": True, "status": status, "job_id": int(job["id"]), "error": outcome.get("error")}
            with Ledger(cfg.ledger_path) as ledger:
                ledger.finish_extraction_job(int(job["id"]), status="done", result=results)
                ledger.set_extraction_checkpoint(
                    str(job.get("session_id") or ""),
                    int(job.get("message_id") or 0),
                    float(job.get("message_ts") or 0),
                )
        return {"ok": True, "status": "done", "job_id": int(job["id"]), "results": results}
    except Exception as exc:  # noqa: BLE001 - worker must not die
        log.exception("extraction job failed")
        try:
            with Ledger(cfg.ledger_path) as ledger:
                ledger.finish_extraction_job(int(job.get("id") or 0), status="failed", error=str(exc)[:1000])
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "status": "error", "error": str(exc)}


def worker_loop(cfg: Config, stop: threading.Event | None = None) -> None:
    stop = stop or _STOP
    poll = max(0.5, float(cfg.automatic_extraction.get("poll_seconds", 2.0)))
    last_recovery = 0.0
    while not stop.is_set():
        try:
            now = time.time()
            # Recovery is cheap-ish but should not run on every poll; the hot
            # path enqueues directly, and restarts run an explicit sweep.
            if now - last_recovery >= 30.0:
                recovery_scan(cfg, limit=100)
                last_recovery = now
            process_one(cfg)
        except Exception:  # noqa: BLE001 - never let the bounded worker die
            log.exception("extraction worker iteration failed")
        stop.wait(poll)


def start_worker(cfg: Config) -> bool:
    global _WORKER
    with _WORKER_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return True
        if not (cfg.automatic_extraction or {}).get("worker_enabled", True):
            return False
        ensure_initialized(cfg)
        _STOP.clear()
        _WORKER = threading.Thread(target=worker_loop, args=(cfg, _STOP), name="memory-center-extraction", daemon=True)
        _WORKER.start()
        return True


def stop_worker(timeout: float = 2.0) -> None:
    global _WORKER
    _STOP.set()
    if _WORKER is not None:
        _WORKER.join(timeout=timeout)
    _WORKER = None


def stats(cfg: Config) -> dict[str, Any]:
    try:
        with Ledger(cfg.ledger_path) as ledger:
            conn = ledger.connect()
            counts = {
                row[0]: int(row[1])
                for row in conn.execute(
                    "SELECT status, COUNT(*) FROM extraction_jobs GROUP BY status"
                )
            }
            return {
                "ok": True,
                "counts": counts,
                "pending": int(conn.execute("SELECT COUNT(*) FROM extraction_jobs WHERE status='pending'").fetchone()[0]),
                "checkpoints": int(conn.execute("SELECT COUNT(*) FROM extraction_checkpoints").fetchone()[0]),
                "results": int(conn.execute("SELECT COUNT(*) FROM extraction_results").fetchone()[0]),
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}