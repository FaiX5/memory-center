"""Isolated 6F.1 validation.

Runs against a temporary vault, ledger and state.db.  No production memory,
production ledger, production state.db, gateway or service is touched.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from memory_center.config import Config
from memory_center.extraction import (
    enqueue_turn,
    ensure_initialized,
    process_one,
    recovery_scan,
    start_worker,
    stats,
    stop_worker,
)
from memory_center.hooks import configure as configure_hooks
from memory_center.hooks import post_llm_call
from memory_center.ledger import Ledger
from memory_center.vault import iter_notes


def _new_config(root: Path, *, worker_enabled: bool = False) -> Config:
    return Config.from_mapping(
        {
            "enabled": True,
            "vault_root": str(root / "vault"),
            "memory_dir": "memory",
            "ledger_path": str(root / "ledger.sqlite3"),
            "versions_dir": "_memory_center/versions",
            "local_rag_db": str(root / "rag.db"),
            "projects_db": str(root / "projects.sqlite3"),
            "state_db": str(root / "state.db"),
            "namespace": "vault",
            "automatic_extraction": {
                "enabled": True,
                "worker_enabled": worker_enabled,
                "poll_seconds": 0.2,
                "max_facts_per_turn": 5,
                "max_pending": 200,
                "max_attempts": 5,
                "defer_grace_seconds": 30,
                "job_lease_seconds": 120,
            },
        }
    )


def _make_state_db(path: Path, messages: list[tuple[str, str, float]]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, "
        "content TEXT, timestamp REAL)"
    )
    for index, (session_id, content, ts) in enumerate(messages, start=1):
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
            (session_id, "user", content, ts),
        )
    conn.commit()
    conn.close()


def _drain(cfg: Config, limit: int = 100) -> None:
    for _ in range(limit):
        out = process_one(cfg)
        if out.get("status") in {"idle", "deferred"}:
            if out.get("status") == "deferred":
                time.sleep(0.05)
                continue
            return
        if out.get("status") == "done":
            continue
        raise AssertionError(f"unexpected process_one status: {out}")


def _all_text(cfg: Config) -> str:
    chunks = []
    for note in iter_notes(cfg.memory_root()):
        chunks.append(f"{note.memory_id}\n{note.title}\n{note.body}")
    return "\n".join(chunks)


def _results(cfg: Config) -> list[dict]:
    with Ledger(cfg.ledger_path) as ledger:
        conn = ledger.connect()
        rows = conn.execute(
            "SELECT fact_key, value, action, status, memory_id, detail "
            "FROM extraction_results ORDER BY id"
        ).fetchall()
        conn.close()
        return [dict(row) for row in rows]


def _job_status(cfg: Config, job_id: int) -> str:
    with Ledger(cfg.ledger_path) as ledger:
        conn = ledger.connect()
        row = conn.execute(
            "SELECT status, attempts, run_after FROM extraction_jobs WHERE id=?", (job_id,)
        ).fetchone()
        conn.close()
        return str(row["status"])


COMPACTION_SUMMARY_TEXT = (
    "These are the user's actual words and override any paraphrase of them above.)\n"
    "## Context Recovery\n"
    "The 19 compacted message(s) remain fully preserved in session history.\n"
    "[STILL IN PROGRESS — this is the active request, restated after the compaction boundary.]\n"
    "Taurus is 3 years old. My sister Ana lives in Lisbon.\n"
)


class AutomaticExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path("/tmp/mc6f1-test")
        if self.root.exists():
            import shutil

            shutil.rmtree(self.root)
        self.root.mkdir(parents=True)
        self.cfg = _new_config(self.root)
        _make_state_db(
            self.cfg.state_db,
            [
                ("s1", "My pet Taurus is 3 years old.", time.time() + 1),
                ("s1", "Taurus is a cat.", time.time() + 2),
                ("s1", "My sister Ana lives in Lisbon.", time.time() + 3),
                ("s1", "What a nice day, I had pizza for lunch.", time.time() + 4),
            ],
        )
        ensure_initialized(self.cfg)
        with Ledger(self.cfg.ledger_path) as ledger:
            ledger.set_meta("initialized_at", "0")

    def _enqueue(self, content: str, session_id: str = "s1", message_id: int | None = None) -> int:
        if message_id is None:
            conn = sqlite3.connect(self.cfg.state_db)
            cur = conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
                (session_id, "user", content, time.time() + 1000),
            )
            conn.commit()
            message_id = int(cur.lastrowid)
            conn.close()
        result = enqueue_turn(
            self.cfg,
            session_id=session_id,
            user_message=content,
            message_id=int(message_id),
            timestamp=time.time(),
            source="test",
        )
        self.assertTrue(result.get("ok"), result)
        return int(message_id)

    def test_personal_facts_relationship_and_location_are_saved(self):
        self._enqueue("My pet Taurus is 3 years old.")
        self._enqueue("Taurus is a cat.")
        self._enqueue("My sister Ana lives in Lisbon.")
        _drain(self.cfg)

        text = _all_text(self.cfg)
        self.assertIn("Taurus", text)
        self.assertIn("3 years", text)
        self.assertIn("cat", text)
        self.assertIn("Ana", text)
        self.assertIn("sister", text)
        self.assertIn("Lisbon", text)

        rows = _results(self.cfg)
        self.assertTrue(any(r["fact_key"] == "location" and r["value"] == "Lisbon" for r in rows))
        self.assertTrue(any(r["fact_key"] == "relation" and r["value"] == "sister" for r in rows))

    def test_corrections_update_and_keep_versions(self):
        self._enqueue("Taurus is 3 years old.")
        self._enqueue("Taurus is not 3 years old, he is 4 years old.")
        self._enqueue("Taurus is 5 years old.")
        _drain(self.cfg)

        text = _all_text(self.cfg)
        self.assertIn("5 years", text)
        age_rows = [r for r in _results(self.cfg) if r["fact_key"] == "age"]
        self.assertGreaterEqual(len(age_rows), 3)
        memory_id = age_rows[-1]["memory_id"]
        with Ledger(self.cfg.ledger_path) as ledger:
            count = ledger.version_count(memory_id)
        self.assertGreaterEqual(count, 2)

    def test_conflicting_and_regression_facts_are_quarantined(self):
        self._enqueue("Taurus is 3 years old.")
        self._enqueue("Taurus is a cat.")
        self._enqueue("Taurus is a dog.")
        self._enqueue("Taurus is 2 years old.")
        _drain(self.cfg)

        rows = _results(self.cfg)
        dog = [r for r in rows if r["fact_key"] == "species" and r["value"] == "dog"]
        young = [r for r in rows if r["fact_key"] == "age" and r["value"] == "2 years"]
        self.assertTrue(dog and dog[-1]["action"] == "quarantined")
        self.assertTrue(young and young[-1]["action"] == "quarantined")
        text = _all_text(self.cfg)
        self.assertIn("cat", text)
        self.assertIn("3 years", text)
        self.assertNotIn("Taurus is a dog", text)
        self.assertNotIn("Taurus is 2 years old", text)

    def test_sensitive_value_is_quarantined_and_not_copied(self):
        self._enqueue("My password is hunter2.")
        _drain(self.cfg)

        rows = _results(self.cfg)
        sensitive = [r for r in rows if r["fact_key"] == "sensitive"]
        self.assertTrue(sensitive)
        self.assertEqual(sensitive[-1]["action"], "quarantined")
        self.assertEqual(sensitive[-1]["value"], "[sensitive]")
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 0)
        vault_files = [p for p in Path(self.cfg.vault_root).rglob("*") if p.is_file()]
        self.assertTrue(vault_files, "vault should contain the ledger/database files")
        for path in vault_files:
            self.assertNotIn("hunter2", path.read_text(errors="ignore"))

    def test_ambiguous_vague_and_casual_text_is_ignored(self):
        self._enqueue("Taurus is a cat or dog.")
        self._enqueue("Taurus is fine.")
        self._enqueue("What a nice day, I had pizza for lunch.")
        _drain(self.cfg)

        self.assertEqual(len(_results(self.cfg)), 0)
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 0)

    def test_compaction_summary_is_not_extracted_as_memory(self):
        self._enqueue(COMPACTION_SUMMARY_TEXT)
        _drain(self.cfg)

        self.assertEqual(_results(self.cfg), [])
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 0)
        text = _all_text(self.cfg)
        self.assertNotIn("## Context Recovery", text)
        self.assertNotIn("My sister Ana lives in Lisbon", text)

    def test_compaction_metadata_skips_summary_and_old_copy_but_keeps_authorised_text(self):
        conn = sqlite3.connect(self.cfg.state_db)
        conn.execute("ALTER TABLE messages ADD COLUMN _compressed_summary INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE messages ADD COLUMN compacted INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary, compacted) "
            "VALUES ('s1','user',?,?,1,0)",
            (COMPACTION_SUMMARY_TEXT, time.time() + 500),
        )
        summary_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary, compacted) "
            "VALUES ('s1','user',?,?,0,1)",
            ("My sister Ana lives in Lisbon.\nTaurus is 3 years old.\n", time.time() + 501),
        )
        old_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary, compacted) "
            "VALUES ('s1','user','Taurus is a cat.',?,0,0)",
            (time.time() + 502,),
        )
        normal_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.commit()
        conn.close()

        self._enqueue(COMPACTION_SUMMARY_TEXT, message_id=summary_id)
        self._enqueue("My sister Ana lives in Lisbon.\nTaurus is 3 years old.\n", message_id=old_id)
        self._enqueue("Taurus is a cat.", message_id=normal_id)
        _drain(self.cfg)

        pairs = {(r["fact_key"], r["value"]) for r in _results(self.cfg)}
        self.assertIn(("species", "cat"), pairs)
        self.assertFalse(("location", "Lisbon") in pairs)
        self.assertFalse(("age", "3 years") in pairs)
        self.assertFalse(("relation", "sister") in pairs)
        text = _all_text(self.cfg)
        self.assertNotIn("## Context Recovery", text)
        self.assertNotIn("Lisbon", text)
        self.assertIn("cat", text)

    def test_mid_message_compression_marker_is_not_extracted(self):
        self._enqueue(
            "Context: ⟪HERMES-CONTEXT-COMPRESSION: "
            "1,813 of 2,417 chars omitted here by Hermes's context compressor.⟫"
        )
        _drain(self.cfg)

        self.assertEqual(_results(self.cfg), [])
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 0)

    def test_context_compaction_header_is_not_extracted_without_metadata(self):
        self._enqueue(
            "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted "
            "into the summary below.\n"
            "These are the user's actual words and override any paraphrase of them above.)\n"
            "## Context Recovery\n"
            "The 19 compacted message(s) remain fully preserved in session history.\n"
            "Taurus is a cat.\n"
        )
        _drain(self.cfg)

        self.assertEqual(_results(self.cfg), [])
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 0)

    def test_failed_job_is_not_auto_reprocessed_by_recovery_scan(self):
        conn = sqlite3.connect(self.cfg.state_db)
        cur = conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) "
            "VALUES (?,?,?,?)",
            ("s1", "user", "Taurus is a cat.", time.time() + 200),
        )
        failed_mid = int(cur.lastrowid)
        cur.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
            ("s1", "user", "My friend Sam lives in Cairo.", time.time() + 201),
        )
        new_mid = int(cur.lastrowid)
        conn.commit()
        conn.close()

        self._enqueue("Taurus is a cat.", message_id=failed_mid)
        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            conn.execute(
                "UPDATE extraction_jobs SET status='failed', attempts=? WHERE message_id=?",
                (int(self.cfg.automatic_extraction["max_attempts"]), failed_mid),
            )
            conn.commit()
            conn.close()

        result = recovery_scan(self.cfg, limit=100)
        self.assertGreaterEqual(int(result.get("queued", 0)), 1, result)

        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            rows = conn.execute(
                "SELECT message_id, status FROM extraction_jobs ORDER BY id"
            ).fetchall()
            conn.close()
        failed_jobs = [r for r in rows if r["message_id"] == failed_mid]
        self.assertEqual(len(failed_jobs), 1)
        self.assertEqual(failed_jobs[0]["status"], "failed")
        self.assertTrue(any(r["message_id"] == new_mid for r in rows))

        _drain(self.cfg)
        self.assertIn("Sam", _all_text(self.cfg))

    def test_worker_enabled_does_not_reprocess_failed_job(self):
        conn = sqlite3.connect(self.cfg.state_db)
        cur = conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) "
            "VALUES (?,?,?,?)",
            ("s1", "user", "Taurus is a cat.", time.time() + 300),
        )
        assert cur.lastrowid is not None
        failed_mid = int(cur.lastrowid)
        cur.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
            ("s1", "user", "My friend Sam lives in Cairo.", time.time() + 301),
        )
        assert cur.lastrowid is not None
        new_mid = int(cur.lastrowid)
        conn.commit()
        conn.close()

        self._enqueue("Taurus is a cat.", message_id=failed_mid)
        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            conn.execute(
                "UPDATE extraction_jobs SET status='failed', attempts=? WHERE message_id=?",
                (int(self.cfg.automatic_extraction["max_attempts"]), failed_mid),
            )
            conn.commit()
            conn.close()

        self.cfg.automatic_extraction["worker_enabled"] = True
        self.cfg.automatic_extraction["poll_seconds"] = 0.2
        self.assertTrue(start_worker(self.cfg))
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline:
                with Ledger(self.cfg.ledger_path) as ledger:
                    conn = ledger.connect()
                    row = conn.execute(
                        "SELECT status FROM extraction_jobs WHERE message_id=?",
                        (new_mid,),
                    ).fetchone()
                    conn.close()
                if row is not None and row["status"] == "done":
                    break
                time.sleep(0.1)
        finally:
            stop_worker()

        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            rows = conn.execute(
                "SELECT message_id, status FROM extraction_jobs ORDER BY id"
            ).fetchall()
            conn.close()
        failed_jobs = [r for r in rows if r["message_id"] == failed_mid]
        self.assertEqual(len(failed_jobs), 1)
        self.assertEqual(failed_jobs[0]["status"], "failed")
        self.assertTrue(
            any(r["message_id"] == new_mid and r["status"] == "done" for r in rows)
        )

    def test_recovery_scan_skips_compaction_metadata(self):
        conn = sqlite3.connect(self.cfg.state_db)
        conn.execute("DELETE FROM messages")
        conn.execute("ALTER TABLE messages ADD COLUMN _compressed_summary INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE messages ADD COLUMN compacted INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary, compacted) "
            "VALUES ('s1','user','Taurus is a cat.',?,0,0)",
            (time.time() + 100,),
        )
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, _compressed_summary, compacted) "
            "VALUES ('s1','user','My sister Ana lives in Lisbon.\nTaurus is 3 years old.\n',?,0,1)",
            (time.time() + 101,),
        )
        conn.commit()
        conn.close()

        result = recovery_scan(self.cfg, limit=100)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("queued"), 1, result)
        self.assertEqual(result.get("skipped"), 1, result)
        _drain(self.cfg)
        text = _all_text(self.cfg)
        self.assertIn("cat", text)
        self.assertNotIn("Lisbon", text)

    def test_duplicate_content_creates_only_one_note(self):
        mid = self._enqueue("Taurus is a cat.")
        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            original = conn.execute(
                "SELECT id, content_hash, dedupe_key, status FROM extraction_jobs ORDER BY id LIMIT 1"
            ).fetchone()
            conn.close()
        self.assertEqual(original["status"], "pending")
        # Exact same message ID must not enqueue a second job.
        self._enqueue("Taurus is a cat.", message_id=mid)
        _drain(self.cfg)

        rows = _results(self.cfg)
        self.assertTrue(any(r["fact_key"] == "species" and r["value"] == "cat" for r in rows))
        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            jobs = conn.execute(
                "SELECT COUNT(*) FROM extraction_jobs WHERE message_id=?", (mid,)
            ).fetchone()[0]
            conn.close()
        self.assertEqual(int(jobs), 1)
        self.assertEqual(len([r for r in rows if r["fact_key"] == "species"]), 1)
        self.assertEqual(len(list(iter_notes(self.cfg.memory_root()))), 1)

    def test_queue_survives_restart_and_new_sessions(self):
        self._enqueue("My sister Ana lives in Lisbon.")
        self._enqueue("My friend Sam lives in Cairo.", session_id="s2")
        _drain(self.cfg)

        # Restart: a new Config object, same persistent storage.
        restarted = _new_config(self.root)
        _drain(restarted)
        self.assertIn("Ana", _all_text(restarted))
        self.assertIn("Sam", _all_text(restarted))

        # /new: a different session in the same ledger/vault.
        self._enqueue("My colleague Omar lives in Dubai.", session_id="s3")
        _drain(restarted)
        text = _all_text(restarted)
        self.assertIn("Ana", text)
        self.assertIn("Sam", text)
        self.assertIn("Omar", text)

        before = hashlib.sha256(Path(restarted.state_db).read_bytes()).hexdigest()
        _drain(restarted)
        after = hashlib.sha256(Path(restarted.state_db).read_bytes()).hexdigest()
        self.assertEqual(before, after, "extraction must not write state.db")

    def test_interrupted_job_is_reclaimed_and_processed(self):
        self._enqueue("Taurus is 3 years old.")
        _drain(self.cfg)
        self._enqueue("Taurus is 4 years old.")

        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            job = conn.execute(
                "SELECT id FROM extraction_jobs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            job_id = int(job["id"])
            conn.execute(
                "UPDATE extraction_jobs SET status='running', started_at=?"
                " WHERE id=?",
                (time.time() - 300, job_id),
            )
            conn.commit()
            conn.close()

        queued = recovery_scan(self.cfg, limit=10)
        self.assertTrue(queued.get("ok"), queued)
        self.assertEqual(int(queued.get("queued", 0)), 0)
        self.assertEqual(_job_status(self.cfg, job_id), "pending")

        _drain(self.cfg)
        text = _all_text(self.cfg)
        self.assertIn("4 years", text)
        rows = [r for r in _results(self.cfg) if r["fact_key"] == "age"]
        self.assertEqual(rows[-1]["action"], "updated")

    def test_resource_pressure_defers_then_resumes(self):
        self._enqueue("Taurus is 5 years old.")
        with patch("memory_center.extraction._resource_deferred", return_value=True):
            out = process_one(self.cfg)
        self.assertEqual(out.get("status"), "deferred")

        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            row = conn.execute(
                "SELECT run_after FROM extraction_jobs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            conn.close()
        self.assertGreater(float(row["run_after"]), time.time())

        with patch("memory_center.extraction._resource_deferred", return_value=False):
            with Ledger(self.cfg.ledger_path) as ledger:
                conn = ledger.connect()
                conn.execute("UPDATE extraction_jobs SET run_after=0")
                conn.commit()
                conn.close()
            _drain(self.cfg)

        self.assertIn("5 years", _all_text(self.cfg))

    def test_post_llm_call_enqueues_without_memory_write_tool(self):
        conn = sqlite3.connect(self.cfg.state_db)
        cur = conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) "
            "VALUES (?,?,?,?)",
            ("s1", "user", "My mother is named Maria.", time.time() + 2000),
        )
        message_id = int(cur.lastrowid)
        conn.commit()
        conn.close()

        configure_hooks(self.cfg)
        post_llm_call(
            session_id="s1",
            user_message="My mother is named Maria.",
            timestamp=time.time() + 2000,
            message_id=message_id,
        )
        _drain(self.cfg)

        text = _all_text(self.cfg)
        self.assertIn("Maria", text)
        self.assertIn("mother", text)

        with Ledger(self.cfg.ledger_path) as ledger:
            conn = ledger.connect()
            writes = conn.execute(
                "SELECT COUNT(*) FROM events WHERE action='tool_memory_write'"
            ).fetchone()[0]
            conn.close()
        self.assertEqual(int(writes), 0)


if __name__ == "__main__":
    unittest.main()