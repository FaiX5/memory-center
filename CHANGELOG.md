# Changelog

## 0.1.0-20261213 (2026-12-13)

### Fixed
- `vault_search` returned the local_rag SQLite rowid as `memory_id`, so
  `memory_get`/`memory_update` could not consume a search result. It now returns
  the stable Obsidian note id from validated indexed metadata and exposes the
  primary key separately as `rag_row_id`. Non-vault rows retain the rowid for
  backward compatibility. Historical archive rows remain distinguishable via
  `trust`/`status` and are excluded from default editable results.
- `memory_update` created a new version but did not refresh
  `sources.content_hash`, leaving source metadata stale. `ledger.add_version()`
  now refreshes the source row (content hash, bytes, mtime) automatically from
  the current file when no explicit `source_sync` is supplied. `memory_update`
  relies on that path.
- Clean-install harness failed on binary `git archive` output when the packaged
  tree contains a binary `dist` tarball. It now reads the archive as bytes and
  extracts it with `tarfile`.

### Added
- `HashInvariantTests`: content-hash consistency across create, update, dedup,
  and native synchronization, including `add_version` source-row refresh.
- `scripts/repair_content_hashes.py`: isolated diagnostic/repair utility for
  pre-existing stale `sources.content_hash` values. Dry run by default; `--apply`
  updates only `sources` rows whose file exists and never rewrites vault files,
  `versions`, or the RAG index. It is not the implementation of the refresh bug.
- `ARCHITECTURE.md` and `DEVELOPMENT.md`.
- Continuous-checkpoint rule in `DEVELOPMENT.md` and the plugin `HANDOVER.md`.

### Verification
- 57/57 hermetic tests pass (`Ran 57 tests in 7.630s`, OK).
- Phase 5A: 24/24 on the repaired isolated snapshot (23/23 pre-repair with two
  legacy ledger WARNs).
- Phase 5B: 15/15 isolated write/update/rollback/dedup/native-sync and
  production-ledger isolation checks.
- Search-to-`memory_get`/`memory_update` contract passes.
- Clean-install harness passes (13 passed / 0 failed / 1 skipped) with
  `--skip-real-model`.

### Known issues / limits
- Live dashboard process predates the latest `plugin_api.py`; an operator
  restart is required (not performed).
- `dist/` from the prior build bundles the pre-fix harness; rebuild and re-run
  clean install from the validated commit before deployment.
- Native synchronization is not implemented; design/requirements remain in
  `docs/SYNC_REQUIREMENTS.md`.
- Retrieval latency remains high (6.7–8.4 s/query on the Pi).
- Real-model validation evidence is preserved and was not re-run.