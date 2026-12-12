#!/usr/bin/env python3
"""CLI wrapper: merge per-session JSON directories into Obsidian session notes.

Dry run by default; pass --apply to write Sessions/, INDEX.md and README.md.
Existing notes are backed up to _backup_stubs/unified-<utc stamp>/ first.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memory_center.importers import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["vault", *sys.argv[1:]]))