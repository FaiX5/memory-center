"""Unified memory retrieval for the memory_center plugin.

Sources (automatic only unless a caller opts in):
  native   MEMORY.md / USER.md entries, split on the "§" separator.
  vault    Obsidian memory/**/*.md notes, parsed from disk. The vault is the
           authoritative structured long-term store, so the vault body always
           wins over a cached RAG row.
  projects projects.sqlite3 projects/milestones/decisions.

Local RAG is used for two things only: freshness checks (a cached row whose
content_hash differs from the current vault note is stale and never injected)
and optional dense fusion when a configured embedder is available (Megamind
over HTTP by default, or the local LiteRT model). It is never a second
authoritative copy of a note.

The retriever is fail-open and dependency-free (stdlib only) so it runs in the
agent process, which may not have numpy or the LiteRT runtime. Optional dense
retrieval is a separate, opt-in fallback: it loads the configured embedder
lazily, enforces memory/CPU limits, and is disabled unless configured.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from .config import _expand_path

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "than", "so", "because",
    "is", "are", "was", "were", "be", "been", "being", "am", "do", "does", "did",
    "have", "has", "had", "will", "would", "could", "should", "may", "might",
    "must", "can", "shall", "to", "of", "in", "on", "at", "by", "for", "with",
    "from", "as", "about", "into", "through", "during", "before", "after",
    "this", "that", "these", "those", "it", "its", "we", "you", "they", "them",
    "i", "my", "your", "our", "us", "me", "he", "she", "him", "her",
    "what", "which", "who", "whom", "when", "where", "why", "how",
    "please", "tell", "show", "give", "find", "search", "recall", "remember",
    "there", "here", "all", "any", "some", "more", "most", "less", "few",
    "much", "many", "now", "today", "yes", "no", "not", "also", "just",
}

# Applied only on a second pass when the first pass scores too low, so clear
# queries are not diluted with synonyms.
SYNONYMS: dict[str, str] = {
    "codename": "name named project",
    "called": "named name project",
    "reply": "response answer communicate wording concise english direct",
    "project": "project experiment codename initiative",
    "experiment": "experiment project codename",
    "pi": "raspberry pi computer",
    "camera": "usb camera vision",
    "memory": "memory recall retrieval",
    "memories": "memory recall retrieval",
    "rag": "retrieval augmented generation index search",
    "obsidian": "vault notes markdown",
    "vault": "vault notes markdown",
    "streaming": "mjpeg video stream",
    "stream": "mjpeg video stream",
    "progress": "progress status milestone update",
    "decision": "decision rationale choice",
    "decisions": "decision rationale choice",
    "todo": "task milestone checklist",
    "tasks": "task milestone checklist",
    "fix": "repair bug issue",
    "bug": "fix repair issue",
}

EXCLUDE_GLOBS_DEFAULT = (
    "**/Sessions/**",
    "**/_backup_stubs/**",
    "**/_memory_center/**",
    "**/quarantine/**",
    "**/.obsidian/**",
    "**/request_dump*",
    "**/transcripts/**",
    "**/stubs/**",
)

TYPE_WEIGHTS = {
    "preference": 1.0,
    "identity": 1.0,
    "decision": 1.0,
    "project": 0.95,
    "fact": 0.85,
    "milestone": 0.8,
    "task": 0.75,
    "note": 0.7,
}

HALFLIFE_DAYS = {
    "preference": 365,
    "identity": 365,
    "decision": 365,
    "project": 365,
    "fact": 180,
    "milestone": 180,
    "task": 90,
    "note": 180,
}

# Phrase bonuses: multi-word cues that usually indicate a specific memory.
PHRASE_BONUS = (
    "blue falcon",
    "raspberry pi",
    "mjpeg",
    "native memory",
    "obsidian",
)

# Optional dense fallback. Disabled by default: lexical search stays the normal
# path, and semantic results are used only when lexical relevance is below the
# configured floor. The engine is a process-wide singleton so repeated lookups
# reuse the loaded EmbeddingGemma model rather than reloading it.
_SEMANTIC_LOCK = threading.Lock()
_SEMANTIC_ENGINE: Any = None
_SEMANTIC_ENGINE_ERROR = ""
_SEMANTIC_ENGINE_NAME = ""


def _now() -> float:
    return time.time()


def _iso(ts: Any) -> str:
    """Format a epoch/ISO value as UTC ISO-8601 for logs and the prompt."""
    if ts is None or ts == "":
        return ""
    try:
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = str(ts).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return str(ts)


def _parse_ts(value: Any, default: float | None = None) -> float:
    if value is None or value == "":
        return default if default is not None else 0.0
    try:
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return default if default is not None else 0.0


def tokenize(text: str) -> list[str]:
    if not text:
        return []
    low = text.lower()
    # Keep digits and hyphenated identifiers (830, mjpeg, local-rag).
    tokens = re.findall(r"[a-z0-9][a-z0-9+_.-]*", low)
    out: list[str] = []
    for tok in tokens:
        tok = tok.strip(".-_+")
        if not tok:
            continue
        if tok in STOPWORDS:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        out.append(tok)
    return out


def _content_hash(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm(text: str) -> str:
    return " ".join((text or "").split()).lower()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


# ---------------------------------------------------------------------------
# front matter / note parsing
# ---------------------------------------------------------------------------

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse the simple ``---`` front matter used by memory notes.

    Returns (meta, body). Handles scalars, quoted strings, inline lists and
    ``- item`` blocks. Unknown/nested structures are left as raw strings.
    """
    meta: dict[str, Any] = {}
    if not text.startswith("---"):
        return meta, text
    end = text.find("\n---", 3)
    if end < 0:
        return meta, text
    block = text[3:end]
    body = text[end + 4:]
    lines = block.splitlines()
    current_list: str | None = None
    for raw in lines:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") or line.startswith("- "):
            if current_list:
                item = line.strip()[2:].strip()
                if len(item) >= 2 and item[0] == item[-1] and item[0] in "\"'":
                    item = item[1:-1]
                meta.setdefault(current_list, [])
                if isinstance(meta[current_list], list):
                    meta[current_list].append(item)
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        current_list = key
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [p.strip().strip("\"'") for p in value[1:-1].split(",") if p.strip()]
        elif value == "":
            meta[key] = []
        elif value.startswith("\"") and value.endswith("\"") and len(value) >= 2:
            meta[key] = value[1:-1]
        elif value.startswith("'") and value.endswith("'") and len(value) >= 2:
            meta[key] = value[1:-1]
        elif value.lower() in ("true", "false"):
            meta[key] = value.lower() == "true"
        elif value.lower() in ("null", "~"):
            meta[key] = None
        else:
            meta[key] = value
    return meta, body.lstrip("\n")


@dataclass
class Candidate:
    source: str
    id: str
    path: str = ""
    title: str = ""
    kind: str = "note"
    status: str = "active"
    trust: str = "active"
    authority: float = 0.98
    created_at: float = 0.0
    updated_at: float = 0.0
    content_hash: str = ""
    confidence: float = 1.0
    project: str = ""
    native_entry: str = ""
    tags: list[str] = field(default_factory=list)
    body: str = ""
    text: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    tokens: list[str] = field(default_factory=list)
    vec: dict[str, float] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    # filled at score time
    score: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    method: str = "lexical+metadata"
    rag_stale: bool = False
    rag_id: str = ""
    index_mode: str = "disk"

    @property
    def dedupe_key(self) -> str:
        if self.content_hash:
            return self.content_hash
        blob = (self.title + "\n" + self.body)[:400]
        return _content_hash(blob)


# ---------------------------------------------------------------------------
# lexical index (BM25 + TF-IDF cosine)
# ---------------------------------------------------------------------------

class LexIndex:
    def __init__(self, docs: Sequence[Candidate]) -> None:
        self.docs = list(docs)
        self.tok_docs: list[list[str]] = [d.tokens for d in self.docs]
        self.df: dict[str, int] = {}
        for toks in self.tok_docs:
            for tok in set(toks):
                self.df[tok] = self.df.get(tok, 0) + 1
        n = max(1, len(self.docs))
        self.idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in self.df.items()}
        self.avgdl = sum(len(t) for t in self.tok_docs) / max(1, len(self.tok_docs))
        # TF-IDF vectors, l2-normalised per document.
        self.vec: list[dict[str, float]] = []
        for toks in self.tok_docs:
            tf: dict[str, float] = {}
            for t in toks:
                tf[t] = tf.get(t, 0.0) + 1.0
        for d, toks in zip(self.docs, self.tok_docs):
            tf: dict[str, float] = {}
            for t in toks:
                tf[t] = tf.get(t, 0.0) + 1.0
            vec = {t: (1.0 + math.log(c)) * self.idf.get(t, 1.0) for t, c in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            d.vec = {t: v / norm for t, v in vec.items()}
            self.vec.append(d.vec)

    def bm25(self, query: Sequence[str], doc_tokens: Sequence[str], k1: float = 1.2, b: float = 0.75) -> float:
        if not query or not doc_tokens:
            return 0.0
        dl = len(doc_tokens)
        tf: dict[str, float] = {}
        for t in doc_tokens:
            tf[t] = tf.get(t, 0.0) + 1.0
        total = 0.0
        for t in query:
            f = tf.get(t, 0.0)
            if not f:
                continue
            idf = self.idf.get(t, 1.0)
            total += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / max(1.0, self.avgdl)))
        return total

    def tfidf_cos(self, query_vec: dict[str, float], doc_vec: dict[str, float]) -> float:
        if not query_vec or not doc_vec:
            return 0.0
        if len(query_vec) > len(doc_vec):
            small, big = doc_vec, query_vec
        else:
            small, big = query_vec, doc_vec
        return sum(v * big.get(t, 0.0) for t, v in small.items())


def _query_vector(query: str, lex: LexIndex) -> dict[str, float]:
    toks = tokenize(query)
    vec: dict[str, float] = {}
    for t in toks:
        vec[t] = 1.0 + math.log(toks.count(t))
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {t: v / norm for t, v in vec.items()}


# ---------------------------------------------------------------------------
# source loaders
# ---------------------------------------------------------------------------

def _load_native(native_dir: str) -> list[Candidate]:
    out: list[Candidate] = []
    if not native_dir or not os.path.isdir(native_dir):
        return out
    for name in ("USER.md", "MEMORY.md"):
        path = os.path.join(native_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            raw = _read_text(path)
        except OSError:
            continue
        mtime = os.path.getmtime(path)
        # Entries are separated by a line containing only the section sign.
        chunks = re.split(r"^\s*§\s*$", raw, flags=re.M)
        for idx, chunk in enumerate(chunks, 1):
            text = chunk.strip()
            if not text:
                continue
            # A leading "§" can survive when the separator had trailing text.
            text = re.sub(r"^§\s*", "", text).strip()
            if not text:
                continue
            # Infer a stable type; native MEMORY/USER entries are facts unless
            # they clearly state a standing preference.
            low = text.lower()
            kind = "preference"
            if not any(
                w in low for w in ("prefer", "always", "never", "only when", "reply", "language", "voice", "communication", "concise", "english")
            ):
                kind = "fact"
            conf = 1.0
            if kind == "fact":
                conf = 0.9
            out.append(
                Candidate(
                    source=f"native:{name}:{idx}",
                    id=f"native:{name}:{idx}",
                    native_entry=str(idx),
                    path=path,
                    title=text[:120].replace("\n", " "),
                    kind=kind,
                    status="active",
                    trust="active",
                    authority=1.0,
                    created_at=mtime,
                    updated_at=mtime,  # file mtime; entries are undated in native files
                    content_hash=_content_hash(text),
                    confidence=conf,
                    body=text,
                    text=text,
                    tokens=tokenize(text),
                    meta={"native_file": name, "native_entry": idx},
                    index_mode="native",
                )
            )
    return out


def _load_archive_transcripts(vault_root: str) -> list[Candidate]:
    """Load explicit transcripts: Sessions, Archive/** and **/transcripts/**."""
    roots: list[str] = []
    for name in ("Sessions", "Archive"):
        path = os.path.join(vault_root, name)
        if os.path.isdir(path):
            roots.append(path)
    if os.path.isdir(vault_root):
        for dirpath, dirnames, _filenames in os.walk(vault_root):
            dirnames[:] = [
                d for d in dirnames
                if d not in {".obsidian", "_memory_center", "_backup_stubs", "quarantine"}
            ]
            if os.path.basename(dirpath) in {"Archive", "transcripts"} and dirpath not in roots:
                roots.append(dirpath)
    out: list[Candidate] = []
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
                seen.add(rel)
                meta, body = parse_frontmatter(text)
                stem = os.path.splitext(os.path.basename(path))[0]
                vault_id = f"transcript:{rel}"
                out.append(
                    Candidate(
                        source=f"transcript:{rel}",
                        id=vault_id,
                        path=path,
                        title=str(meta.get("title") or stem),
                        kind="transcript",
                        status="active",
                        trust="archive",
                        authority=0.6,
                        created_at=_parse_ts(meta.get("created_at"), os.path.getmtime(path)),
                        updated_at=_parse_ts(meta.get("updated_at"), os.path.getmtime(path)),
                        content_hash=_content_hash(text),
                        confidence=0.6,
                        body=body.strip()[:4000],
                        tokens=tokenize(body[:20000]),
                        meta={"transcript": True, "historical": True},
                        index_mode="explicit_transcript",
                    )
                )
    return out


def _load_vault(vault_root: str, memory_dir: str, include_proposed: bool, include_archived: bool) -> list[Candidate]:
    root = os.path.join(vault_root, memory_dir) if memory_dir else vault_root
    out: list[Candidate] = []
    if not os.path.isdir(root):
        return out
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(".md"):
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) > 2_000_000:
                    continue
                text = _read_text(path)
            except OSError:
                continue
            meta, body = parse_frontmatter(text)
            status = str(meta.get("status") or "active")
            if status == "proposed" and not include_proposed:
                continue
            if status in ("archived", "superseded", "rejected") and not include_archived:
                continue
            if str(meta.get("trust") or "active") in ("quarantined", "rejected"):
                continue
            note_id = str(meta.get("id") or os.path.splitext(os.path.basename(path))[0])
            updated = _parse_ts(meta.get("updated_at") or meta.get("created_at"), os.path.getmtime(path))
            created = _parse_ts(meta.get("created_at"), updated)
            body_text = body.strip()
            # A vault note may be a mirror of a native entry; keep the marker
            # out of the injected body but retain it as provenance.
            native_marker = re.match(r"^Native source:.*?\n\n", body_text, flags=re.S)
            provenance_note = ""
            if native_marker:
                provenance_note = body_text[: native_marker.end()].strip()
                body_text = body_text[native_marker.end():].strip()
            out.append(
                Candidate(
                    source=f"vault:{os.path.relpath(path, vault_root)}",
                    id=str(meta.get("id") or os.path.splitext(os.path.basename(path))[0]),
                    path=path,
                    title=str(meta.get("title") or body_text[:120].replace("\n", " ")),
                    kind=str(meta.get("type") or "note"),
                    status=status,
                    trust=str(meta.get("trust") or "active"),
                    authority=0.98,
                    created_at=created,
                    updated_at=updated,
                    content_hash=str(meta.get("content_hash") or _content_hash(text)),
                    confidence=float(meta.get("confidence") or 1.0),
                    project=str(meta.get("project") or ""),
                    native_entry=str(meta.get("native_entry") or ""),
                    tags=[str(t) for t in (meta.get("tags") or []) if isinstance(t, str)],
                    body=body_text,
                    text=text,
                    tokens=tokenize(body_text + " " + str(meta.get("title") or "")),
                    meta=meta,
                    index_mode="disk",
                    rag_stale=False,
                )
            )
            if provenance_note:
                out[-1].meta["_native_marker"] = provenance_note
    return out


def _load_projects(projects_db: str) -> list[Candidate]:
    if not projects_db or not os.path.isfile(projects_db):
        return []
    out: list[Candidate] = []
    try:
        conn = sqlite3.connect(f"file:{projects_db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        projects = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM projects")}
        for p in projects.values():
            out.append(
                Candidate(
                    source=f"projects:{p['id']}",
                    id=p["id"],
                    title=p.get("name") or "",
                    kind="project",
                    status=p.get("status") or "active",
                    trust="active",
                    authority=0.95,
                    created_at=float(p.get("created_at") or 0),
                    updated_at=float(p.get("updated_at") or 0),
                    content_hash=_content_hash(f"{p['id']}:{p.get('summary','')}"),
                    confidence=1.0,
                    project=p["id"],
                    body=f"{p.get('name','')}\n\n{p.get('summary','')}".strip(),
                    tokens=tokenize(f"{p.get('name','')} {p.get('summary','')}"),
                    meta={"project_id": p["id"], "summary": p.get("summary", "")},
                    index_mode="sqlite",
                )
            )
        for table, kind, text_col, due_col in (
            ("milestones", "milestone", "title", "due"),
            ("decisions", "decision", "text", ""),
        ):
            try:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            except sqlite3.Error:
                continue
            for r in rows:
                item = dict(r)
                pid = item.get("project_id") or ""
                proj = projects.get(pid, {})
                if table == "milestones":
                    text = f"{item.get('title','')} (due {item.get('due','')})" if item.get("due") else str(item.get("title",""))
                else:
                    text = str(item.get("text",""))
                    if item.get("rationale"):
                        text += f"\n\nRationale: {item['rationale']}"
                out.append(
                    Candidate(
                        source=f"projects:{pid}:{table}:{item.get('id','')}",
                        id=str(item.get("id","")),
                        title=str(item.get("title") or item.get("text") or "")[:160],
                        kind=kind,
                        status="active",
                        trust="active",
                        authority=0.95,
                        created_at=float(item.get("created_at") or 0),
                        updated_at=float(item.get("updated_at") or item.get("created_at") or 0),
                        content_hash=_content_hash(f"{item.get('id')}:{text}"),
                        confidence=1.0,
                        project=pid,
                        body=text.strip(),
                        tokens=tokenize(text),
                        meta={"project_id": pid, "project_name": proj.get("name", ""), "table": table},
                        index_mode="sqlite",
                    )
                )
        conn.close()
    except sqlite3.Error:
        return out
    return out


def _load_rag_index(local_rag_db: str, namespace: str) -> dict[str, dict[str, Any]]:
    if not local_rag_db or not os.path.isfile(local_rag_db):
        return {}
    try:
        conn = sqlite3.connect(f"file:{local_rag_db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        # Older local-rag schemas may not carry every metadata column. Read
        # what exists and fill the rest with neutral values so the unified
        # retriever still works on a partially populated cache.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)")}
        select = ["id", "source", "text"]
        select.append("content_hash" if "content_hash" in cols else "'' AS content_hash")
        select.append("created_at" if "created_at" in cols else "'' AS created_at")
        select.append("project" if "project" in cols else "'' AS project")
        select.append("confidence" if "confidence" in cols else "0 AS confidence")
        rows = conn.execute(
            "SELECT " + ", ".join(select) + " FROM memories WHERE namespace=?",
            (namespace,),
        ).fetchall()
        conn.close()
        return {str(r["id"]): dict(r) for r in rows}
    except sqlite3.Error:
        return {}


# ---------------------------------------------------------------------------
# optional dense fallback (lexical first)
# ---------------------------------------------------------------------------

_SEMANTIC_MODEL_DIR_DEFAULT = "@hermes@/models/embeddinggemma-litert"


def _semantic_setting(cfg: Any, override: bool | None) -> tuple[bool, dict[str, Any]]:
    """Resolve the lexical-first dense fallback configuration."""
    pre = getattr(cfg, "pre_llm", {}) or {}
    raw = pre.get("semantic_fallback") or {}
    if override is not None:
        enabled = bool(override)
    else:
        enabled = bool(raw.get("enabled", False))
    return enabled, {
        "min_lexical_score": float(raw.get("min_lexical_score", 0.26)),
        "min_semantic_score": float(raw.get("min_semantic_score", 0.40)),
        "max_results": max(1, int(raw.get("max_results", 3))),
        "timeout_ms": max(500, int(raw.get("timeout_ms", 2500))),
        "max_memory_mb": max(128, int(raw.get("max_memory_mb", 1536))),
        "max_memory_pct": max(1.0, float(raw.get("max_memory_pct", 85.0))),
        "max_query_chars": max(1, int(raw.get("max_query_chars", 1000))),
        "max_threads": max(1, int(raw.get("max_threads", 2))),
        "max_loadavg": max(0.1, float(raw.get("max_loadavg", 1.5))),
    }


def _proc_meminfo_mb() -> tuple[float | None, float | None]:
    """Return (total_mb, available_mb) from /proc/meminfo, or (None, None)."""
    total = available = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key == "MemTotal":
                    total = float(rest.split()[0]) / 1024.0
                elif key == "MemAvailable":
                    available = float(rest.split()[0]) / 1024.0
    except (OSError, ValueError, IndexError):
        return None, None
    return total, available


def _proc_rss_mb() -> float | None:
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return float(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        return None
    return None


def _semantic_resources_ok(settings: dict[str, Any]) -> tuple[bool, str]:
    """Refuse to load/use the dense model when resources are outside limits."""
    load1 = os.getloadavg()[0]
    if load1 > settings["max_loadavg"]:
        return False, "semantic_resources_high_load"
    total, available = _proc_meminfo_mb()
    rss = _proc_rss_mb()
    if rss is not None and rss > settings["max_memory_mb"]:
        return False, "semantic_resources_memory_limit"
    if total is not None and rss is not None:
        used_pct = 100.0 * rss / max(1.0, total)
        if used_pct > settings["max_memory_pct"]:
            return False, "semantic_resources_memory_pct"
    if available is not None and available < settings["max_memory_mb"]:
        return False, "semantic_resources_low_available_memory"
    return True, ""


def _semantic_engine(cfg: Any, settings: dict[str, Any]):
    """Load the configured dense embedder once per process."""
    global _SEMANTIC_ENGINE, _SEMANTIC_ENGINE_ERROR, _SEMANTIC_ENGINE_NAME
    with _SEMANTIC_LOCK:
        if _SEMANTIC_ENGINE is not None:
            return _SEMANTIC_ENGINE, ""
        if _SEMANTIC_ENGINE_ERROR:
            return None, _SEMANTIC_ENGINE_ERROR
        try:
            pre = getattr(cfg, "pre_llm", {}) or {}
            semantic = pre.get("semantic_fallback") or {}
            url = str(semantic.get("embedder_url") or "").strip()
            if url:
                from .http_embedder import HttpEmbedder

                dimensions = int(
                    semantic.get("dimensions")
                    or (getattr(cfg, "indexer", {}) or {}).get("dimensions")
                    or 384
                )
                _SEMANTIC_ENGINE = HttpEmbedder(
                    base_url=url,
                    dimensions=dimensions,
                    timeout=max(1.0, settings["timeout_ms"] / 1000.0),
                    document_prefix=str(semantic.get("document_prefix") or ""),
                    query_prefix=str(semantic.get("query_prefix") or ""),
                )
                _SEMANTIC_ENGINE_NAME = "http_embedder"
                _SEMANTIC_ENGINE_ERROR = ""
                return _SEMANTIC_ENGINE, ""
            from ._local_rag import classes

            _, Embedder, _ = classes()
            dimensions = int((getattr(cfg, "indexer", {}) or {}).get("dimensions", 512))
            if dimensions not in {128, 256, 512, 768}:
                dimensions = 512
            _SEMANTIC_ENGINE = Embedder(
                dimensions=dimensions,
                num_threads=min(settings["max_threads"], 2),
            )
            _SEMANTIC_ENGINE_NAME = "embeddinggemma-litert"
            _SEMANTIC_ENGINE_ERROR = ""
            return _SEMANTIC_ENGINE, ""
        except Exception as exc:  # noqa: BLE001 - fail open, keep lexical working
            _SEMANTIC_ENGINE_ERROR = f"{type(exc).__name__}: {exc}"
            return None, _SEMANTIC_ENGINE_ERROR


_SEMANTIC_INDEX: Any | None = None
_SEMANTIC_INDEX_ERROR = ""


def _semantic_index(cfg: Any, settings: dict[str, Any]):
    """Return a ready SemanticIndex, or (None, reason).

    The separate 768-d index is preferred whenever it exists and matches the
    configured model/dimensions. It is never mixed with the original 512-d
    rows.
    """
    global _SEMANTIC_INDEX
    with _SEMANTIC_LOCK:
        if _SEMANTIC_INDEX is not None:
            return _SEMANTIC_INDEX, ""
        try:
            pre = getattr(cfg, "pre_llm", {}) or {}
            semantic = pre.get("semantic_fallback") or {}
            url = str(semantic.get("embedder_url") or "").strip()
            path = str(semantic.get("index_path") or "").strip()
            if not url:
                return None, "semantic_embedder_unconfigured"
            if not path:
                return None, "semantic_index_not_configured"
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                return None, "semantic_index_not_built"
            from .semantic_index import DEFAULT_MODEL, SemanticIndex

            dimensions = int(
                semantic.get("index_dimensions")
                or semantic.get("dimensions")
                or settings.get("semantic_dimensions")
                or 768
            )
            model = str(semantic.get("index_model") or DEFAULT_MODEL)
            index = SemanticIndex(
                path,
                dimensions=dimensions,
                model=model,
                base_url=url,
                timeout=max(2.0, settings.get("timeout_ms", 4000) / 1000.0),
                batch_size=4,
                max_batch_tokens=2500,
                retries=2,
                max_chunk_tokens=800,
            )
            if not index.ready():
                index.close()
                return None, "semantic_index_not_ready"
            _SEMANTIC_INDEX = index
            return index, ""
        except Exception as exc:  # noqa: BLE001 - fail open, keep lexical working
            return None, f"{type(exc).__name__}: {exc}"


def _semantic_search(
    cfg: Any,
    query: str,
    limit: int,
    min_semantic_score: float,
    timeout_ms: int,
    max_results: int,
    settings: dict[str, Any],
) -> tuple[list[dict[str, Any]], str, str]:
    """Return (dense results, reason, engine name). Never raises."""
    index, index_error = _semantic_index(cfg, settings)
    if index is not None:
        try:
            results = index.search(
                query,
                limit=max(1, min(int(limit), int(max_results))),
                min_score=float(min_semantic_score),
            )
            return results, "", "semantic_index"
        except Exception as exc:  # noqa: BLE001
            return [], f"semantic_index_error: {type(exc).__name__}: {exc}", ""
    if index_error:
        return [], index_error, ""
    engine, engine_error = _semantic_engine(cfg, settings)
    if engine is None:
        return [], engine_error or "semantic_unavailable", ""
    try:
        import numpy as np
    except Exception:
        return [], "semantic_numpy_unavailable", ""
    query = str(query)[:1000]
    if not query.strip():
        return [], "semantic_empty_query", ""
    try:
        vector = engine.embed_query(query)
        q = np.asarray(vector, dtype=np.float32)
        q_norm = float(np.linalg.norm(q))
        if q_norm == 0 or q.size == 0:
            return [], "semantic_empty_vector", ""
    except Exception as exc:  # noqa: BLE001
        return [], f"semantic_embed_error: {type(exc).__name__}", ""
    try:
        conn = sqlite3.connect(f"file:{cfg.local_rag_db}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT id, text, source, content_hash, created_at, kind, confidence, "
                "importance, project, metadata_json, embedding "
                "FROM memories WHERE namespace=? AND (expires_at IS NULL OR expires_at>?)",
                (str(getattr(cfg, "namespace", "vault")), time.time()),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return [], f"semantic_db_error: {type(exc).__name__}", ""
    scored: list[dict[str, Any]] = []
    for row in rows:
        try:
            emb = np.frombuffer(row["embedding"], dtype=np.float32)
            if emb.size != q.size:
                continue
            denom = float(np.linalg.norm(emb))
            if denom == 0:
                continue
            sim = float(np.dot(q, emb) / (denom * q_norm))
        except (ValueError, TypeError):
            continue
        if sim < min_semantic_score:
            continue
        source = str(row["source"] or "")
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        title = str(meta.get("title") or os.path.basename(source))
        updated = float(row["created_at"] or 0)
        scored.append(
            {
                "source": source,
                "id": f"rag:{row['id']}",
                "path": source,
                "title": title,
                "type": str(row["kind"] or "memory"),
                "status": "active",
                "trust": "active",
                "score": round(sim, 6),
                "method": "semantic_vector",
                "updated_at": _iso(updated) if updated else "",
                "content_hash": str(row["content_hash"] or ""),
                "snippet": str(row["text"] or "")[:1200],
                "body": str(row["text"] or ""),
                "components": {"semantic": round(sim, 6)},
                "project": str(row["project"] or ""),
                "native_entry": "",
                "rag_stale": False,
                "index_mode": "semantic_fallback",
                "aliases": [],
                "sources": [source],
            }
        )
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[: max(1, min(int(limit), int(max_results)))], "", _SEMANTIC_ENGINE_NAME or "embeddinggemma-litert"


def _semantic_search_bounded(
    cfg: Any,
    query: str,
    limit: int,
    min_semantic_score: float,
    timeout_ms: int,
    max_results: int,
) -> tuple[list[dict[str, Any]], str, str]:
    """Run the dense lookup with a wall-clock ceiling and resource guards."""
    # Resolve the full limits from the same settings object used by retrieve().
    # This helper is called from retrieve() with a bound settings mapping.
    settings = getattr(cfg, "_semantic_settings", None)
    if not isinstance(settings, dict):
        settings = {
            "min_lexical_score": 0.26,
            "min_semantic_score": min_semantic_score,
            "max_results": max_results,
            "timeout_ms": timeout_ms,
            "max_memory_mb": 1536,
            "max_memory_pct": 85.0,
            "max_query_chars": 1000,
            "max_threads": 2,
            "max_loadavg": 1.5,
        }
    ok, reason = _semantic_resources_ok(settings)
    if not ok:
        return [], reason, ""
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="memory-semantic"
    )
    try:
        future = executor.submit(
            _semantic_search,
            cfg,
            query,
            limit,
            min_semantic_score,
            timeout_ms,
            max_results,
            settings,
        )
        return future.result(timeout=max(0.2, timeout_ms / 1000.0))
    except concurrent.futures.TimeoutError:
        return [], "semantic_timeout", ""
    except Exception as exc:  # noqa: BLE001
        return [], f"semantic_error: {type(exc).__name__}", ""
    finally:
        executor.shutdown(wait=False)


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------

def _recency(candidate: Candidate) -> float:
    if not candidate.updated_at:
        return 0.9
    age_days = max(0.0, (_now() - candidate.updated_at) / 86400.0)
    half = HALFLIFE_DAYS.get(candidate.kind, 180)
    return max(0.0, min(1.0, math.exp(-age_days / max(1.0, half))))


def _importance(candidate: Candidate) -> float:
    tw = TYPE_WEIGHTS.get(candidate.kind, 0.7)
    conf = max(0.0, min(1.0, candidate.confidence))
    return max(0.0, min(1.0, 0.65 * tw + 0.35 * conf))


def _project_boost(query: str, candidate: Candidate, project_names: dict[str, str]) -> float:
    if not candidate.project:
        return 0.0
    haystack = " ".join(
        filter(
            None,
            [
                candidate.project,
                project_names.get(candidate.project, ""),
                candidate.meta.get("project_name", ""),
            ],
        )
    ).lower()
    if not haystack:
        return 0.0
    q = query.lower()
    # Full project name or id, or a distinctive title token.
    if candidate.project and candidate.project in q:
        return 0.18
    if haystack and haystack in q:
        return 0.18
    tokens = set(tokenize(haystack))
    if tokens and len(tokens & set(tokenize(q))) >= max(1, min(2, len(tokens))):
        return 0.08
    return 0.0


def _phrase_bonus(query: str, text: str) -> float:
    q = query.lower()
    t = text.lower()
    # Keep phrases meaningful: ignore very short query phrases.
    for phrase in PHRASE_BONUS:
        if len(phrase) < 4:
            continue
        if phrase in q and phrase in t:
            return 0.08
    return 0.0


def _score(
    candidate: Candidate,
    query: str,
    lex: LexIndex,
    qvec: dict[str, float],
    project_names: dict[str, str],
    include_proposed: bool = False,
) -> tuple[float, dict[str, float]]:
    toks = tokenize(query)
    bm = lex.bm25(toks, candidate.tokens)
    bm_n = bm / (bm + 8.0)
    tf = lex.tfidf_cos(qvec, candidate.vec)
    phrase = _phrase_bonus(query, candidate.body + " " + candidate.title)
    rec = _recency(candidate)
    imp = _importance(candidate)
    proj = _project_boost(query, candidate, project_names)

    lexical = 0.55 * bm_n + 0.35 * tf + 0.10 * min(1.0, phrase / 0.08)
    # Authority and status are multiplicative; recency/importance shape the rest.
    # An explicit include_proposed opt-in removes both the unreviewed-status
    # penalty and the manual-source penalty for ordinary proposals. Default
    # retrieval keeps both; relevance filtering still applies.
    if include_proposed and candidate.status == "proposed" and candidate.trust == "manual":
        status_mult = trust_mult = 1.0
    else:
        status_mult = 1.0 if candidate.status == "active" else 0.5
        trust_mult = 1.0 if candidate.trust == "active" else 0.6
    score = lexical * (0.85 + 0.15 * imp) * (0.85 + 0.15 * rec) * status_mult * trust_mult
    score = min(1.0, score + proj)

    # An explicitly requested archive that contains every query token is a
    # direct historical hit even when the corpus is small enough that the
    # generic TF/IDF floor leaves it below the active threshold.
    archive_full_match = bool(
        candidate.trust == "archive" and toks and all(t in candidate.tokens for t in toks)
    )
    if archive_full_match:
        score = max(score, 0.27)

    candidate.components = {
        "bm25": round(bm_n, 4),
        "tfidf": round(tf, 4),
        "phrase": round(min(1.0, phrase / 0.08), 4),
        "recency": round(rec, 4),
        "importance": round(imp, 4),
        "project": round(proj, 4),
        "authority": round(candidate.authority, 4),
        "archive_all_tokens": archive_full_match,
    }
    candidate.score = round(score, 4)
    return candidate.score, candidate.components


# ---------------------------------------------------------------------------
# public retrieval
# ---------------------------------------------------------------------------

@dataclass
class RetrieveOptions:
    limit: int = 3
    include_archives: bool = False
    include_notebook: bool = False
    include_proposed: bool = False
    include_rag_orphans: bool = False
    semantic: bool = False
    query_vector: Sequence[float] | None = None
    min_score: float = 0.26
    max_exclusions: int = 40


def _read_notebook_exclusion(cfg_root: str) -> str:
    # The large engineering notebook lives outside the vault by default. It is
    # never automatic; this path exists only for explicit opt-in searches.
    return os.path.join(cfg_root, "memory.md")


def retrieve(
    cfg: Any,
    query: str,
    *,
    limit: int = 3,
    include_archives: bool = False,
    include_notebook: bool = False,
    include_proposed: bool = False,
    include_rag_orphans: bool = False,
    semantic: bool = False,
    query_vector: Mapping[str, float] | Sequence[float] | None = None,
    min_score: float = 0.26,
    max_exclusions: int = 40,
    session_id: str = "",
) -> dict[str, Any]:
    started = time.monotonic()
    exclusions: list[dict[str, Any]] = []
    suppressed: set[str] = set()

    def exclude(candidate: Candidate | None, reason: str, **extra: Any) -> None:
        item = {
            "source": candidate.source if candidate else "",
            "id": candidate.id if candidate else "",
            "reason": reason,
        }
        item.update(extra)
        exclusions.append(item)
        if candidate is not None and reason in ("conflict_superseded", "duplicate_content"):
            suppressed.add(candidate.id)

    vault_root = _expand_path(str(getattr(cfg, "vault_root", "~/AI/Obsidian")))
    memory_dir = str(getattr(cfg, "memory_dir", "memory"))
    native_dir = _expand_path(str(getattr(cfg, "native_memory_dir", "~/.hermes/memories")))
    projects_db = _expand_path(
        str(getattr(cfg, "projects_db", "@hermes@/memory-center/projects.sqlite3"))
    )
    rag_db = _expand_path(str(getattr(cfg, "local_rag_db", "@hermes@/local-rag/memory.db")))
    namespace = str(getattr(cfg, "namespace", "vault"))
    performance = getattr(cfg, "performance", {}) or {}

    max_file_mb = float(performance.get("max_file_mb", 50))
    exclude_globs = tuple(performance.get("exclude_globs") or EXCLUDE_GLOBS_DEFAULT)

    native = _load_native(native_dir)
    vault = _load_vault(vault_root, memory_dir, include_proposed, include_archives)
    projects = _load_projects(projects_db)
    rag_rows = _load_rag_index(rag_db, namespace)

    # Freshness: a RAG row whose hash differs from the current vault note is
    # stale. The disk note stays eligible (it is authoritative) and the stale
    # cache row is what gets excluded, so a correction can never be hidden by
    # an old embedding row. Orphans are logged, not injected.
    rag_by_name: dict[str, list[dict[str, Any]]] = {}
    stale_basenames: set[str] = set()
    for row in rag_rows.values():
        src = str(row.get("source") or "")
        if src.startswith("vault:"):
            src = src[len("vault:"):]
        rag_by_name.setdefault(os.path.basename(src), []).append(row)
    for note in vault:
        rows = rag_by_name.get(os.path.basename(note.path)) or []
        if not rows:
            note.index_mode = "disk_fallback_not_in_rag"
            continue
        current_norm = _norm(_read_text(note.path))
        stale_rows = [
            row for row in rows
            if _norm(row.get("text")) and _norm(row.get("text")) not in current_norm
        ]
        if stale_rows:
            # The disk file is authoritative: keep the note eligible and
            # exclude the stale cache row(s), never the other way around.
            note.rag_stale = True
            note.index_mode = "disk_fresh_rag_stale"
            stale_basenames.add(os.path.basename(note.path))
            for row in stale_rows:
                exclusions.append(
                    {
                        "source": str(row.get("source") or ""),
                        "id": str(row.get("id")),
                        "reason": "rag_stale",
                        "rag_hash": str(row.get("content_hash") or ""),
                        "vault_hash": note.content_hash,
                        "note_id": note.id,
                        "note_source": note.source,
                    }
                )
        else:
            note.index_mode = "disk_and_rag_fresh"

    # Explicit-only sources are never scanned here; callers opt in separately.
    if include_archives:
        vault.extend(_load_archive_transcripts(vault_root))
    # The large engineering notebook (MEMORY.md) is never loaded here: it is
    # too large to index per turn and must stay explicit.
    # memory_history_search(..., include_notebook=True) streams it on request.
    _ = include_notebook

    docs = native + vault + projects
    # Drop anything matching an exclude glob (defensive; loaders already skip).
    def excluded_by_glob(path: str) -> bool:
        if not path:
            return False
        import fnmatch

        rel = os.path.relpath(path, vault_root) if path.startswith(vault_root) else path
        for pattern in exclude_globs:
            if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(rel, pattern):
                return True
        return False

    docs = [d for d in docs if d.kind == "transcript" or not excluded_by_glob(d.path)]

    lex = LexIndex(docs)

    # Semantic fusion is opt-in and only usable when the caller supplies a
    # sparse token->weight vector (an embedding vocabulary aligned to the
    # lexical index). A raw sequence has no vocabulary alignment here, so it
    # cannot be fused safely and we degrade to keyword search with an explicit
    # fallback reason rather than silently pretending semantic retrieval ran.
    vector: dict[str, float] | None = None
    if isinstance(query_vector, Mapping):
        vector = {str(k): float(v) for k, v in query_vector.items() if float(v)}

    # Score with a project-name map so project boosts can fire.
    project_names = {p.id: p.title for p in projects}

    # Always score the original wording and the synonym-expanded wording, then
    # keep the better score per document. This catches "codename" -> "named"
    # without diluting queries that already match strongly.
    def apply_query(q: str) -> dict[int, float]:
        qv = vector if vector is not None else _query_vector(q, lex)
        for d in docs:
            _score(d, q, lex, qv, project_names, include_proposed)
        return {id(d): d.score for d in docs}

    base_tokens = set(tokenize(query))
    expanded_terms: list[str] = []
    for tok in tokenize(query):
        for part in SYNONYMS.get(tok, "").split():
            if part not in base_tokens and part not in expanded_terms:
                expanded_terms.append(part)
    scores1 = apply_query(query)
    query_used = query
    if expanded_terms:
        q2 = (query + " " + " ".join(expanded_terms)).strip()
        scores2 = apply_query(q2)
        improved = [d for d in docs if scores2[id(d)] > scores1[id(d)] + 1e-12]
        if improved:
            qv2 = vector if vector is not None else _query_vector(q2, lex)
            qv1 = vector if vector is not None else _query_vector(query, lex)
            for d in docs:
                if scores2[id(d)] > scores1[id(d)]:
                    _score(d, q2, lex, qv2, project_names, include_proposed)
                else:
                    _score(d, query, lex, qv1, project_names, include_proposed)
            query_used = q2

    # Merge exact-body mirrors across native memory and the vault before
    # grouping. Do not group by native_entry: the sync assigns shared entry
    # numbers to unrelated notes, which would create fake conflicts. Matching
    # on the actual body is safe and catches off-by-one mapping errors.
    native_by_text: dict[str, list[Candidate]] = {}
    for d in docs:
        if d.source.startswith("native:"):
            native_by_text.setdefault(_norm(d.body), []).append(d)
    merged: list[Candidate] = []
    consumed_native: set[int] = set()
    for d in docs:
        if not d.source.startswith("native:"):
            key = _norm(d.body)
            matches = native_by_text.get(key, [])
            if matches and len(key) >= 40:
                d.sources = [d.source] + [c.source for c in matches]
                d.meta.setdefault("_aliases", []).extend(c.source for c in matches)
                consumed_native.update(id(c) for c in matches)
                merged.append(d)
                continue
        if id(d) in consumed_native:
            continue
        merged.append(d)
    docs = merged

    # Cross-note conflicts: same vault title, substantial shared vocabulary,
    # different content. The newest/highest-authority note wins; the older is
    # excluded with a reason so the correction is visible in the ledger.
    by_title: dict[str, list[Candidate]] = {}
    for d in docs:
        if d.source.startswith("vault:") and d.title:
            by_title.setdefault(_norm(d.title)[:120], []).append(d)
    for _key, group in by_title.items():
        if len(group) < 2 or len({d.content_hash for d in group}) < 2:
            continue
        if max(d.score for d in group) < min_score * 0.75:
            continue
        def _overlap(a: Candidate, b: Candidate) -> float:
            ta, tb = set(a.tokens), set(b.tokens)
            return len(ta & tb) / max(1, len(ta | tb))
        if max(_overlap(a, b) for i, a in enumerate(group) for b in group[i + 1:]) < 0.28:
            continue
        ranked = sorted(group, key=lambda d: (d.authority, d.updated_at, d.score), reverse=True)
        winner = ranked[0]
        for loser in ranked[1:]:
            exclude(
                loser,
                "conflict_superseded",
                winner_id=winner.id,
                winner_source=winner.source,
                reason_detail="same vault title, related but different content; newer/higher authority wins",
            )

    # Conflict resolution: group by identity (native entry, note id, or
    # project+title) and keep the strongest, preferring the newest/highest
    # authority when content differs.
    groups: dict[str, list[Candidate]] = {}
    # Include proposed notes: they are real candidates when the caller opts in,
    # and skipping them here silently dropped them before scoring/selection.
    for d in docs:
        if d.source.startswith("native:"):
            key = d.id
        elif d.source.startswith("projects:"):
            key = f"{d.project}|{d.title[:80]}"
        else:
            key = d.id
        groups.setdefault(key, []).append(d)

    winners: list[Candidate] = []
    for key, group in groups.items():
        if len(group) == 1:
            winners.append(group[0])
            continue
        distinct = {d.content_hash for d in group}
        if len(distinct) == 1:
            winners.append(max(group, key=lambda d: (d.authority, d.updated_at)))
            continue
        ranked = sorted(group, key=lambda d: (d.score, d.authority, d.updated_at), reverse=True)
        winner = ranked[0]
        winners.append(winner)
        for loser in ranked[1:]:
            exclude(
                loser,
                "conflict_superseded",
                winner_id=winner.id,
                winner_source=winner.source,
                reason_detail="same slot, different content; newer/higher authority wins",
            )

    # Deduplicate identical content across native/vault/projects, keeping the
    # canonical body and recording every source it came from.
    by_hash: dict[str, Candidate] = {}
    for d in sorted(winners, key=lambda d: (d.score, d.authority), reverse=True):
        key = d.dedupe_key
        if key in by_hash:
            canonical = by_hash[key]
            if d.source not in canonical.sources:
                canonical.sources.append(d.source)
                canonical.meta.setdefault("_aliases", []).append(d.source)
            continue
        d.sources = [d.source]
        by_hash[key] = d

    ranked = sorted(by_hash.values(), key=lambda d: d.score, reverse=True)
    # Suppress near-duplicates that share >= 90% of their tokens (older sync
    # copies of the same note). Keep the highest-scoring copy and record it.
    # Only candidates that clear the floor are considered, so unrelated low
    # scores do not generate duplicate noise in the exclusion report.
    eligible = [d for d in ranked if d.score >= min_score]
    final: list[Candidate] = []
    for d in eligible:
        if d.id in suppressed:
            continue
        duplicate_of = None
        dtokens = set(d.tokens)
        if len(d.body) >= 40 and dtokens:
            for c in final:
                ctokens = set(c.tokens)
                if ctokens:
                    jac = len(dtokens & ctokens) / len(dtokens | ctokens)
                    if jac >= 0.9:
                        duplicate_of = c
                        break
        if duplicate_of is not None:
            exclude(
                d,
                "duplicate_content",
                duplicate_of=duplicate_of.id,
                duplicate_source=duplicate_of.source,
            )
            continue
        final.append(d)
    selected = final[: max(1, int(limit))]

    # Optional dense fusion: embed the query on Megamind and add semantically
    # related vault rows that keyword search missed. Lexical results stay first;
    # dense rows only fill the slots the lexical pass did not use.
    dense_results: list[dict[str, Any]] = []
    dense_reason = ""
    dense_engine = ""
    if semantic:
        semantic_cfg = (getattr(cfg, "pre_llm", {}) or {}).get("semantic_fallback") or {}
        semantic_settings = {
            "min_lexical_score": float(semantic_cfg.get("min_lexical_score", 0.26)),
            "min_semantic_score": float(semantic_cfg.get("min_semantic_score", 0.40)),
            "max_results": max(1, int(semantic_cfg.get("max_results", 3))),
            "timeout_ms": max(500, int(semantic_cfg.get("timeout_ms", 2500))),
            "max_memory_mb": max(128, int(semantic_cfg.get("max_memory_mb", 1536))),
            "max_memory_pct": max(1.0, float(semantic_cfg.get("max_memory_pct", 85.0))),
            "max_query_chars": max(1, int(semantic_cfg.get("max_query_chars", 1000))),
            "max_threads": max(1, int(semantic_cfg.get("max_threads", 2))),
            "max_loadavg": max(0.1, float(semantic_cfg.get("max_loadavg", 1.5))),
        }
        cfg._semantic_settings = semantic_settings
        slots = max(0, int(limit) - len(selected))
        if slots > 0:
            dense, dense_reason, dense_engine = _semantic_search_bounded(
                cfg,
                query,
                limit=slots,
                min_semantic_score=semantic_settings["min_semantic_score"],
                timeout_ms=semantic_settings["timeout_ms"],
                max_results=semantic_settings["max_results"],
            )
            selected_hashes = {d.content_hash for d in selected}
            selected_sources = {d.source for d in selected}
            selected_basenames = {os.path.basename(d.path) for d in selected if d.path}
            vault_basenames = {os.path.basename(n.path) for n in vault}
            seen_hashes: set[str] = set()
            for item in dense:
                source = str(item.get("source") or "")
                rel = source[len("vault:") :] if source.startswith("vault:") else source
                basename = os.path.basename(rel)
                # Never inject a stale cache row while the disk note is newer.
                if basename in stale_basenames:
                    continue
                # Explicit opt-in for orphan cache rows; otherwise only notes
                # that exist in the eligible vault set may be returned.
                if not include_rag_orphans and basename not in vault_basenames:
                    continue
                content_hash = str(item.get("content_hash") or "")
                if content_hash and content_hash in selected_hashes:
                    continue
                if source in selected_sources or basename in selected_basenames:
                    continue
                if content_hash and content_hash in seen_hashes:
                    continue
                seen_hashes.add(content_hash)
                dense_results.append(item)
                if len(dense_results) >= slots:
                    break

    # Bounded exclusion report: anything near-miss or dropped by the limit.
    for d in sorted(docs, key=lambda d: d.score, reverse=True):
        if len(exclusions) >= max_exclusions:
            break
        if any(d is s for s in selected):
            continue
        if d.score >= min_score * 0.75:
            exclude(d, "below_adaptive_limit", score=d.score, limit=limit)

    results = [
        {
            "source": d.source,
            "id": d.id,
            "path": d.path,
            "title": d.title,
            "type": d.kind,
            "status": d.status,
            "trust": d.trust,
            "score": d.score,
            "method": d.method,
            "updated_at": _iso(d.updated_at),
            "content_hash": d.content_hash,
            "snippet": d.body[:1200],
            "body": d.body,
            "components": d.components,
            "project": d.project,
            "native_entry": d.native_entry,
            "rag_stale": d.rag_stale,
            "index_mode": d.index_mode,
            "aliases": list(dict.fromkeys(d.meta.get("_aliases", []))),
            "sources": list(dict.fromkeys(d.sources)) or [d.source],
        }
        for d in selected
    ]
    for item in dense_results:
        results.append(
            {
                "source": item.get("source", ""),
                "id": item.get("id", ""),
                "path": item.get("path", ""),
                "title": item.get("title", ""),
                "type": item.get("type", "memory"),
                "status": item.get("status", "active"),
                "trust": item.get("trust", "active"),
                "score": float(item.get("score", 0.0)),
                "method": "semantic_vector",
                "updated_at": item.get("updated_at", ""),
                "content_hash": item.get("content_hash", ""),
                "snippet": item.get("snippet", "")[:1200],
                "body": item.get("body", ""),
                "components": {"semantic": float(item.get("score", 0.0))},
                "project": item.get("project", ""),
                "native_entry": "",
                "rag_stale": False,
                "index_mode": "semantic_fallback",
                "aliases": [],
                "sources": [item.get("source", "")],
            }
        )

    semantic_used = bool(semantic and dense_results)
    fallback_reason = ""
    if semantic and not dense_results:
        fallback_reason = dense_reason or "semantic_no_results"

    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "ok": True,
        "query": query,
        "query_used": query_used,
        "mode": "hybrid_lexical_semantic" if semantic_used else "hybrid_lexical",
        "results": results,
        "exclusions": exclusions[:max_exclusions],
        "duration_ms": duration_ms,
        "limit": len(results),
        "limit_requested": int(limit),
        "semantic": semantic_used,
        "semantic_engine": dense_engine,
        "fallback_reason": fallback_reason,
        "counts": {
            "native": len(native),
            "vault": len(vault),
            "projects": len(projects),
            "rag_rows": len(rag_rows),
            "semantic": len(dense_results),
        },
    }