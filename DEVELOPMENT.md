# Memory Center — Development Guide

**Version:** 0.1.0-20261213
**Repository:** `$HOME/.hermes/plugins/memory_center/`
**Status:** Phase 5 complete (2026-12-13). For operators and contributors.

## 1. Prerequisites

- Python 3.10+; validated on Python 3.14.9 ARM64 (`$HOME/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14`).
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
cd $HOME/.hermes/plugins/memory_center
python3 -m venv /tmp/mc-venv  # optional; tests can use system Python
export PYTHONPATH=/tmp/mc_py_deps   # isolated deps (ruamel etc.) when needed
export MEMORY_CENTER_LOCAL_RAG_PLUGIN=/tmp/upstream-lr160/local_rag
```

Use the Hermes Python for plugin/dashboard/tool-contract work if the host Python
lacks dependencies. No installation into the live plugin is required for tests.

## 4. Tests

Hermetic suite (57 tests, exit 0, ~7.6 s):

```bash
cd $HOME/.hermes/plugins/memory_center
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

Clean-install harness (fresh clone, isolated work, stub embedder):

```bash
git clone $HOME/.hermes/plugins/memory_center /tmp/mc-clean-head
PYTHONPATH=/tmp/mc_py_deps \
  $HOME/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14 \
  scripts/test_clean_install.py \
  --source /tmp/mc-clean-head \
  --work /tmp/mc_clean_room_head \
  --local-rag /tmp/upstream-lr160/local_rag \
  --python $HOME/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14 \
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

`dist/` is generated release output, never source and never committed. The
release archive is built from one exact Git commit by
`scripts/build_release.sh`, which refuses a dirty worktree, stages only
Git-tracked files, and verifies the staged inventory equals the commit's
tracked inventory minus exclusions.

Exclusions (enforced by the builder and by `install.sh` for non-Git sources):

- `dist/`, `*.tar.gz`, `*.tgz`, `*.sha256`, `SHA256SUMS`, `FROZEN.txt`
- `__pycache__/`, `*.pyc`, `*.pyo`, `*.egg-info/`, `.pytest_cache/`,
  `.mypy_cache/`, `.ruff_cache/`
- runtime data: `*.db`, `*.sqlite3` (and journal/WAL/SHM), `*.lock`, `*.bak`,
  `*.orig`, `.env`, `auth.json`, ledger/projects databases, local RAG index
  files, native-sync state, Hermes `state.db`
- any nested archive or previous release artifact

The builder writes `dist/<name>.tar.gz`, `dist/SHA256SUMS`, and
`dist/FROZEN.txt` (commit, short hash, date, version, file count, entries,
SHA-256, size). The archive has one top-level directory and is deterministic
for a fixed commit (sorted entries, fixed owner/group/mtime, gzip with no
name/time).

Release procedure:

1. Commit all intended changes; ensure a clean worktree.
2. `bash scripts/build_release.sh --commit <commit> --out-dir dist`.
3. Record the commit and SHA-256 in the private release verification record;
   do not require the archive to match later documentation-only HEAD changes.
4. Verify the archive inventory, then extract it without `git init` for a bare
   install test (see `docs/DEPLOYMENT.md`).

`scripts/install.sh` stages Git-tracked files from a clean Git checkout
(`git archive HEAD`) or, for a non-Git/dirty source, the working tree with the
same exclusions. It never stages `dist/` or runtime data.

The bundled `test_clean_install.py` is a clean-room harness on a Git checkout
with a clean worktree; a bare tarball is not a valid harness input (see
`docs/DEPLOYMENT.md`, "Harness precondition vs installation failure").

No publish/destination is configured. Do not publish externally without a
named destination and approval. The package contains no runtime data, vault
contents, or credentials; run the builder's privacy scan before shipping.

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

## 12. Phase 6F.1 — automatic fact extraction checkpoint (2026-12-13)

**Status: implementation complete and isolated-validated; `automatic_extraction.enabled` is `false` by default. 6F.2 remains unwired.**

- New `extraction.py` performs deterministic, LLM-free extraction from user-authored text only, queues jobs by `state.db` message ID, and defers under resource pressure rather than dropping work.
- New ledger tables and methods: `extraction_jobs`, `extraction_checkpoints`, `extraction_results`, `quarantine`, `extraction_meta`; `enqueue_extraction` deduplicates by message/content key; `reclaim_stale_extraction_jobs` recovers orphaned jobs after a lease.
- `post_llm_call` enqueues one completed user turn without requiring a `memory_write` tool call; the worker starts only when automatic extraction is enabled.
- `tests/test_automatic_extraction.py` adds 10 isolated cases; the full suite is 67 tests and passes.
- No production memory, service restart, gateway test, backup restore, metadata repair, synchronization, or external publish was performed.

## 13. Phase 6F.2 — entity-aware merge and opt-in enrichment (2026-12-13)

**Status: implemented and isolated-validated; full suite 85/85 OK.**

- `memory_center/merge.py` is canonical and committed (590+ lines). External
  helper `/home/admin/.hermes/cache/scratch/merge-6f2-helper.py` was deleted;
  `test_no_external_merge_copy_in_repo` guards the rule.
- Entity resolution: exact title decisive; partial matches need a 0.25 margin
  and 0.7 best score; ambiguity returns up to 5 candidate ids; duplicate
  project rows matching a note title are suppressed.
- `enrich_note` adds facts to the existing note, keeps unrelated facts/metadata,
  quarantines sensitive content and age regressions, and handles the
  "exists with different content" creation race by merging into the stable id.
- `tools.memory_write`/`memory_update` gained opt-in `merge=False` by default;
  `merge=True` uses the same resolution/enrichment, and
  `memory_update(merge=True)` requires `expected_hash` + `body`.
- `vault.note_lock()` serializes per-note read-modify-write with `fcntl.flock`.
- `tests/test_merge_enrichment.py`: 18 isolated cases covering the full
  requested matrix (auto+explicit, multi-conversation, multi-attribute,
  personal/preferences/relationships/projects, similar names, corrections
  and rollback, duplicates, concurrency/hash consistency, unrelated fields,
  sensitive filtering, age regression, contract/opt-in, hash consistency).
- Run with `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
  -p 'test_*.py'` from the plugin root; the full suite is 85 tests.

## 14. Phase 6F.3 — persistent session archival and historical retrieval (2026-12-13)

**Status: implementation and isolated validation complete; full regression 85/85 OK; production archival and fallback remain disabled; commit pending.**

- `memory_center/archival.py` is the canonical archive worker: it opens Hermes `state.db` read-only, preserves original user/assistant messages, writes compression summaries to a separate `<session_id>.summaries.md` sidecar, and generates per-session index cards under `Sessions/Hermes/_index/`. It supports incremental appends, summary-only updates, rebuild-on-backfill, duplicate prevention by message/summary IDs, redaction, and tool-output omission by policy.
- `ledger.py` owns `archive_jobs` (queue/lease/attempts/error), `archive_checkpoint`, `archive_index` (hashes/counts/transcript/summary/card paths), and `hermes_archive_fts`/`hermes_archive_fts_fts` (FTS5 over original and summary messages). Jobs and checkpoints live only in `ledger.sqlite3`; `state.db` is never opened read-write.
- `tools.history_search` supports `include_transcripts`, tolerates missing `sessions.source/title/archived` columns, and exposes original-message and transcript hits. `_history_fallback` in `hooks.py` adds bounded historical hits only when structured results are missing/thin, deduplicates sources, caps limits/characters, records lookup errors in counts, and returns the original result on failure. Both default to off except `history_search.enabled` itself.
- `hooks._archive_tick` is a metadata-only no-op when `session_archive.enabled` is false and starts a daemon worker only when `worker.enabled` is true. `indexer.py` keeps transcripts/sidecars out of the normal vault index while indexing the generated `_index/` cards.
- `tests` focused isolation: `/home/admin/.hermes/cache/scratch/6f3_isolated_test.py` passes 45/45 checks; the existing suite passes 85/85 after adding the missing `import time` in `hooks.py`.
- No production service restart, production archive job/checkpoint, production memory/config change, backup restore, or external publish was performed.