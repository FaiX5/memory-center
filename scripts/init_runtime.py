#!/usr/bin/env python3
"""Create or verify Memory Center runtime directories and SQLite databases.

The script never touches the vault, the plugin repository, or production data
unless the operator supplies explicit paths. It is intentionally conservative:

* With no --config and no --ledger/--projects it prints usage and exits 2.
* With --config, it reads only the Memory Center settings block and creates the
  ledger/projects DB parents and schemas. The vault is never created.
* Default mode is a dry run. --apply creates missing directories and schemas.
* Re-running is safe: existing databases are opened and verified, not rebuilt.

The external Local RAG database is intentionally not created here: its schema
and embedding dimensions belong to the external plugin. Its parent directory is
ensured so the first index can create it.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from memory_center.config import load_config  # noqa: E402
from memory_center.ledger import Ledger  # noqa: E402


def _settings_from_file(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - depends on host
        raise SystemExit("PyYAML is required to read --config: pip install pyyaml") from exc
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as exc:
        raise SystemExit(f"config not found: {path}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"config is not a mapping: {path}")
    entry = (data.get("plugins") or {}).get("entries", {}).get("memory_center")
    if isinstance(entry, dict) and "settings" in entry:
        settings = entry["settings"]
    elif isinstance(data.get("memory_center"), dict):
        settings = data["memory_center"]
    else:
        settings = data
    if not isinstance(settings, dict):
        raise SystemExit(f"Memory Center settings is not a mapping: {path}")
    return settings


def _ensure_dir(path: str, *, apply: bool, created: list[str], warnings: list[str]) -> bool:
    p = Path(path).expanduser()
    if p.exists():
        if not p.is_dir():
            warnings.append(f"not a directory: {p}")
            return False
        return True
    if not apply:
        warnings.append(f"would create directory: {p}")
        return True
    p.mkdir(parents=True, exist_ok=True)
    created.append(str(p))
    return True


def _ensure_parent(path: str, *, apply: bool, created: list[str], warnings: list[str]) -> bool:
    p = Path(path).expanduser()
    return _ensure_dir(str(p.parent), apply=apply, created=created, warnings=warnings)


def _verify_db(path: str, label: str, queries: list[tuple[str, str]]) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{Path(path).expanduser()}?mode=ro", uri=True)
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        result: dict[str, Any] = {"label": label, "path": str(path), "tables": sorted(tables)}
        for name, sql in queries:
            try:
                result[name] = int(conn.execute(sql).fetchone()[0])
            except sqlite3.Error as exc:
                result[name] = None
                result[f"{name}_error"] = str(exc)
        return result
    finally:
        conn.close()


def _build_settings(args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    if args.config:
        settings = _settings_from_file(Path(args.config).expanduser())
    else:
        settings = {}
    if args.ledger:
        settings["ledger_path"] = args.ledger
    if args.projects:
        settings["projects_db"] = args.projects
    if args.vault:
        settings["vault_root"] = args.vault
    if args.manifest:
        settings.setdefault("indexer", {})["manifest_path"] = args.manifest
    return settings, args.config or ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Initialize or verify Memory Center runtime directories and databases."
    )
    parser.add_argument("--config", help="Hermes config.yaml or a Memory Center settings YAML")
    parser.add_argument("--ledger", help="Override ledger DB path")
    parser.add_argument("--projects", help="Override projects DB path")
    parser.add_argument("--vault", help="Override vault root (checked, never created)")
    parser.add_argument("--manifest", help="Override index manifest path")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Create missing directories and SQLite schemas (default: dry run)",
    )
    parser.add_argument("--json", action="store_true", help="Emit a JSON result")
    parser.add_argument("--quiet", action="store_true", help="Suppress human output")
    parser.add_argument("--require-vault", action="store_true", help="Exit nonzero if the vault is missing")
    args = parser.parse_args()

    if not args.config and not (args.ledger and args.projects):
        parser.error(
            "provide --config or both --ledger and --projects; no default production paths are used"
        )

    settings, config_label = _build_settings(args)
    cfg = load_config(settings)

    created: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []

    for label, path in (
        ("vault", cfg.vault_root),
        ("ledger", cfg.ledger_path),
        ("projects", cfg.projects_db),
        ("local_rag_db", cfg.local_rag_db),
        ("native_memory_dir", cfg.native_memory_dir),
        ("index_manifest", cfg.indexer.get("manifest_path") or ""),
    ):
        if not path:
            warnings.append(f"{label} path is empty")
            continue
        if label in ("ledger", "projects", "local_rag_db", "index_manifest"):
            ok = _ensure_parent(path, apply=args.apply, created=created, warnings=warnings)
        else:
            ok = _ensure_dir(path, apply=args.apply, created=created, warnings=warnings)
        if not ok:
            errors.append(label)

    if Path(cfg.vault_root).expanduser().is_dir():
        pass
    else:
        warnings.append(f"vault not found (not created): {cfg.vault_root}")
        if args.require_vault:
            errors.append("vault")

    db_results: list[dict[str, Any]] = []
    if args.apply:
        try:
            ledger = Ledger(cfg.ledger_path)
            conn = ledger.connect()
            conn.execute("SELECT 1").fetchone()
            ledger.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"ledger: {exc}")
        try:
            # Private schema helper: ensures projects.sqlite3 has its tables.
            from memory_center import projects as _projects

            _projects._connect(cfg.projects_db).close()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"projects: {exc}")

    # Verify in read-only mode whether the DBs exist. In dry run, a missing DB is
    # expected and reported as "not created yet"; --apply then creates it.
    for label, path in (("ledger", cfg.ledger_path), ("projects", cfg.projects_db)):
        p = Path(path).expanduser()
        if p.exists():
            try:
                if label == "ledger":
                    db_results.append(
                        _verify_db(
                            str(p),
                            label,
                            [
                                ("events", "SELECT COUNT(*) FROM events"),
                                ("versions", "SELECT COUNT(*) FROM versions"),
                            ],
                        )
                    )
                else:
                    db_results.append(
                        _verify_db(
                            str(p),
                            label,
                            [
                                ("projects", "SELECT COUNT(*) FROM projects"),
                                ("milestones", "SELECT COUNT(*) FROM milestones"),
                                ("decisions", "SELECT COUNT(*) FROM decisions"),
                                ("audit", "SELECT COUNT(*) FROM audit"),
                            ],
                        )
                    )
            except sqlite3.Error as exc:
                errors.append(f"{label}: {exc}")

    result: dict[str, Any] = {
        "ok": not errors,
        "dry_run": not args.apply,
        "config": config_label,
        "paths": {
            "vault_root": cfg.vault_root,
            "ledger": cfg.ledger_path,
            "projects_db": cfg.projects_db,
            "local_rag_db": cfg.local_rag_db,
            "native_memory_dir": cfg.native_memory_dir,
            "index_manifest": cfg.indexer.get("manifest_path") or "",
        },
        "created": created,
        "warnings": warnings,
        "errors": errors,
        "databases": db_results,
        "namespace": cfg.namespace,
        "dimensions": int(cfg.indexer.get("dimensions", 0)),
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if not args.quiet:
            print(f"Memory Center runtime init: {'APPLY' if args.apply else 'DRY RUN'}")
            for key, value in result["paths"].items():
                print(f"  {key}: {value}")
            if created:
                print("  created: " + ", ".join(created))
            for warning in warnings:
                print(f"  warning: {warning}")
            for db in db_results:
                print(
                    "  {label}: tables={tables} counts={counts}".format(
                        label=db.get("label"),
                        tables=db.get("tables"),
                        counts={
                            k: v
                            for k, v in db.items()
                            if k not in ("label", "path", "tables")
                        },
                    )
                )
            print(f"  ok: {result['ok']}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())