"""Batch F: persistent project/task tracking tests (isolated temp DB)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from memory_center import projects as pt  # noqa: E402


class ProjectsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(os.environ.get("MC_TEST_TMP", "/tmp/mc_projects_test"))
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.db = str(self.tmp / "projects.sqlite3")
        if os.path.exists(self.db):
            os.unlink(self.db)

    def test_create_get_update_milestones_decisions(self) -> None:
        created = pt.create(self.db, "Memory Center rollout", "Phases 4-6")
        self.assertTrue(created["ok"])
        project = created["project"]
        self.assertEqual(project["status"], "active")
        self.assertEqual(len(project["milestones"]), 0)

        ms = pt.add_milestone(self.db, project["id"], "Enable plugin", done=False)
        self.assertTrue(ms["ok"])
        ms2 = pt.add_milestone(self.db, project["id"], "End-to-end Telegram", due="2026-12-12")
        self.assertTrue(ms2["ok"])
        done = pt.set_milestone(self.db, project["id"], ms["milestone"]["id"], done=True)
        self.assertTrue(done["ok"])
        self.assertTrue(done["milestone"]["done"])

        dec = pt.add_decision(self.db, project["id"], "Keep retrieval read-only", "No writes from the dashboard")
        self.assertTrue(dec["ok"])

        updated = pt.update(self.db, project["id"], status="blocked")
        self.assertTrue(updated["ok"])
        self.assertEqual(updated["project"]["status"], "blocked")

        fetched = pt.get(self.db, project["id"])
        self.assertTrue(fetched["ok"])
        self.assertEqual(len(fetched["project"]["milestones"]), 2)
        self.assertEqual(len(fetched["project"]["decisions"]), 1)
        self.assertTrue(any(m["done"] for m in fetched["project"]["milestones"]))

        listing = pt.list_projects(self.db, status="blocked")
        self.assertTrue(listing["ok"])
        self.assertEqual(listing["count"], 1)

    def test_persistence_across_connections(self) -> None:
        created = pt.create(self.db, "Persistence")
        pid = created["project"]["id"]
        pt.add_decision(self.db, pid, "Survives restart")
        # New connection, same file.
        again = pt.get(self.db, pid)
        self.assertTrue(again["ok"])
        self.assertEqual(len(again["project"]["decisions"]), 1)

    def test_rejects_bad_status_and_missing_project(self) -> None:
        created = pt.create(self.db, "Bad status")
        bad = pt.update(self.db, created["project"]["id"], status="deleted")
        self.assertFalse(bad["ok"])
        missing = pt.get(self.db, "prj_does_not_exist")
        self.assertFalse(missing["ok"])
        orphan = pt.add_decision(self.db, "prj_missing", "x")
        self.assertFalse(orphan["ok"])

    def test_audit_trail(self) -> None:
        created = pt.create(self.db, "Audited")
        pt.add_decision(self.db, created["project"]["id"], "Record me")
        events = pt.audit_trail(self.db, created["project"]["id"], limit=50)
        self.assertTrue(events["ok"])
        actions = {e["action"] for e in events["events"]}
        self.assertIn("project_create", actions)
        self.assertIn("decision_add", actions)


if __name__ == "__main__":
    unittest.main()