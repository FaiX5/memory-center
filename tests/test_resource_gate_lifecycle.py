"""Production resource-gate lifecycle: blocked at load, resumed when load drops.

The gate is exercised with the production thresholds (max_loadavg 1.5,
pause_on_high_load true, 75% memory, 1024 + 1536 MiB index/model budget) but
with temporary vault/ledger/rag paths. No production paths or limits are
changed.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from memory_center import indexer, tools
from memory_center.config import DEFAULTS, Config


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


class ProductionGateLifecycleTests(unittest.TestCase):
    def test_blocked_at_load_and_resumes_when_load_drops(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcgate-") as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "vault" / "memory").mkdir(parents=True)
            (tmp_path / "native").mkdir()

            perf = dict(DEFAULTS["performance"])
            # The production thresholds from config.yaml; unchanged.
            perf.update(
                {
                    "auto_memory_ops": "allow",
                    "max_loadavg": 1.5,
                    "pause_on_high_load": True,
                    "max_memory_pct": 75,
                    "index_memory_mb": 1024,
                    "model_memory_mb": 1536,
                    "max_threads": 2,
                }
            )

            cfg = Config.from_mapping(
                {
                    "enabled": True,
                    "vault_root": str(tmp_path / "vault"),
                    "memory_dir": "memory",
                    "ledger_path": str(tmp_path / "ledger.sqlite3"),
                    "versions_dir": "_memory_center/versions",
                    "local_rag_db": str(tmp_path / "localrag" / "memory.db"),
                    "projects_db": str(tmp_path / "projects.sqlite3"),
                    "state_db": str(tmp_path / "state.db"),
                    "native_memory_dir": str(tmp_path / "native"),
                    "performance": perf,
                    "write": {"index_after_write": False, "allow_update": True, "allow_delete": False},
                    "indexer": {
                        "manifest_path": str(tmp_path / "indexer.json"),
                        "queue_enabled": True,
                        "worker_enabled": False,
                    },
                }
            )

            created = tools.memory_write(
                cfg, "fact", "Gate probe", "The gate probe contains gateprobe-alpha."
            )
            self.assertTrue(created["ok"], created)
            rel = os.path.relpath(created["path"], cfg.vault_root)

            store = FakeStore()
            svc = FakeService(store)
            idx = indexer.Indexer(
                cfg,
                store=store,
                embedder=object(),
                service=svc,
                manifest_path=str(tmp_path / "indexer.json"),
            )

            # Production gate: high load must block and queue the change.
            with mock.patch("memory_center.indexer.os.getloadavg", return_value=(99.0, 99.0, 99.0)):
                blocked = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
            self.assertFalse(blocked["ok"], blocked)
            self.assertEqual(blocked["status"], "blocked", blocked)
            self.assertIn("loadavg", blocked["reason"], blocked)
            self.assertGreaterEqual(blocked.get("queued", 0), 1, blocked)
            self.assertEqual(store.rows, {}, "blocked run must not index anything")

            # Load drops: the queued change must be indexed on the next job.
            idx.enqueue(rel, reason="gate-resume")
            with mock.patch("memory_center.indexer.os.getloadavg", return_value=(0.1, 0.1, 0.1)):
                resumed = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
            self.assertTrue(resumed["ok"], resumed)
            key = f"vault:{rel}"
            self.assertIn(key, store.rows, store.rows.keys())
            self.assertIn("gateprobe-alpha", store.rows[key])


if __name__ == "__main__":
    unittest.main()