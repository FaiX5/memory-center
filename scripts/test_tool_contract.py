#!/usr/bin/env python3
"""Reusable contract harness for the Memory Center plugin.

Loads the plugin through the same PluginManager the agent uses, registers its
tools through the real tool registry, and dispatches every tool through
registry.dispatch with isolated data.

Usage:
    python3 test_tool_contract.py [--work DIR] [--results FILE]

The isolated home is a copy of the plugin under $WORK/home/plugins/memory_center
with a config.yaml that points every writable path at $WORK. Production vault,
ledger, RAG index and project database are never read or written.

Each tool is checked twice:
  1. a boundary dispatch with intentionally invalid arguments (no writes) that
     proves the registered handler returns a JSON string rather than a dict;
  2. the real scenario through registry.dispatch, exactly once, so mutating
     tools are not applied twice.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
HERMES_AGENT = Path(os.environ.get("MEMORY_CENTER_HERMES_AGENT") or (HERMES_HOME / "hermes-agent"))
PLUGIN_SRC = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = [
    "vault_search",
    "memory_write",
    "memory_update",
    "memory_propose",
    "memory_get",
    "history_search",
    "project_create",
    "project_update",
    "project_milestone",
    "project_decision",
    "project_get",
    "project_list",
]

CONFIG_YAML = """plugins:
  enabled:
    - memory_center
  entries:
    memory_center:
      settings:
        enabled: true
        vault_root: {vault}
        memory_dir: memory
        ledger_path: {ledger}
        versions_dir: _memory_center/versions
        local_rag_db: {rag}
        namespace: vault
        projects_db: {projects}
        performance:
          auto_memory_ops: allow
        pre_llm:
          enabled: false
        write:
          enabled: false
        indexer:
          worker_enabled: false
          queue_enabled: false
"""

# Invalid arguments that must never mutate data, but exercise every tool's
# dispatch/registration boundary and its error envelope.
SAFE_BOUNDARY_ARGS = {
    "vault_search": {"query": "", "limit": 1},
    "memory_write": {"memory_type": "fact", "title": "", "body": ""},
    "memory_update": {
        "memory_id": "mc_does_not_exist",
        "expected_hash": "0" * 64,
        "body": "x",
    },
    "memory_propose": {"memory_type": "fact", "title": "", "body": ""},
    "memory_get": {"memory_id": "mc_does_not_exist"},
    "history_search": {"query": "", "limit": 1, "include_transcripts": False},
    "project_create": {"name": "", "summary": ""},
    "project_update": {"project_id": "prj_does_not_exist"},
    "project_milestone": {"project_id": "prj_does_not_exist", "title": ""},
    "project_decision": {"project_id": "prj_does_not_exist", "text": ""},
    "project_get": {"project_id": "prj_does_not_exist"},
    "project_list": {"status": "bogus"},
}


def build_isolated_home(work: Path) -> tuple[Path, dict[str, str]]:
    if work.exists():
        shutil.rmtree(work)
    home = work / "home"
    (home / "plugins" / "memory_center").parent.mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC,
        home / "plugins" / "memory_center",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
    )
    vault = work / "vault"
    (vault / "memory").mkdir(parents=True)
    (vault / "_memory_center").mkdir(parents=True)
    (work / "rag").mkdir(parents=True)
    paths = {
        "vault": str(vault),
        "ledger": str(work / "ledger.sqlite3"),
        "rag": str(work / "rag" / "memory.db"),
        "projects": str(work / "projects.sqlite3"),
    }
    (home / "config.yaml").write_text(
        CONFIG_YAML.format(**paths), encoding="utf-8"
    )
    return home, paths


# The isolated harness disables the background indexer, so vault_search would
# otherwise find no FTS rows. Seed the isolated RAG database from the test note
# using the same schema/trigger layout as the production index; the search itself
# is still exercised through the real tool handler.
RAG_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    namespace TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    embedding BLOB NOT NULL,
    created_at REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'episodic',
    confidence REAL NOT NULL DEFAULT 1.0,
    importance REAL NOT NULL DEFAULT 0.5,
    expires_at REAL,
    project TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    accessed_at REAL,
    access_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(namespace, content_hash)
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, content='memories', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
"""


def seed_rag_chunk(path: str, namespace: str, content_hash: str, text: str, source: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(RAG_SCHEMA)
        conn.execute(
            "INSERT INTO memories (namespace, content_hash, text, source, embedding, created_at, kind, confidence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (namespace, content_hash, text, source, b"", time.time(), "fact", 1.0),
        )
        conn.commit()
    finally:
        conn.close()


def parse_tool_result(name: str, result: object) -> dict:
    """Validate the result a registry produced. Hermes accepts str (JSON) or the
    multimodal envelope; a bare dict is a contract violation."""
    entry = {
        "tool": name,
        "result_type": type(result).__name__,
        "json_valid": False,
        "ok": None,
        "error": None,
        "parsed": None,
    }
    if not isinstance(result, str):
        entry["error"] = f"handler returned {type(result).__name__}, not str"
        return entry
    try:
        parsed = json.loads(result)
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"result is not valid JSON: {exc}"
        return entry
    entry["json_valid"] = True
    if not isinstance(parsed, dict):
        entry["error"] = f"JSON root is {type(parsed).__name__}, not object"
        return entry
    entry["parsed"] = parsed
    entry["ok"] = parsed.get("ok")
    if parsed.get("error"):
        entry["error"] = str(parsed["error"])
    return entry


def first_id(parsed: dict, *keys: str) -> str | None:
    for key in keys:
        value = parsed.get(key)
        if isinstance(value, str) and value:
            return value
    project = parsed.get("project")
    if isinstance(project, dict):
        for key in ("id", "project_id"):
            value = project.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def run(args: argparse.Namespace) -> int:
    work = Path(args.work or tempfile.mkdtemp(prefix="mc_contract_")).resolve()
    home, paths = build_isolated_home(work)
    os.environ["HERMES_HOME"] = str(home)
    sys.path.insert(0, str(HERMES_AGENT))

    from hermes_cli.plugins import PluginManager
    from tools.registry import registry

    pm = PluginManager()
    pm.discover_and_load()
    plugin = pm._plugins.get("memory_center")
    registered = sorted(
        t for t in registry.get_all_tool_names()
        if t == "vault_search" or t == "history_search" or t.startswith(("memory_", "project_"))
    )
    missing = [t for t in EXPECTED_TOOLS if t not in registered]
    print(f"isolated work: {work}")
    print(f"plugin load: enabled={bool(plugin and plugin.enabled)} error={plugin.error if plugin else None!r}")
    print(f"registered Memory Center tools: {len(registered)}/{len(EXPECTED_TOOLS)}")
    if missing:
        print(f"MISSING: {missing}")
        return 2

    results: list[dict] = []
    failures: list[str] = []

    def dispatch_once(tool: str, args: dict, *, expect_ok: bool = True) -> dict:
        entry = registry.get_entry(tool)
        if entry is None:
            failures.append(f"{tool}: not registered")
            return {"tool": tool, "registered": False}
        result = registry.dispatch(tool, dict(args))
        parsed = parse_tool_result(tool, result)
        record = {
            "tool": tool,
            "args": args,
            "registered": True,
            "result_type": type(result).__name__,
            "handler_is_str": isinstance(result, str),
            "json_valid": parsed["json_valid"],
            "ok": parsed["ok"],
            "error": parsed["error"],
            "parsed": parsed.get("parsed"),
        }
        results.append(record)
        if not parsed["json_valid"]:
            failures.append(f"{tool}: invalid JSON: {parsed['error']}")
        elif expect_ok and parsed["ok"] is not True:
            failures.append(f"{tool}: ok={parsed['ok']!r} error={parsed['error']!r}")
        return parsed

    # 0. Boundary: invalid args, no writes. Every tool must return a JSON string.
    for tool in EXPECTED_TOOLS:
        parsed = dispatch_once(tool, SAFE_BOUNDARY_ARGS[tool], expect_ok=False)
        if not parsed.get("json_valid"):
            failures.append(f"{tool}: boundary not JSON: {parsed.get('error')}")

    # 0b. history_search read-only query.
    dispatch_once("history_search", {"query": "Contract probe", "limit": 5}, expect_ok=False)

    # 1. memory_write
    write_args = {
        "memory_type": "fact",
        "title": "Contract probe alpha",
        "body": "Unique fictional marker CONTRACT_PROBE_20261212 for tool-contract validation.",
        "source": "manual",
        "tags": ["contract", "probe"],
    }
    written = dispatch_once("memory_write", write_args)
    mem_id = first_id(written.get("parsed") or {}, "memory_id", "id")
    if not mem_id:
        failures.append("memory_write: no memory_id in result")
    print(f"memory_write -> {mem_id}")

    # 2. memory_get
    got = dispatch_once("memory_get", {"memory_id": mem_id})
    content_hash = (got.get("parsed") or {}).get("content_hash")
    if not content_hash:
        failures.append("memory_get: no content_hash")
    else:
        seed_rag_chunk(
            paths["rag"],
            "vault",
            content_hash,
            write_args["title"] + "\n\n" + write_args["body"],
            "vault:memory/Contract probe alpha.md",
        )

    # 3. memory_update with the hash from memory_get
    updated = dispatch_once(
        "memory_update",
        {
            "memory_id": mem_id,
            "expected_hash": content_hash,
            "body": "Updated body marker CONTRACT_PROBE_20261212B.",
            "reason": "contract test",
        },
    )
    reread = dispatch_once("memory_get", {"memory_id": mem_id})
    if "Updated body marker" not in json.dumps(reread.get("parsed") or {}):
        failures.append("memory_update: body not reflected on reread")

    # 4. memory_propose
    proposed = dispatch_once(
        "memory_propose",
        {
            "memory_type": "preference",
            "title": "Contract probe proposal",
            "body": "Proposed marker CONTRACT_PROBE_20261212C.",
        },
    )
    prop_id = first_id(proposed.get("parsed") or {}, "memory_id", "id")
    if not prop_id:
        failures.append("memory_propose: no memory_id")

    # 5. project_create
    project = dispatch_once(
        "project_create",
        {"name": "Contract Probe Project", "summary": "Isolated harness project"},
    )
    project_id = first_id(project.get("parsed") or {}, "project_id", "id")
    if not project_id:
        # Some handlers nest the object under "project".
        project_id = ((project.get("parsed") or {}).get("project") or {}).get("id")
    if not project_id:
        failures.append("project_create: no project id")

    # 6. project_update
    dispatch_once("project_update", {"project_id": project_id, "status": "active"})

    # 7. project_milestone
    dispatch_once(
        "project_milestone",
        {"project_id": project_id, "title": "Probe milestone", "due": "2026-12-31"},
    )

    # 8. project_decision
    dispatch_once(
        "project_decision",
        {
            "project_id": project_id,
            "text": "Use the isolated contract harness",
            "rationale": "validation",
        },
    )

    # 9. project_get
    project_get = dispatch_once("project_get", {"project_id": project_id})
    project_obj = (project_get.get("parsed") or {}).get("project") or {}
    if len(project_obj.get("milestones") or []) < 1:
        failures.append("project_get: milestone missing")
    if len(project_obj.get("decisions") or []) < 1:
        failures.append("project_get: decision missing")

    # 10. project_list
    project_list = dispatch_once("project_list", {"status": "active"})
    listed = (project_list.get("parsed") or {}).get("projects") or []
    if not any(p.get("id") == project_id for p in listed):
        failures.append("project_list: project not listed")

    # 11. vault_search after writes
    search = dispatch_once(
        "vault_search", {"query": "CONTRACT_PROBE_20261212", "limit": 10}
    )
    search_blob = json.dumps(search.get("parsed") or {})
    if "CONTRACT_PROBE_20261212" not in search_blob:
        failures.append("vault_search: written memory not found")

    all_ok = not failures
    payload = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "work_dir": str(work),
        "paths": paths,
        "registered_tools": registered,
        "expected_tools": EXPECTED_TOOLS,
        "missing_tools": missing,
        "all_ok": all_ok,
        "failures": failures,
        "results": results,
    }
    results_file = Path(args.results) if args.results else work / "results.json"
    results_file.parent.mkdir(parents=True, exist_ok=True)
    results_file.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"results: {results_file}")
    print(f"all_ok: {all_ok}  failures: {len(failures)}")
    for f in failures:
        print(f"  FAIL: {f}")
    return 0 if all_ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", default=None, help="isolated scratch directory (default: a temp directory)")
    parser.add_argument("--results", default=None)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())