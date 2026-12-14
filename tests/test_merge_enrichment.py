"""Phase 6F.2 isolated validation: entity-aware merging.

Every test runs against a temporary vault/ledger/state.db.  No production
memory, production ledger, gateway, service or Hermes core is touched.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from memory_center import merge, tools
from memory_center.config import Config
from memory_center.extraction import ensure_initialized, enqueue_turn, process_one
from memory_center.ledger import Ledger
from memory_center.projects import create as create_project
from memory_center.vault import content_hash, iter_notes, read_note


def _new_config(root: Path) -> Config:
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
            "write": {"index_after_write": False},
            "automatic_extraction": {
                "enabled": True,
                "worker_enabled": False,
                "poll_seconds": 0.2,
                "max_facts_per_turn": 5,
                "max_pending": 200,
                "max_attempts": 5,
                "defer_grace_seconds": 30,
                "job_lease_seconds": 120,
            },
        }
    )


class MergeEnrichmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = _new_config(self.root)
        ensure_initialized(self.cfg)
        with Ledger(self.cfg.ledger_path) as ledger:
            ledger.set_meta("initialized_at", "0")
        self._msg = 1000

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def _next_id(self) -> int:
        self._msg += 1
        return self._msg

    def _seed_message(self, content: str, session: str, message_id: int, timestamp: float) -> None:
        """Hermes persists the turn in state.db before background extraction."""
        import sqlite3

        conn = sqlite3.connect(self.cfg.state_db)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS messages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, "
            "content TEXT, timestamp REAL)"
        )
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content, timestamp) VALUES (?,?,?,?,?)",
            (message_id, session, "user", content, timestamp),
        )
        conn.commit()
        conn.close()

    def _auto(self, content: str, session: str = "s1", message_id: int | None = None) -> None:
        message_id = message_id or self._next_id()
        self._seed_message(content, session, message_id, time.time())
        queued = enqueue_turn(
            self.cfg,
            session_id=session,
            user_message=content,
            message_id=message_id,
            timestamp=time.time(),
            source="test",
        )
        self.assertTrue(queued.get("ok"), queued)
        deadline = time.time() + 15
        while time.time() < deadline:
            out = process_one(self.cfg)
            if out.get("status") == "idle":
                return
            if out.get("status") == "deferred":
                time.sleep(0.05)
                continue
            time.sleep(0.02)
        self.fail(f"extraction worker did not drain for: {content!r}")

    def _notes(self) -> list:
        return sorted(iter_notes(self.cfg.memory_root()), key=lambda n: (n.title, n.memory_id))

    def _note(self, memory_id: str):
        return read_note(self.cfg.note_path(memory_id))

    def _facts(self, note) -> list[dict]:
        return [item for item in (merge._parse_fact_line(line) for line in note.body.splitlines() if line.startswith("- ")) if item]

    def _fact_value(self, note, key: str) -> str | None:
        for item in self._facts(note):
            if merge._norm(item["key"]) == merge._norm(key):
                return item["value"]
        return None

    def _create(self, title: str, body: str, **kwargs) -> str:
        result = tools.memory_write(self.cfg, "fact", title, body, **kwargs)
        self.assertTrue(result.get("ok"), result)
        return result["memory_id"]

    # -- 1. automatic and explicit on the same entity ----------------------
    def test_automatic_then_explicit_enrich_same_entity(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat. She lives with me.")
        self._auto("Taurus is 3 years old.")

        note = self._note(memory_id)
        self.assertEqual(note.memory_id, memory_id)
        self.assertIn("Taurus is my pet cat.", note.body)
        self.assertEqual(self._fact_value(note, "age"), "3 years")
        self.assertEqual(len([n for n in self._notes() if n.title == "Taurus"]), 1)
        before_hash = note.content_hash

        result = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 4 years old.", memory_id=memory_id, merge=True
        )
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("memory_id"), memory_id)
        self.assertEqual(result.get("action"), "updated")

        note = self._note(memory_id)
        self.assertEqual(note.memory_id, memory_id)
        self.assertIn("Taurus is my pet cat.", note.body)
        self.assertEqual(self._fact_value(note, "age"), "4 years")
        self.assertTrue(
            (Path(self.cfg.versions_root()) / memory_id / f"{before_hash}.md").exists(),
            "pre-merge snapshot must be preserved",
        )

    # -- 2. enrichment across conversations --------------------------------
    def test_enrichment_across_conversations(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        self._auto("Taurus is 3 years old.", session="alpha")
        self._auto("Taurus uses a Raspberry Pi 4.", session="beta")
        self._auto("Taurus is a cat.", session="gamma")

        note = self._note(memory_id)
        self.assertEqual(note.memory_id, memory_id)
        self.assertEqual(self._fact_value(note, "age"), "3 years")
        self.assertEqual(self._fact_value(note, "hardware"), "a Raspberry Pi 4")
        self.assertEqual(self._fact_value(note, "species"), "cat")
        self.assertEqual(len([n for n in self._notes() if n.title == "Taurus"]), 1)

    # -- 3. multiple attributes in one message -----------------------------
    def test_multiple_attributes_in_one_message(self) -> None:
        self._auto("Taurus is 3 years old. Taurus is a cat. Taurus uses a Raspberry Pi 4.")
        matches = [n for n in self._notes() if n.title == "Taurus"]
        self.assertEqual(len(matches), 1)
        note = matches[0]
        self.assertEqual(self._fact_value(note, "age"), "3 years")
        self.assertEqual(self._fact_value(note, "species"), "cat")
        self.assertEqual(self._fact_value(note, "hardware"), "a Raspberry Pi 4")
        self.assertEqual(len(self._facts(note)), 3)

    # -- 4. preferences, relationships and technical projects ---------------
    def test_preferences_relationships_and_projects(self) -> None:
        self._auto("I prefer tea over coffee.")
        self._auto("I prefer tea over coffee.")  # duplicate must not create a second note
        prefs = [n for n in self._notes() if n.type == "preference"]
        self.assertEqual(len(prefs), 1)
        self.assertIn("tea", prefs[0].title.lower())

        self._auto("My sister Ana lives in Lisbon. Ana is a doctor.")
        ana = [n for n in self._notes() if n.title == "Ana"]
        self.assertEqual(len(ana), 1)
        self.assertEqual(self._fact_value(ana[0], "relation"), "sister")
        self.assertEqual(self._fact_value(ana[0], "location"), "Lisbon")

        # A project row must not shadow an existing note of the same title.
        create_project(self.cfg.projects_db, "Blue Falcon 830", "solar project")
        project_note_id = self._create("Blue Falcon 830", "Blue Falcon 830 is my solar project.")
        self._auto("Blue Falcon 830 uses a Raspberry Pi 4.")
        note = self._note(project_note_id)
        self.assertEqual(note.memory_id, project_note_id)
        self.assertEqual(self._fact_value(note, "hardware"), "a Raspberry Pi 4")
        self.assertEqual(len([n for n in self._notes() if n.title == "Blue Falcon 830"]), 1)

    # -- 5. similar names --------------------------------------------------
    def test_similar_names_exact_match_wins(self) -> None:
        taurus = self._create("Taurus", "Taurus is my pet cat.")
        taurus_jr = self._create("Taurus Jr", "Taurus Jr is a different cat.")
        self._auto("Taurus is 6 years old.")

        note = self._note(taurus)
        self.assertEqual(note.memory_id, taurus)
        self.assertEqual(self._fact_value(note, "age"), "6 years")
        self.assertNotIn("Taurus Jr", note.body)
        self.assertNotIn("- age ||| 6 years", self._note(taurus_jr).body)

    def test_identical_titles_are_ambiguous_and_quarantined(self) -> None:
        self._create("Taurus", "First Taurus note.")
        self._create("Taurus", "Second Taurus note.")
        before = len(list((Path(self.cfg.vault_root) / "quarantine").glob("*.md"))) if (Path(self.cfg.vault_root) / "quarantine").exists() else 0
        self._auto("Taurus is 9 years old.")
        quarantine_dir = Path(self.cfg.vault_root) / "quarantine"
        after = len(list(quarantine_dir.glob("*.md"))) if quarantine_dir.exists() else 0
        self.assertGreater(after, before)
        # Neither note was silently overwritten.
        bodies = [n.body for n in self._notes() if n.title == "Taurus"]
        self.assertTrue(any("First Taurus note." in b for b in bodies))
        self.assertTrue(any("Second Taurus note." in b for b in bodies))

    # -- 6. age regression and explicit correction --------------------------
    def test_age_regression_quarantined_and_explicit_correction(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        self._auto("Taurus is 3 years old.")
        self.assertEqual(self._fact_value(self._note(memory_id), "age"), "3 years")

        before = self._note(memory_id).body
        self._auto("Taurus is 2 years old.")
        self.assertEqual(self._note(memory_id).body, before, "regression must not overwrite age")
        quarantine_dir = Path(self.cfg.vault_root) / "quarantine"
        self.assertTrue(any("age does not advance" in p.read_text() for p in quarantine_dir.glob("*.md")))

        current = self._note(memory_id).content_hash
        result = tools.memory_update(
            self.cfg,
            memory_id,
            current,
            "Taurus is not 3 years old, he is 4 years old.",
            merge=True,
        )
        self.assertTrue(result.get("ok"), result)
        note = self._note(memory_id)
        self.assertEqual(self._fact_value(note, "age"), "4 years")
        self.assertIn("Taurus is my pet cat.", note.body)
        self.assertEqual(note.memory_id, memory_id)

    # -- 7. corrections, rollback and hash guards ---------------------------
    def test_correction_rollback_and_hash_guards(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        stale = self._note(memory_id).content_hash

        rejected = tools.memory_update(self.cfg, memory_id, "0" * 64, "Stale replacement.")
        self.assertFalse(rejected.get("ok"))
        self.assertEqual(rejected.get("error"), "hash_mismatch")
        self.assertEqual(self._note(memory_id).body, "Taurus is my pet cat.")

        replaced = tools.memory_update(self.cfg, memory_id, stale, "Replacement body.")
        self.assertTrue(replaced.get("ok"), replaced)
        self.assertEqual(self._note(memory_id).body, "Replacement body.")
        self.assertEqual(replaced.get("old_hash"), stale)
        self.assertEqual(replaced.get("new_hash"), content_hash("Replacement body."))
        snapshots = list((Path(self.cfg.versions_root()) / memory_id).glob("*.md"))
        self.assertTrue(any(p.stem == stale for p in snapshots), "old hash must be preserved as a version snapshot")

        # A merge after the replacement uses the new hash and preserves the new body.
        new_hash = self._note(memory_id).content_hash
        merged = tools.memory_update(
            self.cfg, memory_id, new_hash, "Taurus is 7 years old.", merge=True
        )
        self.assertTrue(merged.get("ok"), merged)
        note = self._note(memory_id)
        self.assertTrue(note.body.startswith("Replacement body."))
        self.assertEqual(self._fact_value(note, "age"), "7 years")

    # -- 8. duplicate prevention -------------------------------------------
    def test_duplicate_prevention(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        count_before = len(self._notes())

        # Same title and body dedupes to the stable id before any enrichment.
        dup = tools.memory_write(self.cfg, "fact", "Taurus", "Taurus is my pet cat.")
        self.assertTrue(dup.get("ok"), dup)
        self.assertEqual(dup.get("memory_id"), memory_id)
        self.assertEqual(len(self._notes()), count_before)

        self._auto("Taurus is 3 years old.")
        self._auto("Taurus is 3 years old.")
        self.assertEqual(len(self._notes()), count_before, "duplicate fact must not create a note")
        note = self._note(memory_id)
        self.assertEqual(sum(1 for f in self._facts(note) if f["key"] == "age"), 1)

    # -- 9. concurrent merges ----------------------------------------------
    def test_concurrent_merges_do_not_lose_facts(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        barrier = threading.Barrier(2)
        errors: list[str] = []

        def worker(text: str) -> None:
            try:
                barrier.wait(timeout=10)
                result = tools.memory_write(
                    self.cfg, "fact", "Taurus", text, memory_id=memory_id, merge=True
                )
                if not result.get("ok"):
                    errors.append(repr(result))
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [
            threading.Thread(target=worker, args=("Taurus is 8 years old.",)),
            threading.Thread(target=worker, args=("Taurus is orange.",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(errors, [])
        note = self._note(memory_id)
        self.assertEqual(self._fact_value(note, "age"), "8 years")
        self.assertIsNotNone(self._fact_value(note, "description"), "orange fact must be preserved")
        self.assertIn("Taurus is my pet cat.", note.body)

    def test_stale_expected_hash_is_rejected_under_race(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        old_hash = self._note(memory_id).content_hash
        # Simulate another writer committing between the read and the update.
        other = tools.memory_update(self.cfg, memory_id, old_hash, "Other writer's body.")
        self.assertTrue(other.get("ok"), other)

        stale = tools.memory_update(self.cfg, memory_id, old_hash, "Late writer's body.")
        self.assertFalse(stale.get("ok"))
        self.assertEqual(stale.get("error"), "hash_mismatch")
        self.assertEqual(self._note(memory_id).body, "Other writer's body.")

    # -- 10. unrelated fields preserved -------------------------------------
    def test_preserves_unrelated_fields(self) -> None:
        memory_id = self._create(
            "Taurus",
            "Taurus is my pet cat. She lives with me.",
            project="Blue Falcon 830",
            tags=["pet", "cat"],
            confidence=0.7,
        )
        self._auto("Taurus is 3 years old.")
        self._auto("Taurus is a cat.")
        before = self._note(memory_id)

        result = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 4 years old.", memory_id=memory_id, merge=True
        )
        self.assertTrue(result.get("ok"), result)
        after = self._note(memory_id)
        self.assertEqual(after.memory_id, memory_id)
        self.assertEqual(after.meta["project"], "Blue Falcon 830")
        self.assertEqual(after.meta["tags"], ["pet", "cat"])
        self.assertAlmostEqual(float(after.meta["confidence"]), 0.7)
        self.assertIn("Taurus is my pet cat. She lives with me.", after.body)
        self.assertEqual(self._fact_value(after, "species"), "cat")
        self.assertEqual(self._fact_value(after, "age"), "4 years")
        self.assertNotEqual(after.content_hash, before.content_hash)

    # -- 11. sensitive filtering -------------------------------------------
    def test_sensitive_quarantined_not_copied(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        before = self._note(memory_id).body
        result = tools.memory_write(
            self.cfg,
            "fact",
            "Taurus",
            "My password is hunter2secretvalue.",
            memory_id=memory_id,
            merge=True,
        )
        self.assertEqual(result.get("action"), "quarantined")
        self.assertEqual(self._note(memory_id).body, before)
        vault_text = "\n".join(p.read_text() for p in Path(self.cfg.vault_root).rglob("*.md"))
        self.assertNotIn("hunter2secretvalue", vault_text)
        self.assertIn("[sensitive]", "\n".join(p.read_text() for p in (Path(self.cfg.vault_root) / "quarantine").glob("*.md")))

    # -- 12. explicit contract and opt-in -----------------------------------
    def test_explicit_write_contract_and_opt_in(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        old_hash = self._note(memory_id).content_hash

        refused = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 6 years old.", memory_id=memory_id, merge=False
        )
        self.assertFalse(refused.get("ok"))
        self.assertIn("exists with different content", refused.get("error", ""))

        merged = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 6 years old.", memory_id=memory_id, merge=True
        )
        self.assertTrue(merged.get("ok"), merged)
        self.assertEqual(self._fact_value(self._note(memory_id), "age"), "6 years")

        # Non-merge update still replaces the body (original contract).
        replaced = tools.memory_update(self.cfg, memory_id, self._note(memory_id).content_hash, "Replacement.")
        self.assertTrue(replaced.get("ok"), replaced)
        self.assertEqual(self._note(memory_id).body, "Replacement.")

        # Merge update requires the current hash.
        stale = tools.memory_update(
            self.cfg, memory_id, old_hash, "Taurus is 8 years old.", merge=True
        )
        self.assertFalse(stale.get("ok"))
        self.assertEqual(stale.get("error"), "hash_mismatch")
        self.assertEqual(self._note(memory_id).body, "Replacement.")

    def test_explicit_merge_without_memory_id_enriches_by_title(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        count_before = len(self._notes())
        result = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 9 years old.", merge=True
        )
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("memory_id"), memory_id)
        self.assertEqual(len(self._notes()), count_before, "must not create a duplicate note")
        self.assertEqual(self._fact_value(self._note(memory_id), "age"), "9 years")

    def test_explicit_merge_without_facts_is_rejected(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        before = self._note(memory_id).body
        result = tools.memory_write(
            self.cfg, "fact", "Taurus", "Just some prose with no fact.", memory_id=memory_id, merge=True
        )
        self.assertFalse(result.get("ok"))
        self.assertIn("no extractable facts", result.get("error", ""))
        self.assertEqual(self._note(memory_id).body, before)

    # -- 13. hash consistency after enrichment ------------------------------
    def test_hash_consistency_after_enrichment(self) -> None:
        memory_id = self._create("Taurus", "Taurus is my pet cat.")
        old_hash = self._note(memory_id).content_hash
        result = tools.memory_write(
            self.cfg, "fact", "Taurus", "Taurus is 3 years old.", memory_id=memory_id, merge=True
        )
        self.assertTrue(result.get("ok"), result)
        note = self._note(memory_id)
        self.assertEqual(note.content_hash, content_hash(note.body))
        self.assertEqual(note.meta["content_hash"], note.content_hash)
        self.assertEqual(result.get("new_hash"), note.content_hash)
        with Ledger(self.cfg.ledger_path) as ledger:
            latest = ledger.latest_version(memory_id)
            self.assertEqual(latest["content_hash"], note.content_hash)
            self.assertGreaterEqual(int(latest["seq"]), 2)
        self.assertTrue((Path(self.cfg.versions_root()) / memory_id / f"{old_hash}.md").exists())

    def test_partial_partial_entities_quarantine_without_tuple_error(self) -> None:
        """Two partial-entity gaps must quarantine both, not raise a tuple unpack."""
        self._create("Taurus the cat", "Taurus the cat is a cat.")
        self._create("Taurus the dog", "Taurus the dog is a dog.")
        before = [n.body for n in self._notes()]
        self._auto("Taurus is 3 years old.")
        qdir = Path(self.cfg.vault_root) / "quarantine"
        qnotes = list(qdir.glob("*.md"))
        self.assertTrue(qnotes, "expected a quarantine note for the ambiguous partial entity")
        text = "\n".join(p.read_text(encoding="utf-8") for p in qnotes)
        self.assertIn("Taurus the cat", text)
        self.assertIn("Taurus the dog", text)
        self.assertEqual(before, [n.body for n in self._notes()])

    # -- 14. no external implementation copy in the repo ---------------------
    def test_no_external_merge_copy_in_repo(self) -> None:
        root = Path(__file__).resolve().parents[1]
        self.assertTrue((root / "memory_center" / "merge.py").is_file())
        self.assertFalse((Path.home() / ".hermes" / "cache" / "scratch" / "merge-6f2-helper.py").exists())


if __name__ == "__main__":
    unittest.main()