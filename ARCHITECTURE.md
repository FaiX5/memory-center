# Memory Center — Architecture

**Version:** 0.1.0-20261213
**Repository:** `$HOME/.hermes/plugins/memory_center/`
**Status:** Phase 5 verification complete (2026-12-13). This document describes the
current single-repo implementation. It is not a design proposal and adds no features.

## 1. Purpose and scope

Memory Center is a Hermes plugin that gives an assistant durable, retrievable
memory backed by an Obsidian vault, a SQLite ledger, and a local RAG index. It
provides memory tools for the assistant, a dashboard API, import/export helpers,
and packaging/upgrade scripts.

In scope: note storage, versioning, retrieval, indexing, project tracking, native
memory sync, importers, dashboard read APIs, and deployment/rollback mechanics.

Out of scope (current): synchronization between installations, semantic retrieval
enhancements, dashboard redesign, new features, and any automatic production
migration. `docs/SYNC_REQUIREMENTS.md` is a requirements-only list; nothing
implements it.

## 2. Components

```
Hermes tool/registry
  └─ memory_center/__init__.py        plugin manifest, tool/hook registration
     ├─ config.py                     path resolution, defaults, env overrides
     ├─ tools.py                      memory_write/update/delete/get, vault_search,
     │                               history_search, project_* handlers
     ├─ vault.py                      note read/write, frontmatter, content hash,
     │                               version snapshots, type allow-list
     ├─ ledger.py                     sources, versions, events, projects/audit
     ├─ retriever.py                  lexical-first retrieval, optional dense path
     ├─ indexer.py                    queue, worker, retry, manifest, per-note indexing
     ├─ _local_rag.py                 adapter to external local_rag plugin
     ├─ importers.py                  ChatGPT/DeepSeek/vault-note conversion
     ├─ native_sync.py                MEMORY.md/USER.md mirror handling
     └─ types.py                      SearchHit/SearchResult/data models

External:
  local_rag 1.6.0 (store, embedder, service) — not vendored
  EmbeddingGemma model assets (optional, for real-model validation)
  Obsidian vault ($HOME/AI/Obsidian) — storage, not a runtime dependency

Dashboard:
  dashboard/plugin_api.py             HTTP API (health/overview/search/memories/projects)
  dashboard/dist/index.js             compiled SPA (source/build inputs not located)
```

Plugin registration goes through Hermes' plugin loader. Tool results must be JSON
strings with an object root; the project tools use the adapter that normalizes
handler return values.

## 3. Data model and storage

### 3.1 Vault notes

Notes live under `<vault>/memory/*.md` (plus archive/notebook paths when enabled).
Frontmatter includes at least: `id`, `type`, `title`, `status`, `project`,
`created_at`, `updated_at`, `source`, `content_hash`, `confidence`, `trust`,
`native`, `tags`, `retention`. Body is markdown after the closing frontmatter
delimiter.

- `id` is `mc_` + a SHA-256 prefix (typically 16 hex characters).
- `content_hash` is `sha256` of the frontmatter-stripped body with CRLF
  normalized and a single trailing newline (verified against existing data).
- Status values: `active`, `superseded`, `archived`, `deleted`; current notes are
  `active`. Superseded versions remain in `<versions>/<id>/<content_hash>.md`
  and in ledger `versions`, but are excluded from current retrieval.
- Updates write a new version snapshot, rewrite the current note with a new
  `content_hash`/`updated_at`, and mark the prior version `superseded` in the
  ledger. A no-op update returns `created: false` / `no_change`.

### 3.2 Ledger

`ledger.sqlite3` (path configurable, default under HERMES_HOME) holds:

- `sources` — one row per memory/source: id, path, kind, trust, content hash,
  bytes, timestamps.
- `versions` — per-memory history: seq, action (`create`/`update`/`delete`),
  status (`current`/`superseded`), content hash, bytes, snapshot text, reason.
- `events` — audit log: action, actor, source/memory id, timestamps, detail.
- `projects` / milestones / decisions / audit tables — project tracking.
- An index manifest records queue/job state and processed refs.

The ledger is the authoritative history and status source; the vault holds current
notes and immutable snapshots; RAG holds indexed text and metadata.

### 3.3 RAG / local_rag

The external `local_rag` plugin provides the store, embedder, and service. Memory
Center writes/reads through `_local_rag.py` and an indexer queue/worker. Rows
carry `metadata_json` with `path`, `sha256`, `indexed_sha256`, `bytes`, `run_id`,
`batch`, `redacted`, and `memory_id` (the stable note id). FTS mirrors the text
for lexical search.

Indexer config: queue + optional background worker, drain/scan intervals, batch
size, retries, dimensions, file/file-count limits. `write.index_after_write`
controls synchronous per-write indexing; when false, writes land in the queue and
are indexed by the worker/scan.

### 3.4 Projects

`projects.sqlite3` stores projects, milestones, decisions, and audit rows. Tool
handlers read/write them through the ledger/projects connection. Project tool
registration uses the result-normalizing adapter (the earlier
`TypeError`/contract issue is fixed).

### 3.5 Native memory

`native_sync.py` mirrors `MEMORY.md`/`USER.md` entries into vault notes with
`source=native:MEMORY.md:<line>` (or USER.md) and `native=true`. Native mirrors
may carry source hashes rather than body hashes; that is expected and not a
retrieval defect.

## 4. Retrieval and write flow

### Retrieval

1. Tool call (`vault_search`, `memory_get`, `history_search`, project tools).
2. `vault_search` builds an FTS/BM25 query over the RAG index, filters by
   namespace/status/excludes/archives, and returns `SearchHit` objects with
   `path`, `score`, `mode`, `trust`, `snippet`, and `memory_id`.
3. `memory_get` resolves a note id/path (or legacy id) from the vault/ledger and
   returns current content/metadata. It does not read superseded snapshots.
4. `history_search` queries Hermes session history (config-gated, read-only,
   snippet-only, bounded) and is never called by automatic retrieval.

Retrieval is lexical-first (BM25/TF-IDF + metadata). A dense EmbeddingGemma path
exists as a scaffold but is not wired/enabled by default; the real-model validation
used the available embedding path in an isolated run.

### Write

1. `memory_write` / `memory_update` validate type/body/title/hash.
2. `vault.write_note` writes the current note (and a version snapshot on update).
3. The ledger records/links the source, version, and events; updates supersede
   the prior version.
4. If `write.index_after_write` is true, the indexer enqueues and drains the note;
   otherwise the background worker/scan indexes it. Indexing failures do not roll
   back the note; they are queued/retried and reported separately.
5. `memory_get` reads current vault content; `vault_search` reads indexed text.
   A write that completes before indexing is visible by id but may be temporarily
   absent from search until the index drains.

### Memory IDs and content hashes (Task 1 / Task 2, fixed)

`vault_search` now returns the stable Obsidian note id in `memory_id`, read from
the indexed metadata and validated against the file; the local_rag primary key
is exposed separately as `SearchHit.rag_row_id`. Non-vault rows keep the rowid
for backward compatibility. `memory_get`/`memory_update` consume a search result
directly. Historical archive rows remain distinguishable via `trust`/`status`
and are excluded from default editable results.

`ledger.add_version()` refreshes the `sources` row (content hash, bytes, mtime)
automatically from the current file when no explicit `source_sync` is supplied;
`memory_update` relies on that. `HashInvariantTests`, the isolated 5B ledger
assertion, and the 5E contract cover create/update/dedup/native-sync hash
consistency. `scripts/repair_content_hashes.py` is an isolated diagnostic/repair
aid for pre-existing stale rows (dry run by default; `--apply` touches only
`sources`, never vault files, `versions`, or the RAG index) and is not the
implementation. See `$HOME/.hermes/memory-center/DEFECTS.md` (MC-DEF-001,
closed in the working tree).

## 5. Packaging, install, upgrade, rollback

- Source package: `dist/memory-center-0.1.0-20261213.tar.gz` + `SHA256SUMS`,
  built from the validated Git commit. It contains no runtime data, vault
  contents, or credentials. The harness reads `git archive` as binary so a
  bundled `dist` tarball cannot break extraction; the release is rebuilt from
  the commit that passes the full suite and clean-room install.
- Clean-room harness (`scripts/test_clean_install.py`) installs from a fresh clone,
  initializes runtime data, exercises 12/12 tool contracts, retrieval, indexing,
  importer dry-runs, upgrade/data preservation, repeat install, dashboard, and
  uninstall/reinstall. Expected: 13 passed / 0 failed / 1 skipped (stub embedder)
  with `--skip-real-model`.
- Upgrade preserves unknown user files, prunes stale manifest entries, and keeps
  a code-only backup; runtime data is untouched.
- Rollback is code-only via `scripts/upgrade.sh --target <target> --rollback
  <backup>`; it restores code/`install.json` and leaves runtime data intact.
  Use an operator-verified backup; do not restore the pre-refactor backup blindly.
- Deployment/restart: the gateway may need an external restart to load new plugin
  code. Restart from a separate shell outside the active gateway; never from
  inside the active session. No restart was performed in Phase 5.

## 6. Configuration and portability

Paths are resolved through `HERMES_HOME`, `@hermes@`, `~`, and env overrides
(`MEMORY_CENTER_VAULT`, `_LEDGER`, `_PROJECTS_DB`, `_RAG_DB`, `_NATIVE_MEMORY`,
`_INDEX_MANIFEST`, and the local-rag plugin pointer). Defaults target the live
Pi layout. Docs use `$HOME`; operational paths avoid hard-coded `$HOME`
outside historical prose/tests.

## 7. Security and data handling

- Redaction on write/read for secrets in tool results; credential tests use dummy
  values.
- The dashboard binds loopback only; the SPA may embed a per-start session token
  (known exposure limitation; remediation pending).
- Production data is opened read-only for verification; isolated copies are used
  for write tests. No sync, publish, migration, or deletion is performed without
  explicit approval.
- Credentials are redacted in logs/reports (`[REDACTED]`); never print tokens.

## 8. Phase 5 verification summary

- 5A existing-data compatibility: 24/24 on the repaired isolated snapshot
  (23/23 pre-repair with two legacy ledger WARNs); real archive dry-runs
  (ChatGPT 600/597, DeepSeek 143/4302). Task 1 contract checks pass; 10/38
  non-ledger native-mirror source hashes are expected migration artifacts, and
  the 2/27 pre-repair ledger lags are corrected on `/tmp` copies.
- 5B functional regression: 15/15 on the repaired snapshot; write/update/versioning,
  stale-hash rejection, superseded exclusion, retrieval, source-hash refresh,
  and production-ledger isolation. 57/57 hermetic tests OK.
- 5C deployment readiness: rebuild from the validated commit, verify tarball
  contents/SHA-256, then clean install the packaged implementation; live
  dashboard process predates `plugin_api.py` and needs an operator restart
  (not performed).
- 5D documentation: this file, `DEVELOPMENT.md`, updated `HANDOVER.md`, root
  handover synchronization, and defect note.

Remaining blockers/limitations: dashboard restart (operator, deferred); dist
harness staleness (rebuild/revalidate before shipping); sync unimplemented;
x86_64/WSL2 untested; real-model evidence preserved, not re-benchmarked;
retrieval latency is high on the Pi.

## 9. Phase 6F.1 — automatic fact extraction checkpoint (2026-12-13)

**Status: isolated-validated; disabled by default. 6F.2 is implemented and
opt-in; see section 10 for its architecture and section 15 of HANDOVER.md for
the validation record.**

- `extraction.py` is a separate deterministic pipeline: user-authored text → normalized facts → durable `extraction_jobs` queue → single bounded worker → `merge_fact` into the vault. It never writes `state.db` and never stores raw transcripts; a missing message ID fails the job rather than recording a transcript.
- `ledger.py` owns queue/checkpoint/result state; `config.py` owns the default budget and disabled gate; `hooks.py` provides the `post_llm_call` enqueue boundary. The worker starts only when `automatic_extraction.enabled` is true.
- Recovery is restart-safe: checkpoints advance per session, jobs are keyed by message ID/content hash, and stale `running` jobs are reclaimed after a lease. Under resource pressure jobs are deferred, not permanently skipped.
- `merge.py` is committed and canonical; it is no longer an unwired helper.
  The 6F.1 worker calls `merge_fact`, which now shares the same entity
  resolution, and explicit `memory_write`/`memory_update` can opt in via
  `merge=True`.

## 10. Phase 6F.2 — entity-aware merge and opt-in enrichment (2026-12-13)

**Status: implemented and isolated-validated; 85/85 tests pass. Automatic
extraction remains disabled by default; explicit writes keep their original
contract unless `merge=True` is passed.**

**Entity resolution.** Entities are notes plus project rows. A single exact
title match (`score >= 1.0`) is decisive, so "Taurus" is not quarantined by
a similar "Taurus Jr". Partial matches require a margin of at least 0.25
between the best and second candidate and a best score of at least 0.7;
otherwise the result is ambiguous and callers receive up to five candidate
ids. Project rows whose normalized title matches an existing note are dropped
so the note remains the content authority.

**Enrichment and conflicts.** `enrich_note` parses an explicit `## Facts`
block (falling back to the extraction parser for prose), adds facts to the
existing note, and preserves unrelated facts, metadata and prose. `age` is
marked time-dependent: an older age is quarantined rather than silently
overwriting, while an explicit correction with the right hash updates it.
Sensitive facts are quarantined, never copied into the note or vault. Explicit
corrections may replace values; ambiguous contradictions are quarantined.

**Explicit-write contract.** `memory_write(..., merge=False)` and
`memory_update(..., merge=False)` preserve the existing behavior (a different
body for an existing id is refused). Opt-in `merge=True` enriches by title
when no id is supplied, enriches a supplied existing id, and returns candidate
ids when the entity is ambiguous. `memory_update(merge=True)` requires
`expected_hash` and a body; the tool-schema wrappers expose `merge`.

**Concurrency.** `vault.note_lock()` takes an exclusive `fcntl.flock` on
`.locks/<safe_id>.lock` around read-modify-write, so the extraction worker and
explicit writes cannot overwrite each other. A lost creation race falls back
to merging into the now-existing stable id; a stale `expected_hash` is
rejected before the write.

**Synchronization.** No duplicate structured memories are written; native
synchronization remains a separate concern.

## 11. Phase 6F.3 — persistent session archival and historical retrieval (2026-12-13)

**Status: implemented and isolated-validated (45/45); full regression 85/85 OK; production archival and automatic fallback remain disabled by default; commit pending.**

**Archive pipeline.** `archival.archive_session` opens Hermes `state.db` read-only, reconstructs a session's canonical message list (original user/assistant messages plus compression summaries), and renders two artifacts: a transcript containing original messages and a separate `*.summaries.md` sidecar containing only summaries. A per-session index card under `Sessions/Hermes/_index/` is the semantic entry point. New messages are appended by ID; a summary-only update appends to the sidecar; a backfill arriving after later messages rebuilds both files from canonical state, preventing a stale gap. Re-running unchanged content writes nothing (`changed: False`). Tool output is omitted by policy, while tool-call metadata is retained and arguments are redacted.

**Durable state.** All queue/checkpoint/index state is in the Memory Center `ledger.sqlite3`: `archive_jobs` carries session status, attempts, lease token/expiry, run-after, and last error; `archive_checkpoint` carries the high-water checkpoint; `archive_index` carries transcript/summary/card paths, hashes, counts and index status; `hermes_archive_fts`/`hermes_archive_fts_fts` carry original and summary messages for bounded retrieval. `scan_state_archives` reads only session/message metadata from read-only `state.db`; `archive_session` lazily reads bodies only when it has work. The worker leases jobs and reclaims stale leases, so a crash does not silently drop work.

**Index policy.** `indexer.py` excludes transcript files and summary sidecars from the normal vault scan while still indexing the generated `_index/*.md` cards. This keeps one conversation from being embedded twice and lets archive cards act as retrieval entry points.

**Historical retrieval.** `tools.history_search` supports explicit `include_transcripts` and returns structured memory plus original-message/transcript hits. `_history_fallback` in `hooks.py` is opt-in and only runs when structured results are missing or thin; it deduplicates by source, caps results/characters, and records lookup errors in the result counts instead of failing the turn. The automatic path remains disabled by default; `history_search.enabled` itself stays true for the explicit tool.

**Read-only/lease invariants.** `state.db` is opened read-only and its hash is unchanged by archival; the ledger is writable. Production defaults keep `session_archive.enabled: false`, both archive workers disabled, and `history_search.fallback.enabled: false`, so importing/configuring the plugin changes nothing on disk until an operator explicitly enables it.
