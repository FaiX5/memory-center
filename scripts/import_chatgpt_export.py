#!/usr/bin/env python3
"""CLI wrapper: convert a ChatGPT export zip into per-session JSON.

Dry run by default; pass --apply to write chat_sessions/ and the index.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_center.importers import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["chatgpt-zip", *sys.argv[1:]]))