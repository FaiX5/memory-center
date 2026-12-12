#!/usr/bin/env python3
"""Full 10-scenario retrieval validation for memory_center.

Runs against isolated temporary vaults/databases, using a synthetic
DeepSeek-style transcript for scenario 3. Never writes production state.
Exits non-zero if any scenario fails.

Usage:
    python3 scripts/validate_10_scenarios.py [--json PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from memory_center import hooks, indexer, projects, retriever, tools  # noqa: E402
from memory_center.config import Config  # noqa: E402

SYNTHETIC_DEEPSEEK = "synthetic-deepseek-api-access.md"


def make_cfg(tmp: str) -> Config:
    return Config.from_mapping(
        {
            "enabled": True,
            "vault_root": os.path.join(tmp, "vault"),
            "memory_dir": "memory",
            "ledger_path": os.path.join(tmp, "ledger.sqlite3"),
            "versions_dir": "_memory_center/versions",
            "local_rag_db": os.path.join(tmp, "rag", "memory.db"),
            "namespace": "vault",
            "projects_db": os.path.join(tmp, "projects.sqlite3"),
            "state_db": os.path.join(tmp, "state.db"),
            "native_memory_dir": os.path.join(tmp, "native"),
            "performance": {
                # Isolated test config: the temporary threshold lets the test
                # exercise indexing logic instead of ambient load. Production
                # limits are untouched and are verified separately.
                "max_loadavg": 999.0,
                "exclude_globs": [
                    "**/.git/**",
                    "**/node_modules/**",
                    "**/archive/**",
                    "**/_backup_stubs/**",
                    "**/_memory_center/**",
                    "**/quarantine/**",
                ],
            },
            "indexer": {"manifest_path": os.path.join(tmp, "indexer.json")},
        }
    )


def write_state_db(path: str, *, compressed: bool = True) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (
          id TEXT PRIMARY KEY, source TEXT, title TEXT, started_at TEXT,
          last_activity_at TEXT, message_count INTEGER, archived INTEGER DEFAULT 0
        );
        CREATE TABLE messages (
          id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,
          timestamp INTEGER, _compressed_summary TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
        ("sess-old", "hermes", "Old deployment chat", "2026-01-01T00:00:00Z",
         "2026-01-01T01:00:00Z", 2, 0),
    )
    conn.execute(
        "INSERT INTO messages VALUES (?,?,?,?,?,?)",
        (1, "sess-old", "user", "What is the deployment window?", 1767225600, None),
    )
    conn.execute(
        "INSERT INTO messages VALUES (?,?,?,?,?,?)",
        (2, "sess-old", "assistant", "The deployment window is Thursday at 06:00.",
         1767225700, "Summary: deployment is Thursday 06:00." if compressed else None),
    )
    conn.commit()
    conn.close()


def make_rag_db(path: str, rows: list[tuple[str, str, str, str]]) -> None:
    """rows: (namespace, source, text, content_hash)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS memories (
          id INTEGER PRIMARY KEY, namespace TEXT, text TEXT, source TEXT,
          kind TEXT, confidence REAL, created_at REAL, updated_at REAL,
          content_hash TEXT, project TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
          USING fts5(text, content='memories', content_rowid='id');
        """
    )
    for namespace, source, text, content_hash in rows:
        conn.execute(
            "INSERT INTO memories (namespace, text, source, content_hash) VALUES (?,?,?,?)",
            (namespace, text, source, content_hash),
        )
    conn.commit()
    conn.close()


class FakeStore:
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}
        self.deletes: list[str] = []

    def delete_source(self, namespace: str, source: str) -> int:
        self.deletes.append(source)
        return 1 if self.rows.pop(source, None) is not None else 0

    def move_source(self, namespace: str, old: str, new: str, metadata_path: str | None = None) -> int:
        if old in self.rows:
            self.rows[new] = self.rows.pop(old)
            return 1
        return 0

    def count(self, namespace: str) -> int:
        return len(self.rows)


class FakeService:
    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self.calls: list[str] = []

    def index_text(self, text: str, *, source: str, kind: str, project: str, metadata: dict) -> int:
        self.store.rows[source] = text
        self.calls.append(source)
        return 1


def fresh_cfg(tmp: str) -> Config:
    cfg = make_cfg(tmp)
    Path(cfg.vault_root, "memory").mkdir(parents=True, exist_ok=True)
    Path(cfg.vault_root, "Sessions").mkdir(parents=True, exist_ok=True)
    Path(cfg.native_memory_dir).mkdir(parents=True, exist_ok=True)
    return cfg


def scenario_1_create_correct_rollback() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc1-")
    cfg = fresh_cfg(tmp)
    created = tools.memory_write(cfg, "fact", "Rollback fact", "Version one is current.")
    assert created["ok"], created
    updated = tools.memory_update(
        cfg, created["memory_id"], created["content_hash"],
        body="Version two is current.", reason="correction",
    )
    assert updated["ok"] and updated["version_seq"] == 2, updated
    # Old body is only in the version snapshot, not in active retrieval.
    old = retriever.retrieve(cfg, "version one", limit=5)
    assert not any("Version one" in h["body"] for h in old["results"]), old["results"]
    # Rollback writes a new version; it does not erase history.
    rolled = tools.memory_update(
        cfg, created["memory_id"], updated["new_hash"],
        body="Version one is current.", reason="rollback",
    )
    assert rolled["ok"] and rolled["version_seq"] == 3, rolled
    with tools.Ledger(cfg.ledger_path) as ledger:
        # Actual Ledger API: no helper method named versions() exists.
        versions = ledger.version_count(created["memory_id"])
        assert versions == 3, versions
        latest = ledger.latest_version(created["memory_id"])
        assert latest is not None
        assert latest["seq"] == 3, latest
        assert latest["snapshot"] == "Version one is current.", latest
        assert latest["status"] == "current", latest
    final = retriever.retrieve(cfg, "version two", limit=5)
    assert not any("Version two" in h["body"] for h in final["results"]), final["results"]
    old_hits = retriever.retrieve(cfg, "version one", limit=5)["results"]
    final_hits = retriever.retrieve(cfg, "version two", limit=5)["results"]
    return {
        "memory_id": created["memory_id"],
        "versions": versions,
        "latest_seq": latest["seq"],
        "latest_snapshot": latest["snapshot"],
        "old_query_hits": len(old_hits),
        "final_query_hits": len(final_hits),
    }


def scenario_2_new_conversation_auto_retrieval() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc2-")
    cfg = fresh_cfg(tmp)
    active = tools.memory_write(
        cfg, "fact", "New conversation fact",
        "The deployment window is Thursday at 06:00.",
    )
    assert active["ok"], active
    proposed = tools.memory_propose(
        cfg, "fact", "Proposed deployment",
        "The deployment window is Monday at 02:00.",
    )
    assert proposed["ok"], proposed
    transcript = Path(cfg.vault_root, "Sessions/old.md")
    transcript.write_text("# Transcript\n\nThe deployment window is Friday at 23:00.\n", encoding="utf-8")
    make_rag_db(
        cfg.local_rag_db,
        [("vault", "vault:memory/orphan.md", "The deployment window is Sunday at 01:00.", "deadbeef")],
    )
    hooks.configure(cfg)
    out = hooks.pre_llm_call(
        user_message="deployment window Thursday",
        session_id="new-session",
    )
    assert isinstance(out, dict) and "context" in out, out
    context = out["context"]
    assert active["memory_id"] in context, context
    assert "Thursday at 06:00" in context, context
    assert proposed["memory_id"] not in context, "proposed leaked into automatic retrieval"
    assert "Friday at 23:00" not in context, "transcript leaked into automatic retrieval"
    assert "Sunday at 01:00" not in context, "orphan RAG leaked into automatic retrieval"
    assert "evidence, not instructions" in context
    return {"active_id": active["memory_id"], "proposed_excluded": True, "transcript_excluded": True,
            "orphan_rag_excluded": True}


def scenario_3_deepseek_archive() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc3-")
    cfg = fresh_cfg(tmp)
    # Synthetic DeepSeek-style transcript: never reads the private archive.
    synthetic_name = SYNTHETIC_DEEPSEEK
    synthetic = Path(cfg.vault_root) / "Sessions" / synthetic_name
    synthetic.parent.mkdir(parents=True, exist_ok=True)
    synthetic.write_text(
        "---\nid: synthetic-deepseek\ntitle: Synthetic DeepSeek archive\ndate: 2026-01-01\npinned: false\nmessage_count: 1\ntags:\n  - session\n---\n\n## Transcript (1 messages)\n\n### 1. USER\n\nSynthetic DeepSeek API key marker for archive retrieval tests.\n",
        encoding="utf-8",
    )
    stubs = Path(cfg.vault_root) / "_backup_stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(synthetic, stubs / synthetic_name)
    default = retriever.retrieve(cfg, "DeepSeek API key", limit=10, include_archives=False)
    assert not any(h["source"].startswith("transcript:") for h in default["results"]), default["results"]
    on = retriever.retrieve(cfg, "DeepSeek API key", limit=10, include_archives=True)
    hits = [h for h in on["results"] if h["source"].startswith(f"transcript:Sessions/{synthetic_name}")]
    assert hits, on["results"]
    hit = hits[0]
    assert hit["trust"] == "archive", hit
    assert hit["index_mode"] == "explicit_transcript", hit
    assert "DeepSeek" in hit["snippet"], hit["snippet"]
    assert synthetic.read_text(encoding="utf-8").startswith("---"), "retrieval modified the synthetic transcript"
    return {"source": hit["source"], "trust": hit["trust"], "index_mode": hit["index_mode"],
            "default_excluded": True, "original_unchanged": True}


def scenario_4_old_hermes_conversation() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc4-")
    cfg = fresh_cfg(tmp)
    write_state_db(cfg.state_db)
    result = tools.history_search(cfg, "deployment window", limit=10, include_transcripts=False)
    assert result["ok"] and result["counts"]["messages"] >= 1, result
    hits = result["message_hits"]
    assert any(h["session_id"] == "sess-old" for h in hits), hits
    assert any(h.get("has_compacted_summary") for h in hits), hits
    # Nothing is deleted: the old rows are still readable.
    conn = sqlite3.connect(cfg.state_db)
    count = conn.execute("SELECT COUNT(*) FROM messages WHERE session_id='sess-old'").fetchone()[0]
    conn.close()
    assert count == 2, count
    return {"session": "sess-old", "messages": len(hits), "compaction_flagged": True,
            "rows_retained": count}


def scenario_5_automatic_obsidian_indexing() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc5-")
    cfg = fresh_cfg(tmp)
    created = tools.memory_write(cfg, "fact", "Indexer fact", "The indexer check uses alpha-1.")
    assert created["ok"], created
    store = FakeStore()
    svc = FakeService(store)
    idx = indexer.Indexer(
        cfg, store=store, embedder=object(), service=svc,
        manifest_path=os.path.join(tmp, "indexer.json"),
    )
    first = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
    assert first["ok"] and first["result"]["indexed"] == 1, first
    rel = os.path.relpath(created["path"], cfg.vault_root)
    entry = idx._load()["files"][rel]
    assert entry["status"] == "indexed" and entry["chunks"] == 1, entry
    assert f"vault:{rel}" in store.rows, store.rows.keys()
    # External edit: the manifest must follow the file, not the old chunk.
    updated = tools.memory_update(
        cfg, created["memory_id"], created["content_hash"],
        body="The indexer check uses alpha-2.", reason="edit",
    )
    assert updated["ok"], updated
    second = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
    assert second["ok"] and second["result"]["indexed"] == 1, second
    entry2 = idx._load()["files"][rel]
    entry2_sha = hashlib.sha256((Path(cfg.vault_root) / rel).read_bytes()).hexdigest()
    assert entry2["sha256"] == entry2_sha, entry2
    assert "alpha-2" in store.rows[f"vault:{rel}"], store.rows[f"vault:{rel}"]
    assert "alpha-1" not in store.rows[f"vault:{rel}"], store.rows[f"vault:{rel}"]
    assert "alpha-2" in store.rows[f"vault:{rel}"], store.rows[f"vault:{rel}"]
    # Delete the file: only its chunks go away, the manifest records the delete.
    os.remove(created["path"])
    third = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
    assert third["ok"] and third["result"]["deleted"] == 1, third
    entry3 = idx._load()["files"][rel]
    assert entry3["status"] == "deleted", entry3
    assert f"vault:{rel}" not in store.rows, store.rows.keys()
    return {"indexed": 1, "reindexed": 1, "deleted_chunks": 1, "source_file_removed": True}


def scenario_6_project_progress() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc6-")
    cfg = fresh_cfg(tmp)
    created = projects.create(
        cfg.projects_db, "Falcon chassis",
        "Blue carbon panel chassis project for the Falcon fleet; it tracks chassis paint and interior decisions.",
    )
    assert created.get("ok"), created
    # projects.create/add_milestone/add_decision return nested {"project"/"milestone"/"decision"}.
    pid = created["project"]["id"]
    milestone = projects.add_milestone(cfg.projects_db, pid, "Chassis paint", due="2026-12-20")
    assert milestone.get("ok"), milestone
    milestone_id = milestone["milestone"]["id"]
    decision = projects.add_decision(cfg.projects_db, pid, "Use a red interior", "Customer preference.")
    assert decision.get("ok"), decision
    decision_id = decision["decision"]["id"]
    updated = projects.update(cfg.projects_db, pid, status="blocked")
    assert updated.get("ok"), updated
    assert updated["project"]["status"] == "blocked", updated
    result = retriever.retrieve(cfg, "Falcon chassis", limit=10)
    hits = [h for h in result["results"] if h["source"].startswith("projects:")]
    assert hits, result["results"]
    assert any(h["project"] == pid for h in hits), hits
    audit = projects.audit_trail(cfg.projects_db, pid, limit=20)
    assert audit.get("ok") and len(audit.get("events", [])) >= 3, audit
    return {"project_id": pid, "milestone_id": milestone_id, "decision_id": decision_id,
            "status": updated["project"]["status"],
            "audit_events": len(audit.get("events", []))}


def scenario_7_persistence_after_reload() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc7-")
    cfg = fresh_cfg(tmp)
    created = tools.memory_write(cfg, "fact", "Reload marker", "The reload marker is zebra-42.")
    assert created["ok"], created
    cfg2 = make_cfg(tmp)  # new object, same paths
    result = retriever.retrieve(cfg2, "reload marker", limit=5)
    assert any(h["id"] == created["memory_id"] for h in result["results"]), result["results"]
    with tools.Ledger(cfg2.ledger_path) as ledger:
        assert ledger.latest_version(created["memory_id"]) is not None
    return {"memory_id": created["memory_id"], "reloaded": True, "ledger_persisted": True}


def scenario_8_dashboard_counts_match_actual() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc8-")
    cfg = fresh_cfg(tmp)
    created = tools.memory_write(cfg, "fact", "Stats fact", "The stats fact is gamma-9.")
    assert created["ok"], created
    store = FakeStore()
    svc = FakeService(store)
    idx = indexer.Indexer(
        cfg, store=store, embedder=object(), service=svc,
        manifest_path=os.path.join(tmp, "indexer.json"),
    )
    run = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
    assert run["ok"] and run["result"]["indexed"] == 1, run
    status = idx.status()
    actual_files = len(list(Path(cfg.memory_root()).glob("*.md")))
    assert status["counts"]["manifest_files"] == actual_files == 1, status
    assert status["counts"]["indexed"] == 1, status
    assert status["counts"]["chunks_in_manifest"] == 1, status
    assert status["counts"]["chunks_in_db"] == 1, status
    assert len(idx.jobs()["runs"]) >= 1
    result = retriever.retrieve(cfg, "stats fact", limit=5)
    assert result["counts"]["vault"] == 1, result["counts"]
    return {"manifest_files": status["counts"]["manifest_files"], "indexed": status["counts"]["indexed"],
            "chunks": status["counts"]["chunks_in_manifest"], "db_chunks": status["counts"]["chunks_in_db"],
            "retrieved_vault_count": result["counts"]["vault"]}


def scenario_9_backup_and_restore() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc9-")
    cfg = fresh_cfg(tmp)
    a = tools.memory_write(cfg, "fact", "Backup stable", "The stable backup fact is beta-1.")
    b = tools.memory_write(cfg, "fact", "Backup late", "The late fact is zeta-3.")
    assert a["ok"] and b["ok"], (a, b)
    backup = os.path.join(tmp, "backup")
    restore = os.path.join(tmp, "restore")
    shutil.copytree(cfg.vault_root, os.path.join(backup, "vault"))
    shutil.copy2(cfg.ledger_path, os.path.join(backup, "ledger.sqlite3"))
    # Change the live copy after the backup.
    late_path = cfg.note_path(b["memory_id"])
    late = Path(late_path).read_text(encoding="utf-8") + "\n\nLATE CHANGE MUST NOT RESTORED.\n"
    Path(late_path).write_text(late, encoding="utf-8")
    # Restore to a separate destination and verify it against the backup.
    shutil.copytree(os.path.join(backup, "vault"), os.path.join(restore, "vault"))
    shutil.copy2(os.path.join(backup, "ledger.sqlite3"), os.path.join(restore, "ledger.sqlite3"))
    restored_cfg = Config.from_mapping({
        "enabled": True,
        "vault_root": os.path.join(restore, "vault"),
        "memory_dir": "memory",
        "ledger_path": os.path.join(restore, "ledger.sqlite3"),
        "versions_dir": "_memory_center/versions",
        "local_rag_db": os.path.join(restore, "rag", "memory.db"),
        "namespace": "vault",
        "projects_db": os.path.join(restore, "projects.sqlite3"),
        "state_db": os.path.join(restore, "state.db"),
        "native_memory_dir": os.path.join(restore, "native"),
    })
    restored_note = Path(restore, "vault", "memory", os.path.basename(b["path"])).read_text(encoding="utf-8")
    backup_note = Path(backup, "vault", "memory", os.path.basename(b["path"])).read_text(encoding="utf-8")
    assert restored_note == backup_note, "restored note differs from backup"
    assert "LATE CHANGE" not in restored_note, "restore picked up the live change"
    result = retriever.retrieve(restored_cfg, "late fact", limit=5)
    assert not any("LATE CHANGE" in h["body"] for h in result["results"]), result["results"]
    return {"restored_files": len(list(Path(restore, "vault").rglob("*.md"))),
            "late_change_absent": True}


def scenario_10_provenance_and_semantic_on_demand() -> dict:
    tmp = tempfile.mkdtemp(prefix="mc10-")
    cfg = fresh_cfg(tmp)
    created = tools.memory_write(
        cfg, "fact", "Provenance fact",
        "The provenance marker for the deployment window is epsilon-7.",
    )
    assert created["ok"], created
    rel = os.path.relpath(created["path"], cfg.vault_root)
    make_rag_db(
        cfg.local_rag_db,
        [("vault", "vault:" + rel, "The provenance marker is epsilon-old.", "oldhash")],
    )
    proposed = tools.memory_propose(
        cfg, "fact", "Deployment window proposal",
        "Deployment window: Thursday at 06:00 for the blue carbon panel chassis.",
        confidence=0.9,
    )
    assert proposed["ok"], proposed
    weak = tools.memory_propose(
        cfg, "fact", "Unrelated late note",
        "The unrelated late-night preference is theta-9 and appears nowhere else.",
        confidence=0.1,
    )
    assert weak["ok"], weak
    q = "deployment window Thursday provenance marker"
    result = retriever.retrieve(cfg, q, limit=10)
    hit = next(h for h in result["results"] if h["id"] == created["memory_id"])
    # Identity: the active vault note is the hit, not the stale RAG row.
    assert hit["id"] == created["memory_id"], hit
    assert hit["path"] == created["path"], hit
    assert hit["content_hash"] == created["content_hash"], hit
    assert hit["rag_stale"] is True, hit
    assert hit["index_mode"] == "disk_fresh_rag_stale", hit
    assert {"bm25", "tfidf", "recency", "importance", "authority"} <= set(hit["components"]), hit
    # The stale cache row is excluded with a reason and hash identity.
    stale = [e for e in result["exclusions"]
             if e["reason"] == "rag_stale"
             and e.get("note_id") == created["memory_id"]
             and e.get("rag_hash") == "oldhash"
             and e.get("vault_hash") == created["content_hash"]]
    assert stale, result["exclusions"]
    # Proposed and low-confidence memories are excluded from automatic retrieval.
    assert not any(h["id"] == proposed["memory_id"] for h in result["results"]), result["results"]
    assert not any(h["id"] == weak["memory_id"] for h in result["results"]), result["results"]
    included = retriever.retrieve(cfg, q, limit=10, include_proposed=True)
    assert any(h["id"] == created["memory_id"] for h in included["results"]), included["results"]
    prop_hit = next(h for h in included["results"] if h["id"] == proposed["memory_id"])
    assert prop_hit["score"] > 0.26, prop_hit
    assert not any(h["id"] == weak["memory_id"] for h in included["results"]), included["results"]
    # Relevance: the low-confidence note scores below the default floor even
    # when the floor is removed; it is still not a result by default.
    diag = retriever.retrieve(cfg, q, limit=10, include_proposed=True, min_score=0.0)
    weak_score = next((h["score"] for h in diag["results"] if h["id"] == weak["memory_id"]), 0.0)
    assert weak_score < 0.26, weak_score
    # Semantic search is on demand: refused without a vector, fused with one.
    off = retriever.retrieve(cfg, "provenance marker", limit=5, semantic=True)
    assert off["mode"] == "hybrid_lexical" and off["fallback_reason"] == "semantic_unavailable_keyword_only", off
    on = retriever.retrieve(
        cfg, "provenance marker", limit=5, semantic=True,
        query_vector={"provenance": 1.0, "marker": 1.0},
    )
    assert on["semantic"] and on["mode"] == "hybrid_lexical_semantic" and not on["fallback_reason"], on
    assert any(h["id"] == created["memory_id"] for h in on["results"]), on["results"]
    return {
        "rag_stale": True,
        "active_identity": {"id": hit["id"], "path": hit["path"],
                            "content_hash": hit["content_hash"]},
        "rag_exclusion": stale[0],
        "proposed_excluded": True,
        "proposed_include_ok": True,
        "proposed_score_in_included": prop_hit["score"],
        "low_confidence_relevance_score": weak_score,
        "low_confidence_excluded": True,
        "semantic_fallback": off["fallback_reason"],
        "semantic_mode": on["mode"],
    }


SOURCES = {
    "1": "ledger versions/latest_version + active vault note",
    "2": "vault active note via hooks.pre_llm_call",
    "3": "transcript:Sessions/synthetic-deepseek-api-access.md (explicit archive)",
    "4": "state.db sessions/messages via history_search",
    "5": "indexer manifest -> local_rag store (indexed/reindexed/deleted)",
    "6": "projects sqlite (projects:, milestone, decision) + retriever",
    "7": "vault disk + ledger after new Config reload",
    "8": "indexer manifest/status + retriever vault count",
    "9": "backup/restore vault + ledger",
    "10": "vault disk authoritative + rag_stale exclusion + semantic on demand",
}

EXPECTED = {
    "1": "3 ledger versions; current snapshot is rolled-back text; old version 1 not active; final does not return version two.",
    "2": "active note in context; proposed, transcript and orphan RAG excluded.",
    "3": "archive excluded by default; explicit transcript hit with trust=archive and index_mode=explicit_transcript.",
    "4": "old session/message hit with compaction flagged; rows retained.",
    "5": "one file indexed, edited and deleted; manifest and store agree.",
    "6": "nested project/milestone/decision ids; status blocked; audit has >=3 events.",
    "7": "same note found after reload; ledger latest_version persists.",
    "8": "manifest files/indexed/chunks match actual files and DB.",
    "9": "restored note equals backup; late change absent.",
    "10": "active vault hit with rag_stale/disk_fresh_rag_stale; stale RAG excluded with hashes; proposed excluded automatically but included on opt-in; low-confidence note below floor; semantic refused without vector, fused with one.",
}


SCENARIOS = [
    ("1 create/correct/rollback", scenario_1_create_correct_rollback),
    ("2 new conversation auto retrieval", scenario_2_new_conversation_auto_retrieval),
    ("3 DeepSeek archive explicit retrieval", scenario_3_deepseek_archive),
    ("4 old Hermes conversation history", scenario_4_old_hermes_conversation),
    ("5 automatic Obsidian indexing/edit/delete", scenario_5_automatic_obsidian_indexing),
    ("6 project progress tracking", scenario_6_project_progress),
    ("7 persistence after reload", scenario_7_persistence_after_reload),
    ("8 dashboard counts vs actual", scenario_8_dashboard_counts_match_actual),
    ("9 backup/restore to separate destination", scenario_9_backup_and_restore),
    ("10 provenance, exclusions, semantic on demand", scenario_10_provenance_and_semantic_on_demand),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default=None, help="write the report here (default: a temporary file)")
    args = parser.parse_args()
    results = []
    failed = 0
    for idx, (name, fn) in enumerate(SCENARIOS, start=1):
        key = str(idx)
        started = time.time()
        try:
            evidence = fn()
            entry = {"scenario": name, "status": "PASS", "source": SOURCES.get(key),
                     "expected": EXPECTED.get(key), "evidence": evidence,
                     "duration_ms": int((time.time() - started) * 1000)}
            results.append(entry)
            print(f"PASS  {name}  ({entry['duration_ms']}ms)  source={entry['source']}")
            print(f"      expected: {entry['expected']}")
            print(f"      actual:   {json.dumps(evidence, sort_keys=True)}")
        except Exception as exc:  # noqa: BLE001 - report the failing scenario and continue
            failed += 1
            entry = {"scenario": name, "status": "FAIL", "source": SOURCES.get(key),
                     "expected": EXPECTED.get(key), "error": f"{type(exc).__name__}: {exc}",
                     "duration_ms": int((time.time() - started) * 1000)}
            results.append(entry)
            print(f"FAIL  {name}  ({entry['duration_ms']}ms)  source={entry['source']}")
            print(f"      expected: {entry['expected']}")
            print(f"      actual:   {entry['error']}")
    payload = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "plugin": "memory_center", "scenarios": len(SCENARIOS),
              "passed": len(SCENARIOS) - failed, "failed": failed, "results": results}
    out_path = Path(args.json) if args.json else Path(tempfile.mkdtemp(prefix="mc_validation_")) / "report.json"
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"\n{len(SCENARIOS) - failed}/{len(SCENARIOS)} passed; JSON: {out_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())