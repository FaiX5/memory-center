"""Regression: the archive worker must use the configured ledger.

The bug was in run_archive_worker(): it constructed Ledger(cfg) instead of
Ledger(cfg.ledger_path), so it scanned an empty/different database while the
real pending jobs stayed in the configured ledger.  Every test uses a temporary
vault, ledger and state.db; no production store or service is touched.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from memory_center.archival import (
    ArchiveWorker,
    archive_worker_stats,
    run_archive_worker,
    scan_state_archives,
    start_archive_worker,
    stop_archive_worker,
)
from memory_center.config import Config
from memory_center.ledger import Ledger


class ArchiveWorkerLedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="mc-archive-worker-"))
        self.cfg = Config.from_mapping(
            {
                "enabled": True,
                "vault_root": str(self.root / "vault"),
                "memory_dir": "memory",
                "ledger_path": str(self.root / "ledger.sqlite3"),
                "versions_dir": "_memory_center/versions",
                "local_rag_db": str(self.root / "rag.db"),
                "projects_db": str(self.root / "projects.sqlite3"),
                "state_db": str(self.root / "state.db"),
                "namespace": "vault",
                "session_archive": {
                    "enabled": True,
                    "root": "Sessions/Hermes",
                    "state_db": str(self.root / "archive_state.db"),
                    "vault_root": str(self.root / "vault"),
                    "worker": {
                        "enabled": True,
                        "poll_seconds": 0.2,
                        "max_sessions_per_run": 1,
                        "max_seconds": 10,
                        "lease_seconds": 60,
                        "heartbeat_seconds": 5,
                        "idle_after_seconds": 0,
                    },
                    "index": {
                        "namespace": "hermes_archive",
                        "manifest_path": str(self.root / "sessions-index.json"),
                        "queue_enabled": True,
                        "worker_enabled": False,
                    },
                },
            }
        )

        archive_db = Path(self.cfg.session_archive["state_db"])
        conn = sqlite3.connect(archive_db)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, "
            "created_at REAL, updated_at REAL)"
        )
        conn.execute(
            "INSERT INTO sessions VALUES ('s1', 'Test session', 1000, 1000)"
        )
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, "
            "role TEXT, content TEXT, timestamp REAL)"
        )
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content, timestamp) "
            "VALUES (1, 's1', 'user', 'Taurus is a cat.', 1000)"
        )
        conn.commit()
        conn.close()

        with Ledger(self.cfg.ledger_path) as ledger:
            ledger.enqueue_archive(
                "s1",
                content_hash="test",
                message_count=1,
                last_message_id=1,
            )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_run_archive_worker_uses_configured_ledger(self) -> None:
        out = run_archive_worker(self.cfg, limit=1, max_seconds=10)
        self.assertEqual(out.get("processed"), 1, out)

        with Ledger(self.cfg.ledger_path) as ledger:
            index = ledger.archive_index_get("s1")
        self.assertIsNotNone(index, "archive index row missing")
        self.assertEqual(int(index["last_message_id"]), 1)

        transcript = Path(index["path"])
        self.assertTrue(transcript.exists(), f"missing transcript: {transcript}")
        card = transcript.parent / "_index" / "s1.md"
        self.assertTrue(card.exists(), f"missing index card: {card}")


class PersistentArchiveWorkerTest(unittest.TestCase):
    """The production worker must be one persistent loop, not one-shot threads."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="mc-archive-worker-loop-"))
        self.cfg = Config.from_mapping(
            {
                "enabled": True,
                "vault_root": str(self.root / "vault"),
                "memory_dir": "memory",
                "ledger_path": str(self.root / "ledger.sqlite3"),
                "versions_dir": "_memory_center/versions",
                "local_rag_db": str(self.root / "rag.db"),
                "projects_db": str(self.root / "projects.sqlite3"),
                "state_db": str(self.root / "state.db"),
                "namespace": "vault",
                "session_archive": {
                    "enabled": True,
                    "root": "Sessions/Hermes",
                    "state_db": str(self.root / "archive_state.db"),
                    "vault_root": str(self.root / "vault"),
                    "worker": {
                        "enabled": True,
                        "poll_seconds": 0.2,
                        "max_sessions_per_run": 1,
                        "max_seconds": 10,
                        "lease_seconds": 60,
                        "heartbeat_seconds": 5,
                        "idle_after_seconds": 0,
                    },
                    "index": {
                        "namespace": "hermes_archive",
                        "manifest_path": str(self.root / "sessions-index.json"),
                        "queue_enabled": True,
                        "worker_enabled": False,
                    },
                },
            }
        )
        archive_db = Path(self.cfg.session_archive["state_db"])
        conn = sqlite3.connect(archive_db)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, "
            "started_at REAL, last_activity_at REAL)"
        )
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "session_id TEXT, role TEXT, content TEXT, timestamp REAL)"
        )
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        stop_archive_worker(timeout=2.0)
        shutil.rmtree(self.root, ignore_errors=True)

    def _add_session(self, session_id: str, message_count: int = 1) -> int:
        conn = sqlite3.connect(self.cfg.session_archive["state_db"])
        try:
            ts = 1700000000.0
            conn.execute(
                "INSERT INTO sessions VALUES (?,?,?,?)",
                (session_id, session_id, ts, ts),
            )
            last_id = 0
            for i in range(message_count):
                cur = conn.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) "
                    "VALUES (?,?,?,?)",
                    (session_id, "user", f"{session_id} message {i}", ts + i),
                )
                last_id = int(cur.lastrowid)
            conn.commit()
            return last_id
        finally:
            conn.close()

    def _enqueue(self, session_id: str, last_message_id: int, count: int = 1) -> None:
        with Ledger(self.cfg.ledger_path) as ledger:
            ledger.enqueue_archive(
                session_id,
                content_hash=f"h-{session_id}",
                message_count=count,
                last_message_id=last_message_id,
            )

    def _wait_done(self, session_id: str, timeout: float = 8.0) -> dict:
        deadline = time.time() + timeout
        stats: dict = {}
        while time.time() < deadline:
            stats = archive_worker_stats(self.cfg)
            if stats.get("ok") and stats.get("counts", {}).get("done"):
                return stats
            time.sleep(0.05)
        self.fail(f"archive worker did not finish {session_id}: {stats}")
        return stats

    def _worker_threads(self) -> list[threading.Thread]:
        return [t for t in threading.enumerate() if t.name == "hermes-archive-worker"]

    def test_start_processes_pending_job_and_blocks_duplicates(self) -> None:
        last = self._add_session("s1", 2)
        self._enqueue("s1", last, 2)

        self.assertTrue(start_archive_worker(self.cfg))
        self.assertTrue(start_archive_worker(self.cfg))
        self.assertEqual(len(self._worker_threads()), 1, self._worker_threads())

        stats = self._wait_done("s1")
        self.assertTrue(stats["running"])
        self.assertEqual(stats["counts"].get("done"), 1, stats)
        with Ledger(self.cfg.ledger_path) as ledger:
            index = ledger.archive_index_get("s1")
        self.assertIsNotNone(index, "archive index row missing")
        self.assertTrue(Path(str(index["path"])).exists(), index["path"])

    def test_worker_sleeps_when_idle_then_processes_new_session(self) -> None:
        self.assertTrue(start_archive_worker(self.cfg))
        time.sleep(0.7)
        stats = archive_worker_stats(self.cfg)
        self.assertTrue(stats["running"], stats)
        self.assertEqual(stats["pending"], 0, stats)

        self._add_session("s2", 2)
        stats = self._wait_done("s2")
        self.assertTrue(stats["running"])
        self.assertEqual(stats["counts"].get("done"), 1, stats)
        with Ledger(self.cfg.ledger_path) as ledger:
            self.assertIsNotNone(ledger.archive_index_get("s2"))

    def test_resource_gate_defers_job_until_clear(self) -> None:
        last = self._add_session("s1", 1)
        self._enqueue("s1", last, 1)
        blocked = {
            "ok": False,
            "reasons": ["test_pressure"],
            "load1": 99.0,
            "memory_used_pct": 99.0,
            "vault_free_pct": 100.0,
        }
        with patch.object(ArchiveWorker, "_resource_ok", return_value=blocked):
            self.assertTrue(start_archive_worker(self.cfg))
            time.sleep(1.0)
            stats = archive_worker_stats(self.cfg)
            self.assertTrue(stats["running"], stats)
            self.assertEqual(stats["counts"].get("pending"), 1, stats)
            self.assertNotIn("done", stats["counts"], stats)

        # Resource pressure clears; the same persistent worker must pick it up.
        stats = self._wait_done("s1")
        self.assertEqual(stats["counts"].get("done"), 1, stats)

    def test_stop_is_clean_and_restart_recovers(self) -> None:
        last = self._add_session("s1", 1)
        self._enqueue("s1", last, 1)
        self.assertTrue(start_archive_worker(self.cfg))
        self._wait_done("s1")

        stop_archive_worker(timeout=2.0)
        self.assertFalse(archive_worker_stats(self.cfg)["running"])
        self.assertEqual(len(self._worker_threads()), 0)

        # Restart must start one new worker and recover the new backlog.
        self._add_session("s2", 1)
        self.assertTrue(start_archive_worker(self.cfg))
        self.assertEqual(len(self._worker_threads()), 1)
        stats = self._wait_done("s2")
        self.assertTrue(stats["running"])
        self.assertEqual(stats["counts"].get("done"), 1, stats)
        stop_archive_worker(timeout=2.0)

    def test_resource_ok_uses_existing_performance_limits(self) -> None:
        worker = ArchiveWorker(self.cfg)
        with patch(
            "memory_center.performance.current_usage",
            return_value={"load1": 9.0, "memory_used_pct": 99.0},
        ):
            gate = worker._resource_ok()
        self.assertFalse(gate["ok"], gate)
        self.assertTrue(any("load1" in reason for reason in gate["reasons"]), gate)
        self.assertTrue(
            any("memory_used" in reason for reason in gate["reasons"]), gate
        )


class ArchiveWorkerDrainTest(unittest.TestCase):
    """The worker must drain a real backlog, not just one synthetic job.

    Uses the production state.db column names (started_at/last_activity_at) and
    21 pending jobs so the old one-page/ledger-path failures cannot hide.
    """

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="mc-archive-drain-"))
        self.cfg = Config.from_mapping(
            {
                "enabled": True,
                "vault_root": str(self.root / "vault"),
                "memory_dir": "memory",
                "ledger_path": str(self.root / "ledger.sqlite3"),
                "versions_dir": "_memory_center/versions",
                "local_rag_db": str(self.root / "rag.db"),
                "projects_db": str(self.root / "projects.sqlite3"),
                "state_db": str(self.root / "state.db"),
                "namespace": "vault",
                "session_archive": {
                    "enabled": True,
                    "root": "Sessions/Hermes",
                    "state_db": str(self.root / "archive_state.db"),
                    "vault_root": str(self.root / "vault"),
                    "worker": {
                        "enabled": True,
                        "poll_seconds": 0.2,
                        "max_sessions_per_run": 21,
                        "max_seconds": 60,
                        "lease_seconds": 60,
                        "heartbeat_seconds": 5,
                        "idle_after_seconds": 0,
                    },
                    "index": {"enabled": False},
                },
            }
        )

        archive_db = Path(self.cfg.session_archive["state_db"])
        conn = sqlite3.connect(archive_db)
        # Production Hermes schema: started_at / last_activity_at.
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, "
            "started_at REAL, last_activity_at REAL)"
        )
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "session_id TEXT, role TEXT, content TEXT, timestamp REAL)"
        )
        for i in range(21):
            sid = f"sess{i:02d}"
            ts = 1700000000 + i
            conn.execute(
                "INSERT INTO sessions VALUES (?,?,?,?)", (sid, f"session {i}", ts, ts)
            )
            for j in range(2):
                conn.execute(
                    "INSERT INTO messages (session_id, role, content, timestamp) "
                    "VALUES (?,?,?,?)",
                    (sid, "user", f"message {i}-{j}", ts),
                )
        conn.commit()
        conn.close()

        with Ledger(self.cfg.ledger_path) as ledger:
            for i in range(21):
                ledger.enqueue_archive(
                    f"sess{i:02d}",
                    content_hash=f"h{i}",
                    message_count=2,
                    last_message_id=i * 2 + 2,
                )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_run_archive_worker_drains_all_pending_jobs(self) -> None:
        # No ledger argument: this is the exact hooks._archive_tick call path
        # that used to build Ledger(cfg) and fail.
        out = run_archive_worker(self.cfg, limit=21, max_seconds=60)
        self.assertEqual(out.get("processed"), 21, out)

        con = sqlite3.connect(self.cfg.ledger_path)
        try:
            statuses = dict(
                con.execute(
                    "SELECT status, COUNT(*) FROM archive_jobs GROUP BY status"
                ).fetchall()
            )
            indexed = con.execute("SELECT COUNT(*) FROM archive_index").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(statuses, {"done": 21}, statuses)
        self.assertEqual(indexed, 21, indexed)

        index = Ledger(self.cfg.ledger_path).archive_index_get("sess20")
        self.assertIsNotNone(index, "newest session missing from archive index")
        assert index is not None
        index_path = Path(str(index["path"]))
        self.assertTrue(index_path.exists(), index_path)
        self.assertTrue((index_path.parent / "_index" / "sess20.md").exists())

    def test_scan_past_indexed_sessions_drains_backlog(self) -> None:
        # Pre-index the newest 20, leaving only the oldest unarchived.  A
        # windowed scan that pages only the newest 20 would enqueue nothing.
        with Ledger(self.cfg.ledger_path) as ledger:
            for i in range(21):
                ledger.enqueue_archive(
                    f"sess{i:02d}",
                    content_hash=f"h{i}",
                    message_count=2,
                    last_message_id=i * 2 + 2,
                )
            for i in range(1, 21):
                ledger.archive_index_upsert(
                    f"sess{i:02d}",
                    path=str(self.root / "vault" / "Archive" / f"{i:02d}.md"),
                    content_hash=f"c{i:02d}",
                    message_count=2,
                    last_message_id=i * 2 + 2,
                )
                (self.root / "vault" / "Archive").mkdir(parents=True, exist_ok=True)
                (self.root / "vault" / "Archive" / f"{i:02d}.md").write_text("# archived\n")

        out = scan_state_archives(self.cfg, max_sessions=1)
        self.assertEqual(out.get("enqueued"), 1, out)
        self.assertIn("sess00", out.get("session_ids", []))


class ArchiveWorkerPlaceholderConfigTest(unittest.TestCase):
    """Default @hermes@ paths must resolve without a Config.hermes_root."""

    def test_default_hermes_placeholder_config_starts_and_drains(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mc-archive-ph-") as tmp:
            herm = Path(tmp) / "hermes"
            (herm / "memory-center").mkdir(parents=True)
            vault = Path(tmp) / "vault"
            vault.mkdir()

            with patch.dict(os.environ, {"HERMES_HOME": str(herm)}):
                cfg = Config.from_mapping(
                    {
                        "enabled": True,
                        "vault_root": str(vault),
                        "memory_dir": "memory",
                        "ledger_path": "@hermes@/memory-center/ledger.sqlite3",
                        "state_db": "@hermes@/state.db",
                        "namespace": "vault",
                        "session_archive": {
                            "enabled": True,
                            "root": "Sessions/Hermes",
                            "state_db": "@hermes@/state.db",
                            "vault_root": str(vault),
                            "worker": {
                                "enabled": True,
                                "max_sessions_per_run": 3,
                                "max_seconds": 30,
                                "lease_seconds": 60,
                            },
                            "index": {"enabled": False},
                        },
                    }
                )

                conn = sqlite3.connect(cfg.state_db)
                conn.execute(
                    "CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, "
                    "started_at REAL, last_activity_at REAL)"
                )
                conn.execute(
                    "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "session_id TEXT, role TEXT, content TEXT, timestamp REAL)"
                )
                for i in range(3):
                    sid = f"ph{i}"
                    ts = 1700000000 + i
                    conn.execute(
                        "INSERT INTO sessions VALUES (?,?,?,?)",
                        (sid, f"placeholder {i}", ts, ts),
                    )
                    conn.execute(
                        "INSERT INTO messages (session_id, role, content, timestamp) "
                        "VALUES (?,?,?,?)",
                        (sid, "user", f"placeholder message {i}", ts),
                    )
                conn.commit()
                conn.close()

                with Ledger(cfg.ledger_path) as ledger:
                    for i in range(3):
                        ledger.enqueue_archive(
                            f"ph{i}",
                            content_hash=f"ph-h{i}",
                            message_count=1,
                            last_message_id=i + 1,
                        )

                # Same call shape as the production tick: no ledger argument.
                out = run_archive_worker(cfg, limit=3, max_seconds=30)
                self.assertEqual(out.get("processed"), 3, out)

                scanned = scan_state_archives(cfg)
                self.assertTrue(scanned.get("ok"), scanned)


if __name__ == "__main__":
    unittest.main()
