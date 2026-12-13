#!/usr/bin/env python3
"""Detect and safely repair stale ledger source content hashes.

The ledger is the metadata index for vault notes.  A note's body hash is the
authoritative value; the sources.content_hash/bytes/mtime columns must follow
it.  This tool never rewrites vault files or the RAG index.

Default is a read-only dry run.  --apply updates only sources rows whose
current note body hash differs from the stored hash, and only when the file
exists.  Use it on an isolated copy first.
"""
import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path


def body_hash(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end == -1:
            return None
        body = text[end + 4 :]
    else:
        body = text
    normalized = body.replace("\r\n", "\n").strip() + "\n"
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def frontmatter_hash(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    for line in text[3:end].splitlines():
        if line.strip().startswith("content_hash:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger", required=True, help="path to ledger.sqlite3")
    ap.add_argument("--vault-root", default=None, help="vault root for untracked-note reporting (default: derived from ledger location)")
    ap.add_argument("--apply", action="store_true", help="write corrected source rows (default: dry run)")
    ap.add_argument("--json", action="store_true", help="emit machine-readable output")
    args = ap.parse_args()

    ledger_path = Path(args.ledger)
    if not ledger_path.is_file():
        print(f"ERROR: ledger not found: {ledger_path}", file=sys.stderr)
        return 2

    uri = f"file:{ledger_path}" + ("" if args.apply else "?mode=ro")
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT source_id, path, kind, status, content_hash, bytes, mtime "
            "FROM sources ORDER BY source_id"
        ).fetchall()
    finally:
        con.close()

    stale = []
    missing = []
    frontmatter_stale = []
    no_source = []
    for row in rows:
        path = Path(row["path"])
        if not path.is_file():
            missing.append(
                {
                    "source_id": row["source_id"],
                    "path": row["path"],
                    "reason": "missing_file",
                }
            )
            continue
        current = body_hash(path)
        fm = frontmatter_hash(path)
        if fm and fm != current:
            frontmatter_stale.append(
                {
                    "source_id": row["source_id"],
                    "path": row["path"],
                    "frontmatter_hash": fm,
                    "body_hash": current,
                }
            )
        if current != row["content_hash"]:
            stale.append(
                {
                    "source_id": row["source_id"],
                    "path": row["path"],
                    "kind": row["kind"],
                    "status": row["status"],
                    "old_hash": row["content_hash"],
                    "new_hash": current,
                    "old_bytes": row["bytes"],
                    "new_bytes": path.stat().st_size,
                    "old_mtime": row["mtime"],
                    "new_mtime": path.stat().st_mtime,
                }
            )

    # Vault notes with no ledger source are reported, never modified.
    vault_root = Path(args.vault_root) if args.vault_root else ledger_path.parent.parent / "vault"
    if vault_root.is_dir():
        scan_root = vault_root / "memory" if (vault_root / "memory").is_dir() else vault_root
        known = {Path(r["path"]).resolve() for r in rows if r["path"]}
        for note in sorted(scan_root.rglob("*.md")):
            if note.resolve() in known:
                continue
            current = body_hash(note)
            fm = frontmatter_hash(note)
            if current and fm != current:
                no_source.append(
                    {
                        "path": str(note),
                        "frontmatter_hash": fm,
                        "body_hash": current,
                        "reason": "no_ledger_source",
                    }
                )

    result = {
        "ledger": str(ledger_path),
        "apply": args.apply,
        "stale_ledger_sources": stale,
        "missing_files": missing,
        "frontmatter_stale": frontmatter_stale,
        "no_ledger_source_frontmatter_stale": no_source,
        "counts": {
            "ledger_sources": len(rows),
            "stale_ledger_sources": len(stale),
            "missing_files": len(missing),
            "frontmatter_stale": len(frontmatter_stale),
            "no_ledger_source_frontmatter_stale": len(no_source),
        },
    }

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"ledger: {ledger_path} ({'APPLY' if args.apply else 'dry run'})")
        print(f"stale ledger sources: {len(stale)}")
        for item in stale:
            print(f"  {item['source_id']}  {item['old_hash'][:12]} -> {item['new_hash'][:12]}  {item['path']}")
        print(f"missing files: {len(missing)}")
        print(f"frontmatter mismatches (ledger-backed): {len(frontmatter_stale)}")
        for item in frontmatter_stale:
            print(f"  {item['source_id']}  {item['path']}")
        print(f"no ledger source with stale frontmatter: {len(no_source)} (not modified)")
        for item in no_source[:10]:
            print(f"  {item['path']}")
        if args.apply:
            print(f"APPLIED: {len(stale)} source rows updated")
        else:
            print("DRY RUN: no writes. Re-run with --apply on an isolated copy.")

    if args.apply:
        con = sqlite3.connect(ledger_path)
        try:
            with con:
                for item in stale:
                    cur = con.execute(
                        "UPDATE sources SET content_hash=?, bytes=?, mtime=? "
                        "WHERE source_id=? AND content_hash=?",
                        (
                            item["new_hash"],
                            int(item["new_bytes"]),
                            float(item["new_mtime"]),
                            item["source_id"],
                            item["old_hash"],
                        ),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError(
                            f"source changed concurrently: {item['source_id']} (rows={cur.rowcount})"
                        )
        finally:
            con.close()

    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())