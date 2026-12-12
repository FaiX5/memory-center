"""Synthetic fixtures for the ChatGPT/DeepSeek import helpers (no real data)."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from memory_center import importers


class ImportersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mc_importers_"))

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_chatgpt_zip_skips_reasoning_and_keeps_images(self) -> None:
        conversation = {
            "id": "chat-1",
            "title": "Synthetic coffee chat",
            "is_starred": True,
            "create_time": 1_700_000_000,
            "mapping": {
                "n1": {
                    "message": {
                        "id": "m1",
                        "author": {"role": "user"},
                        "create_time": 1_700_000_001,
                        "content": {"content_type": "text", "parts": ["Hello world"]},
                    }
                },
                "n2": {
                    "message": {
                        "id": "m2",
                        "author": {"role": "assistant"},
                        "create_time": 1_700_000_002,
                        "content": {"content_type": "text", "parts": ["Hi there"]},
                    }
                },
                "n3": {
                    "message": {
                        "id": "m3",
                        "author": {"role": "assistant"},
                        "create_time": 1_700_000_003,
                        "content": {"content_type": "reasoning_recap", "content": "private thinking"},
                    }
                },
                "n4": {
                    "message": {
                        "id": "m4",
                        "author": {"role": "assistant"},
                        "create_time": 1_700_000_004,
                        "content": {
                            "content_type": "multimodal_text",
                            "parts": [
                                {"text": "See "},
                                {
                                    "content_type": "image_asset_pointer",
                                    "asset_pointer": {"file_id": "file-123"},
                                },
                            ],
                        },
                    }
                },
                "n5": {
                    "message": {
                        "id": "m5",
                        "author": {"role": "assistant"},
                        "create_time": 1_700_000_005,
                        "content": {"content_type": "text", "parts": ["Thanks"]},
                    }
                },
            },
            "current_node": "n5",
        }
        for parent, child in (("n1", "n2"), ("n2", "n3"), ("n3", "n4"), ("n4", "n5")):
            conversation["mapping"][child]["message"]["parent"] = parent

        zip_path = self.tmp / "export.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr(
                "conversations-0001.json",
                json.dumps([conversation], ensure_ascii=False),
            )

        sessions = importers.conversations_from_zip(zip_path)
        self.assertEqual(len(sessions), 1)
        session = sessions[0]
        self.assertTrue(session["pinned"])
        self.assertEqual(len(session["messages"]), 4)  # reasoning node dropped
        texts = [message["fragments"][0]["content"] for message in session["messages"]]
        self.assertIn("Hello world", texts)
        self.assertIn("Hi there", texts)
        self.assertIn("See", texts[2])
        self.assertIn("[image attachment: file-123]", texts[2])
        self.assertIn("Thanks", texts)
        self.assertNotIn("private thinking", "\n".join(texts))
        self.assertEqual(session["inserted_at"], "2023-11-14T22:13:20.000Z")

    def test_merge_deduplicates_by_id(self) -> None:
        deep = self.tmp / "deepseek"
        deep.mkdir()
        (deep / "d1.json").write_text(
            json.dumps(
                {
                    "id": "shared",
                    "title": "DeepSeek version",
                    "pinned": False,
                    "inserted_at": "2026-01-01T00:00:00.000Z",
                    "messages": [{"id": "x1", "role": "USER", "inserted_at": "2026-01-01T00:00:00.000Z",
                                  "fragments": [{"type": "REQUEST", "content": "hello"}]}],
                }
            ),
            encoding="utf-8",
        )
        chat = self.tmp / "chatgpt"
        chat.mkdir()
        (chat / "c1.json").write_text(
            json.dumps(
                {
                    "id": "chat-1",
                    "title": "ChatGPT",
                    "pinned": False,
                    "inserted_at": "2026-01-02T00:00:00.000Z",
                    "messages": [],
                }
            ),
            encoding="utf-8",
        )
        (chat / "d1.json").write_text(
            json.dumps(
                {
                    "id": "shared",
                    "title": "ChatGPT version",
                    "pinned": True,
                    "inserted_at": "2026-01-03T00:00:00.000Z",
                    "messages": [{"id": "x2", "role": "ASSISTANT", "inserted_at": "2026-01-03T00:00:00.000Z",
                                  "fragments": [{"type": "RESPONSE", "content": "hi"}]}],
                }
            ),
            encoding="utf-8",
        )

        merged, duplicates = importers.merge_sessions(
            {"deepseek_export": importers.load_sessions(deep),
             "chatgpt_export": importers.load_sessions(chat)}
        )
        self.assertEqual(duplicates, 1)
        self.assertEqual(len(merged), 2)
        shared = next(session for session in merged if session["id"] == "shared")
        self.assertEqual(shared["title"], "ChatGPT version")
        self.assertTrue(shared["pinned"])
        self.assertIn("chatgpt_export", shared["_source"])
        self.assertEqual(len(shared["messages"]), 1)

    def test_write_sessions_notes_index_readme_and_backup(self) -> None:
        vault = self.tmp / "vault"
        sessions = [
            {
                "id": "s1",
                "title": "Synthetic first",
                "pinned": True,
                "inserted_at": "2026-01-01T01:02:03.000Z",
                "messages": [
                    {"id": "m1", "role": "USER", "inserted_at": "2026-01-01T01:02:03.000Z",
                     "fragments": [{"type": "REQUEST", "content": "hello"}]},
                    {"id": "m2", "role": "ASSISTANT", "inserted_at": "2026-01-01T01:02:04.000Z",
                     "fragments": [{"type": "RESPONSE", "content": "hi"}]},
                ],
            },
            {
                "id": "s2",
                "title": "Synthetic second",
                "pinned": False,
                "inserted_at": "2026-01-02T00:00:00.000Z",
                "messages": [
                    {"id": "m3", "role": "USER", "inserted_at": "2026-01-02T00:00:00.000Z",
                     "fragments": [{"type": "REQUEST", "content": "again"}]},
                ],
            },
        ]
        result = importers.write_sessions(sessions, vault)
        self.assertEqual(result["sessions"], 2)
        self.assertEqual(result["messages"], 3)
        self.assertEqual(result["pinned"], 1)
        self.assertTrue((vault / "Sessions").is_dir())
        self.assertEqual(len(list((vault / "Sessions").glob("*.md"))), 2)

        note = next((vault / "Sessions").glob("s1*.md"))
        text = note.read_text(encoding="utf-8")
        self.assertIn("id: s1", text)
        self.assertIn("title: \"Synthetic first\"", text)
        self.assertIn("pinned: true", text)
        self.assertIn("message_count: 2", text)
        self.assertIn("## Transcript (2 messages)", text)
        self.assertIn("### 1. USER", text)

        index = (vault / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("## Pinned", index)
        self.assertIn("Synthetic first", index)
        self.assertIn("derived: true", index)
        self.assertIn("Sessions/", index)
        readme = (vault / "README.md").read_text(encoding="utf-8")
        self.assertIn("2 chat sessions", readme)

        # Second write must back up the existing session note.
        sessions.append(
            {
                "id": "s3",
                "title": "Synthetic third",
                "pinned": False,
                "inserted_at": "2026-01-03T00:00:00.000Z",
                "messages": [],
            }
        )
        importers.write_sessions(sessions, vault)
        backups = list((vault / "_backup_stubs").glob("unified-*"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(any(backup.name.startswith("s1") for backup in (backups[0] / "Sessions").glob("*.md")))

    def test_cli_dry_run_writes_nothing(self) -> None:
        sessions_dir = self.tmp / "sessions"
        sessions_dir.mkdir()
        (sessions_dir / "a.json").write_text(
            json.dumps(
                {
                    "id": "a1",
                    "title": "A",
                    "pinned": False,
                    "inserted_at": "2026-01-01T00:00:00.000Z",
                    "messages": [],
                }
            ),
            encoding="utf-8",
        )
        vault = self.tmp / "vault"
        code = importers.main(["vault", "--sessions", str(sessions_dir), "--vault", str(vault)])
        self.assertEqual(code, 0)
        self.assertFalse(vault.exists())

        code = importers.main(
            [
                "chatgpt-zip",
                "--zip",
                str(self.tmp / "missing.zip"),
                "--out",
                str(self.tmp / "out"),
            ]
        )
        self.assertEqual(code, 2)

    def test_parse_frontmatter_and_header_count(self) -> None:
        text = "---\nid: s1\ntitle: \"A\"\n---\n\n### 1. USER\n\nhello\n"
        frontmatter = importers.parse_frontmatter(text)
        self.assertEqual(frontmatter["id"], "s1")
        self.assertEqual(importers.header_count(text), 1)


if __name__ == "__main__":
    unittest.main()