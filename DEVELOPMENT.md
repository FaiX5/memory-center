# Memory Center — Development Guide

**Version:** 0.1.0-20261213
**Repository:** `/home/admin/.hermes/plugins/memory_center/`
**Status:** Phase 5 complete (2026-12-13). For operators and contributors.

## 1. Prerequisites

- Python 3.10+; validated on Python 3.14.9 ARM64 (`/home/admin/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14`).
- Git.
- External `local_rag` 1.6.0 plugin (`store.MemoryStore`, `embedder`,
  `service.LocalRagService`), not vendored. Point
  `MEMORY_CENTER_LOCAL_RAG_PLUGIN` at its directory (containing `plugin.yaml`
  and `__init__.py`) when indexing.
- Optional: EmbeddingGemma model assets for real-model indexing/retrieval.
- `ruamel.yaml` only for some harnesses/tests; install isolated if needed.
- No Hermes core edits are required.

## 2. Layout

```
memory_center/           package (config, tools, vault, ledger, retriever,
                        indexer, _local_rag, importers, native_sync, types)
scripts/                 clean-install harness, importers, validators, upgrade,
                        hash repair/diagnostic (isolated only)
tests/                   hermetic unit/integration tests
dashboard/               plugin_api.py, manifest, compiled dist/ bundle
docs/                    AUDIT, CONSOLIDATION_PLAN, CROSS_PLATFORM,
                        SYNC_REQUIREMENTS, DEPENDENCIES, DEPLOYMENT
ARCHITECTURE.md          component/data-flow/storage/deployment map
DEVELOPMENT.md           this guide
HANDOVER.md              authoritative development checkpoint
dist/                    release tarball + SHA256SUMS
plugin.yaml              plugin manifest/tool defaults
```

Runtime data lives outside the plugin: ledger/projects SQLite, local-rag DB,
index manifest, native memory, and the Obsidian vault.

## 3. Setup

```bash
cd /home/admin/.hermes/plugins/memory_center
python3 -m venv /tmp/mc-venv  # optional; tests can use system Python
export PYTHONPATH=/tmp/mc_py_deps   # isolated deps (ruamel etc.) when needed
export MEMORY_CENTER_LOCAL_RAG_PLUGIN=/tmp/upstream-lr160/local_rag
```

Use the Hermes Python for plugin/dashboard/tool-contract work if the host Python
lacks dependencies. No installation into the live plugin is required for tests.

## 4. Tests

Hermetic suite (57 tests, exit 0, ~7.6 s):

```bash
cd /home/admin/.hermes/plugins/memory_center
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

Clean-install harness (fresh clone, isolated work, stub embedder):

```bash
git clone /home/admin/.hermes/plugins/memory_center /tmp/mc-clean-head
PYTHONPATH=/tmp/mc_py_deps \
  /home/admin/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14 \
  scripts/test_clean_install.py \
  --source /tmp/mc-clean-head \
  --work /tmp/mc_clean_room_head \
  --local-rag /tmp/upstream-lr160/local_rag \
  --python /home/admin/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14 \
  --skip-real-model --force
```

Expected: exit 0 and a report with 13 passed / 0 failed / 1 skipped (real-model
smoke skipped). The harness reads `git archive` as binary; do not decode it as
UTF-8.

Tool contract (real dispatcher, isolated work):

```bash
python3 scripts/test_tool_contract.py \
  --work "${TMPDIR:-/tmp}/mc_contract" \
  --results "${TMPDIR:-/tmp}/mc_contract/results.json"
```

Expected: 11/11 tools registered, 23 dispatches (11 boundary + 12 success),
0 failures, exit 0.

Importers dry-run by default; `--apply` writes. Run against real exports only in
an isolated output directory unless explicitly approved:

```bash
python3 scripts/import_chatgpt_export.py --zip <export.zip> --out <dir>
python3 scripts/import_chatgpt_export.py --help
```

## 5. Clean-room and real-model validation

- Clean-room: fresh clone, pristine `local_rag`, isolated runtime/vault, stub
  embedder, `--skip-real-model`; preserve `clean-report.json` and logs.
- Real model: isolated work directory, real EmbeddingGemma, index/retrieval/
  restart persistence; record timings/RSS. Do not re-run the real benchmark just
  to repeat Phase 4; preserve existing evidence.
- Production: read-only copies/SQLite backups for verification. Never point a
  write-enabled config at production during tests.

## 6. Writing and indexing

- `memory_write` creates a note + ledger source; `memory_update` requires the
  current `content_hash`, writes a new version, and supersedes the old one.
- `write.index_after_write` (default false) controls synchronous indexing. When
  false, the background worker/scan indexes; indexing failures are queued/retried
  and do not roll back the note.
- If indexing reports `local_rag is not installed...`, set
  `MEMORY_CENTER_LOCAL_RAG_PLUGIN` to the plugin directory.
- `memory_get` by note id/path works; `vault_search`'s `memory_id` is a known
  rowid defect (MC-DEF-001). Use the path stem/note id for lookups.

## 7. Environment variables

| Variable | Purpose |
|---|---|
| `HERMES_HOME` | Base for defaults (`~/.hermes`) |
| `MEMORY_CENTER_VAULT` / `_LEDGER` / `_PROJECTS_DB` / `_RAG_DB` / `_NATIVE_MEMORY` / `_INDEX_MANIFEST` | Path overrides |
| `MEMORY_CENTER_LOCAL_RAG_PLUGIN` | Directory of the external local_rag plugin |
| `MEMORY_CENTER_NAMESPACE` | RAG namespace (default `vault`) |

`plugin.yaml` defaults remain disabled-by-default; live enablement is documented
production drift in `HANDOVER.md`.

## 8. Packaging and release

- Rebuild/refresh `dist/` from Git-tracked files when runtime or harness code
  changes; update `dist/SHA256SUMS`; verify the tarball hash and extracted tree.
- Current tarball runtime code matches HEAD; its bundled harness is stale by
  commit `17c65d7` (rebuild before shipping the harness).
- No publish/destination is configured. Do not publish externally without a
  named destination and approval.
- Package contains no runtime data, vault contents, or credentials.

## 9. Deployment and restart constraints

- The gateway may need an external restart to load new plugin code. Run from a
  separate shell outside the active gateway:
  `hermes gateway restart` then `hermes gateway status`.
  Never run it from inside the active session.
- The live dashboard may serve older code until restart; check process start time
  vs `dashboard/plugin_api.py`/`dist/index.js` mtimes.
- No restart, deploy, publish, sync, or production write was performed in
  Phase 5. These require explicit approval.

## 10. Troubleshooting

- **Indexer says local_rag not discoverable:** set
  `MEMORY_CENTER_LOCAL_RAG_PLUGIN` and re-run; verify `plugin.yaml`/`__init__.py`.
- **Search hit fails `memory_get`:** should be fixed by MC-DEF-001; if it
  occurs, confirm the installed `memory_center/tools.py` and `SearchHit.rag_row_id`
  contract, then report. Do not patch around it in clients.
- **No search hits after a write:** check `index_after_write`/worker/scan and
  index status; the note may be queued, not indexed.
- **Hash WARNs:** ledger/native source hashes may lag edited bodies; RAG hashes
  are current. Verify retrieval by path, not metadata hash. Run
  `scripts/repair_content_hashes.py` against an isolated ledger/vault copy (dry
  run first, then `--apply` only on the copy); it never writes vault files or the
  RAG index. Production metadata must not be repaired outside an approved change.
- **Content-hash invariant:** `memory_update` should refresh `sources.content_hash`
  automatically; `HashInvariantTests` and the isolated 5B/5E harnesses cover this.
  The repair utility is a diagnostic/migration aid, not the implementation.
- **Dashboard 401/old data:** auth/loopback and stale process; restart is an
  operator action outside the active session.
- **Stale `__pycache__`/`.bak`/lock files:** outside the plugin; prune only after
  confirming they are not live runtime files.

## 11. Rules for changes

Keep tests synthetic; do not re-import/re-index existing history, relocate
production data, modify Hermes core, restart the gateway from the active session,
or publish/push without approval. Incremental commits, isolated environments,
and explicit checkpoints. Preserve completed work; do not revert to the old
backup.

**Mandatory checkpoint rule:** update the authoritative plugin `HANDOVER.md`
immediately after every numbered point, completed test, fix, or failed attempt
(not at the end of a task/phase). Record the current task, completed work, test
evidence, modified files, Git status/commit, blockers, and the exact next action
so another session can resume without repeating work. Keep the root handover and
`CHECKPOINTS.md`/`IMPLEMENTATION_PROGRESS.md` synchronized so they do not report
conflicting statuses. Designate the plugin `HANDOVER.md` as the authoritative
development checkpoint.