# Changelog

## Unreleased — Phase 6F.3 — persistent session archival and historical retrieval (2026-12-13)

### Added
- `memory_center/archival.py` — canonical archive writer for Hermes sessions. It reads Hermes `state.db` read-only, preserves original user/assistant messages in `Sessions/Hermes/<session_id>.md`, keeps compression summaries in a separate `<session_id>.summaries.md` sidecar, and maintains per-session index cards under `Sessions/Hermes/_index/`. Tool output is omitted by policy (`include_tool_output: false`). Incremental updates append new messages/summaries; a backfill after a later message rebuilds the canonical transcript so no stale gap can appear. Redaction is applied to tool-call arguments and transcript content.
- `memory_center/ledger.py` — `archive_jobs` (queue, lease, attempts, last error), `archive_checkpoint` (global/high-water checkpoint), `archive_index` (transcript/summary/card hashes and counts) and `hermes_archive_fts` / `hermes_archive_fts_fts` (SQLite FTS5 over original and summary messages). Archive jobs and checkpoints live only in the Memory Center ledger; the plugin never opens `state.db` read-write.
- `memory_center/tools.py` — `history_search` now tolerates a `sessions` table without `source`/`title`/`archived` columns (returns NULL/0 placeholders) and accepts `include_transcripts` to enable or disable transcript hits. The explicit tool and the automatic fallback share the same bounded, lexical, embedding-free lookup path.
- `memory_center/hooks.py` — `_archive_tick` scans metadata-only when `session_archive.enabled` is true and starts the bounded, leased worker only when `worker.enabled` is true; otherwise it returns immediately. `_history_fallback` adds historical hits only when structured results are missing/thin, deduplicates by source, caps results/characters, and on lookup failure records `history_fallback_error` in the counts while still returning a result. A missing `time` import was added so `_sync_native` no longer raises `NameError` in `pre_llm_call`/`post_tool_call`.
- `memory_center/indexer.py` — archive transcripts and summary sidecars remain excluded from the normal vault index; the generated `_index/<session_id>.md` cards are the semantic entry point so one conversation is not embedded twice.
- `memory_center/config.py` — defaults keep `session_archive.enabled: false`, its worker disabled, its index worker disabled, and `history_search.fallback.enabled: false`.

### Verification
- Focused isolated suite `/home/admin/.hermes/cache/scratch/6f3_isolated_test.py`: **RESULT PASS (45/45)** covering archival, separate summary sidecars, original-message preservation, no summary duplication, tool-output exclusion, credential redaction, repeat no-op, incremental update, summary-only update, duplicate prevention, ledger rows for jobs/checkpoints/index/FTS, read-only `state.db` and unchanged hash, stale-lease recovery, checkpoint advancing to the real max message ID, historical retrieval, `history_search` schema tolerance, automatic fallback on empty structured memory, short-question suppression, multipart allowance, lookup-error recording, and ordinary conversations avoiding fallback lookup in under 50 ms.
- Full existing regression: **85 tests, OK** (`Ran 85 tests in 26.816s`) after adding the missing `time` import. The previous 82/85 run was superseded.
- `py_compile` on all modified/new modules: OK.

### Known issues / limits
- Production archival remains disabled and has not run against production state; no live archival job, checkpoint write, or production memory change was performed.
- No large-session, distributed, or long-running archival benchmark; latency evidence is the isolated ordinary-conversation measurement (<50 ms) and not a production load test.
- Dashboard Search/nonworking tabs, merged-memory dashboard, and encrypted Secret Vault requirements remain unactioned and are recorded separately.
- 6F.3 is isolated-validated and committed pending this final documentation pass; production services were not restarted.

## Unreleased — Phase 6F.2 (2026-12-13)

### Added
- `memory_center/merge.py` — canonical, committed entity-aware merge: exact-title-first entity resolution (0.25 margin, 0.7 weak threshold, up to 5 candidates on ambiguity), project de-dup against note titles, `_facts_from_enrich_body` (`## Facts` parsing with `age` as a dated observation), sensitive-fact quarantine, and a fallback that merges into the stable id when a creation race loses.
- `memory_center/tools.py` — opt-in `merge=False` on `memory_write`/`memory_update`; `merge=True` resolves by title or a supplied id and enriches in place; ambiguous entities return candidate ids; `memory_update(merge=True)` requires `expected_hash` and a body.
- `memory_center/vault.py` — `note_lock()`, a per-note `fcntl.flock` on `.locks/<safe_id>.lock` serializing extraction and explicit read-modify-write.
- `tests/test_merge_enrichment.py` — 18 isolated tests covering the 6F.2 matrix: automatic+explicit enrichment, cross-conversation merge, multi-attribute messages, personal facts/preferences/relationships/projects, similar-name disambiguation, corrections/rollback with version snapshots, duplicate prevention, concurrent merges and hash consistency, unrelated-field preservation, sensitive quarantine, age regression quarantine, the default write contract and opt-in behavior.

### Verification
- Full hermetic suite: **85 tests, OK** (`Ran 85 tests in 26.565s`), including 10/10 6F.1 automatic-extraction tests with `merge.py` present.
- Manual probes confirmed: explicit `memory_write(merge=True)` enriches the existing entity (not a new note); concurrent explicit writes both land; secrets never reach the vault; older ages quarantine; stale hashes are rejected.
- External helper `/home/admin/.hermes/cache/scratch/merge-6f2-helper.py` deleted; `test_no_external_merge_copy_in_repo` guards it.

### Known issues / limits
- Entity resolution is lexical/structural, not semantic/LLM; paraphrased aliases may need an explicit id.
- `memory_write(merge=True)` with a nonexistent explicit id creates a new note with that id.
- Merge bodies with no extractable facts are rejected (use `memory_update` without `merge` to replace the body).
- Advisory lock assumes a local POSIX filesystem; NFS/network filesystems may not honor it.
- No native synchronization or distributed/multi-host test; no production load or latency benchmark. 6F.3 not started.

## Unreleased — Phase 6F.1 (2026-12-13)

### Added
- `memory_center/extraction.py` — deterministic, LLM-free, network-free fact
  extraction from user-authored text; supports ages, species, locations,
  relationships, preferences, corrections, and explicit conflict/ambiguity
  quarantine. Extraction remains disabled by default (`automatic_extraction.enabled: false`).
- `memory_center/ledger.py` — durable `extraction_jobs`, `extraction_checkpoints`,
  `extraction_results`, `quarantine`, and `extraction_meta` tables, plus
  `enqueue_extraction`, checkpointing, and stale-job reclamation.
- `memory_center/hooks.py` — `post_llm_call` enqueue path that does not depend on
  the main LLM calling `memory_write`; the background worker is started only when
  automatic extraction is enabled.
- `tests/test_automatic_extraction.py` — 10 isolated regression tests.
- `plugin.yaml` / package wiring for the `post_llm_call` hook.

### Verification
- `py_compile` on modified/new modules and tests: OK.
- Full isolated suite: **67 tests, OK** (57 existing + 10 new).
- Isolated 14-message smoke: exit 0; age 3→4→5 with version history, species,
  relationship/location, project, preference, correction, duplicate no-op,
  secret quarantine without secret copy, conflict/age-regression quarantine, and
  casual/vague/ambiguous filtering.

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