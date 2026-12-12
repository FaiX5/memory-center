"""Dummy-credential redaction tests. No real secrets are used or stored."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memory_center"))
from redaction import scrub, scrub_detail  # noqa: E402


class RedactionTests(unittest.TestCase):
    def test_openai_style_token(self):
        out = scrub("token sk-test-1234567890abcdef please")
        self.assertNotIn("sk-test", out)
        self.assertIn("<redacted>", out)

    def test_github_token(self):
        out = scrub("github ghp_" + "a" * 24 + " end")
        self.assertNotIn("ghp_", out)
        self.assertIn("<redacted>", out)

    def test_aws_key(self):
        out = scrub("aws AKIA" + "ABCDEFGHIJKLMNOP")
        self.assertNotIn("AKIA", out)
        self.assertIn("<redacted>", out)

    def test_labelled_assignment(self):
        out = scrub("password: hunter2")
        self.assertNotIn("hunter2", out)
        out2 = scrub("api_key = ABCDEFGHIJKLMNOP")
        self.assertNotIn("ABCDEFGHIJKLMNOP", out2)

    def test_bearer_header(self):
        out = scrub("Authorization: Bearer dummy-token-1234")
        self.assertNotIn("dummy-token", out)

    def test_private_key_block(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
        out = scrub("before " + key + " after")
        self.assertNotIn("MIIabc", out)
        self.assertIn("<redacted>", out)

    def test_normal_text_unchanged(self):
        text = "Raspi Hermes is the assistant. The vault is /vault/AI/Obsidian."
        self.assertEqual(scrub(text), text)

    def test_scrub_detail_recurses(self):
        data = {"nested": ["password: hunter2", {"token": "sk-test-1234567890abcdef"}]}
        clean = scrub_detail(data)
        self.assertNotIn("hunter2", str(clean))
        self.assertNotIn("sk-test", str(clean))
        self.assertEqual(clean["nested"][1]["token"], "<redacted>")

    def test_idempotent(self):
        once = scrub("token sk-test-1234567890abcdef password: hunter2")
        twice = scrub(once)
        self.assertEqual(once, twice)

    def test_short_values_not_redacted(self):
        self.assertEqual(scrub("a=b"), "a=b")

    def test_log_filter_scrubs_message_and_args(self):
        import io
        import logging

        logger = logging.getLogger("memory_center.test_redaction")
        logger.handlers.clear()
        logger.setLevel(logging.INFO)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(__import__("redaction").RedactionFilter())
        logger.addHandler(handler)
        logger.info("token sk-test-1234567890abcdef password: hunter2 %s", "secret")
        self.assertNotIn("sk-test", stream.getvalue())
        self.assertNotIn("hunter2", stream.getvalue())


if __name__ == "__main__":
    unittest.main()