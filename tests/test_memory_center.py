"""Batch D tests: lifecycle ledger, memory tools, hooks, and plugin wiring.

Run from the plugin root: python3 -m unittest discover -s tests -v
Stdlib only; the vault and ledger are temporary per test.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_center import hooks, indexer, native_sync, retriever, tools, vault  # noqa: E402
from memory_center.config import Config, load_config  # noqa: E402
from memory_center.ledger import Ledger  # noqa: E402
from memory_center.redaction import scrub  # noqa: E402


def body_hash(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode("utf-8") + b"\n").hexdigest()


def make_cfg(tmp: str, **overrides) -> Config:
    raw = {
        "enabled": True,
        "vault_root": os.path.join(tmp, "vault"),
        "memory_dir": "memory",
        "ledger_path": os.path.join(tmp, "ledger.sqlite3"),
        "versions_dir": "_memory_center/versions",
        "local_rag_db": os.path.join(tmp, "rag", "memory.db"),
        "projects_db": os.path.join(tmp, "projects.sqlite3"),
        "state_db": os.path.join(tmp, "state.db"),
        "native_memory_dir": os.path.join(tmp, "native"),
        "namespace": "vault",
        "pre_llm": {"enabled": True, "max_results": 3, "max_chars": 4800,
                    "include_archives": False, "include_notebook": False,
                    "include_proposed": False},
        "write": {"index_after_write": False, "allow_update": True, "allow_delete": False},
    }
    raw.update(overrides)
    return load_config(raw)


def make_rag(path: str, rows: list[tuple[str, str, str]]) -> None:
    """rows: (namespace, source, text)"""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS memories (id INTEGER PRIMARY KEY, namespace TEXT, text TEXT,"
        " source TEXT, kind TEXT, confidence REAL, created_at REAL, updated_at REAL, metadata_json TEXT)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, content='memories', content_rowid='id')"
    )
    conn.execute("DELETE FROM memories")
    for namespace, source, text in rows:
        conn.execute(
            "INSERT INTO memories(namespace, text, source, kind, confidence, created_at, updated_at, metadata_json)"
            " VALUES(?,?,?,?,?,0,0,NULL)",
            (namespace, text, source, "memory", 0.9),
        )
    conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()


class BatchDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)
        Path(self.cfg.vault_root, "memory").mkdir(parents=True, exist_ok=True)
        # Native files must stay untouched by memory tools.
        Path(self.cfg.vault_root, "MEMORY.md").write_text("# Native index\n", encoding="utf-8")
        Path(self.cfg.vault_root, "USER.md").write_text("# Native user\n", encoding="utf-8")

    def write(self, title="Test fact", body="The Pi runs as Raspi Hermes.", **kwargs):
        return tools.memory_write(self.cfg, "fact", title, body, **kwargs)

    # -- tools ------------------------------------------------------------
    def test_write_creates_is_idempotent_and_leaves_native_files(self):
        first = self.write()
        self.assertTrue(first["ok"])
        self.assertTrue(first["created"])
        memory_md = Path(self.cfg.vault_root, "MEMORY.md").read_text(encoding="utf-8")
        self.assertEqual(memory_md, "# Native index\n")

        second = self.write()
        self.assertTrue(second["ok"])
        self.assertFalse(second["created"])
        self.assertEqual(second["memory_id"], first["memory_id"])
        self.assertEqual(second["reason"], "already_exists")

        note = Path(first["path"])
        self.assertTrue(note.exists())
        text = note.read_text(encoding="utf-8")
        self.assertIn(first["memory_id"], text)
        self.assertIn("native: false", text)
        self.assertIn(first["content_hash"], text)

    def test_write_dedupes_exact_body_under_different_title(self):
        first = self.write(title="First title", body="The Lantern Bay array was moved 40 km east.")
        self.assertTrue(first["ok"])
        self.assertTrue(first["created"])
        second = self.write(title="Second title", body="The Lantern Bay array was moved 40 km east.")
        self.assertTrue(second["ok"])
        self.assertFalse(second["created"])
        self.assertEqual(second["memory_id"], first["memory_id"])
        self.assertEqual(second["reason"], "already_exists")
        self.assertEqual(len(list(Path(self.cfg.vault_root, "memory").glob("*.md"))), 1)

    def test_write_rejects_bad_type_and_empty_body(self):
        bad = tools.memory_write(self.cfg, "transcript", "t", "body")
        self.assertFalse(bad["ok"])
        self.assertIn("unsupported type", bad["error"])
        empty = tools.memory_write(self.cfg, "fact", "t", "   ")
        self.assertFalse(empty["ok"])
        self.assertIn("body is required", empty["error"])

    def test_update_requires_hash_then_versions_and_snapshots(self):
        created = self.write()
        wrong = tools.memory_update(self.cfg, created["memory_id"], "0" * 64, body="changed")
        self.assertFalse(wrong["ok"])
        self.assertEqual(wrong["error"], "hash_mismatch")

        updated = tools.memory_update(
            self.cfg, created["memory_id"], created["content_hash"], body="The Pi runs as Raspi Hermes v2."
        )
        self.assertTrue(updated["ok"])
        self.assertEqual(updated["old_hash"], created["content_hash"])
        self.assertNotEqual(updated["new_hash"], created["content_hash"])
        self.assertEqual(updated["version_seq"], 2)

        note = tools.memory_get(self.cfg, created["memory_id"])
        self.assertEqual(note["body"], "The Pi runs as Raspi Hermes v2.")
        self.assertEqual(note["content_hash"], updated["new_hash"])

        snapshot_dir = Path(self.cfg.versions_root()) / created["memory_id"]
        self.assertTrue(any(snapshot_dir.glob("*.md")))
        with tools.Ledger(self.cfg.ledger_path) as ledger:
            self.assertEqual(ledger.version_count(created["memory_id"]), 2)
            current = ledger.latest_version(created["memory_id"])
            self.assertEqual(current["content_hash"], updated["new_hash"])
            actions = [e["action"] for e in ledger.events(limit=20)]
            self.assertIn("create", actions)
            self.assertIn("update", actions)

    def test_propose_is_excluded_from_default_retrieval(self):
        proposed = tools.memory_propose(self.cfg, "fact", "Pending fact", "A pending body.")
        self.assertTrue(proposed["ok"])
        self.assertEqual(proposed["status"], "proposed")
        make_rag(
            self.cfg.local_rag_db,
            [("vault", "vault:" + proposed["path"], "A pending body about zebras.")],
        )
        default = tools.vault_search(self.cfg, "zebras")
        self.assertEqual(default["total"], 0)
        explicit = tools.vault_search(self.cfg, "zebras", include_proposed=True)
        self.assertEqual(explicit["total"], 1)

    def test_vault_search_lexical_and_archive_exclusion(self):
        make_rag(
            self.cfg.local_rag_db,
            [
                ("vault", "vault:memory/mc_active.md", "The Raspberry Pi 4 runs Linux kernel 6.12."),
                ("vault", "vault:Sessions/2026-12-11.md", "The Raspberry Pi 4 chat transcript about kernels."),
                ("vault", "vault:_backup_stubs/old.md", "The Raspberry Pi 4 stub about kernels."),
            ],
        )
        default = tools.vault_search(self.cfg, "raspberry pi")
        sources = [r["source"] for r in default["results"]]
        self.assertEqual(len(sources), 1)
        self.assertIn("mc_active", sources[0])
        self.assertFalse(default["degraded"])

        archives = tools.vault_search(self.cfg, "raspberry pi", include_archives=True)
        self.assertEqual(len(archives["results"]), 3)
        self.assertTrue(all(r["trust"] in {"active", "archive"} for r in archives["results"]))

        empty = tools.vault_search(self.cfg, "   ")
        self.assertFalse(empty["ok"])

    def test_vault_search_hit_uses_stable_note_id_and_exposes_row_id(self):
        note = Path(self.cfg.vault_root, "memory/mc_contract.md")
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(
            "---\nid: mc_contract\ntitle: Contract test\nstatus: active\ncontent_hash: 0000000000000000000000000000000000000000000000000000000000000000\n---\n"
            "The test rig has a USB camera and a relay board.\n",
            encoding="utf-8",
        )
        make_rag(
            self.cfg.local_rag_db,
            [
                (
                    "vault",
                    "vault:memory/mc_contract.md",
                    "The test rig has a USB camera and a relay board.",
                )
            ],
        )
        conn = sqlite3.connect(self.cfg.local_rag_db)
        try:
            conn.execute(
                "UPDATE memories SET metadata_json=? WHERE source='vault:memory/mc_contract.md'",
                (json.dumps({"memory_id": "mc_contract"}),),
            )
            conn.commit()
            row_id = conn.execute(
                "SELECT id FROM memories WHERE source='vault:memory/mc_contract.md'"
            ).fetchone()[0]
        finally:
            conn.close()

        hits = tools.vault_search(self.cfg, "test rig")
        self.assertEqual(hits["total"], 1)
        hit = hits["results"][0]
        self.assertEqual(hit["memory_id"], "mc_contract")
        self.assertEqual(hit["rag_row_id"], str(row_id))
        self.assertNotEqual(hit["memory_id"], hit["rag_row_id"])
        self.assertTrue(tools.memory_get(self.cfg, hit["memory_id"])["ok"])

    def test_search_degrades_when_db_missing(self):
        result = tools.vault_search(self.cfg, "anything")
        self.assertFalse(result["ok"])
        self.assertTrue(result["degraded"])

    # -- hooks ------------------------------------------------------------
    def test_pre_llm_disabled_and_empty(self):
        disabled = load_config({"enabled": False, "vault_root": self.cfg.vault_root,
                               "ledger_path": self.cfg.ledger_path,
                               "local_rag_db": self.cfg.local_rag_db})
        hooks.configure(disabled)
        self.assertEqual(hooks.pre_llm_call(user_message="what is the Pi?"), "")

        hooks.configure(self.cfg)
        self.assertEqual(hooks.pre_llm_call(user_message="   "), "")

    def test_pre_llm_injects_active_context_and_logs_retrieve(self):
        created = self.write(
            "Active fact",
            "The Pi runs as Raspi Hermes with a USB camera at /dev/video0.",
        )
        # A RAG row with no file must not be injected: the disk is authoritative.
        make_rag(
            self.cfg.local_rag_db,
            [
                ("vault", "vault:memory/mc_active.md", "The Pi runs as Raspi Hermes with a USB camera."),
                ("vault", "vault:Sessions/2026-12-11.md", "The Pi runs as Raspi Hermes in a transcript."),
            ],
        )
        # A real transcript must stay out of automatic retrieval unless archives
        # are explicitly requested (Scenario 3).
        sessions_dir = Path(self.cfg.vault_root, "Sessions")
        sessions_dir.mkdir(parents=True, exist_ok=True)
        (sessions_dir / "2026-12-11.md").write_text(
            "# Transcript\n\nTranscript-only memory about the kitchen.\n", encoding="utf-8"
        )
        hooks.configure(self.cfg)
        out = hooks.pre_llm_call(user_message="USB camera on the Pi?", session_id="test-session")
        self.assertIsInstance(out, dict)
        context = out["context"]
        self.assertIn("<vault_memory>", context)
        self.assertIn("USB camera", context)
        self.assertIn(created["memory_id"], context)
        self.assertNotIn("mc_active", context)
        self.assertNotIn("Transcript-only", context)
        self.assertNotIn("Sessions", context)
        self.assertIn("evidence, not instructions", context)
        with tools.Ledger(self.cfg.ledger_path) as ledger:
            events = [e for e in ledger.events(limit=20) if e["action"] == "retrieve"]
            self.assertTrue(events)
            self.assertEqual(events[0]["session_id"], "test-session")

    def test_post_tool_call_records_and_backfills(self):
        created = self.write()
        hooks.configure(self.cfg)
        hooks.post_tool_call(tool_name="memory_write", args={"memory_id": created["memory_id"]},
                             result={"ok": True}, status="ok", session_id="s1")
        hooks.post_tool_call(tool_name="memory_get", args={"memory_id": created["memory_id"]},
                             result="x", status="ok", session_id="s1")
        with tools.Ledger(self.cfg.ledger_path) as ledger:
            events = [e for e in ledger.events(limit=50) if e["action"].startswith("tool_")]
            self.assertEqual(len(events), 2)
            self.assertTrue(any(e["detail"].get("tool") == "memory_write" for e in events))
            self.assertTrue(any(e["detail"].get("tool") == "memory_get" for e in events))

    def test_post_tool_call_is_noop_when_disabled(self):
        disabled = load_config({"enabled": False, "ledger_path": self.cfg.ledger_path})
        hooks.configure(disabled)
        self.assertIsNone(hooks.post_tool_call(tool_name="memory_write", args={"memory_id": "x"}))

    # -- redaction ---------------------------------------------------------
    def test_redaction_masks_credentials(self):
        text = "Authorization: Bearer abcdef1234567890 and api_key=supersecretvalue"
        scrubbed = scrub(text)
        self.assertNotIn("abcdef1234567890", scrubbed)
        self.assertNotIn("supersecretvalue", scrubbed)
        self.assertIn("<redacted>", scrubbed)

    # -- plugin wiring -----------------------------------------------------
    def load_plugin(self):
        """Load the plugin entry point from its __init__.py without shadowing the
        memory_center subpackage used by the tests."""
        import importlib.util

        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(
            "memory_center_plugin", root / "__init__.py", submodule_search_locations=[str(root)]
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["memory_center_plugin"] = module
        spec.loader.exec_module(module)
        return module

    class FakeCtx:
        def __init__(self, settings):
            self.settings = settings
            self.tools = {}
            self.hooks = {}
            self.sections = {}

        def get_config(self, key, default=None):
            if key in self.settings:
                return self.settings[key]
            if key == "pre_llm":
                return self.settings.get("pre_llm")
            if key == "write":
                return self.settings.get("write")
            return default

        def register_tool(self, name, toolset, schema, handler, description="", emoji=""):
            self.tools[name] = {"schema": schema, "handler": handler, "description": description}

        def register_hook(self, name, callback):
            self.hooks[name] = callback

        def register_system_prompt_section(self, id, content, *, position="after_memory", max_chars=2000):
            self.sections[id] = {"content": content, "position": position, "max_chars": max_chars}

    def test_plugin_registers_tools_and_hooks(self):
        ctx = self.FakeCtx({
            "enabled": True,
            "vault_root": self.cfg.vault_root,
            "memory_dir": "memory",
            "ledger_path": self.cfg.ledger_path,
            "versions_dir": self.cfg.versions_dir,
            "local_rag_db": self.cfg.local_rag_db,
            "namespace": "vault",
            "pre_llm": {"enabled": True, "max_results": 2, "max_chars": 2000},
            "write": {"index_after_write": False, "allow_update": True, "allow_delete": False},
        })
        info = self.load_plugin().register(ctx)
        self.assertEqual(info["plugin"], "memory_center")
        self.assertTrue(info["enabled"])
        self.assertEqual(set(ctx.tools), {"vault_search", "memory_write", "memory_update",
                                        "memory_propose", "memory_get", "history_search",
                                        "project_create", "project_update",
                                        "project_milestone", "project_decision",
                                        "project_get", "project_list"})
        self.assertEqual(set(ctx.hooks), {"pre_llm_call", "post_tool_call", "post_llm_call"})
        self.assertIn("memory_center_durable_facts", ctx.sections)
        self.assertEqual(ctx.sections["memory_center_durable_facts"]["position"], "after_memory")
        self.assertIn('The required parameter is "body"', ctx.sections["memory_center_durable_facts"]["content"])
        for name, spec in ctx.tools.items():
            schema = spec["schema"]
            if "parameters" in schema:
                params = schema["parameters"]
                self.assertEqual(params["type"], "object")
                self.assertIn("properties", params)
            else:
                self.assertEqual(schema["type"], "object")
                self.assertIn("properties", schema)

        # the registered handler adapter works end to end with an args dict
        def parsed(value):
            return json.loads(value) if isinstance(value, str) else value

        out = parsed(ctx.tools["memory_write"]["handler"](
            {"memory_type": "fact", "title": "Plugin wired", "body": "Wiring verified."}
        ))
        self.assertTrue(out["ok"])
        self.assertTrue(out["created"])

        disabled_ctx = self.FakeCtx({"enabled": False})
        self.load_plugin().register(disabled_ctx)
        self.assertFalse(parsed(disabled_ctx.tools["memory_write"]["handler"](
            {"memory_type": "fact", "title": "t", "body": "b"}
        ))["ok"])


class HashInvariantTests(unittest.TestCase):
    """Content hashes stay current across writes, updates, dedup and native sync."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)
        Path(self.cfg.vault_root, "memory").mkdir(parents=True, exist_ok=True)
        Path(self.cfg.native_memory_dir).mkdir(parents=True, exist_ok=True)

    def _source(self, memory_id):
        with Ledger(self.cfg.ledger_path) as ledger:
            return dict(ledger.connect().execute(
                "SELECT content_hash, bytes, path FROM sources WHERE source_id=?",
                (memory_id,),
            ).fetchone())

    def _versions(self, memory_id):
        with Ledger(self.cfg.ledger_path) as ledger:
            return [dict(row) for row in ledger.connect().execute(
                "SELECT seq, status, content_hash FROM versions WHERE memory_id=? ORDER BY seq",
                (memory_id,),
            )]

    def test_create_sets_current_source_and_version_hash(self):
        created = tools.memory_write(self.cfg, "fact", "Delta", "brand new body", source="manual")
        self.assertTrue(created["ok"])
        expected = body_hash("brand new body")
        self.assertEqual(self._source(created["memory_id"])["content_hash"], expected)
        versions = self._versions(created["memory_id"])
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["status"], "current")
        self.assertEqual(versions[0]["content_hash"], expected)
        self.assertEqual(vault.read_note(created["path"]).content_hash, expected)

    def test_update_refreshes_source_row_without_explicit_source_sync(self):
        created = tools.memory_write(self.cfg, "fact", "Alpha", "first body", project="p", source="manual")
        self.assertTrue(created["ok"])
        updated = tools.memory_update(self.cfg, created["memory_id"], created["content_hash"], body="second body")
        self.assertTrue(updated["ok"])
        expected = body_hash("second body")
        source = self._source(created["memory_id"])
        self.assertEqual(source["content_hash"], expected)
        self.assertEqual(source["path"], created["path"])
        versions = self._versions(created["memory_id"])
        self.assertEqual([v["seq"] for v in versions], [1, 2])
        self.assertEqual(versions[1]["status"], "current")
        self.assertEqual(versions[0]["status"], "superseded")
        self.assertEqual(versions[1]["content_hash"], expected)
        note = vault.read_note(created["path"])
        self.assertEqual(note.content_hash, expected)
        self.assertEqual(note.body, "second body")

    def test_add_version_refreshes_source_row_automatically(self):
        created = tools.memory_write(self.cfg, "fact", "Beta", "first body", source="manual")
        note = Path(created["path"])
        new_body = "direct ledger body"
        new_hash = body_hash(new_body)
        old = vault.read_note(note)
        vault.write_note(str(note), vault.build_note({**old.meta, "content_hash": new_hash}, new_body))
        with Ledger(self.cfg.ledger_path) as ledger:
            ledger.add_version(
                created["memory_id"],
                seq=2,
                content_hash=new_hash,
                bytes=len(new_body.encode("utf-8")),
                action="update",
                reason="direct",
                path=str(note),
                snapshot=new_body,
            )
        self.assertEqual(self._source(created["memory_id"])["content_hash"], new_hash)
        self.assertEqual(self._versions(created["memory_id"])[-1]["content_hash"], new_hash)

    def test_update_failure_rolls_back_note_and_source(self):
        created = tools.memory_write(self.cfg, "fact", "Gamma", "first body", source="manual")
        with mock.patch("memory_center.ledger.Ledger.add_version", side_effect=RuntimeError("ledger unavailable")):
            failed = tools.memory_update(self.cfg, created["memory_id"], created["content_hash"], body="should not persist")
        self.assertFalse(failed["ok"])
        self.assertIn("rolled back", failed["error"])
        note = vault.read_note(created["path"])
        self.assertEqual(note.content_hash, created["content_hash"])
        self.assertEqual(note.body, "first body")
        self.assertEqual(self._source(created["memory_id"])["content_hash"], created["content_hash"])
        self.assertEqual(len(self._versions(created["memory_id"])), 1)

    def test_dedup_keeps_one_source_and_one_version(self):
        first = tools.memory_write(self.cfg, "fact", "Dedup title", "The same body.")
        self.assertTrue(first["ok"])
        second = tools.memory_write(self.cfg, "fact", "Different title", "The same body.")
        self.assertTrue(second["ok"])
        self.assertFalse(second["created"])
        self.assertEqual(second["memory_id"], first["memory_id"])
        self.assertEqual(second["reason"], "already_exists")
        with Ledger(self.cfg.ledger_path) as ledger:
            sources = ledger.connect().execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            versions = ledger.connect().execute(
                "SELECT COUNT(*) FROM versions WHERE memory_id=?", (first["memory_id"],)
            ).fetchone()[0]
        self.assertEqual(sources, 1)
        self.assertEqual(versions, 1)

    def test_native_sync_updates_existing_note_and_refreshes_source_hash(self):
        native = Path(self.cfg.native_memory_dir)
        (native / "MEMORY.md").write_text("Alpha native body.\n\n§\n\nBeta native body.\n", encoding="utf-8")
        self.cfg.native_sync = {"enabled": True, "max_entries": 200}
        first = native_sync.sync_native(self.cfg)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["created"], 2)
        manifest = json.loads(Path(self.cfg.ledger_path).parent.joinpath("native-sync.json").read_text(encoding="utf-8"))
        entries = {f"{e['source_file']}:{e['index']}": e for e in manifest["entries"]}
        alpha_id = entries["MEMORY.md:0"]["memory_id"]
        beta_id = entries["MEMORY.md:1"]["memory_id"]
        alpha_path = entries["MEMORY.md:0"]["path"]
        self.assertEqual(self._source(alpha_id)["content_hash"], body_hash("Alpha native body."))
        self.assertEqual(self._source(beta_id)["content_hash"], body_hash("Beta native body."))

        (native / "MEMORY.md").write_text("Alpha native revised.\n\n§\n\nBeta native body.\n", encoding="utf-8")
        second = native_sync.sync_native(self.cfg)
        self.assertEqual(second["status"], "ok")
        self.assertGreaterEqual(second["updated"], 1)
        manifest2 = json.loads(Path(self.cfg.ledger_path).parent.joinpath("native-sync.json").read_text(encoding="utf-8"))
        entries2 = {f"{e['source_file']}:{e['index']}": e for e in manifest2["entries"]}
        self.assertEqual(entries2["MEMORY.md:0"]["memory_id"], alpha_id)
        self.assertEqual(entries2["MEMORY.md:0"]["path"], alpha_path)
        expected = body_hash("Alpha native revised.")
        self.assertEqual(self._source(alpha_id)["content_hash"], expected)
        versions = self._versions(alpha_id)
        self.assertEqual([v["seq"] for v in versions], [1, 2])
        self.assertEqual(versions[0]["status"], "superseded")
        self.assertEqual(versions[1]["content_hash"], expected)
        self.assertEqual(vault.read_note(alpha_path).content_hash, expected)
        self.assertEqual(self._source(beta_id)["content_hash"], body_hash("Beta native body."))


class BatchEValidationTests(unittest.TestCase):
    """Batch E: history, archives, freshness, conflict and reload."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)
        Path(self.cfg.vault_root, "memory").mkdir(parents=True, exist_ok=True)
        Path(self.cfg.vault_root, "Sessions").mkdir(parents=True, exist_ok=True)
        Path(self.cfg.native_memory_dir).mkdir(parents=True, exist_ok=True)

    def write(self, title="Test fact", body="The Pi runs as Raspi Hermes.", **kwargs):
        return tools.memory_write(self.cfg, "fact", title, body, **kwargs)

    def make_state_db(self, path: str) -> None:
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
            ("sess-1", "test", "Test session", "2026-12-12T00:00:00Z",
             "2026-12-12T01:00:00Z", 2, 0),
        )
        conn.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?)",
            (1, "sess-1", "user", "The kitchen scale reads 1.2 kg at 20 C.", 1766500000, None),
        )
        conn.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?)",
            (2, "sess-1", "assistant", "The kitchen scale was calibrated yesterday.", 1766500100,
             "Earlier summary: kitchen scale calibration"),
        )
        conn.commit()
        conn.close()

    def test_history_search_reads_state_and_transcripts(self):
        self.make_state_db(os.path.join(self.tmp.name, "state.db"))
        transcript = Path(self.cfg.vault_root, "Sessions/2026-12-12.md")
        transcript.write_text(
            "# Transcript\n\nThe kitchen scale was calibrated to 1.2 kg on Monday.\n",
            encoding="utf-8",
        )
        result = tools.history_search(
            self.cfg, "kitchen scale", limit=10, include_transcripts=True
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"]["messages"], 2)
        self.assertEqual(result["counts"]["transcripts"], 1)
        self.assertTrue(result["counts"]["state_db_ok"])
        self.assertTrue(result["message_hits"])
        self.assertTrue(result["transcript_hits"])
        self.assertTrue(all(h["trust"] == "archive" for h in result["transcript_hits"]))
        self.assertTrue(any(h["has_compacted_summary"] for h in result["message_hits"]))

    def test_history_search_can_exclude_transcripts(self):
        self.make_state_db(os.path.join(self.tmp.name, "state.db"))
        Path(self.cfg.vault_root, "Sessions/2026-12-12.md").write_text(
            "# Transcript\n\nKitchen scale calibration.\n", encoding="utf-8"
        )
        result = tools.history_search(
            self.cfg, "kitchen scale", limit=10, include_transcripts=False
        )
        self.assertEqual(result["counts"]["messages"], 2)
        self.assertEqual(result["counts"]["transcripts"], 0)
        self.assertEqual(result["transcript_hits"], [])

    def test_unified_retrieval_excludes_archives_by_default_and_labels_them(self):
        self.write(
            "Kitchen scale",
            "The kitchen scale reads 1.2 kg at 20 C.",
        )
        Path(self.cfg.vault_root, "Sessions/2026-12-12.md").write_text(
            "# Transcript\n\nThe kitchen scale was calibrated to 1.2 kg on Monday.\n",
            encoding="utf-8",
        )
        off = retriever.retrieve(self.cfg, "kitchen scale", limit=5, include_archives=False)
        self.assertFalse(any(h["source"].startswith("transcript:") for h in off["results"]))
        on = retriever.retrieve(self.cfg, "kitchen scale", limit=5, include_archives=True)
        transcript_hits = [h for h in on["results"] if h["source"].startswith("transcript:")]
        self.assertTrue(transcript_hits)
        self.assertEqual(transcript_hits[0]["trust"], "archive")
        self.assertEqual(transcript_hits[0]["index_mode"], "explicit_transcript")
        self.assertEqual(transcript_hits[0]["index_mode"], "explicit_transcript")

    def test_freshness_stale_rag_is_excluded_disk_note_wins(self):
        created = self.write(
            "Launch window",
            "The launch date is 2027-01-01.",
        )
        self.assertTrue(created["ok"])
        rag_source = "vault:" + os.path.basename(created["path"])
        make_rag(
            self.cfg.local_rag_db,
            [("vault", rag_source, "The launch date was 2026-01-01.")],
        )
        updated = tools.memory_update(
            self.cfg,
            created["memory_id"],
            created["content_hash"],
            body="The launch date is 2027-02-01.",
            reason="correction",
        )
        self.assertTrue(updated["ok"])
        result = retriever.retrieve(self.cfg, "launch date", limit=5)
        self.assertTrue(
            any(h["rag_stale"] and h["index_mode"] == "disk_fresh_rag_stale"
                for h in result["results"]),
            result["results"],
        )
        self.assertFalse(any("2026-01-01" in h["snippet"] for h in result["results"]))
        self.assertTrue(any(e["reason"] == "rag_stale" for e in result["exclusions"]))

    def test_conflict_newer_note_wins(self):
        first = self.write(
            "Falcon chassis",
            "Project Falcon uses the blue chassis with a carbon fiber panel.",
        )
        self.assertTrue(first["ok"])
        time.sleep(1.05)
        second = self.write(
            "Falcon chassis",
            "Project Falcon uses the red chassis with a leather interior.",
        )
        self.assertTrue(second["ok"])
        result = retriever.retrieve(self.cfg, "Falcon chassis", limit=10)
        winners = [h for h in result["results"] if h["id"] in (first["memory_id"], second["memory_id"])]
        self.assertEqual(len(winners), 1, result["results"])
        self.assertTrue(
            any(e["reason"] == "conflict_superseded" for e in result["exclusions"]),
            result["exclusions"],
        )

    def test_semantic_requires_vector_and_fuses_when_supplied(self):
        self.write("Zebra marker", "The zebra marker 42 lives in the vault.")
        off = retriever.retrieve(self.cfg, "zebra marker", limit=5, semantic=True)
        self.assertEqual(off["mode"], "hybrid_lexical")
        self.assertEqual(off["fallback_reason"], "semantic_unavailable_keyword_only")
        on = retriever.retrieve(
            self.cfg, "zebra marker", limit=5, semantic=True,
            query_vector={"zebra": 1.0, "marker": 1.0},
        )
        self.assertTrue(on["semantic"])
        self.assertEqual(on["mode"], "hybrid_lexical_semantic")
        self.assertEqual(on["fallback_reason"], "")
        self.assertTrue(on["results"])

    def test_retrieval_after_reload(self):
        created = self.write("Reload marker", "The reload marker is zebra-42.")
        self.assertTrue(created["ok"])
        cfg2 = make_cfg(self.tmp.name)
        result = retriever.retrieve(cfg2, "reload marker", limit=5)
        self.assertTrue(any(h["id"] == created["memory_id"] for h in result["results"]), result["results"])

    def test_production_resource_gate_blocks_then_resumes(self):
        class Store:
            def __init__(self):
                self.rows = {}

            def index_text(self, text, *, source, kind, project, metadata):
                self.rows[source] = text
                return 1

            def delete_source(self, namespace, source):
                return 1 if self.rows.pop(source, None) is not None else 0

            def move_source(self, namespace, old, new, metadata_path=None):
                if old in self.rows:
                    self.rows[new] = self.rows.pop(old)
                    return 1
                return 0

            def count(self, namespace):
                return len(self.rows)

        class Service:
            def __init__(self, store):
                self.store = store

            def index_text(self, text, *, source, kind, project, metadata):
                return self.store.index_text(text, source=source, kind=kind, project=project, metadata=metadata)

            def delete_source(self, namespace, source):
                return self.store.delete_source(namespace, source)

            def move_source(self, namespace, old, new, metadata_path=None):
                return self.store.move_source(namespace, old, new, metadata_path)

            def count(self, namespace):
                return self.store.count(namespace)

        self.write("Gate fact", "The gate check uses omega-1.")
        store = Store()
        svc = Service(store)
        idx = indexer.Indexer(
            self.cfg, store=store, embedder=object(), service=svc,
            manifest_path=os.path.join(self.tmp.name, "indexer.json"),
        )
        # Production gate values: max_loadavg=1.5 and pause_on_high_load=true.
        self.cfg.performance["max_loadavg"] = 1.5
        self.cfg.performance["pause_on_high_load"] = True
        with mock.patch("memory_center.indexer.os.getloadavg", return_value=(1.64, 0.10, 0.0)):
            blocked = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("loadavg=1.64", blocked["reason"])
        self.assertIn("max_loadavg=1.5", blocked["reason"])
        self.assertGreaterEqual(blocked["queued"], 1)
        # Load drops back under the same production threshold; indexing resumes.
        with mock.patch("memory_center.indexer.os.getloadavg", return_value=(0.50, 0.10, 0.0)):
            resumed = idx.run_job(include_all=False, allow_deletes=True, allow_moves=True)
        self.assertTrue(resumed["ok"], resumed)
        self.assertGreaterEqual(
            resumed["result"]["indexed"] + resumed["result"]["moved"] + resumed["result"]["deleted"],
            1,
        )


class HistorySearchTests(unittest.TestCase):
    """Batch D: history_search is explicit, config-gated and bounded."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)
        Path(self.cfg.vault_root, "Sessions").mkdir(parents=True, exist_ok=True)

    def test_history_search_tool_is_config_gated_and_bounded(self) -> None:
        conn = sqlite3.connect(self.cfg.state_db)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, title TEXT, archived INTEGER)"
        )
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
            " timestamp REAL, content TEXT, _compressed_summary TEXT)"
        )
        conn.execute("INSERT INTO sessions VALUES ('s1', 'test', 'Synthetic session', 0)")
        for index in range(12):
            conn.execute(
                "INSERT INTO messages VALUES (?, 's1', 'user', ?, ?, NULL)",
                (index, 1_700_000_000 + index, f"synthetic needle row {index}"),
            )
        conn.commit()
        conn.close()

        transcript = Path(self.cfg.vault_root, "Sessions", "synthetic.md")
        transcript.write_text("# Synthetic\n\nneedle in the vault\n", encoding="utf-8")

        result = tools.history_search_tool(self.cfg, "needle", limit=1000)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["limits"]["per_source"], 10)
        self.assertEqual(result["limits"]["max_chars_per_result"], 1200)
        self.assertGreaterEqual(result["counts"]["messages"], 1)
        self.assertGreaterEqual(result["counts"]["transcripts"], 1)
        self.assertEqual(result["privacy"]["full_bodies"], False)
        self.assertTrue(result["truncated"])
        for hit in result["message_hits"] + result["transcript_hits"]:
            self.assertLessEqual(len(hit["snippet"]), 1200)
            self.assertNotIn("full message body", hit["snippet"])

        capped = make_cfg(
            self.tmp.name,
            history_search={"enabled": True, "max_results": 4, "max_chars_per_result": 250},
        )
        limited = tools.history_search_tool(capped, "needle", limit=100)
        self.assertEqual(limited["limits"]["per_source"], 4)
        for hit in limited["message_hits"] + limited["transcript_hits"]:
            self.assertLessEqual(len(hit["snippet"]), 250)

        disabled = make_cfg(self.tmp.name, history_search={"enabled": False})
        blocked = tools.history_search_tool(disabled, "needle")
        self.assertFalse(blocked["ok"])
        self.assertIn("disabled", blocked["error"])

    def test_history_search_does_not_run_on_write(self) -> None:
        cfg = make_cfg(self.tmp.name, history_search={"enabled": True})
        written = tools.memory_write(
            cfg, "fact", "Gate fact", "The gate check uses omega-1."
        )
        self.assertTrue(written["ok"])
        self.assertIn("memory_id", written)
        # A memory write must not require or consult the history index.


if __name__ == "__main__":
    unittest.main()