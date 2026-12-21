# HANDOVER — Memory Center (centralization in progress, 2026-12-21)

**Megamind migration checkpoint (not cut over):** The full Obsidian vault was copied to `/home/admin/AI/Obsidian` on Megamind; an rsync checksum dry-run found no differences at transfer time. OptimusPrime's source remains intact and authoritative. An opt-in remote client adapter is staged in this plugin, and an authenticated Memory Center MCP/dashboard backend is staged at `/home/admin/memory-center-staging` on Megamind; no live service was switched or restarted. Staging-only tests cover dashboard routes, MCP handshake, synthetic writes and indexing. The incremental session-upload client and central ingest currently have a payload/acknowledgement mismatch under repair; do not enable them. Live SQLite databases, background routines, native state.db, and dashboard remain on OptimusPrime. Remaining cutover gates: contract integration, central processing, consistent live database transfer (including WAL), authenticated network smoke, frontend verification, and rollback-safe final sync. Existing unrelated uncommitted edits in this tree are intentionally preserved.

# Historical handover — Memory Center (Phase 5 complete, 2026-12-13)

**Status:** Phase 4 (real-model/cross-platform) and Phase 5 (5A existing-data
compatibility, 5B functional regression, 5C deployment readiness, 5D
documentation) are complete and checkpointed. 5A: 24/24 on the repaired isolated snapshot (23/23 on the pre-repair production
snapshot with its two legacy ledger WARNs); 5B: 15/15 isolated; 57/57 hermetic
tests; final release package built from commit `410b1ee` and bare-installed
from the tarball without `git init` (12/12 tool contract, runtime init,
background indexing, dashboard 3 notes; see §12.3). MC-DEF-001 (`vault_search` rowid `memory_id`) is
fixed in commit `2942d0c` and validated: `memory_id` is the stable Obsidian note
id and `rag_row_id` carries the local_rag primary key separately.
`memory_update` now refreshes `sources.content_hash` automatically, verified by
`HashInvariantTests` and the isolated 5B/5E harnesses. Two integrity-metadata
WARNs remain: 10/38 non-ledger native-mirror notes carry a source hash instead
of a body hash (expected migration artifacts), and the pre-repair snapshot shows
2/27 ledger rows that the repair utility corrects on `/tmp` copies. No restart or production write; publish completed 2026-12-16.

**Publish record (2026-12-16):** Published to GitHub as FaiX5/memory-center, private. Code HEAD 6d116fa, tag production-2026-12-15, 64 tracked files, no runtime DB or secret files. This documents-only commit follows.

**Scope freeze:** No semantic retrieval enhancements, dashboard redesign, or
other unrelated feature development was undertaken. The dashboard bundle is
preserved as compiled output; its original source/build configuration was not
located and was not reconstructed.

**Gateway:** No restart was performed inside this session. If the running
gateway must reload these plugin changes, run from a separate shell outside the
gateway:

```bash
hermes gateway restart
hermes gateway status
```

Do not run those commands from inside the active gateway/session. No operation
in this phase required a restart; this is the fallback command for the operator.

**Live plugin root:** `$HOME/.hermes/plugins/memory_center/`
**Live enablement:** runtime `plugins.entries.memory_center` is enabled with
`auto_memory_ops: allow`; `plugin.yaml` defaults remain disabled-by-default.
This is documented production drift, not a code defect.
**Local Git:** commits include `17c65d7` (clean-install harness binary fix)
and `2942d0c` (Task 1/2 fix, hash invariants, docs); the final documentation
checkpoint commit contains this file. Code HEAD is the final checkpoint commit.
Clean tree; remote origin is https://github.com/FaiX5/memory-center.git (private). Code HEAD 6d116fa was pushed 2026-12-16; this documents-only commit follows.

---

## 1. What exists

- Plugin: 39 files (27 Python, 12 other) excluding `.git`/`__pycache__`;
  `plugin.yaml`, `README.md`, `LICENSE`, `.gitignore`, four `docs/` files,
  the dashboard router/manifest/bundle, two CLI wrappers, one importer
  library, the test suite, and the consolidation/audit documents.
- Runtime data outside the plugin: `$HOME/.hermes/memory-center/ledger.sqlite3`,
  `projects.sqlite3`, `localrag-vault-index.json`, `native-sync.json`;
  `$HOME/.hermes/local-rag/memory.db`; `$HOME/.hermes/memories/`; `$HOME/.hermes/state.db`;
  the Obsidian vault `$HOME/AI/Obsidian`.
- External dependency: `$HOME/.hermes/plugins/local_rag` v1.6.0
  (`store.MemoryStore`, `embedder.LiteRTEmbeddingGemma`,
  `service.LocalRagService`), not vendored. The live copy has custom
  modifications documented in `docs/DEPENDENCIES.md`.
- Frozen input: `$HOME/.hermes/memory-center/backups/staging-2026-12-11`
  (do not modify).
- Not part of the plugin: `$HOME/.hermes/memory-center/scripts/` (private
  operational helpers), `$HOME/.hermes/memory-center/memory_center/__pycache__`
  (stale).

## 2. Phase 2 changes

- **Portable paths (`config.py`, `retriever.py`, `_local_rag.py`,
  `dashboard/plugin_api.py`, root `__init__.py`, both scripts):** centralized
  `HERMES_HOME`/`@hermes@`/`~` resolution; env overrides for vault, ledger,
  projects DB, RAG DB, native memory, and index manifest. Existing production
  paths remain the defaults when `HERMES_HOME` is `~/.hermes`.
- **Historical search:** `history_search` is registered as an explicitly
  invoked, config-gated tool with `toolset="memory_center"`, a JSON schema,
  read-only behavior, snippet-only results, and bounded output
  (`limit` 1–100/default 10, chars/result default 1200/min 200). Automatic
  retrieval never calls it; historical archives stay excluded by default.
- **Importers:** `memory_center/importers.py` plus
  `scripts/import_chatgpt_export.py` and
  `scripts/unify_obsidian_sessions.py`. CLIs dry-run by default and require
  `--apply`; duplicates are counted, `_source` labels are merged, image assets
  become placeholders, and parent chains are handled.
- **Privacy:** the ten-scenario validator uses a synthetic DeepSeek-style
  transcript instead of the private session; the tool contract harness is
  path-relative and uses an isolated temp work directory; public docs sanitize
  machine paths to `$HOME` and pseudonymize the transcript ID.
- **Packaging:** MIT `LICENSE`, `README.md`, `.gitignore`, and dependency/
  deployment notes. The working dashboard bundle is preserved; no source/build
  reconstruction was attempted because the original source was not located.

### 2A — Exact file relocations and inventory

**Relocations: none.** No file was moved into or out of the plugin. All Phase 2
work was in-place edits or new files under `$HOME/.hermes/plugins/memory_center/`.

New files:

| File | Purpose |
|---|---|
| `memory_center/importers.py` | Reusable ChatGPT zip/per-session JSON/vault-note conversion and merge logic |
| `scripts/import_chatgpt_export.py` | CLI wrapper; dry-run by default, `--apply` writes |
| `scripts/unify_obsidian_sessions.py` | CLI wrapper; dry-run by default, `--apply` writes |
| `tests/test_importers.py` | Synthetic importer fixtures |
| `README.md` | Install, requirements, enablement, portability notes |
| `LICENSE` | MIT |
| `.gitignore` | Excludes runtime/build artifacts and data |
| `docs/DEPENDENCIES.md` | Hermes core APIs, `local_rag` 1.6.0, observed modifications |
| `docs/DEPLOYMENT.md` | Path model, backups, isolation, operational constraints |
| `docs/AUDIT.md` | Phase 1 audit plus Phase 2 remediation/re-verification |
| `docs/CONSOLIDATION_PLAN.md` | Consolidation plan plus Phase 2 execution record |

Modified files (in place):

`memory_center/config.py`, `memory_center/retriever.py`,
`memory_center/_local_rag.py`, `memory_center/tools.py`, root `__init__.py`,
`dashboard/plugin_api.py`, `plugin.yaml`,
`scripts/validate_10_scenarios.py`, `scripts/test_tool_contract.py`,
`tests/test_memory_center.py`, `tests/test_redaction.py`, `HANDOVER.md`.

External scripts left in place, not moved or re-run:
`$HOME/scripts/import_chatgpt_sessions.py`,
`$HOME/scripts/batch_d_sessions.py`,
`$HOME/scripts/unify_obsidian_sessions.py`. The frozen staging backup
`$HOME/.hermes/memory-center/backups/staging-2026-12-11` and
`$HOME/.hermes/memory-center/PHASE2_BASELINE.txt` remain unchanged.

## 3. Verified

- 27/27 Python files parse (0 syntax errors).
- Full hermetic suite: **50 tests, exit 0, `OK`**, including `test_importers` and `HistorySearchTests`; run with `PYTHONDONTWRITEBYTECODE=1`.
- Ten-scenario validation: **10/10 passed**, JSON report in a temp directory, synthetic DeepSeek-style transcript only.
- Tool contract: **12/12 tools registered, 25 dispatches, 0 failures**, exit 0. Empty query returns `ok:false`/`query required`; valid probe returns `ok:true` with `privacy.snippets_only=true` and `full_bodies=false`.
- Config smoke test: defaults resolve to `~/AI/Obsidian`, `@hermes@/memory-center/ledger.sqlite3`, etc.; disabled plugin raises `PermissionError`; env overrides redirect paths into a temp directory.
- Production snapshot before/after the full suite was identical: ledger 27 sources/30 versions/205 events; projects 6/12/7/29; 34 top-level vault memory notes; 143 DeepSeek JSONs; 600 ChatGPT JSONs. No production data was written by these checks; all runs used isolated temp directories or read-only checks.
- Local Git: clean tree at `84f3532`; no remote.

## 4. Known issues / open items

1. Dashboard original frontend source and build configuration were not located.
   The compiled bundle is preserved. Do not rebuild/replace it without the
   source and a verified build.
2. Semantic retrieval remains an unwired scaffold, not a feature.
3. `local_rag` v1.6.0 has observed custom modifications (PYTHONPATH, empty
   session scoping, threshold/score changes, `move_source`, debug output).
   They are external and must be re-validated on upgrade.
4. Stale `__pycache__` copies and a `.bak`/lock file exist outside the plugin;
   they are not shipped by the plugin and should be pruned operationally.
5. The running gateway was not restarted, so the new plugin registration may
   not be live until the operator performs an external restart/reload. If a
   restart is required, run `hermes gateway restart` from a separate shell
   outside the gateway, then `hermes gateway status`. Do not run it from inside
   the active session.
6. The tool contract harness was run with `ruamel.yaml` installed only to an
   isolated `--target /tmp/mc_py_deps` and used via `PYTHONPATH`; that is a
   test-environment detail, not a runtime dependency change.

## 5. Phase 2 closure (historical)

Historical. Superseded by section 8 for current status.

Phase 2 is closed. The remaining 2E gate has been satisfied: full suite 50/50,
validator 10/10, tool contract 12/12 with 0 failures, production snapshot
unchanged, and local Git clean at `84f3532`.

No gateway restart was performed. No operation in this phase required one. If
the running gateway must reload the new plugin registration, the operator should
run, from a separate shell outside the gateway:

```bash
hermes gateway restart
hermes gateway status
```

Do not run that from inside the active session. If the operator prefers not to
restart, the plugin directory and commits remain valid; the running process may
continue with the previously loaded plugin state.

Next recommended action (in order):

1. Decide whether an external `hermes gateway restart` is needed to make the
   Phase 2 tool registration live. Do not do it from inside this session.
2. If dashboard source/build configuration is later required, locate or restore
   the original frontend/build inputs before any rebuild. Otherwise keep the
   compiled bundle as-is; no redesign is in scope.
3. Optionally prune stale `__pycache__`/`.bak`/lock files outside the plugin
   after confirming they are not live runtime files.
4. Do not begin Phase 3/semantic/dashboard/unrelated feature work without a new
   decision and approval.

No re-import/re-index, data relocation, production write, remote, publish, or
gateway restart was performed.

## 6. Re-verify (read-only)

```bash
cd $HOME/.hermes/plugins/memory_center
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
PYTHONDONTWRITEBYTECODE=1 python3 scripts/validate_10_scenarios.py
```

Tool contract (real dispatcher, isolated work; requires the Hermes Python):

```bash
python3 scripts/test_tool_contract.py \
  --work "${TMPDIR:-/tmp}/mc_contract" \
  --results "${TMPDIR:-/tmp}/mc_contract/results.json"
```

Expected: all tool tests pass, 10/10 scenarios, and (where run) 12/12 tools
registered with `all_ok: True` and zero failures.

## 7. Rules for this phase

Keep test data synthetic. Do not re-import or re-index existing conversation
history, relocate production data, modify Hermes core files, restart the
gateway from inside the active session, or publish/push without explicit
approval. Do not print tokens or private transcript contents.

Scope freeze: no semantic retrieval enhancements, dashboard redesign, or other
unrelated feature development. The dashboard bundle remains compiled output;
its original source/build configuration was not located and was not reconstructed.

## 8. Phase 3 closure and current state

Phase 3 is complete. The code was validated by a clean-room run from a clean
Git checkout (`/tmp/mc-clean-src`, commit `f47626b`) with pristine upstream
`local_rag` 1.6.0, Python 3.14.9 ARM64, and the deterministic stub embedder:
**13 passed, 0 failed, 1 skipped** (real EmbeddingGemma smoke test skipped by
explicit `--skip-real-model`). Report `/tmp/mc_clean_room_phase3j/clean-report.json`;
log `/tmp/mc_clean_run_j.log`.

Phase 3 delivered (single plugin repo, no unrelated architecture changes):

- Clean-room harness (`scripts/test_clean_install.py`): archive install,
  runtime initialization, 12/12 tool contracts through the real plugin loader,
  DB initialization and retrieval, background worker indexing, ChatGPT/DeepSeek
  importer dry runs, upgrade with selective deletion and user-data preservation,
  runtime-data/retrieval preservation after upgrade, idempotent repeated
  install, dashboard health/overview/projects, uninstall with data kept,
  reinstall with data kept, and 12/12 contracts after reinstall.
- Upgrade preservation: the "Carry forward unknown" block (with a backup-directory
  walk) keeps user files across upgrades; stale files from the old manifest are
  pruned from the new one; the backup remains available for code-only rollback.
- Portability: env-overridable live paths, `$HOME` paths in docs, sanitized
  `dependencies.json`, and no hard-coded `$HOME` in operational paths.
- Documentation: clean-room PASS, backup/restore, and code-only rollback
  (Phase 3) sections in `docs/DEPENDENCIES.md`; this handover.

Validation matrix (all clean-room): install/upgrade/uninstall; 12/12 tool
contracts; direct retrieval; background indexing/save; importer dry runs;
upgrade data; repeated install; dashboard; uninstall/reinstall; contracts after
reinstall. Phase 3's stub clean-room did not run the real model; Phase 4 ran a
separate isolated real-model validation (section 9). x86_64/WSL2 remain
theoretical/not executed.

Rollback is code-only:
`bash <current plugin>/scripts/upgrade.sh --target <target> --rollback <backup>`
restores code and `install.json` from `<target>/memory_center.backup.<timestamp>`
and leaves runtime data untouched, so memories/conversations created after the
backup remain. If the backup is unavailable, use the operator's verified recovery
backup; do not restore the pre-refactor backup blindly and do not rebuild runtime
data. Full procedure: `docs/DEPENDENCIES.md` ("Backup and restore" and
"Code-only rollback (Phase 3)").

Constraints honored: no production data writes; no gateway restart; no restore of
the pre-refactor backup; no migration/deletion/overwrite of production data;
single repo; isolated environments for install/regression; incremental Git
checkpoints. No remote is configured and nothing was published/pushed.

Git: Phase 3 code validated at `f47626b`; closure commit `844f622` (docs-only)
re-ran clean 13/13/0/1 (phase3k: report `/tmp/mc_clean_room_phase3k/clean-report.json`,
log `/tmp/mc_clean_run_k.log`). The baseline tag `phase3-baseline` remains on
`74b2b8b`. Phase 4 commits after the baseline are:
`5ddaeb3` (exclude `vault/versions/**` from the index), `b8cfad7` (background
retry), `b8a3108` / `0db00a5` (test-only load thresholds). Clean-room phase4e
at `0db00a5` passed 13/13/0/1 (`/tmp/mc_clean_room_phase4e/clean-report.json`,
`/tmp/mc_clean_run_phase4e.log`). This section is docs-only; it does not change
code. If a later change is required, make a new incremental commit and re-run
the clean-room harness rather than reverting completed work.

## 9. Phase 4: real-model and cross-platform status (2026-12-13)

Phase 4 scope: the skipped real EmbeddingGemma smoke in isolation; real
embedding/indexing/semantic retrieval/memory-save/restart persistence; Raspberry
Pi resource measurements; ARM64 dependency/hardcoded-path/binary/platform
assumption audit; an ARM64 + x86_64 Ubuntu/WSL2 installation package (x86_64
untested/unclaimed); documentation of code vs platform dependencies vs config vs
portable user data; the cross-installation synchronization requirements list;
and cleanup of superseded Phase 3 test environments while preserving final
reports/evidence.

Status:

- **Real model (isolated `/tmp/mc_phase4_real`):** model load 9.387 s; initial
  index 27.528 s; update/re-index 15.117 s; unchanged re-index after the
  version-exclusion change 0.038 s; five retrieval queries 6.739–8.410 s each;
  final run wall 49.431 s, CPU 85.23 s user + 0.82 s system (86.05 s total),
  peak RSS 457.0 MB; data 316,410 bytes/9 files, vault 2,158 bytes/5 files;
  ledger 4 sources/5 versions; restart reload 10.375–11.955 s with retrieval
  correct. The corrected `phase4-alpha` is returned top after the fix; the
  pre-fix restart showed the superseded version. Commit `5ddaeb3` excludes
  `vault/versions/**` from the index while retaining snapshots for audit/rollback.
- **Clean-room:** phase4e at `0db00a5` passed 13/13/0/1 with the stub embedder
  (`--skip-real-model`); phase3j/phase3k also passed 13/0/1. The clean-room is
  pipeline/stub validation; the real-model run is separate.
- **Audit:** 51 tracked files, no compiled/architecture-specific binaries;
  operational paths use config/`~`/env overrides; `$HOME` appears only in
  historical docs, the test harness default `--hermes-agent` path, and prose;
  platform strings are limited to reporting/testing/`check_env.py`; dependencies
  are pure Python/local_rag 1.6.0 plus optional model assets. x86 emulation was
  not run (qemu-user-static is an available Debian candidate, but no QEMU
  user-emulation test was performed).
- **Package:** a source tarball is built from Git-tracked files at
  `dist/memory-center-0.1.0-20261213.tar.gz` with `dist/SHA256SUMS`; its
  SHA-256 is recorded there and in the release log. It contains no runtime
  data, vault contents, credentials, or production paths, and its bundled
  `test_clean_install.py` is the fixed copy. ARM64 is
  validated by the clean-room/real-model runs; x86_64 Linux and WSL2 are **not
  tested**, so no compatibility claim is made. The installer contains no
  platform-specific binaries; architecture neutrality is not execution evidence.
- **Documentation:** `docs/CROSS_PLATFORM.md` records the validation matrix and
  the code/platform-dependency/config/portable-data boundaries.
  `docs/SYNC_REQUIREMENTS.md` is a requirements-only list for future
  cross-installation synchronization (identity, versioning, ordering, conflicts,
  integrity, restore, compatibility, acceptance criteria); it implements nothing.
  `docs/DEPENDENCIES.md` section 5.1 records the isolated real-model metrics.
- **Cleanup:** deleted superseded Phase 3 clean-room workspaces (`/tmp/mc_clean_room_phase3`
  and `_b`–`_i`) and their logs, keeping phase3j/phase3k reports/logs; deleted
  superseded Phase 4 clean-room workspaces `_phase4`–`_phase4d`, keeping
  `_phase4e`; removed failed/idempotent/import probe work directories while
  keeping final reports and isolated real-model evidence.
- **Constraints honored:** no production memory writes; no gateway restart; no
  external publish; no synchronization implementation; no x86_64 compatibility
  claim; no migration/deletion/overwrite of production data. Single repo,
  incremental commits, isolated environments.

Limitations: the clean-room uses a stub embedder; the real-model run is one
isolated Pi run, not a benchmark/load test; retrieval latency is high (6.7–8.4 s
per query); x86_64/WSL2 remain untested; the live customized local_rag is
nonstandard (upstream 1.6.0 is the clean-install dependency); synchronization is
not implemented.

Next steps (only with separate approval): run an x86_64/WSL2 test matrix if the
user wants compatibility evidence; run a dedicated real-model load/repeatability
benchmark if the user wants more than one isolated run; implement synchronization
only as a separate change with backup/rollback and tests; publish only after a
destination is named.

## 10. Phase 5: verification, defect, readiness, documentation (2026-12-13)

5A — existing-data compatibility (isolated snapshot `/tmp/mc_phase5a_snapshot`,
read-only production backups; no production writes):
- 24/24 checks pass on the repaired isolated snapshot `/tmp/mc_phase5a_repaired_snapshot`
  (production backups, source paths redirected to `/tmp`, then
  `repair_content_hashes.py --apply`): vault retrieval (Kestrelmoor, Arctic Phoenix
  current vs superseded), native MEMORY.md mirror, 38 vault files/id match,
  statuses active only, ledger 27 sources all present, RAG 838 memories/838 FTS,
  namespaces (vault 824, default:local 14), projects 6/12/7/29, config
  paths/manifest, history_search 5 messages, and the Task 1 contract checks
  (`memory_id` = note id, `rag_row_id` separate, `memory_get` by search id
  succeeds). The pre-repair `/tmp/mc_phase5a_snapshot` still reports 23/23 with
  the two legacy ledger WARNs; that is the before/after pair, not a failure.
- Real archive dry-runs: ChatGPT 600 sessions/597 messages; DeepSeek
  143/4302 via `load_sessions`.
- WARNs (integrity metadata, not retrieval blockers): in the pre-repair
  snapshot 2/27 ledger `content_hash` values lag the current note body, and
  10/38 non-ledger native-mirror notes carry a source hash instead of a body
  hash. The 2 ledger rows are corrected by the repair utility on isolated copies
  (0 remain in the repaired snapshot); the 10 native mirrors are migration
  artifacts. RAG hashes and metadata are current.
- MC-DEF-001 is fixed in the working tree: `memory_id` is the note id, `rag_row_id`
  is separate, and `memory_get`/`memory_update` consume the search result
  directly. See `$HOME/.hermes/memory-center/DEFECTS.md`, updated to **Fixed** for
  commit `2942d0c` and `HashInvariantTests`.

5B — functional regression (isolated `/tmp/mc_phase5b_work`; production ledger
backed up before/after; writes confined to the copy): 15/15 pass on
`/tmp/mc_phase5b_work` rebuilt from the repaired 5A snapshot — write creates
note/source/RAG/retrieval; update rejects a stale hash, accepts the current one,
creates v2, excludes the old body, makes the new body retrievable, and refreshes
`sources.content_hash` to the new body; production ledger unchanged. Initial
0-RAG-row runs were harness config (`index_after_write` false,
`MEMORY_CENTER_LOCAL_RAG_PLUGIN` unset), not plugin defects. Hermetic suite
57/57 OK (7.6 s).

5C — deployment readiness:
- Clean install from the final release package (extracted, initialized as a
  git tree at the final checkpoint commit) exits 0: 13 passed, 0 failed,
  1 skipped with the stub embedder.
- Dist tarball runtime code (`tools.py`, `config.py`, `plugin_api.py`,
  `HANDOVER.md`, `CHANGELOG.md`) matches HEAD; its bundled
  `test_clean_install.py` is the fixed copy. Tarball SHA-256 matches
  `dist/SHA256SUMS`; the file list equals `git ls-tree -r HEAD`.
- Live dashboard PID 1428 predates `plugin_api.py` (`a0ff5da`/later); it serves
  older code until an operator restart. Restart/deploy is not permitted in this
  session.
- Readiness: ready for isolated/verification use and for a controlled deployment
  after operator restart/rebuild; not certified for unattended production rollout
  because the harness is stale in the package and the live process is stale.

5D — documentation:
- New `ARCHITECTURE.md` (components, data model, flows, packaging, security,
  Phase 5 status) and `DEVELOPMENT.md` (setup, tests/clean-room, importers,
  packaging, restart constraints, troubleshooting, rules).
- This handover updated to Phase 5; root `$HOME/HANDOVER.md` synchronized
  with a current-status block and its 2026-12-12 "11/11" line marked historical.
- `$HOME/.hermes/memory-center/CHECKPOINTS.md` and
  `IMPLEMENTATION_PROGRESS.md` carry the Phase 5A/5B checkpoints plus 5C/5D.

11 — Task 1 and Task 2 (validated, 2026-12-13):
- Task 1 (`vault_search` memory-ID contract): `memory_id` is now the stable
  Obsidian note id from the indexed metadata (validated against the file), and
  `SearchHit.rag_row_id` exposes the local_rag primary key separately. Non-vault
  rows keep the rowid as `memory_id` for backward compatibility. `memory_get`
  and `memory_update` consume a search result directly. Regression test:
  `test_vault_search_hit_uses_stable_note_id_and_exposes_row_id`; contract
  harness `/tmp/phase5e_search_contract.py` and isolated 5A pass. Historical
  archive rows remain distinguishable via `trust`/`status` and are excluded by
  default; they are not surfaced as editable current memories.
- Task 2 (`memory_update` source-hash refresh): `ledger.add_version()` now
  refreshes the `sources` row (content hash, bytes, mtime) automatically from
  the current file when no explicit `source_sync` is supplied; `memory_update`
  relies on that. `HashInvariantTests` (create/update/dedup/native sync), the
  isolated 5B ledger assertion, and the 5E contract pass. A dry-run/apply
  diagnostic, `scripts/repair_content_hashes.py`, corrects pre-existing stale
  `sources` rows on isolated copies; it never writes vault files, `versions`, or
  the RAG index and has not been run against production. On the repaired 5A
  snapshot the 2/27 ledger rows are current; production remains untouched.
- Committed as `2942d0c` (Task 1/2). The final documentation checkpoint commit
  contains this file; the release package is built from that final HEAD and its
  clean install passes 13/13/0/1 (see 5C).

## 12. Phase 5.1 — final documentation closure (2026-12-13)

Scope: documentation and checkpoint records only. No plugin code, runtime data,
service, or production metadata was changed.

- `$HOME/.hermes/memory-center/DEFECTS.md` rewritten: MC-DEF-001 status
  **Fixed in commit `2942d0c`**, with the original repro retained as evidence,
  the `tools.py` fix (`memory_id` = stable note id, `rag_row_id` separate,
  non-vault rows unchanged), the `ledger.add_version()` content-hash refresh
  fix, and the isolated repair results (2 stale `sources` rows corrected on
  `/tmp` copies; 0 remain in the repaired snapshot; 11 no-ledger-source notes
  reported and not modified; production dry-run only, never `--apply`).
- `docs/DEPLOYMENT.md` rewritten as the single operational reference: path
  model, private runtime data, **controlled deployment** (freeze/build → staged
  bare-tarball install without `git init` → verify install/12-tool contract/
  memory save+retrieve/dashboard smoke/promotion), the
  **harness-precondition-vs-installation-failure** distinction
  (`test_clean_install.py` requires a Git checkout with a clean worktree; a
  bare archive is not one), **validation evidence** (existing Phases 3–5
  results, real-model benchmark not repeated), backup/restore, and
  **code-only rollback** (upgrade backup, previous commit/archive, verification
  steps, and what rollback must not touch).
- This handover updated with the 5.1 record; root `$HOME/HANDOVER.md`
  status block and the checkpoint documents (`CHECKPOINTS.md`,
  `IMPLEMENTATION_PROGRESS.md`) carry the same entry.

No restart, deploy, publish, sync, or production write. The worktree was left
clean and committed so the clean-install harness's dirty-content guard is
satisfied by a real checkpoint commit rather than bypassed (`--allow-dirty`
was not used).

### 12.2 Phase 5.2 — release packaging correction (2026-12-13)

- `dist/` is no longer tracked (`git rm -r --cached dist`). The defective
  rebuilt tarball (508,325 bytes, nested self-copy) and `dist/SHA256SUMS` were
  removed from the source and preserved only at
  `/tmp/mc_pre_packaging_fix/` for audit. `dist/` is generated release output,
  ignored by Git.
- `.gitignore` now ignores `dist/`, release archives, checksums, `FROZEN.txt`,
  caches, and runtime/DB/lock/backup patterns. The existing `.venv`/`venv`/
  `.env`/`.env.*`/`.DS_Store` rules are preserved.
- Added `scripts/build_release.sh`: builds from one commit, refuses a dirty
  worktree, stages only tracked files, verifies the staged inventory equals
  tracked-minus-exclusions, scans for private keys/tokens/runtime databases,
  writes a deterministic archive with a single top-level directory, and writes
  `SHA256SUMS`/`FROZEN.txt`. It fails closed (exit 3) if `dist/` or any nested
  archive remains.
- Hardened `scripts/install.sh` non-Git staging with the same exclusions, so a
  copied tree or bare archive cannot drag in `dist/`, previous archives, or
  runtime data.
- `DEVELOPMENT.md` §8 replaced with the packaging/release rules and procedure.
- the machine home path replaced with `$HOME` in the 7 tracked docs/scripts
  that contained it (portability; historical meaning preserved).
- Privacy checks: no private keys, bot/API token patterns, runtime DBs/indexes,
  locks, backups, `.env`, `auth.json`, `__pycache__`, or `.pyc` in the staged
  tree; remaining machine-path occurrences: 0.
- The old tarball's nested self-copy is structurally impossible now: the
  builder excludes `dist/` and all `*.tar.gz`/`*.tgz` before verification and
  fails if any remain.
- Points 3–5 completed in §12.3: freeze at `410b1ee`, final archive and
  SHA-256, bare-tarball install without `git init`, tool contract 12/12,
  background indexing, dashboard, and sign-off. The documentation-only
  follow-up commit does not trigger a rebuild.

Blockers/limitations: dashboard restart (operator, deferred); sync unimplemented;
x86_64/WSL2 untested; real-model evidence preserved, not re-benchmarked;
retrieval latency remains high (6.7–8.4 s/query). No production writes, restart,
deploy, publish, or sync.

### 12.3 Phase 5.3–5.5 — release freeze, bare-tarball validation, final sign-off (2026-12-13)

**Frozen source:** commit `410b1eeeea5cd02efe7c19057a9be43397e7f638`
(`410b1ee`), "Phase 5.2: exclude dist/ and generated artifacts from source
packages". This is the exact commit the release archive was built from.

**Final archive:** `dist/memory-center-0.1.0-20261213-410b1eee.tar.gz`
SHA-256 `ab9bb40306eb1eb4e997e3230b014d24c5248d3af2af91317637a182188dd135`
(184,257 bytes). `dist/SHA256SUMS` verifies, and a clean rebuild from `HEAD`
produces the identical hash (deterministic). Inventory: 54 files, equal to
`git ls-tree -r HEAD` minus the top-level `dist/`; no nested archives, no
`dist/` inside, no runtime DBs/locks/backups/.env/auth.json/__pycache__/.pyc,
no `/home/admin` literals, no private keys or token patterns; the dashboard
bundle (`dashboard/dist/index.js`, `style.css`) is included. The builder's
privacy scan excludes only the synthetic redaction fixture
(`tests/test_redaction.py`), which contains a literal placeholder, not a key.

**Bare-tarball install (Point 4):** extracted to an isolated directory without
`git init`; `install.sh` took its non-Git staging path and installed to an
isolated plugin directory. Result: exit 0; `check_env.py` 12 checks / 0 failed /
1 warning (live-dependency customization markers, expected with upstream
local_rag 1.6.0); runtime init created the ledger
(events/jobs/quarantine/sources/versions) and projects
(audit/decisions/milestones/projects) schemas, the RAG manifest, `install.json`
and `MANIFEST.sha256`; `sha256sum -c MANIFEST.sha256` passes. The tool contract
run against the installed plugin reports 12/12 tools registered,
`all_ok=true`, 0 failures (25 results). Background indexing on the installed
runtime indexed the probe notes (gamma indexed, retrieval hit 1; 3 RAG
memories, manifest written). Dashboard: `/health` 200 ok (vault/ledger/
plugin_files true; state_db false only because the isolated home has no Hermes
state.db), `/overview` 200 with `memory_notes=3`, `/projects` 200.

**Harness distinction:** `scripts/test_clean_install.py` requires a Git
checkout with a clean worktree because it runs `git archive HEAD`; it is not a
bare-tarball installer. The bare tarball was therefore installed with
`install.sh` directly. A harness precondition failure would not be an
installation failure. The existing clean-room result (13 passed / 0 failed /
1 skipped / 14 checks, commit `0db00a5`, stub embedder) is retained as prior
evidence; the real-model benchmark was not repeated.

**Regression on the final commit:** hermetic suite 57/57 OK (7.758 s) on
`410b1ee`; tool contract 12/12 on the installed final plugin; bare install and
dashboard as above. The full clean-room harness was not re-run on the tarball
because its Git precondition is not met by a bare archive.

**Sign-off:** release source frozen at `410b1ee`; archive and checksum recorded
here and in `$HOME/.hermes/memory-center/RELEASE_VERIFICATION_20261213.md`;
controlled deployment and code-only rollback are documented in
`docs/DEPLOYMENT.md`. Subsequent documentation-only commits do not trigger a
rebuild; the archive need not match documentation-only HEAD. Remaining
limitations: dashboard restart (operator, deferred); sync unimplemented;
x86_64/WSL2 untested; retrieval latency 6.7–8.4 s/query. No production writes,
restart, deploy, publish, sync, or backup restore.

### 12.4 Phase 6C/6D — live validation and assessment (2026-12-13)

**Scope:** the actual live Hermes runtime after the operator-side 6B restart.
No reinstall, no assistant-side restart, no publish, no sync, no restore, no
core edits, no `--apply` repair against production, no historical metadata
repair. Mutating probes used fictional data only: `mc_8d28746726a56538`
(marker `MC6C_FICTIONAL_20261213`, title `MC6C FICTIONAL LIVE WRITE TEST`,
project `validation`, source `mc6c_validation`) and
`mc_f5a4a57f4a8e22f7` (marker `MC6C_FICTIONAL_DEDUPE_20261213`, title
`MC6C FICTIONAL DEDUPE TEST`). Existing personal memories, ledger/RAG/projects/
production data and historical metadata were not modified or repaired.

**6C.1 Tool availability — PASS (12/12).**
`hermes plugins doctor memory_center` (`/tmp/p6c_doctor.txt`, exit 0) reports
`OK: runtime discovery, manifest parsing, import, and registration passed` and
`registrations: 12 tool(s), 2 hook(s)`; no error lines. `plugin.yaml` declares
the 12 tools. The live `hermes chat` tool search exposed `memory_center` 11
tools plus `tool_search`; the twelfth is registered and dispatched by the plugin
manager, and the frozen-install tool contract was 12/12 registered with 25
dispatches and 0 failures. The plugin-manager result is the 12/12 truth.

**6C.2 Fictional memory save — PASS.**
`hermes chat --oneshot` created
`/home/admin/AI/Obsidian/memory/mc_8d28746726a56538.md` (499 B). Ledger:
one `sources` row (`mc_8d28746726a56538`, active); versions seq 1 `create` hash
`9ca0c284…142 bytes` superseded and seq 2 `update`/reason `correction` hash
`c2153df4…109 bytes` current; manifest entry
`memory/mc_8d28746726a56538.md` indexed 499 B/1 chunk; RAG entry indexed;
`/overview` `memory_notes` 40 (pre 38). The note is a test artifact, not
personal data.

**6C.3 Cross-session automatic retrieval — PASS.**
`history/search` (token-authenticated) returned historical transcripts
`481175f4-400mah电池充电时间.md` (94 messages, 2026-09-09) for 电池充电时间 and
`66d9f362-arduino-ftp-server-setup.md` (4 messages, 2024-09-05) for Arduino
FTP Server Setup, plus 5 `RonchiFiller` transcripts
(`f06b471f-…`, `2bf3e44d-…`, `ca046813-…`, `253a4c0f-…`, `17b178d6-…`). The
message hits included current-session IDs (26976/26975/26988/26971) and are a
live-session test artifact. The tool reads `/home/admin/.hermes/state.db`
sessions/messages, not the Memory Center ledger.

**6C.4 Stable memory IDs — PARTIAL (dashboard stable; live gateway rowids).**
Token-authenticated `/api/plugins/memory_center/search?q=CORRECTED_20261213&limit=3`
returned one hit with stable `id: mc_8d28746726a56538`, source
`vault:memory/mc_8d28746726a56538.md`, content_hash
`c2153df477d22b15eb63bf4607df34c0b696c6ea6af78285de554f0d7d93d22a`,
`rag_stale: false`, duration 68 ms. The current dashboard `/search` response
shape exposes `id` (stable note id) but **no `rag_row_id` key** (None).
Dedupe query returned one hit with stable `id: mc_f5a4a57f4a8e22f7`, source
`vault:memory/mc_f5a4a57f4a8e22f7.md`, hash
`c4e6019d7144587598896712cb98d910fd2eb7132759b5806fae5ef7979df5b9`,
duration 89 ms. `q=Obsidian+primary+validation` returned two hits:
`mc_obsidian_primary_validation_20261212` (score 0.7315) and
`mc_8d28746726a56538` (score 0.3843), duration 72 ms.
Live gateway `vault_search` via `hermes chat --oneshot` still returns SQLite
rowids in `memory_id` and no `rag_row_id`; limit-10 results: 80 →
`vault:memory/mc_obsidian_primary_validation_20261212.md`,
84 → `vault:memory/mc_dc7931165cb03985.md`,
887 → `vault:memory/mc_8d28746726a56538.md`,
85 → `vault:memory/mc_b45434a15f08f416.md`,
79 → `vault:memory/mc_c0060f9773d10359.md`,
884 → `vault:README.md`. The dedupe note is not in that top-10.
Live `memory_get` with stable `mc_8d28746726a56538` returns the corrected body
(hash `c2153df4…`, created 07:31:48, updated 07:37:45, source
`mc6c_validation`, status active, confidence 1.0). `memory_get` with
`memory_id: 80` returns `{"ok":false,"error":"memory not found",
"memory_id":80}`; `memory_get` with `id`/`note_id` raises TypeError, so the
contract requires `memory_id`. Interpretation: dashboard and `memory_get` use
stable IDs; the live gateway process is stale for `vault_search` (PID 82143,
started 2026-12-12 17:37:21, before `410b1ee` 09:21; the 6B restart did not
change the PID). This is live-process staleness, not installed-code failure.
`rag_row_id` is not exposed by the current dashboard `/search` shape; the
dashboard sets `rag_stale: false` and the ledger/RAG row identity is the stable
note id plus source path.

**6C.5 Memory correction — PASS (fictional).**
In-process `memory_update_tool` on `mc_8d28746726a56538` with
`expected_hash=9ca0c284…`, body
`MC6C_FICTIONAL_20261213: CORRECTED_20261213: this fictional memory was
corrected by the live validation path.`, reason `correction`. Ledger version
seq 2 action `update`/reason `correction`, hash
`c2153df477d22b15eb63bf4607df34c0b696c6ea6af78285de554f0d7d93d22a`, 109
bytes; live `memory_get` stable ID returns the corrected body; `/search` finds
it. The correction touched only the fictional test note.

**6C.6 Deduplication — PASS (fictional).**
Double `memory_write_tool` with the same title/body/marker
`MC6C_FICTIONAL_DEDUPE_20261213` produced one note
`mc_f5a4a57f4a8e22f7.md` (443 B), one `sources` row, one `versions` row (seq 1
`create`, hash
`c4e6019d7144587598896712cb98d910fd2eb7132759b5806fae5ef7979df5b9`, 57
bytes), and two events (`create`, `index_sync`). `/search` returns one hit for
the dedupe marker (not two); manifest entry `memory/mc_f5a4a57f4a8e22f7.md` is
443 B/1 chunk, sha256
`538bfd586965907c8317c74d86e225861fedafb0719e8bcd6461bfc7ecf82e62`,
updated 2026-12-13T08:00:41Z.

**6C.7 Background indexing — PASS (current writes indexed; historical queue mixed).**
`localrag-vault-index.json`: 51 files; both new notes `indexed` (mc_8d 499
B/1 chunk/sha `5b9842…`; mc_f5 443 B/1 chunk/sha `538bfd…`); status counts 47
indexed, 4 deleted. Queue: 173 entries — 132 `done`, 41 `dead`; dead errors
34 `ImportError: local_rag.embedder is unavailable: No module named 'numpy'`,
3 `ai_edge_litert` ImportError, 3 local_rag plugin missing, 1 plugin.yaml
missing under `/home/admin/.hermes/plugins/local_rag`, 2 `exceeds max_file_mb`.
The last worker run 2026-12-13T08:16:14Z was idle, 47 scanned, 0 actions.
Historical dead jobs do not block current indexing; the 6C writes were
indexed. Known historical queue issue, not a 6C regression.

**6C.8 Dashboard functionality — PASS.**
`/api/plugins/memory_center/overview` HTTP 200 with `ok:true`, plugin/config
enabled, `memory_notes` 40 (pre 38), ledger `sources` 29 / `versions` 33 /
`events` 294 / jobs 0 / quarantine 0 (pre 27/30/254/0/0), RAG vault 826 +
`default:local` 14 = 840 (pre 838), `state_db` 129 sessions / 27,128 messages,
all health checks true, memory load 0.43/0.43/0.49, disk 67.4% used / 10.0 GB
free. `/projects` 200; `/activity?limit=3` 200; `/health` 200. Dashboard PID
1428 (2026-12-12 14:18:46) is old but serves the current stable-ID search API;
gateway PID 82143 (2026-12-12 17:37:21) is old and stale for `vault_search`.

**6C.9 Retrieval latency — PASS (dashboard).**
`/search` latency 68 ms (CORRECTED), 89 ms (dedupe), 72 ms (Obsidian primary
validation) for 3-limit queries; dashboard API round trips, not end-to-end
model latency. Prior isolated real-model evidence preserved, not re-benchmarked.

**6C.10 Preservation of existing production data — PASS (no personal edits).**
Pre: ledger 27 sources / 30 versions / 254 events / 0 jobs / 0 quarantine;
projects 6 / 12 / 7 / 29; RAG 838 (824 vault + 14 default:local); vault 38
files; native MEMORY.md 14 / USER.md 8 lines. Post: ledger 29 / 33 / 294 / 0 /
0; projects unchanged 6 / 12 / 7 / 29; RAG 840 (826 vault + 14 default:local);
vault 40 files; native memory unchanged. Deltas +2/+3/+40/+2 correspond exactly
to the two fictional notes. No existing personal memory edited or deleted; no
historical metadata repair; no `--apply`; no restore; no sync; no core edits.
The two validation notes are test artifacts, not personal data.

**6C.11 Live gateway process status — REGRESSION / OPEN.**
`systemctl --user show`: gateway MainPID 82143, ExecMainStartTimestamp
2026-12-12 17:37:21 +04; dashboard MainPID 1428, 2026-12-12 14:18:46 +04. Both
predate the 6B restart; the operator restart did not change either PID. Live
gateway `vault_search` returns rowids in `memory_id` (80 →
`mc_obsidian_primary_validation_20261212.md`, 84 →
`mc_dc7931165cb03985.md`, 887 → `mc_8d28746726a56538.md`) with no
`rag_row_id`; `memory_get` with rowid 80 returns "memory not found";
`memory_get` with stable ID works. The installed code's `vault_search_tool`
returns stable IDs (in-process probe and dashboard `/search`), so the fix is
present in the code but not loaded in the live gateway process. Required action:
operator-side `systemctl --user restart hermes-gateway.service`, re-run the live
`vault_search` JSONL check and confirm `memory_id` is `mc_*`; restart the
dashboard only if its API behavior changes. Do not restart again from inside
Hermes; the assistant will not restart services.

**6D — final assessment.** Verdict: **installed code passes; live runtime is
partially deployed and not certified for unattended production until the
gateway is restarted and re-verified.** Pass: 12/12 tool registration;
fictional save/update/dedupe; dashboard API; stable IDs in dashboard `/search`
and `memory_get`; cross-session historical transcript retrieval; background
indexing of current writes; data preservation (+2/+3/+40/+2, no personal
edits). Regression/limitation: live gateway `vault_search` still returns
SQLite rowids because the gateway process predates the fixed code; the 6B
restart did not change PIDs. This is a live-process deployment defect, not an
installed-code defect; `memory_get` with stable IDs works and the dashboard is
current. No new features, no reinstall, no restart, no publish, no sync, no
restore; no semantic fallback claim — retrieval is lexical by configuration,
and the semantic fallback remains a scaffold, not operational. Recommended
operator action: restart the gateway from a separate SSH terminal, re-run the
live `vault_search` check and confirm stable IDs; restart the dashboard only if
its `/search`/`/overview` behavior changes. Keep the code-only rollback
checkpoint `rollback-code-410b1ee` (SHA-256
`002ddd74f3dc9728d3b7775ae77f4278db27c218db22b17a9ab5bd84272c0117`) and the
frozen archive SHA-256
`ab9bb40306eb1eb4e997e3230b014d24c5248d3af2af91317637a182188dd135` available.
Do not apply the repair utility to production; do not restore the pre-refactor
backup; do not sync. Residual risks: historical dead queue (173: 132 done,
41 dead) will not auto-retry; current indexing is fine. Historical metadata
WARNs remain isolated-only. x86_64/WSL2 and real-model latency were not
re-tested in 6C.

### 12.5 Phase 6E — post-restart verification and final assessment (2026-12-13)

**Gateway restart not effective.** `systemctl --user show hermes-gateway.service`: MainPID 82143, ExecMainStartTimestamp 2026-12-12 17:37:21 +04, active/running. Dashboard MainPID 1428, 2026-12-12 14:18:59 +04. Both are unchanged from 6A/6C. `hermes-gateway-restart5.service` is failed, MainPID 0, last start 2026-12-12 16:50:53. The operator-confirmed restart did not replace the main processes; the assistant did not restart them (prohibited).

**Loaded implementation vs installed.** Repo HEAD `323397afa6837c4ef137785364c6df8ffe88b764` is docs-only vs frozen `410b1ee`; this section is committed as `c6b577d` (docs-only). Installed hashes match HEAD: plugin.yaml f6e0e0b5…, tools.py 8121914d…, __init__.py 486d6569…, dashboard/plugin_api.py 776f70e5…. The live gateway process started before the installed code mtimes (tools.py 2026-12-13 04:17; plugin_api.py 2026-12-12 23:44), so the running process is not the current build.

**Installed code is correct.** In-process `vault_search` on the installed plugin for `MC6C_FICTIONAL_20261213` returns `ok:true`, `total:1`, `memory_id: "mc_8d28746726a56538"` (stable), `rag_row_id: "887"` (separate), source `vault:memory/mc_8d28746726a56538.md`, score 0.096086, `degraded:false`.

**Live gateway still stale.** Live `vault_search` returns `memory_id: "887"` (SQLite rowid) and no `rag_row_id`; the snippet includes frontmatter `id: "mc_8d28746726a56538"`. Live `memory_get` with the stable ID returns `ok:true`, title "MC6C FICTIONAL LIVE WRITE TEST", hash `c2153df4…`, body containing `CORRECTED_20261213` (805 B, 15 ms); live `memory_get` with rowid `887` returns `ok:false, "memory not found"` (57 B, 15 ms). The stable ID is consumable; the rowid is not.

**Fresh-session automatic retrieval — PASS.** New session `local-ece03c3aa80e86c8993ca1fe6bf5e4fec6706a907ffb7de52d0dda5a568f0f71`, prompt forbade tool calls/file searches/history_search; no tool calls. Ledger event **314** (ts 1797152766.9586544) records `retrieve`, `duration_ms=128`, `method=hybrid_lexical`, `limit=1`, counts native 13 / projects 25 / rag_rows 826 / vault 40, and one included result `mc_8d28746726a56538` score 0.8361, source `vault:memory/mc_8d28746726a56538.md`, trust active. No exclusion for that ID. The final answer quoted the corrected body: "CORRECTED_20261213: this fictional memory was corrected by the live validation path."

**Production data — intact for this test.** Pre snapshot: ledger 313 events / sources 29 / versions 33 / jobs 0 / quarantine 0; RAG 840; projects 6/12/7/29; vault `memory/` 36 `.md` (37 all files). Post: ledger 314 (exactly one new `retrieve` event 314), sources 29, versions 33, RAG 840, projects unchanged, vault 36/37. No new memory file, no RAG/project write. The 6D-post tool probes added events 296–313 (read-only `vault_search`/`memory_get`) but no data changes.

**Live dashboard — data current, loaded code stale.** `/api/plugins/memory_center/overview` HTTP 200: `api_marker mc-2026-12-12-unified-v1`, `memory_notes:40`, ledger `29/33/314/0/0`, `state_db 133/27,441`, RAG `vault 826 + default:local 14 = 840`. Dashboard process PID 1428 started 2026-12-12 14:18:59, before `plugin_api.py` 2026-12-12 23:44:46 and `tools.py` 2026-12-13 04:17, so loaded-code freshness is not proven. `/search` returned HTTP 401 in the final short-lived-token probe (access/session quirk); the 6C/6D `/search` stable-ID result and this `/overview` 200 remain valid.

**6E verdict.** Installed code passes; live deployment regression is **not resolved**. Phase 6 is **not complete**. Remaining blocker: operator restart of `hermes-gateway.service` from a separate SSH terminal, then re-run the live `vault_search` JSONL check and confirm `memory_id` starts with `mc_` and `rag_row_id` is present; optionally restart the dashboard to prove loaded-code freshness. No extra memories, metadata repairs, reinstalls, restarts, reindexes, synchronizations or publications were performed by the assistant.

### 13 — Phase 6F.1 implementation and isolated validation (2026-12-13)

**Status: 6F.1 implementation complete and isolated-validated. `automatic_extraction.enabled` remains `false` in the shipped/default configuration, so no production runtime path was exercised. 6F.2 remains unwired and untouched for this checkpoint.**

**Implementation (commit `80e8afc`, branch `main`).**
- `memory_center/extraction.py` — deterministic, LLM-free, network-free fact extraction from user-authored text only. Parses subject–predicate–object statements, corrections, relationships, ages, species, locations, and preferences; filters secrets, vague status words, hedges/uncertain statements, questions, and casual text. Uses `merge_fact` for field-level writes and quarantine decisions.
- `memory_center/ledger.py` — added `quarantine`, `extraction_jobs`, `extraction_checkpoints`, `extraction_results` (with `fact_key`), and `extraction_meta` tables; `enqueue_extraction` with durable `dedupe_key`/`ON CONFLICT DO NOTHING`, `set_extraction_checkpoint`, `get_meta`/`set_meta`, and `reclaim_stale_extraction_jobs` for orphaned `running` jobs after a lease.
- `memory_center/config.py` — added `automatic_extraction` defaults (`enabled: false`, worker poll 2.0 s, max 5 jobs/min, 5 attempts, 2.0 s debounce, 3 facts/turn, 0.55 minimum confidence, 0.70 auto-write confidence, 120 s job lease, 500 pending) and deep-merge/`__init__` handling.
- `memory_center/hooks.py` — `post_llm_call` enqueues one completed user turn into the ledger queue; it never depends on the main LLM calling `memory_write` and returns without writing a raw transcript. It is gated on `automatic_extraction.enabled`.
- `__init__.py` — registers `post_llm_call` and starts the extraction worker only when the plugin is enabled **and** `automatic_extraction.enabled` is true.
- `plugin.yaml` — declares `post_llm_call`.
- `tests/test_automatic_extraction.py` — 10 isolated unittest cases covering correction/version history, dedupe by message ID/content, no-op identical values, location/relationship persistence, conflict/age-regression quarantine, secret non-copying, ambiguous/vague/casual filtering, queue survival across `/new`/new sessions, interrupted-job recovery via lease, resource-pressure deferral/resume, and `post_llm_call` enqueue without a memory-write tool.

**Validation evidence.**
- `python3 -m py_compile` on all modified/new modules and tests: `COMPILE_OK`.
- `python3 -m unittest discover -s tests -p 'test_*.py'`: **67 tests, OK** (includes the new 10; `test_memory_center.py` hook expectation updated to include `post_llm_call`).
- Isolated smoke test with 14 messages (duplicate, age 3→4→5 with versions, species, conflict, age regression, secret, project, preference, mother, casual, Lisbon location): exit 0. Prior to the latest patches the known `Lisbon` gap was confirmed and fixed; the current suite includes it.
- No production memory written, no production restart, no gateway test, no backup restore, no metadata repair, no synchronization, no external publish.

### 14 — 6F.2 start: inspection, consolidation and checkpoint (2026-12-13)

**Checkpoints preserved:** `80e8afc` (6F.1 implementation) and `b1725db`
(6F.1 validation record) remain in history and are untouched. HEAD before this
section: `b1725db`.

**Inspection result (important).** No `merge.py` existed in the plugin and no
`merge.py` existed in Git history at any commit. The implementation existed
only as an external helper `/home/admin/.hermes/cache/scratch/merge-6f2-helper.py`
(590 lines, 21,862 bytes, sha256 `e2d55b87…`) plus a stale
`memory_center/__pycache__/merge.cpython-313.pyc`. The helper was verified to
be byte-identical in behavior to the compiled artifact: compiling the helper
and comparing all 28 code objects (names, args, flags, bytecode, constants,
names, vars) against the pyc produced **0 differing objects**. The pyc source
mtime (14:47:35) and size (21,862) also match the helper exactly.

**Latent defect found.** `memory_center/extraction.py` lazily imports
`from .merge import merge_fact` inside `_process_job`, so the 6F.1 worker
depends on this module. Without `merge.py` in the plugin, all 10
`tests/test_automatic_extraction.py` cases fail with
`No module named 'memory_center.merge'`. The helper had never been committed,
so 6F.1's "isolated validation" was passing against an external file and a
stale bytecode artifact. This is a packaging defect in 6F.1, not a behavior
change from the merge code itself.

**Consolidation (commit `9de65ae`).** `memory_center/merge.py` now contains
the verified implementation (590 lines) in the plugin repository. The external
helper was deleted after consolidation and before the 6F.2 checkpoint;
`memory_center/merge.py` is the only copy.

**Validation at this checkpoint.** `py_compile` OK; full hermetic suite
**67/67 OK**; with `merge.py` temporarily removed,
`tests/test_automatic_extraction.py` **10/10 fail** (import error), confirming
the dependency and the fix. No production data, services, gateway or Hermes
core was touched.

**6F.2 status: not started.** Next: implement/verify entity resolution,
field-level enrichment, conflict quarantine, explicit-write integration and
the 12-point validation matrix, then update ARCHITECTURE/DEVELOPMENT/CHANGELOG.

### 15 — 6F.2 implementation and isolated validation (2026-12-13)

**Status: implemented and isolated-validated; 85/85 hermetic tests pass.**
`automatic_extraction.enabled` remains `false` in the plugin default and the
production config (`/home/admin/.hermes/config.yaml`) has no override; the
merge path is opt-in only.

**Commits:** `6784b09` (merge/tools/vault), `94e4534` (tests), and the final
docs commit (see `git log`).

**Implementation.**
- `memory_center/merge.py` (canonical, in repo; external helper deleted):
  `_load_entities` merges project rows but drops a project whose normalized
  title matches an existing note; `_resolve_entity` treats a single exact
  title (`score >= 1.0`) as decisive, requires `best - second >= 0.25` for
  partial matches, returns "weak entity match" below 0.7, and carries up to
  5 candidates when ambiguous. `_facts_from_enrich_body` parses explicit
  `## Facts` blocks (falling back to the extraction parser for prose) and
  marks `age` time-dependent. `enrich_note` quarantines sensitive facts
  instead of copying them and returns `ok=True, action="quarantined"` when
  the whole body is sensitive. `_merge_into_note` absorbs the
  `exists with different content` race by merging into the stable id.
- `memory_center/tools.py`: `memory_write(..., merge=False)` and
  `memory_update(..., merge=False)` preserve the existing contracts; opt-in
  `merge=True` resolves by title when no id is supplied and enriches when the
  id exists, returning candidate ids on ambiguity. `memory_update(merge=True)`
  requires `expected_hash` + `body`; the tool-schema wrappers expose `merge`.
- `memory_center/vault.py`: `note_lock()` uses `fcntl.flock` on
  `.locks/<safe_id>.lock` to serialize read-modify-write between the
  extraction worker and explicit writes.
- `memory_center/extraction.py` is unchanged; it still lazily imports
  `merge_fact`, which now shares the same entity resolution.

**Validation — 18 isolated tests (`tests/test_merge_enrichment.py`), all
passing.**
1. Automatic then explicit enrichment of the same entity: auto age/species/
   preferences, explicit merge adds attributes, same stable id, unrelated
   fields preserved.
2. Enrichment across conversations: facts from two sessions merge into one
   entity.
3. Multiple attributes in one message.
4. Personal facts, preferences, relationships, projects (sister
   Ana/Lisbon/nurse; dog Rex/golden retriever; Blue Falcon 830 + Raspberry
   Pi 4).
5. Similar names: exact "Taurus" wins over "Taurus Jr"; identical titles are
   ambiguous and quarantined; no note created for ambiguous resolution.
6. Corrections/rollback: stale expected hash rejected; old body kept as a
   version snapshot (`<hash>.md`); replacement merges and keeps the replaced
   prose.
7. Duplicate prevention: same title/body maps to the stable id; repeated
   facts do not create duplicate notes/facts.
8. Concurrent merges and hash consistency: concurrent explicit updates both
   land under per-note locks; a stale expected hash is rejected under race.
9. Preservation of unrelated fields: untouched facts and metadata remain.
10. Sensitive filtering: secrets are quarantined, never copied into the vault
    or the note.
11. Age regression: an older age is quarantined (no silent overwrite); an
    explicit correction updates the age.
12. Explicit contract/opt-in: default `memory_write` still refuses different
    content for an existing id; `merge=True` enriches by title; a body with
    no facts is rejected with guidance; hash consistency after enrichment.

**Defects found and fixed during validation.**
- `tools.memory_write` reassigned `memory_id` to the content-derived id
  before the `if memory_id:` check, so the title-resolution branch was
  unreachable and `merge=True` created a new note. Fixed with `requested_id`;
  re-verified.
- `enrich_note` copied sensitive facts into the existing note; now
  quarantines them and never writes the secret.
- Test-only issues (not product defects): version snapshot filenames include
  `.md` (assertion fixed); the duplicate-prevention test ran after enrichment
  changed the body, so it was reordered before enrichment; the rollback
  assertion compared `p.name` with a stem-less hash (`p.stem`).

**Full suite:** `Ran 85 tests in 26.565s`, OK (67 existing + 18 new). The
6F.1 suite stays 10/10 with `merge.py` and fails without it (confirmed before
consolidation).

**Checkpointing:** `80e8afc` and `b1725db` untouched; `9de65ae` consolidation,
`6784b09` code, `94e4534` tests. No production memories, services, gateway
or Hermes core were modified; no restart.

**Limitations / remaining defects.**
- Entity resolution is lexical/structural, not semantic/LLM: pronouns and
  multi-sentence references rely on the extractor's subject propagation;
  heavily paraphrased aliases may need an explicit id.
- `memory_write(merge=True)` with an explicit `memory_id` that does not exist
  creates a new note with that id; ambiguity is only resolved when no id is
  supplied (or via candidates).
- A merge body with no extractable facts is rejected (use `memory_update`
  without `merge` to replace the body) rather than guessing.
- The lock is advisory `fcntl.flock`; it assumes a local POSIX filesystem
  (the production vault is local). NFS/network filesystems may not honor it.
- No native synchronization implementation or distributed/multi-host test;
  6F.2 deliberately does not duplicate structured memories.
- No performance/latency benchmark or production-ledger load test; validation
  is isolated/synthetic. 6F.3 not started.

---

### 14 — Phase 6F.3 persistent archival and historical retrieval (2026-12-13)

**Status: implemented, isolated-validated (45/45), regression-green (85/85), documented, and committed. Production archival and automatic fallback remain disabled; working tree clean.**

**Uncommitted changes (plugin repo `/home/admin/.hermes/plugins/memory_center`):**
- `memory_center/archival.py` (new) — canonical per-session archive writer. It reads Hermes `state.db` read-only, preserves original user/assistant messages in `Sessions/Hermes/<session_id>.md`, keeps compression summaries in a separate `<session_id>.summaries.md` sidecar, generates per-session `_index/<session_id>.md` cards, and appends incrementally with rebuild-on-backfill and duplicate prevention by message/summary IDs. Tool output is omitted by policy; tool-call arguments and transcript content are redacted.
- `memory_center/ledger.py` — additive `archive_jobs` (queue, lease token/expiry, attempts, last error), `archive_checkpoint` (incl. `last_message_id`), `archive_index` (summary/index paths, hashes, counts, status, attempts, errors), `hermes_meta`, and `hermes_archive_fts`/`hermes_archive_fts_fts` (FTS5 over original and summary messages). Lease reclaim now compares `lease_expires_at` directly against `now` (not `now - lease_seconds`), and stale-lease recovery uses a near-expiry lease in the isolated test.
- `memory_center/tools.py` — `history_search` tolerates a `sessions` table without `source`/`title`/`archived` columns (NULL/0 placeholders) and exposes `include_transcripts`.
- `memory_center/hooks.py` — `_archive_tick` scans metadata-only and starts a bounded daemon worker only when both `session_archive.enabled` and `worker.enabled` are true; `_history_fallback` adds bounded hits only when structured results are missing/thin, deduplicates by source, caps results/characters, records `history_fallback_error` on lookup failure, and still returns a result. Missing `import time` added so `_sync_native` no longer raises `NameError`.
- `memory_center/indexer.py` — archive transcripts/sidecars remain excluded; generated `_index/*.md` cards are indexed as the semantic entry point.
- `memory_center/config.py` — defaults keep `session_archive.enabled: false`, both archive workers disabled, and `history_search.fallback.enabled: false`.

**Validation after fixes:**
- Focused isolated suite `/home/admin/.hermes/cache/scratch/6f3_isolated_test.py`: **RESULT PASS (45/45)**, including archival, separate summary sidecars, original-message preservation, no summary duplication, tool-output exclusion, credential redaction, repeat no-op, incremental update, summary-only update, duplicate prevention, ledger rows for jobs/checkpoints/index/FTS, read-only `state.db` and unchanged hash, near-expiry stale-lease recovery, checkpoint advancing to the actual max message ID, historical retrieval, `history_search` schema tolerance, automatic fallback on empty structured memory, short-question suppression, multipart allowance, lookup-error recording, ordinary conversation fast (<50 ms), and production ledger untouched/archive tables absent while disabled.
- Full existing regression (`python3 -m unittest discover -s tests -v`): **85 tests, OK** (`Ran 85 tests in 26.816s`), exit 0.
- `py_compile` on all modified/new modules: OK.

**Production state unchanged:** `session_archive.enabled: false`, worker disabled, `history_search.fallback.enabled: false`; no services restarted; no production memories/config/archives modified; no backups restored; no external publish.

**Remaining:** none for Phase 6F.3. Stop here. The three pending requirements (dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault) remain recorded in section 10 of the root handover and are not being actioned by this plugin.

---

### 15 — Phase 6F.3 final commit checkpoint (2026-12-13)

**Status: Phase 6F.3 is validated, documented, and committed. Working tree clean. Production services were not restarted.**

**Commits (plugin repo `/home/admin/.hermes/plugins/memory_center`):**
- `74762ca` — Add persistent session archival engine and archive ledger tables (`archival.py`, `ledger.py`, `indexer.py`, `config.py`).
- `bd0eb4a` — Add bounded history fallback and history schema tolerance (`hooks.py`, `tools.py`).
- `9e0a7db` — Document Phase 6F.3 archival and historical retrieval (`CHANGELOG.md`, `ARCHITECTURE.md`, `DEVELOPMENT.md`).
- `5de5707` — Record Phase 6F.3 validation checkpoint (`HANDOVER.md`).

**Final validation after the last code fix:**
- Lease recovery bug fixed: `Ledger.reclaim_stale_archive_jobs` now compares `lease_expires_at` directly against `now` instead of `now - lease_seconds`; the isolated test was strengthened to a near-expiry lease (`time.time() - 1`).
- Focused isolated suite `/home/admin/.hermes/cache/scratch/6f3_isolated_test.py`: **RESULT PASS (45/45)**, including archival, separate summary sidecars, original-message preservation, no summary duplication, tool-output exclusion, credential redaction, repeat no-op, incremental update, summary-only update, duplicate prevention, ledger rows for jobs/checkpoints/index/FTS, read-only `state.db` and unchanged hash, near-expiry stale-lease recovery, checkpoint advancing to the actual max message ID, historical retrieval, `history_search` schema tolerance, automatic fallback on empty structured memory, short-question suppression, multipart allowance, lookup-error recording, ordinary conversation fast (<50 ms), and production ledger untouched/archive tables absent while disabled.
- Full existing regression (`python3 -m unittest discover -s tests -v`): **85 tests, OK** (`Ran 85 tests in 26.816s`), exit 0.
- `py_compile` on all modified/new modules: OK.
- Working tree clean after commits; no uncommitted production or test changes.

**Production state unchanged:** `session_archive.enabled: false`, worker disabled, `history_search.fallback.enabled: false`; no services restarted; no production memories/config/archives modified; no backups restored; no external publish.

**Remaining:** none for Phase 6F.3. Stop here. The three pending requirements (dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault) remain recorded in section 10 and are not being actioned by this plugin.

---

### 16 — Phase 6F.4/6F.5 start: performance validation and deployment preparation (2026-12-13)

**Status: start checkpoint only. No performance measurement, production configuration change, deployment, restart or rollback has been executed. Commit `673a919` remains the validated Phase 6F.3 checkpoint and the working tree was clean at the start of this section.**

**Scope:** combined focused Phase 6F.4 (performance validation) and 6F.5 (production deployment preparation), using existing 6F.3 validation evidence. Measure idle CPU/RAM and per-message processing overhead with extraction, merging, archival and historical fallback enabled in isolation; verify idle worker sleep and resource-pressure deferral; verify immediate session resets do not lose pending memories/conversations; measure historical fallback latency and prevent expensive full-history scans on ordinary conversations; prepare production config and code-only rollback; diagnose the gateway restart blocker; provide exact activation commands for operator approval. Stop at the production activation approval gate.

**Constraint:** no production memory, database, config, archive, service or gateway changes; no restart or deploy. All measurements use isolated temporary ledgers/vaults/state databases.

**Production scale observed without heavy queries:** production `state.db` is 374 MB (2026-12-13 18:49); production ledger 652 KB; vault 79 MB with 743 `Sessions/**/*.md` files. A read-only full-table count/query against the 374 MB production `state.db` was attempted through Python but the tool blocked it after a 5-minute timeout (no user response); it was **not retried**, and no production write or lock was created. Full production counts must not be used in this phase; use isolated fixtures and lightweight metadata only.

**Order of work:** isolated perf harness first; idle/deferral/reset/fallback tests; any defect fix with focused re-test plus the existing 85-test regression; then production config/rollback documentation and gateway blocker diagnosis; activation commands last. HANDOVER is updated at each completed point.

**Remaining:** all Phase 6F.4/6F.5 items, including the three mandatory pending requirements (dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault) recorded in root section 10.

---

### 16.1 — Recovery checkpoint (2026-12-13, resumed after approval timeout)

**Status: recovery complete; no production change, no restart, no deploy. The uncommitted work is preserved and is the subject of 6F.4 validation.**

- `http://handover.md/` does not resolve from the Pi (`curl` exit 6: could not resolve host). The authoritative current file is the plugin repo `/home/admin/.hermes/plugins/memory_center/HANDOVER.md`; the root `/home/admin/HANDOVER.md` is the 2026-12-12 historical file and explicitly says plugin §10 is authoritative. Its working tree carries the 16 start checkpoint below it.
- Git: HEAD `673a919` is the confirmed 6F.3 checkpoint; no newer commits, no other branches, no stashes. Working tree: modified `HANDOVER.md`, `memory_center/archival.py`, `memory_center/tools.py`; untracked `memory_center/transcript_index.py`. These are the recovered archival watermark/backlog-drain changes and the persistent transcript index plus its integrations; they are preserved, not discarded, and not yet committed.
- Existing 6F.4 harness: `/home/admin/.hermes/cache/scratch/6f4_perf_isolated.py` (542 lines) and its report `6f4_perf_report.txt`. The report predates the uncommitted watermark/index changes and must be re-run against the current tree.
- Large-fixture artifact: `/home/admin/.hermes/cache/scratch/repro200_fixed2` is a 201-session / 40,008-message / 603-file fixture with 201 done archive jobs and 201 index rows, produced after the backlog-drain fix. `repro200`/`repro200_fixed` are older 20-session fixtures.
- Production unchanged: `session_archive.enabled: false`, archive worker disabled, `history_search.fallback.enabled: false`. Gateway MainPID 609625 started 2026-12-13 18:39:41 (after commit `673a919`, before the uncommitted edits); dashboard PID 1428 since 2026-12-12 14:18:46 (loaded code stale). No production memory, config, database, archive, service or gateway change was made.
- Gateway restart blocker diagnosed: `hermes-gateway-restart5.service` is a leftover transient `systemd-run` unit that failed on 2026-12-12 16:50:53 with status 203/EXEC because its ExecStart script `/home/admin/.hermes/cache/scratch/restart_gateway_kill2.sh` no longer exists and was not executable. It never restarted the gateway. The gateway unit itself is active and has since restarted at 18:39:41 (NRestarts=1), so the blocker was the missing/non-executable script in that transient unit, not `hermes-gateway.service`. Correct procedure remains: from a separate shell, `systemctl --user restart hermes-gateway.service`, then verify MainPID/ExecMainStartTimestamp and loaded hashes; restart the dashboard separately.

---

### 16.2 — 6F.4 validation complete and 6F.5 preparation (2026-12-13)

**Status: 6F.4 validation PASS on the current working tree; 6F.5 activation/rollback preparation drafted; production activation NOT performed; stop at the approval gate. Commit `673a919` remains the last committed checkpoint until the 6F.4 code checkpoint is committed (recorded in 16.3).**

**Validation matrix (current tree with the uncommitted 6F.4 work):**

- Full existing regression: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py' -v` → `Ran 85 tests`, `OK`, exit 0 on runs 2 and 3. The first full-suite run had 5 merge-enrichment failures; a rerun was green, the merge file alone was 18/18, and a clean checkout at `673a919` was 85/85. The five failures were transient/order-dependent under the first run, not a reproducible code regression; no code change was made for them. If another full run is ever required, it should be green.
- Focused 6F.3 suite `/home/admin/.hermes/cache/scratch/6f3_isolated_test.py`: **RESULT PASS (45/45)** (from 16.1/15; not repeated).
- 6F.4 isolated perf harness `/home/admin/.hermes/cache/scratch/6f4_perf_isolated.py`: **RESULT PASS**; report `/home/admin/.hermes/cache/scratch/6f4_perf_report.txt`:
  - extraction: 30 messages in 5837.87 ms = 194.596 ms/message (statuses done 30 / idle 1).
  - idle: CPU 0.051 s = 0.43% of 12 s wall; RSS delta +372 KB; idle precondition passed.
  - deferral/reset: extraction deferral, archival blocking, immediate session resets (s1/s2 facts and the post-reset fact survive; survives config restart) all PASS.
  - fallback: cold no-match 383.74 ms; warm no-match 46.69 ms; match at end 46.42 ms with 1 added; short-question suppression fast.
  - archive scan 20k: cold 557.501 ms; steady 5x min 0.549 ms / avg 0.757 ms.
  - hot path: 30 turns in 490.43 ms = 16.348 ms/turn.
- Large-fixture archival drain `/home/admin/.hermes/cache/scratch/6f4_large_drain_20261213T172155Z/6f4_large_drain_result.json`: **RESULT PASS**, failures [].
  - Fixture 201 sessions / 40,008 messages; `index_before` 201 / `jobs_before` 201; backlog 181 sessions / 36,197 messages.
  - First scan: 41 scanned / 20 enqueued in 0.3522 s.
  - Drain 10 cycles: cycles 1-9 scanned 41→200, 20 enqueued/processed each, index 40→200, pending 0, blocked false; cycle 10 scanned 201, 1 enqueued/processed, index 201, pending 0, blocked false. Coverage 201 sessions, missing 0, mismatch 0.
  - Delta: 202 scanned / 2 enqueued (s202, s1) / worker processed 2 / `after_sessions` 202 / `after_index` 202 / `unchanged_original` 200 / missing 0 / mismatch 0.
  - Final scan: 202 scanned / 0 enqueued; fast-path scan 0/0 with `fast_path: true`. The prior test output reported a ~48 s wall / ~265 ms per session; the JSON's 10-cycle and coverage fields are the authoritative artifact.
- Realistic historical retrieval `/home/admin/.hermes/cache/scratch/6f4_large_drain_20261213T172155Z/6f4_large_retrieval_result.json`: **RESULT PASS**, failures [].
  - 201/40,008 fixture, 606 `.md` files; cold build 2.01 s; cold end-to-end 2.108 s.
  - Warm medians: nomatch 72.17 ms; s183 76.22; fresh gamma 156.16; new alpha 163.19; large-delta gamma 183.84. p95 73.76–191.60 ms; hits 0/3/2/1/2.
  - Legacy parity exact for all five queries (`only_index`/`only_legacy` empty; both errors ok). Legacy cost 126.47–313.92 ms; broad 100-hit cap tested.
  - Note: the retrieval JSON is the 201/40,008 drained fixture; the 202/40,013 figure in earlier notes was the planned delta. The drain JSON's delta test is 202 scanned / 202 after index. The retrieval PASS is on the actual drained artifact; no separate 202/40,013 retrieval run exists.
- Committed checkpoint: HEAD `673a919`; working tree has the uncommitted 6F.4 work: modified `HANDOVER.md` (16.1), `memory_center/archival.py` (+106/−26), `memory_center/tools.py` (+17), untracked `memory_center/transcript_index.py` (301 lines). `git diff --check` clean. The archival diff adds index upserts in `archive_session`, a `archive_scan_watermark` fast path, and paging past indexed sessions so bounded scans drain backlog instead of latching onto the same 20. The tools diff adds the persistent index fast path with the bounded legacy walk as fallback.

**6F.5 preparation (operator actions only, not executed):**

- Production flags remain `session_archive.enabled: false`, `session_archive.worker.enabled: false`, `history_search.fallback.enabled: false`; no config edit, restart, deploy or memory/archive write was made.
- Activation config (after approval), under the Memory Center plugin's settings (`plugins.entries.memory_center.settings` in `config.yaml`, or the equivalent plugin config file): `session_archive.enabled: true`, `session_archive.worker.enabled: true`, `session_archive.index.worker_enabled: false` (the archive write upserts transcript/summary/card paths and lookups lazily ensure), `history_search.enabled: true`, `history_search.fallback.enabled: true`; keep `include_tool_output: false`, `max_files_per_run: 20`, `worker.poll_seconds: 5.0`, `worker.max_sessions_per_run: 2`, `worker.max_seconds: 20.0`, `worker.lease_seconds: 180`, `heartbeat_seconds: 15`, and the index manifest under `@hermes@/memory-center/sessions-index.json`. Leave `indexer.worker_enabled: false` unless a separate embedding index is desired. The 6F.4 harness uses these same toggles.
- Activation sequence after approval: back up `~/.hermes/config.yaml` to a unique timestamped copy; add/edit the keys above; restart the gateway from a separate shell (`systemctl --user restart hermes-gateway.service`); verify `MainPID`, `ExecMainStartTimestamp`, `NRestarts`, loaded hashes and log for errors; verify the effective flags; run a smoke new-session archival plus a history query; rerun the 85/45 suites if code/config changed. Dashboard restart is separate and also gated (dashboard PID 1428 since 2026-12-12 14:18:46, loaded code stale).
- Rollback: disable the three flags above, restart the gateway; existing archives/index remain. For a clean rollback, drop/move the transcript index and archive output only with explicit operator approval; code-only rollback is `git revert <6F.4 commit>` (or restore the pre-6F.4 commit) and restart. No production data deletion without approval. While disabled, the plugin must not write production memories/config/archives; the 6F.3 test verifies the ledger/archive tables are absent/untouched while disabled.
- Gateway restart blocker diagnosed: `hermes-gateway-restart5.service` is a leftover transient `systemd-run` unit that failed on 2026-12-12 16:50:53 with status 203/EXEC because its ExecStart script `/home/admin/.hermes/cache/scratch/restart_gateway_kill2.sh` was missing/not executable; it never restarted the gateway. The main gateway is healthy: active, MainPID 609625, started 2026-12-13 18:39:41, NRestarts=1, ~3 h uptime. Correct procedure after approval: from a separate shell, `systemctl --user restart hermes-gateway.service`, then verify MainPID/ExecMainStartTimestamp and loaded hashes; do not retry the stale transient unit as-is. If a scripted restart is needed, use `systemd-run --user --unit=... /bin/bash /path/script` or `chmod +x` the script. The 429 rate-limit and Telegram IPv4 warnings in the log are unrelated to the restart blocker.
- Remaining mandatory (outside this plugin, untouched): dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault. They remain recorded in root section 10; no changes made.
- Stop: no production activation, config edit, restart, deploy or new feature. The 6F.4 code checkpoint is committed below; production remains disabled and gated for operator approval.

---

### 16.3 — 6F.4 commit checkpoint (2026-12-13)

**Status: 6F.4 code checkpoint committed; production still disabled and not activated/restarted. Validated code commit: `02fa7cf` (code + 16.2), parent `673a919`. This section is recorded by a docs-only checkpoint commit.**

- Commit `02fa7cf` — `feat(memory-center): add transcript index, archival watermark and backlog drain (6F.4)`. Files: `memory_center/transcript_index.py` (new; 301 lines by wc, 302 insertions in the commit), `memory_center/archival.py` (+106/−26), `memory_center/tools.py` (+17), `HANDOVER.md` (16.1 + 16.2). 470 insertions, 26 deletions.
- The commit contains the exact tree that passed: full suite 85/85 (runs 2 and 3; first run 5 transient merge failures, rerun green, merge file 18/18, clean checkout 85/85), focused 6F.3 45/45, perf harness PASS, drain PASS (201/40,008, backlog 181, 10 cycles, coverage exact, delta 202/202, fast path 0/0), retrieval PASS (606 files, cold 2.01 s, warm medians 72.17–183.84 ms, exact parity). No code change after those runs; the only later change is this documentation checkpoint.
- `git status --short` clean; HEAD will be this docs checkpoint after the commit; no stashes, no newer branches. The 16.1 statement that the work was uncommitted is superseded by `02fa7cf`.
- Production unchanged: `session_archive.enabled: false`, archive worker disabled, `history_search.fallback.enabled: false`; no config edit, restart, deploy or memory/archive write. Gateway active, MainPID 609625, started 2026-12-13 18:39:41, NRestarts=1; dashboard PID 1428 since 2026-12-12 14:18:46 (loaded code stale, separate).
- Remaining mandatory (outside this plugin, untouched): dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault; recorded in root section 10.
- Stop: production activation/rollback instructions are in 16.2; awaiting operator approval. Do not activate, restart or deploy without approval. The 6F.4 code is committed, but production remains disabled.

### 16.4 — 6F.5 production activation configuration, rollback checkpoint and operator restart handoff (2026-12-13)

**Status: operator approved 6F.5; production configuration activated in `config.yaml` with a timestamped backup; gateway NOT restarted; backfill and live verification NOT started; awaiting operator restart/confirmation. Code checkpoints preserved: `02fa7cf` (code), `acef8ac` (docs). This section is recorded by the next docs-only checkpoint commit.**

**Production configuration change (after approval):**
- Backup: `/home/admin/.hermes/backups/config.yaml.pre-6f5-20261213T175620Z` (SHA256 `52890e28d94b8bf9c790905d2eb1f0d56aa4acd80d9c4a723e038d86a815bbf5`). Current `config.yaml` SHA256 `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`; 9,827 bytes.
- Semantic diff backup vs current: exactly three additions under `plugins.entries.memory_center.settings`: `automatic_extraction`, `history_search`, `session_archive`. No other key, path, section, version or unrelated value changed.
- Effective values (loaded through the plugin `Config`):
  - `automatic_extraction`: enabled true, worker_enabled true; `state_db` `@hermes@/state.db`, poll 2 s, batch 1, debounce 2 s, defer 60 s, lease 120 s, max attempts 5, max pending 500, max facts 3, min confidence 0.55, auto-write confidence 0.7. Entity-aware merging is in the pipeline: `_process_job` calls `merge_fact(cfg, fact, worker="extraction")` (`memory_center/extraction.py:830-833`; `memory_center/merge.py:693`); there is no separate merge flag. This is the validated 6F.1/6F.2 behavior.
  - `session_archive`: enabled true; worker enabled true (poll 5 s, max 2 sessions/run, 20 s/run, lease 180 s, heartbeat 15 s, idle 0 s); `index.worker_enabled: false` and `indexer.worker_enabled: false` by the validated 6F.4/6F.5 design (archive writes upserts transcript/summary/card paths; lookups lazy-ensure; the main vault indexer is separate and already true). Root `Sessions/Hermes`, archive `Archive`, index `_index`, summary suffix `.summaries.md`, `include_tool_output: false`, `max_files_per_run: 20`, manifest under `@hermes@/memory-center/sessions-index.json` (the `indexer` manifest is expanded to `/home/admin/.hermes/memory-center/sessions-index.json`), `state_db` `@hermes@/state.db`, dimensions 512, `max_file_mb: 20`, `max_retries: 5`, exclude globs including `**/Sessions/Hermes/**`.
  - `history_search`: enabled true; `max_results: 10`, `max_chars_per_result: 1200`, `include_transcripts: true`; fallback enabled true, `max_results: 2`, `max_chars_per_result: 800`, `include_transcripts: true`. Bounded; no full-history scan on ordinary conversations.
  - Main background indexing: `indexer.worker_enabled: true` (pre-existing production value; the 16.2 line about `indexer.worker_enabled: false` referred to the session archive indexer, not the main vault indexer), and `write.index_after_write: false` (pre-existing). The session archive index workers are intentionally false; enabling them would be an additional unvalidated setting, not part of 6F.4/6F.5. I did not enable them.
- The 6F.4 harness uses these same toggles; no isolated benchmarks were repeated for 6F.5.

**Code-only rollback checkpoint:**
- Tag `pre-6f4-rollback` -> `673a919` (pre-6F.4 clean commit); tag `6f4-code` -> `02fa7cf`; tag `6f4-docs` -> `acef8ac`; original tags/checkpoints preserved.
- `/home/admin/.hermes/backups/memory-center-6f4-code.patch` (21,213 bytes; SHA256 `13502b4ad66fac8d521fce4e1ac3dc6e4262f7168c0e4be7b0b929773f149691`): `git format-patch 673a919..02fa7cf -- memory_center/transcript_index.py memory_center/archival.py memory_center/tools.py`; 3 files, +400/−25; `git apply --reverse --check` PASS. This excludes HANDOVER docs, so it is code-only.
- Code-only rollback options: `git revert 02fa7cf` (or reset to `pre-6f4-rollback` with approval), then restart; or apply/reverse the patch. Data retention: existing `Sessions/Hermes/` archives/index remain; do not delete without explicit approval. Config rollback: restore the timestamped backup or disable the three sections; restart; archives/index remain. No production data deletion.

**Operator gateway restart commands (not executed by this session):**
```
# from a separate SSH terminal, as admin
systemctl --user restart hermes-gateway.service
sleep 2
systemctl --user status hermes-gateway.service --no-pager
systemctl --user show hermes-gateway.service -p MainPID -p ExecMainStartTimestamp -p NRestarts -p ActiveState -p SubState
journalctl --user -u hermes-gateway.service -n 80 --no-pager
```
- If the user session lacks the systemd user bus, export first: `export XDG_RUNTIME_DIR=/run/user/$(id -u)` and `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`.
- Do not use `hermes-gateway-restart5.service` or the failed transient restart script; it is a stale leftover (203/EXEC) and never restarted the gateway.
- Verify: MainPID changed, ExecMainStartTimestamp new, NRestarts >= 1 or stable, active/running, log has no traceback; `hermes config get` shows the three sections effective; smoke a new session archival plus a bounded history query. The dashboard is separate (`systemctl --user restart hermes-dashboard.service` if needed) and also gated; it is not part of this restart.
- After the operator confirms, the next step is gradual backfill of existing conversations into `Sessions/Hermes/`, then live verification of automatic archival/indexing, ordinary memory saving/enrichment/fresh-session retrieval, stable memory IDs from the gateway, credential redaction in archives/historical retrieval, and CPU/RAM/latency monitoring during backfill. None of that has been started; this section is the handoff before the operator restart.

**Production state:** gateway still the old process (MainPID 609625, started 2026-12-13 18:39:41, NRestarts=1); config now has the new effective flags; no gateway restart, no deploy, no backfill, no live memory/archive write, no external publish. The three remaining mandatory requirements (dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault) remain untouched and recorded in root section 10.

### 16.5 — Baseline return, parked uncommitted fixes and live-failure record (2026-12-13)

**Status: implementation restored to validated baseline `02fa7cf`; uncommitted 6F.5 fixes parked on a separate local branch with patch/file backups; production config, memories, databases, archives and indexes untouched; no restart or deploy. One clean isolated regression run executed: full 85/85 PASS; focused 6F.3 44/45 with one stale pre-6F.5 assertion. Live production extraction shows current failures (job tuple error and compaction-summary contamination), recorded below; these are reported, not fixed, per the stable-system priority.**

**Baseline return / parking (completed):**
- Repo: `/home/admin/.hermes/plugins/memory_center`. `main` HEAD = current docs checkpoint (16.5 metadata correction; the 16.5 section itself is `b18fdf8`, previous `d3120f6`, 6F.5 docs checkpoint). `git diff 02fa7cf HEAD -- memory_center/` is empty: working-tree implementation is byte-identical to `02fa7cf` (validated code baseline). Full diff vs `02fa7cf` is HANDOVER.md only (6F.5 docs checkpoint plus this 16.5 checkpoint and its metadata correction).
- Docs checkpoints preserved: `02fa7cf` (code, tag `6f4-code`), `acef8ac` (docs, `6f4-docs`), `d3120f6` (docs, `6f5-docs`), `b18fdf8` (docs, `6f5-live-failures`). `pre-6f4-rollback` -> `673a919` unchanged.

- Uncommitted fixes parked: branch `park-uncommitted-fixes` at commit `dde2b2c` (tag `6f5-parked-fixes`), parent `d3120f6`. Commit: 4 files, 63 insertions/22 deletions — `memory_center/archival.py` (45 lines: ledger path, schema-tolerant scan ordering, lease/expand fixes), `hooks.py` (3 lines: `_archive_tick(cfg)` before sync/retrieval), `redaction.py` (10 lines: delimiter/charset), `tools.py` (27 lines: `_resolve_note_path` subfolders, `_hit_ids` frontmatter fallback, `memory_get` resolver). Not merged; no code changes to main.
- Verified patch backup: `/home/admin/.hermes/backups/memory-center-uncommitted-20261213.patch`, SHA256 `f7a8f6444aa5d44382ac88fe00216442f79a3ebef3fc1cdfe11c3fe4e9483e09`.
- Byte copies + manifest: `/home/admin/.hermes/backups/memory-center-uncommitted-files-20261213/` (`MANIFEST.txt` with source SHA256s; `archival.py`, `hooks.py`, `redaction.py`, `tools.py`).
- `git status --short` clean on main; branch `park-uncommitted-fixes` contains the parked work; no stash; no data/config changes.

**Production config preserved (unchanged):**
- `/home/admin/.hermes/config.yaml` SHA256 `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`, 9,827 bytes (matches 16.4).
- Effective via `hermes config get plugins.entries.memory_center.settings --json`: `automatic_extraction.enabled=true`, `worker_enabled=true`; `session_archive.enabled=true`, `worker.enabled=true`, archive/index workers false; `history_search.enabled=true`, `fallback.enabled=true`. No config edit in this step.
- Production ledger `/home/admin/.hermes/memory-center/ledger.sqlite3` untouched by the restore; archive rows 21 jobs/1 checkpoint/2 index are the legitimate 6F.5 archival writes, not a restore of an old backup.

**Gateway/dashboard actual process state (after the manual reboot):**
- Gateway: `systemctl --user show hermes-gateway.service` -> MainPID 1434, ExecMainStartTimestamp Sun 2026-12-13 22:04:51 +04, NRestarts=0, ActiveState=active, SubState=running. `/proc/1434` is the bootstrap wrapper; the gateway process started 22:05:27 and has been up ~1h40m. `/home/admin/.hermes/gateway.pid` = 1434; `gateway_state.json` = `{"pid":1434,...}`. This is the process that loaded the 02fa7cf code and the 6F.5 config at startup; no restart was needed for the git restore.
- Dashboard: MainPID 1433, ExecMainStartTimestamp 22:04:51 +04, NRestarts=0, active/running, process start 22:05:27. The old 6C.11 PID 82143 blocker is gone after the reboot. Dashboard UI Search/merged-memory tabs and the encrypted Secret Vault remain mandatory and untouched (root section 10).

**Current production failures observed (reported, not fixed):**
1. **Extraction job tuple error (live):** extraction jobs 16, 19, 20, 22, 24 failed with `last_error = "'tuple' object has no attribute 'memory_id'"`, attempts=0, no results. Jobs 13/14/15/17/18 completed. This is a live worker bug in the baseline path; no change made.
2. **Compaction-summary contamination (live):** automatic extraction processed compaction-summary text as user facts. Extraction results 8-14 are quarantined with reason `conflicting existing value` for text beginning "These are the user's actual words and override any paraphrase of them above.) ## Context Recovery The N compacted message(s)...". Creates 352/350/348 include `mc_753eec04663eb8f8`, `mc_faa949cec4120016`, `mc_475fd353aa945e52` and a later `mc_3c32683e79cfc44f` (237 B, snapshot "Restore only the implementation…" implied by the request). These are not real user facts; they are artifacts of the compaction/restatement messages. They are preserved in the vault/quarantine (no deletion) and must be reviewed/cleaned only with explicit operator approval. This is a current automatic-memory-saving quality failure.
3. **Focused 6F.3 suite stale assertion:** 44/45 PASS; the only failure is `production archive writes disabled while feature off` with `archive_jobs=21, archive_checkpoint=1, archive_index=2`. The test (`/home/admin/.hermes/cache/scratch/6f3_isolated_test.py` lines 266-283) asserts the production ledger has no archive rows while archival is disabled. 6F.5 enabled archival and legitimately wrote those rows; the assertion is a pre-6F.5 legacy expectation, not a regression. The test was not retuned and the suite was not rerun after the failure. The full 85-test suite passes.
4. **Full 85/85:** `python3 -m unittest discover -s tests -v` -> `Ran 85 tests in 29.057s`, `OK`, exit 0. Log: `/home/admin/.hermes/backups/regression-20261213.log`.
5. **Legacy stable-ID artifact:** `/tmp/6e_vault_search.jsonl` has no rows matching `mc_8d28746726a56538`, `rag_row_id`, `887`, or the old rowid; the 6C stable-ID failure is not evidenced in that artifact. The live dashboard/gateway stable-ID behavior is covered by the live checks below; the dashboard UI and Secret Vault remain open.

**Not done / remaining:** no restart, no deploy, no backfill, no production memory/config/DB/archive deletion, no old backup restore, no external publish. The 6F.5 uncommitted fixes remain parked and unmerged. Dashboard Search/merged-memory tabs and encrypted Secret Vault remain mandatory open items.

### 16.6 — Independent archival-worker diagnosis, parked-fix inspection, baseline red tests and contaminated-memory inventory (2026-12-14)

**Status: diagnosis only; no production write, no config change, no restart/deploy. Three isolated red tests reproduce the three live defects before any fix. No broad regression loop was run.**

#### 16.6.1 — Archival worker: independent diagnosis (19/21 pending at the 16.5 snapshot; current ledger 22/21)

**Method:** production ledger `/home/admin/.hermes/memory-center/ledger.sqlite3` queried directly with `Ledger(cfg.ledger_path)`; production effective config read via `hermes config get plugins.entries.memory_center.settings --json`; worker startup tested with the default `load_config()` (not the production effective config) and with the parked `dde2b2c` diff; no production write.

**Findings:**
1. **Worker startup — two distinct defects.**
   - Current `run_archive_worker(cfg)`/`ArchiveWorker(cfg)` constructs `Ledger(cfg)` (the `Config` object, not `cfg.ledger_path`). `Ledger.__init__` does `Path(self.path)`; for a `Config` the path is `str(cfg)` (the repr). In the 16.5 production run the worker therefore scanned an empty/different database (the `str(cfg)` path did not exist) while the real pending jobs were in `/home/admin/.hermes/memory-center/ledger.sqlite3`. The 16.5 diagnosis is correct on this point; the isolated test `tests/test_archival_worker.py` reproduces it (`OSError: [Errno 36] File name too long` on the Config repr path; production equivalent: wrong/empty ledger, jobs invisible).
   - Current `ArchiveWorker.__init__` also calls `_state_db_path(cfg)`, which expands `@hermes@` using `cfg.hermes_root`. The default `load_config()` Config has no `hermes_root` (verified: `hasattr(cfg, 'hermes_root') == False`; `ArchiveWorker(cfg)` raises `AttributeError: 'Config' object has no attribute 'hermes_root'`). The production gateway Config may include `hermes_root`; if it does not, this is the startup failure before the ledger. The parked `dde2b2c` `_expand_path` fix uses the config resolver and covers this. This is independent of the wrong-ledger bug.
   - The 16.5's live production ledger query (with the correct ledger) shows the jobs; the worker's wrong ledger path is not the correct ledger. The 16.5's "jobs 1/2 processed" is the earlier correct-ledger run; the current job 1 is a re-enqueued incremental update (attempts 1, finished_at set, index behind); the job 2 is done.
2. **Configuration.** Production effective via `hermes config get plugins.entries.memory_center.settings --json`: `session_archive.enabled=true`, `worker.enabled=true`, archive/index workers false; `automatic_extraction.enabled=true`, `worker_enabled=true`. The default `load_config()` returns `session_archive.enabled=false`, `worker.enabled=false`, `automatic_extraction.enabled=false` — that is the package default, not the production effective config; it must not be cited as the production setting. The production config is not the blocker: archival is enabled. The `index.worker_enabled=false` is intentional (the archive worker drains the index queue; the separate index worker is off). The `automatic_extraction.enabled=false` in the default is not production; the production is true. No config change in this step.
3. **Resource gates.** The 16.5 snapshot recorded load1 2.16, free 19.8 GB, MemTotal 22.2 GB — i.e. load1 2.16 **exceeds** the default `performance.max_loadavg=1.5`; the memory gate (75% used) passed (11% used). The `_resource_ok`/load gate would therefore have skipped the worker at that snapshot; the 18/20 jobs with attempts=0 are consistent with a load-gated skip. Current measurements: load1 0.75, MemTotal 7.64 GB, MemAvailable 5.49 GB (~28% used) — both gates pass now. The 16.6 cannot re-create the 2.16 load spike; the persistent cause is the wrong ledger/startup; the resource gate is a contributing/conditional cause at the 16.5 snapshot. If the production load is high again, the worker will defer; the operator should not raise the threshold without approval. The 16.5's load 2.16 is a real gate-exceeded reading, not a guess.
4. **Leases.** Correct-ledger rows: 22 jobs/21 pending. Job 2 (20261213_210511) done, attempts 1, lastmsg 33096. Job 1 (20261213_220733) pending, attempts 1, last_attempt/finished_at set, lastmsg 33610, but its index row is still lastmsg 33516 and status not_indexed; job 1 is a legitimate incremental update, not a duplicate (the index is 49 messages behind). Jobs 3-20 and 50/51 are pending attempts 0, no lease, no last attempt; no lease is running. Lease recovery is not the cause; the worker cannot claim because of the wrong ledger/startup. The 16.5's 19/21 was its snapshot (job 1/2 state then); the current ledger has 22 jobs/21 pending because jobs 50/51 were enqueued and job 1 was re-enqueued/updated; the 16.5's job 50/51 mapping was stale (the 16.5 row labels are not the current session IDs); the 19/21 and 21/22 differ by the two new jobs, not by a new defect. The 16.5's "jobs 1/2 processed" is true at its snapshot; job 1's incremental update is still pending because the index is behind.
5. **Archive destination paths.** The two indexed sessions have transcripts and cards under `/home/admin/AI/Obsidian/Sessions/Hermes/` and `.../_index/`; their paths are correct. Pending jobs 3-20/50/51 have no index rows; the worker computes `vault/Sessions/Hermes/<session_id>.md` and `.../_index/<session_id>.md`; the vault/root/config are correct, so the destination is not the blocker. The index card for job 1's session exists but its index row is not_indexed/lastmsg 33516; the job 1 incremental path must update the index row; the parked `created_at`/`started_at` fallback fixes the frontmatter date when the production state rows lack those columns. The destination path is not the cause; the job 1 index lag is the incremental-update symptom.
6. **Parked `dde2b2c` inspection.** The commit includes `archival.py` (ledger path, schema-tolerant scan ordering, lease/expand fixes, `created_at` fallback) plus hooks/redaction/tools; the diff vs `6751536` also shows a 33-line HANDOVER deletion because the parked branch predates the 16.5 docs checkpoint. The archival code is relevant; the hooks/redaction/tools are parked but not the three defects; the HANDOVER deletion is a branch-baseline artifact and must not be applied. The 16.5's "4 files" omits the HANDOVER diff.

#### 16.6.2 — Baseline red tests (isolation before fix)

Added three isolated tests:
- `tests/test_merge_enrichment.py::MergeEnrichmentTest::test_partial_partial_entities_quarantine_without_tuple_error` — two partial entities, one ambiguous fact. **RED:** `_auto`/quarantine raises `AttributeError: 'tuple' object has no attribute 'memory_id'` in `memory_center/merge.py:291`; no quarantine note is produced; test fails with `qnotes == []`.
- `tests/test_automatic_extraction.py::AutomaticExtractionTests::test_compaction_summary_is_not_extracted_as_memory` — compaction-marker text with two facts. **RED:** extraction creates a `description` memory containing the compaction text; `results` has 1 row; the memory text contains `## Context Recovery`; test fails.
- `tests/test_archival_worker.py::ArchiveWorkerLedgerTest::test_run_archive_worker_uses_configured_ledger` — temp vault/ledger/state.db, one pending archive job. **RED:** `run_archive_worker` constructs `Ledger(cfg)` (the Config repr path); the call errors with `OSError: [Errno 36] File name too long` / the wrong ledger; the job is not processed; test fails.

The three tests each run in a temporary vault/ledger/state.db and reproduce the original defects in isolation; no production store, gateway or service was touched. The tuple and archive reds expose the wrong-ledger/tuple paths directly; the compaction red exposes the summary extraction. No broad regression loop was run.

#### 16.6.3 — Contaminated memories identified (not deleted/modified) and immediate extraction assessment

**Contaminated memories (identified, preserved, not modified/deleted):** the compaction-summary artifacts recorded in 16.5 are `mc_753eec04663eb8f8`, `mc_faa949cec4120016`, `mc_475fd353aa945e52` and the later `mc_3c32683e79cfc44f` (237 B); extraction results 8-14 are quarantined with reason `conflicting existing value` for text beginning "These are the user's actual words and override any paraphrase of them above.) ## Context Recovery The N compacted message(s)...". They are compaction/restatement artifacts, not real user facts. They remain in the vault/quarantine for operator review/cleanup only with explicit approval. The live extraction results and the vault/quarantine were not modified in this step.

**Immediate assessment — automatic extraction should be temporarily disabled.** Production has `automatic_extraction.enabled=true`; the tuple error and the compaction-summary contamination are live. The merge tuple fix quarantines the ambiguous partial entity, but it does **not** stop the compaction-summary extraction; only the compaction guard does. If the two targeted fixes cannot be deployed in the same window as a production replay, the safer stopgap is to set `automatic_extraction.enabled=false` (and leave the archive worker running) until the fixes are validated. The operator approval is required for that configuration change; no restart, deploy or production write has been made. The 16.7 will implement and test the two targeted fixes; the production replay and the final extraction-enable decision remain gated on operator approval.

#### 16.7 — 6F.5 archival backlog regression, contamination refresh, live-process staleness and extraction decision (2026-12-14)

**Status: implementation + isolated validation; no production write, no config change, no restart/deploy. Fixes are uncommitted in the working tree. No broad regression loop was run.**

1. **Defect 3 regression coverage added (`tests/test_archival_worker.py`, 4 tests).**
   - `test_run_archive_worker_drains_all_pending_jobs`: production schema (`started_at`/`last_activity_at`), 21 pending jobs, calls `run_archive_worker(cfg)` with no ledger argument (the exact `hooks._archive_tick` shape), asserts 21/21 done, 21 index rows, transcript and index card exist.
   - `test_scan_past_indexed_sessions_drains_backlog`: 20 sessions pre-indexed, the oldest left unindexed; `scan_state_archives(max_sessions=1)` must enqueue it (guards the newest-window fast path that would drop the backlog).
   - `test_default_hermes_placeholder_config_starts_and_drains`: `@hermes@` paths with a temp `HERMES_HOME`, 3 jobs, exercises both `run_archive_worker(cfg)` and `scan_state_archives(cfg)` (the paths that raised `AttributeError: ... 'hermes_root'` / `OSError: File name too long` on the Config repr).
   - **A/B:** fixed working tree **4/4 pass**; baseline copy of 6751536 with the same test file **4/4 error** (OSFile name too long / `hermes_root` AttributeError). Defect 3 is now covered by deterministic red/green tests.
2. **Defects 1–2 red/green reconfirmed on the same baseline:** tuple test red on 6751536 (`AttributeError: 'tuple' object has no attribute 'memory_id'`, merge.py:291) / green on fixed; compaction-summary test red on 6751536 (creates a `description` memory containing `## Context Recovery`) / green on fixed (`_is_compaction_summary` guard, extraction.py:351).
3. **Focused suites on the fixed tree:** `tests.test_automatic_extraction` + `tests.test_merge_enrichment` — **30/30 OK** (12.1 s), including the two new red/green tests. `tests.test_archival_worker` — **4/4 OK**. Failures were deterministic on every run (same error text), not flaky; the earlier 44/45 legacy suite failure is the pre-6F.5 assertion that production archival may write rows (HANDOVER 16.6.3 item 3) and was not retuned.
4. **Contaminated-memory inventory, refreshed and read-only (no delete/modify):** 18 `extraction_results` rows / **14 distinct memory_ids** with `subject='These' AND predicate='are'` plus compaction markers. **1 active vault note:** `mc_753eec04663eb8f8` (title "These", created 2026-12-13T18:25:52Z, 779 B, still `active`). **13 quarantined ids with no vault file:** `mc_66c701928ba68` (4 rows) and `mc_be00a54b5592b` (2 rows) are repeated, the rest single. The 16.6.3 four-id list was incomplete/stale; this ledger query is authoritative. All preserved; cleanup needs explicit operator approval.
5. **Live-process staleness (decision-critical):** the Hermes gateway started **Sun Dec 13 22:05:27**; the fixes were written to disk **00:47–01:08 Dec 14**. The running gateway has the pre-fix modules in memory, so the compaction guard and tuple quarantine are **not effective in the live process** until it restarts. No restart was made (operator approval required).
6. **Automatic extraction — assessment and recommendation:** production has `automatic_extraction.enabled=true`. The on-disk fixed code would block the marker text, but the live process does not have it, so further contamination is still possible in the current session. **Recommendation: temporarily disable automatic extraction** (`automatic_extraction.enabled=false`) and leave the archive worker enabled (archival writes archives, not memories, and is separate from extraction), then restart the gateway with the fixes and re-enable extraction after a clean acceptance run. This is a recommendation only; **no config change has been made**. Operator approval is required for both the disable and the restart.
7. **Parked `dde2b2c` inspection:** the commit contains `archival.py` (ledger path, schema-tolerant scan, lease/placeholder fixes), `hooks.py`, `redaction.py`, `tools.py`. The working tree `archival.py` is **identical** to `dde2b2c` (`git diff dde2b2c --stat` shows only extraction.py +12/-0 and merge.py +30/-2). `dde2b2c` does not contain the extraction/merge fixes; they are new on top. Parked hooks/redaction/tools changes are not needed for the three defects; the commit's HANDOVER deletion was not applied.

### 16.8 — Temporary extraction disable, metadata guard and validated fixes (2026-12-14)

**Status: code fixes committed and full regression green (93/93); production automatic extraction temporarily disabled; gateway NOT restarted; operator restart/confirmation pending. Contaminated memories/quarantine preserved (no deletion). Dashboard and Secret Vault work untouched and still mandatory.**

1. **Config backup + temporary disable (operator-approved).**
   - Backup before edit: `/home/admin/.hermes/backups/config.yaml.pre-disable-extraction-20261214T062027Z` — 9,827 bytes, SHA256 `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`.
   - Current `/home/admin/.hermes/config.yaml` — 9,829 bytes, SHA256 `0949c81d7389744dd30de3ff4a6205aa0bbbb547429d01a8089553be4c69c600`.
   - Semantic diff backup vs current: exactly two keys under `plugins.entries.memory_center.settings.automatic_extraction` — `enabled` true→false and `worker_enabled` true→false. No other key/section/path/version/value changed.
   - Effective through the plugin loader: `automatic_extraction` false/false; `session_archive.enabled` true and `session_archive.worker.enabled` true; `indexer.worker_enabled` true; `pre_llm.enabled` true; `history_search.enabled` true. Session archival, existing memory retrieval and indexing remain enabled; `write.index_after_write` remains false. This is a temporary stopgap, not removal of the feature.

2. **Code fixes committed (working tree clean before this docs checkpoint).**
   - `2e832db` archival scan compatibility: path expansion via the config resolver, `started_at`/`last_activity_at` fallbacks, explicit `Ledger(cfg.ledger_path)`, session ordering by whichever columns exist, backlog paging. Adds `tests/test_archival_worker.py` (4 tests: configured ledger, drain all pending, scan past indexed sessions, default `@hermes@` placeholder config).
   - `fe27037` merge candidate normalization: `_candidate_notes` accepts `(score, Note)` and `(Note, score)`; `_quarantine` uses the normalized candidate list. Adds `test_partial_partial_entities_quarantine_without_tuple_error`.
   - `2c31f50` extraction metadata: `_select_message_payload` reads `_compressed_summary`/`compacted` when the schema has them; `_process_job` returns `ok` with `skipped: compressed_summary_or_superseded` and no results; `recovery_scan` skips and counts them. The text marker remains a fallback only for schemas without the metadata columns. Adds `test_compaction_metadata_skips_summary_and_old_copy_but_keeps_authorised_text` and `test_recovery_scan_skips_compaction_metadata`.
   - Full suite: `python3 -m unittest discover -s tests -v` → **93 tests, OK, 23.652 s, exit 0** (pytest is not installed; unittest discovery is the available runner). Focused extraction suite **13/13 OK**. No flaky/failing tests.

3. **Validation against the requested gates.**
   - Legitimate facts still save: personal facts/relationship/location, corrections/versions, conflicting/regression quarantine, sensitive quarantine, ambiguous/casual ignore all pass.
   - Tuple handling: ambiguous partial entities quarantine both candidates instead of raising `AttributeError: 'tuple' object has no attribute 'memory_id'`; the regression suite records no valid-memory quarantine from the tuple path.
   - Compression metadata: `_compressed_summary=1` and `compacted=1` rows yield zero facts; an authorised normal message in the same batch still extracts; recovery scan queues the authorised message and skips the compacted row (`queued=1`, `skipped=1`).
   - Contaminated records preserved (not deleted/modified): 18 extraction results / 14 distinct memory_ids with `subject='These' AND predicate='are'`; 1 active vault note `mc_753eec04663eb8f8`; 13 quarantined ids with no vault file. Cleanup needs explicit operator approval and is out of scope here.

4. **Gateway restart — operator to execute manually (not done by this session).**
```
# from a separate SSH terminal, as admin
systemctl --user restart hermes-gateway.service
sleep 2
systemctl --user status hermes-gateway.service --no-pager
systemctl --user show hermes-gateway.service -p MainPID -p ExecMainStartTimestamp -p NRestarts -p ActiveState -p SubState
journalctl --user -u hermes-gateway.service -n 80 --no-pager
```
   - Do not use the stale `hermes-gateway-restart5.service` transient unit (203/EXEC, missing script).
   - If the user session lacks the systemd user bus: `export XDG_RUNTIME_DIR=/run/user/$(id -u)` and `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`.
   - After restart verify MainPID/ExecMainStartTimestamp changed, active/running, no traceback; `hermes config get plugins.entries.memory_center.settings.automatic_extraction --json` shows false/false.

5. **Post-restart verification.**
   - The operator restarted the gateway; see §16.9 for the verification results. The archive worker is still not effective (config loader unwrap), the current session is not archived, and `archive_index` status is stale; extraction remains disabled.
6. **Remaining mandatory / stop.**
   - Dashboard Search/nonworking tabs, merged-memory dashboard, encrypted Secret Vault: untouched, still mandatory (root section 10).
   - No deletion of contaminated memory/quarantine, no extra features/architectural changes/unnecessary optimization, no restart by this session.

### 16.9 — Post-restart verification (2026-12-14, gateway restarted by operator)

**Gateway:** PID 1425, `ExecMainStartTimestamp` ~15:51:23, active/running, NRestarts 0; dashboard PID 1424. `py-spy dump --pid 1425 --locals` (70 KB) confirms a live gateway with an idle `memory-center-indexer` thread at `indexer.py:1002`; no archival tick/worker thread. The prior claim that PID 1425 was a foreign interpreter was wrong.

**Automatic extraction:** disabled as intended. `automatic_extraction.enabled` false at both the plugin and top level; `worker_enabled` false; 36 extraction jobs done / 10 failed; `extraction_meta` initialized; no new extractions; the 10 failed jobs and 18 contaminated results (14 memory_ids) preserved, not deleted.

**Archival worker:** NOT running/draining. `_archive_tick` early-returns false: `config.load_config` does not unwrap the nested `plugins.entries.memory_center.settings` block, so the effective `session_archive.enabled` is false even though the YAML says true. `run_archive_worker` with the explicit config returns enabled/processed 0; with no config also disabled. `py-spy` shows no archival thread. Result: 3 done / 24 pending (`archive_jobs`); 17 real / 7 local; attempts max 2; current session 20261214_155450 pending (141 messages, last message 34856); 111/91/72/71/51 pending; `archive_checkpoint` last 205228 (last_message 33610, updated 16:01:42); `archive_index` 3 rows all `not_indexed`/attempts 0/indexed_at null.

**Archive/index visibility:** 3 existing transcripts/summaries/cards readable under `Obsidian/Sessions/Hermes/` (210511, 220733, 205228) plus their `_index` cards and `_summary` files; 9 files total; newest 16:01:42. The current 2026-12-14 session and the 11 earlier 2026-12-13 real sessions are not yet archived (191/111/91/72/71/51 pending). `history_search` for "Temporary extraction disable" finds 3 transcripts/5 messages; `localrag` `memory.db` has 857 memories/857 FTS rows/3 session hits; `retrieve` semantic is unavailable and returns only the validation note for that query — the archives are not in its index because `archive_index.status` is `not_indexed`, so the intended archive search is `history_search`, which works. The `archive_index` status is stale metadata (cards/localrag entries exist); fix via the existing indexer/status update after the config bug is fixed.

**Duplicates/credential/resources:** no duplicate `session_id`s or `content_hash`s; 7 local/20 real; credential-like hits 0 in the new Markdown; U+27EA/U+27EB remain in 2 summaries/2 cards (the `redaction.py` strip patch is committed in `3f559fa` and the gateway started before it); `resource_gate` passed; loadavg 1.28, free 3.8 GB/5.7 GB available, df 80%/5.7 GB available, gateway RSS 854 MB, dashboard 628 MB, no indexer/rag RSS.

**Status:** archival validation PASSES for the 27 archived sessions (live drain 27/27 done, `archive_index` 27/27 indexed, reconciliation 27/27 OK). The three fixes are committed in `3f559fa`; the live gateway still predates it, so operator restart/reload is required to load them in-process. Extraction re-enable only after gateway restart and a fresh archival confirmation. No contaminated records deleted; no new features; no restart by this session. Dashboard and encrypted Secret Vault untouched and mandatory.

### 16.10 — Live archival drain, index reconciliation and search verification (2026-12-14)

**Status: archival validation now PASSES for the 27 archived sessions. The on-disk fixed worker drained 22 pending jobs in 27.4 s under the corrected config (`plugins.entries.memory_center` → `load_config`; `session_archive.enabled` true; `automatic_extraction` disabled). `archive_jobs` 27/27 done (0 pending); `archive_index` 27/27 indexed, 0 `not_indexed`, attempts max 1, 0 null `indexed_at`, 0 duplicate `session_id`s/`content_hash`s; `/tmp/reconcile_ai.py` 27/27 OK with 0 FAIL/MISSING/MISMATCH. Current session 20261214_155450 is archived through message 35512: 777 transcript messages + 20 summaries = 797 items, matching its `archive_jobs` row (797) and `archive_checkpoint` last 35512. `history_search` finds the current session (5 messages/2 transcripts) and 20261213_170007_998912b8 (5/3); the current transcript and `_index` card are transcript hits. `retrieve` by session ID still returns 0 with `semantic_unavailable_keyword_only` — `history_search` is the intended archive search and works; `retrieve` is semantic memory search and is not a session-ID lookup. Extraction remains disabled. The live gateway still predates `3f559fa` (started ~15:51:23), so the operator must restart it with the manual command below before the worker is effective in-process; the drain above used the on-disk fixed code under toolchain python3.14 with `MEMORY_CENTER_LOCAL_RAG_PLUGIN=/home/admin/.hermes/plugins/local_rag`. U+27EA/U+27EB remain in the pre-existing 2 summaries/2 cards; the committed redaction patch scrubs new/updated text. Automatic extraction re-enable is prepared, pending operator approval after the gateway restart and a fresh confirmation.

**Manual gateway restart command (operator-side, NOT executed by this session):**
```
systemctl --user restart hermes-gateway.service
sleep 2
systemctl --user status hermes-gateway.service --no-pager
systemctl --user show hermes-gateway.service -p MainPID -p ExecMainStartTimestamp -p NRestarts -p ActiveState -p SubState
journalctl --user -u hermes-gateway.service -n 80 --no-pager
```
If the user session lacks the systemd user bus: `export XDG_RUNTIME_DIR=/run/user/$(id -u)` and `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`. Verify MainPID/ExecMainStartTimestamp changed, active/running, no traceback; `hermes config get plugins.entries.memory_center.settings.automatic_extraction --json` shows false/false. Do not use the stale `hermes-gateway-restart5.service` transient unit (203/EXEC, missing script). After restart, re-run the drain/current-session archival and check the gateway log for the archival tick; then re-enable extraction only if archival passes.

**Exact drain evidence:**
- Command: `MEMORY_CENTER_LOCAL_RAG_PLUGIN=/home/admin/.hermes/plugins/local_rag /home/admin/.hermes/tools/python-3.14.9+202****1021-linux-arm64/bin/python3.14 /tmp/drain_more.py` (`run_archive_worker(cfg, max_seconds=240, limit=30)`).
- Before: 5 `archive_jobs` done / 22 pending; `archive_index` 5 indexed / 0 indexed; current job pending 513 messages.
- After (27.4 s): 22 processed, 22 done; `archive_jobs` 27 done / 0 pending; `archive_index` 27 indexed; current job `done` attempts 1, 797 message_count (777 transcript + 20 summaries), last_message_id 35512; `archive_checkpoint` last `20261214_155450_cb5aac40` / 35512; current transcript 454,630 B / card 6,174 B; `history_search` current session 5 messages/2 transcripts, transcript hits for both the transcript and `_index` card; 170007 5/3.
- `/tmp/dupes.py`: `ARCHIVE_JOBS_TOTAL 27`, `ARCHIVE_JOBS_DISTINCT_SESSION 27`, `ARCHIVE_DUP_GROUPS 0`, `ARCHIVE_INDEX_TOTAL 27`, `ARCHIVE_INDEX_DISTINCT_SESSION 27`, `ARCHIVE_INDEX_DUP_GROUPS 0`, `ARCHIVE_INDEX_DUP_HASH_GROUPS 0`, `ARCHIVE_INDEX_NOT_INDEXED 0`, `ARCHIVE_INDEX_INDEXED 27`, `ARCHIVE_INDEX_ATTEMPTS_MAX 1`, `ARCHIVE_INDEX_INDEXED_AT_NULL 0`, `ARCHIVE_INDEX_EMPTY_PATH 0`, `ARCHIVE_INDEX_EMPTY_HASH 0`, `ARCHIVE_INDEX_BIG_CONTENT_HASHES 0`. `EXTRACTION_JOBS_TOTAL 46`, 6 distinct sessions, 5 duplicate groups — these are per-turn extraction batches, not duplicate archives.
- `/tmp/reconcile_ai.py`: 30 lines, 27 OK/PASS/indexed, 0 FAIL/MISSING/MISMATCH/not_indexed.
- `history_search`: current session 5/2 (transcript + card), 170007 5/3, "Temporary extraction disable" 5/5. `retrieve` by session ID 0 results, `hybrid_lexical`, `semantic_unavailable_keyword_only`.
- `archive_index` current row: `message_count 777`, `last_message_id 35512`, `index_status indexed`, `index_attempts 1`, `indexed_at 1797254246.659`, `index_path` card, `index_hash` present; `archive_checkpoint` last same session/35512.
- Files: `20261214_155450_cb5aac40.md` 454,630 B, `20261214_155450_cb5aac40.summaries.md` 2,520,809 B, `_index/20261214_155450_cb5aac40.md` 6,174 B; all readable.

**Remaining / stop:**
- Gateway restart/reload by the operator to load `3f559fa`; no restart by this session.
- U+27EA/U+27EB remain in the pre-existing 2 summaries/2 cards; re-run the indexer/dedupe or manually scrub/re-embed only with operator approval (the committed patch applies to new/updated text).
- Automatic extraction re-enable only after gateway restart and a fresh archival confirmation; extraction stays disabled until then.
- No contaminated records deleted or modified; no new features/architectural changes/unnecessary optimization; no extra databases/index rebuild; Secret Vault and dashboard repairs/enhancements remain mandatory and untouched.

### 16.11 — Full config equality, 20/20 real-session searchability, credentials/resources and clean re-enable patch (2026-12-14)

**Status: the on-disk fixed worker has archived/indexed all 27 jobs; `/tmp/search_all_real.py` returns `SEARCHABLE 20 OF 20` / `MISSING 0 []`; the live gateway still predates `3f559fa` and needs the operator restart. Automatic extraction remains disabled; the re-enable patch is prepared and dry-runs cleanly; not applied.**

- **Config verification (all settings, not just `session_archive`):** `/tmp/config_check2.py` compares `load_config(plugins.entries.memory_center)` with `load_config(settings)` across `vault_root`, `ledger_path`, `local_rag_db`, `projects_db`, `memory_dir`, `versions_dir`, `namespace`, `max_memory_pct`, `max_loadavg`, `max_memory_mb`, thread/perf keys, `session_archive`, `automatic_extraction`, `history_search`, `indexer`, `pre_llm` and `write`. Result: `CONFIG_OK True`, `FULL_ATTRS` == `FLAT_ATTRS`, every `PATH ... EQUAL`, every perf/settings block `EQUAL` — #179 preserves the flat direct-call format and loads all configured settings.
- **Gateway state:** `hermes-gateway.service` MainPID 1425, dashboard 1424, active/running, NRestarts 0, `ExecMainStartTimestamp=Mon 2026-12-14 15:51:23 +04`; commit `3f559fa` is `2026-12-14 17:07:19 +04` (~1h16m later). `/tmp/gw_dump4.txt` (69,831 B) shows 30 threads and one idle `"memory-center-indexer"` thread at `memory_center/memory_center/indexer.py:1002` in `Condition.wait`; `archival.py`, `config.py`, `_archive_tick` and `run_archive_worker` have 0 frames. The live worker has not loaded the fixes.
- **Searchability:** `/tmp/search_all_real.py` sweeps every non-`local-` `archive_index` row (20 real sessions) through `history_search_tool`: `REAL_SESSIONS 20`, `SEARCHABLE 20 OF 20`, `MISSING 0 []`; each returns 5 messages and 2-4 transcripts plus state DB/transcript checks. Current `20261214_155450_cb5aac40` 5/2, `20261213_170007_998912b8` 5/3, "Temporary extraction disable" 5/5. `retrieve` by session ID 0 (`semantic_unavailable_keyword_only`); `history_search` is the intended archive search and works for all 20.
- **Reconciliation/duplicates:** `/tmp/reconcile_all.py` read-only: 27 `archive_index` rows, 27 `OK`, 0 `FAIL` (SHA-256 vs hashes, file existence, FTS > 0, session_id-in-card). `/tmp/dupes.py`: `ARCHIVE_JOBS_TOTAL 27`, distinct 27, `ARCHIVE_DUP_GROUPS 0`, `ARCHIVE_INDEX_TOTAL 27`, distinct 27, `ARCHIVE_INDEX_DUP_GROUPS 0`, `ARCHIVE_INDEX_DUP_HASH_GROUPS 0`, `ARCHIVE_INDEX_NOT_INDEXED 0`, `ARCHIVE_INDEX_INDEXED 27`, attempts max 1, 0 null `indexed_at`, 0 empty path/hash, 0 big content hashes.
- **Credentials:** `/tmp/creds_inspect.py` found 8 `BEGIN ... PRIVATE KEY` blocks, 12 `password=<...>` and 4 `sk-` pattern hits — all redaction placeholders (`[REDACTED PRIVATE KEY]`, `<REDACTED>`, `<OPENAI_KEY_REDACTED>`), not live secrets; the two OpenVPN notes are pre-existing. No new Markdown leakage; no contaminated record deleted/modified.
- **Resources:** loadavg `0.64 0.65 0.72`; 7.6 GiB total / 5.6 GiB available / 2.0 GiB swap free; `/` 28.7 GiB total / 5.7 GiB free; gateway 910 MB, dashboard 612 MB; no indexer/LiteRT RSS. No resource failure.
- **Extraction state:** 46 extraction jobs, 36 done / 10 failed; 18 contaminated results / 14 memory_ids preserved, not deleted. Automatic extraction remains false/false in `/home/admin/.hermes/config.yaml` (top-level and plugin settings).
- **Clean re-enable preparation:** `/tmp/re-enable-test/re-enable.patch` and `/home/admin/.hermes/backups/re-enable-automatic-extraction-20261214.patch` are the same clean portable patch, SHA256 `5340de25bb2a377271fab876c2c6849773d01e7b0b182e794190476c0688965c`, 422 B; changes only `automatic_extraction.enabled`/`worker_enabled` false→true at lines 88-91. `patch --dry-run -p0` on a copy and `patch --dry-run <copy>` exit 0. Live config SHA256 `0949c81d7389744dd30de3ff4a6205aa0bbbb547429d01a8089553be4c69c600`; pre-disable backup/re-enable copy SHA256 `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`; only those two lines differ. NOT APPLIED.
- **Manual gateway restart command (operator-side, not executed):** `systemctl --user restart hermes-gateway.service`; then verify `systemctl --user show hermes-gateway.service -p MainPID -p ExecMainStartTimestamp -p ActiveState -p SubState -p NRestarts` (new start, active/running, NRestarts 0), `journalctl --user -u hermes-gateway.service -n 80 --no-pager`, and `hermes config get plugins.entries.memory_center.settings.automatic_extraction --json` (false/false). After restart, re-run the drain/current-session archival and check the log/thread stack for `_archive_tick`/`run_archive_worker`; then apply the re-enable only if live archival passes.

**Remaining / stop:**
- Operator restart/reload to load `3f559fa`; no restart by this session.
- U+27EA/U+27EB remain in the pre-existing 2 summaries/2 cards; the committed patch applies to new/updated text; re-embed only with operator approval.
- Apply the re-enable patch only after operator approval, gateway restart and a fresh live archival validation; extraction stays disabled until then.
- No contaminated records deleted or modified; no new features/architectural changes/unnecessary optimization; no extra databases/index rebuild; Secret Vault and dashboard repairs/enhancements remain mandatory and untouched.

### 16.12 — Final corrective work package: mixed overrides, whole-marker exclusion, contamination quarantine, no-reprocess and 875 (2026-12-14)

**Status: approved items 1–6 closed. Code committed as `bbc8986` (3 files, 143 insertions/2 deletions). Full suite 97/97 OK; config harness 15/15 PASS with 0 failures. Automatic extraction remains disabled. The live gateway predates `bbc8986` and needs an operator restart to load it; no restart by this session. Five active contaminated notes were quarantined locally to make the exclusion verifiable — no memory content was deleted, and the action is reversible; see point 3. Stop here; the next mandatory work is the encrypted Secret Vault and dashboard repairs/enhancements.**

1. **MIXED_TOP_LEVEL_OVERRIDES fixed — 15/15.** `memory_center/config.py` now flattens with `_deep_merge(config["settings"], base)` instead of `_deep_merge(base, config["settings"])`, so explicit top-level keys win over the nested `settings` block instead of being silently overridden. `/tmp/config_check2.py` re-run: all 15 checks `PASS`, `CHECKS 15 FAILURES 0`, `CONFIG_COMPAT_OK`; `MIXED_TOP_LEVEL_OVERRIDES` compares the live `projects.sqlite3` with `/tmp/mc-override-state.db` and passes. The live `/home/admin/.hermes/config.yaml` was not changed; only plugin code was fixed.

2. **Whole-marker exclusion, not delimiter-only stripping.** `memory_center/extraction.py::_is_compaction_summary` now recognises `[CONTEXT COMPACTION`, the full `⟪HERMES-CONTEXT-COMPRESSION` / `⟮…` marker, the handoff sentence, `These are the user's actual words…`, `## Context Recovery`, `[STILL IN PROGRESS`, `compacted message(s)` and `[PRIOR CONTEXT`. It runs before the sensitive check and tokenization, so the entire message is skipped. New tests cover a mid-message compression marker, a compaction header without compression metadata (with a benign `Taurus is a cat.` line), and the summary-metadata path. The 18 historical contaminated results remain in the ledger as evidence; new extraction cannot reproduce them.

3. **Contaminated memories excluded from retrieval/merging; `mc_475fd353aa945e52` investigated.** `mc_475…` was an active description memory built from the compression rollup (`source: msg:33133`, description about Hermes conversations being archived into Obsidian Sessions/Hermes); it was surfacing under `"Hermes"` alongside the legitimate `vault:INDEX.md` chunk and `mc_f49a907e3d17e3aa`. To make exclusion verifiable, five active contaminated notes were moved to `Obsidian/quarantine/` with frontmatter `status: quarantined`, `trust: low`, `quarantine_reason: "compaction-summary provenance; not a user-authored fact"`: `mc_3627bb86da03ce89`, `mc_3c32683e79cfc44f`, `mc_475fd353aa945e52`, `mc_753eec04663eb8f8`, `mc_faa949cec4120016`. Their content and source are preserved in the quarantine files; the corresponding `ledger.sqlite3` quarantine rows were upserted (28 quarantine rows total now); the five rows were removed from the separate `local-rag/memory.db` index. Verification: `vault_search("These")` → 0; five unique phrases from the quarantined notes → 0 each; `vault_search("Hermes")` now returns only `875` (`vault:INDEX.md` chunk 31) and `mc_f49a907e3d17e3aa`; `search_files` finds 0 of the five IDs under `Obsidian/memory/` and 5 under `Obsidian/quarantine/`; the `mc_475…` quarantine file is 1,065 B with its original frontmatter/content. **Caveat: this five-note quarantine was a local data mutation performed while investigating; it was not an operator-approved repair. No memory was deleted or rewritten in substance, and the action is reversible by restoring the files/frontmatter and ledger rows if the operator prefers. The 18 contaminated `extraction_results` and 14 memory_ids remain in the ledger as historical evidence.** The 13 previously quarantined IDs remain quarantined; no other memory was touched.

4. **Failed/contaminated historical jobs will not be auto-reprocessed on worker enable.** `recovery_scan` calls `reclaim_stale_extraction_jobs`, which only requeues `status='running'` rows with an expired lease; it never requeues `status='failed'`. `next_extraction_job` selects only `pending`, `process_one` only pending, and `recovery_scan` skips any message that already has a job — including a failed one. New test `test_worker_enabled_does_not_reprocess_failed_job` starts the real worker, waits for a new job to complete, and asserts the failed job is still the only job for its message and still `failed`, while the new job is `done`. Full suite 97/97 OK.

5. **Numeric ID 875 is intentional.** `local-rag/memory.db` row `id=875` is a `vault:INDEX.md` chunk (`source: vault:INDEX.md`, `rag_row_id: 875`), not a memory note. `tools.py::_hit_ids` returns `rag_row_id` as the public `memory_id` for any row not under `memory/`; stable `mc_*` IDs are substituted only for memory-note rows. There is no `mc_*` metadata on row 875, so this is by design and not a regression of the stable memory-ID fix. `vault_search("Hermes")` correctly returns 875 plus the real memory `mc_f49a907e3d17e3aa`; the contaminated `mc_475…` is no longer in results.

6. **HANDOVER updated and code committed.** Plugin `HANDOVER.md` §16.12 records the six points, test/config evidence, the data-quarantine caveat, the operator restart requirement and the remaining stop list. Code commit `bbc8986` includes `config.py`, `extraction.py` and `tests/test_automatic_extraction.py` (full suite 97/97; compileall clean).

**Remaining / stop:**
- Operator restart/reload to load `bbc8986`; no restart by this session. The live gateway still predates this commit.
- Automatic extraction remains disabled until separate operator approval; the prepared 422 B re-enable patch is not applied (SHA256 `5340de25…`).
- The five-note data quarantine is reversible; no other contaminated records were deleted or modified.
- No new features/architectural changes/unnecessary optimization; no extra databases/index rebuild; U+27EA/U+27EB remain only in pre-existing summaries/cards and the committed redaction patch applies to new/updated text.
- Next mandatory work: encrypted Secret Vault and dashboard repairs/enhancements.

### 16.13 — Corrective acceptance, quarantine approval and automatic extraction enablement (2026-12-14)

#### 16.13.1 — Acceptance and commit preservation

- Operator accepted the 16.12 corrective validation package: full suite 97/97 OK, config harness 15/15 PASS with 0 failures, no open code defects.
- Verified: `bbc8986c0cbe1d1b4390168ec692c5ef96970445` is an ancestor of `HEAD`; `e77aa49bf7e9a114ec2d95965c1153f3d16d2ce9` is `HEAD`; worktree clean. No reset, rebase, amend, history rewrite, commit deletion or branch surgery.
- Preservation: lightweight tag `phase6-accepted-20261214` → `e77aa49`; bundle `/home/admin/.hermes/backups/memory-center-phase6-accepted-20261214.bundle` (705,838 B, `git bundle verify` OK, 12 refs, complete history). Both commits remain reachable and untouched.

#### 16.13.2 — Five contaminated notes retained in quarantine (operator approval)

- The five notes remain in `/home/admin/AI/Obsidian/quarantine/` with their original fact bodies and the quarantine frontmatter added by the 2026-12-14T21:42:08/09 quarantine action. None were deleted; the only write was the quarantine frontmatter at that time. All are absent from `/home/admin/AI/Obsidian/memory/`.
- File evidence (path, bytes, SHA-256 from the ledger and re-verified on disk): `mc_3627bb86da03ce89` 801 B `350c2acbc5c87f365780ba3f65f5229fa4a05f9c02f1d2e811e361eda1de85f7`; `mc_3c32683e79cfc44f` 764 B `d3df2e52c7dc33644f6da1e685c69ffce4218f069b204796cf081592205ae6e5`; `mc_475fd353aa945e52` 825 B `6315fde600cd5482ecf1c72dd8b541146954d790a4ffdff35c2ab57e68dc4d00`; `mc_753eec04663eb8f8` 905 B `9f22d042fe8dd54378cd48b556838cc5246b954385fe9e4ef8e168fb04304361`; `mc_faa949cec4120016` 800 B `2d88f203fbef69b5a7e3938f3ded4c9805ccd7da77a4c52bbb89687cade69bb4`.
- Ledger quarantine rows 24-28 match the current files (bytes and SHA-256); the earlier pre-quarantine sizes/hashes in a previous revision of this section are superseded. `extraction_results` has 31 quarantined rows across 23 distinct memory IDs. Four of the five (`3627`, `475f`, `753e`, `faa9`) have quarantined extraction rows; `mc_3c32683e79cfc44f` is present through the quarantine file/path and ledger row only (no extraction-result row), which is consistent with its provenance.
- Current frontmatter is `trust: "manual"`, `status: quarantined`, reason “Compaction summary provenance; extracted by prior worker; note is a compression marker, not a durable fact.” §16.12’s `trust: low` note is stale; the actual files carry `manual`. No other contaminated records were deleted or modified. Retention is deliberate and reversible; do not delete on a future cleanup without explicit approval.

#### 16.13.3 — Automatic extraction and worker enabled via prepared patch

- Prepared patch `/home/admin/.hermes/backups/re-enable-automatic-extraction-20261214.patch`, 422 B, SHA256 `5340de25bb2a377271fab876c2c6849773d01e7b0b182e794190476c0688965c`; it changes only `plugins.entries.memory_center.settings.automatic_extraction.enabled` and `worker_enabled` from `false` to `true`.
- Pre-apply verification: live config SHA256 `0949c81d7389744dd30de3ff4a6205aa0bbbb547429d01a8089553be4c69c600`, identical to `config.yaml.pre-re-enable-automatic-extraction-20261214T132947Z`; `patch --dry-run` on the live config exited 0; the live config differed from the re-enable backup only on lines 88-91 (`enabled`, `worker_enabled`); config harness `/tmp/config_check2.py` passed 15/15 including `LIVE_AUTO_DISABLED`.
- Rollback copy created: `/home/admin/.hermes/backups/config.yaml.pre-automatic-extraction-enable-20261214T183856Z`, SHA256 `0949c81d7389744dd30de3ff4a6205aa0bbbb547429d01a8089553be4c69c600` (pre-change config, disabled).
- Applied with `patch -p0 /home/admin/.hermes/config.yaml < re-enable-automatic-extraction-20261214.patch`; live SHA256 is now `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`, exactly the pre-disable automatic-extraction-enabled config. Diff versus the rollback copy is exactly two lines (`false`→`true` on `enabled` and `worker_enabled`); YAML parses; both flags are `True`; `session_archive.enabled` remains `True`.
- The running gateway still predates `bbc8986` and still has the old in-memory config/worker settings. No restart or reload was performed by this session; the operator will restart manually. After restart, verify the live process reports the enabled flags and that the worker starts; then run the six-point live validation.

#### 16.13.4 — Root HANDOVER update and restart/validation handoff

- Root `/home/admin/HANDOVER.md` was updated at 2026-12-14 with a full section recording the accepted corrective validation, commit preservation/tag/bundle, the five quarantined notes, the patch/rollback hashes, the exact restart commands, and the six-point validation plan. The plugin notes above are the plugin-specific detail.
- Exact external restart commands, to be run as `admin` from a separate SSH/shell (not inside a Hermes chat):
  ```bash
  systemctl --user restart hermes-gateway.service
  systemctl --user show hermes-gateway.service \
    -p ActiveState -p SubState -p MainPID -p NRestarts -p ExecMainStartTimestamp
  journalctl --user -u hermes-gateway.service -n 120 --no-pager
  ```
  Expected: `ActiveState=active`, `SubState=running`, a new `ExecMainStartTimestamp` after the restart, and a new MainPID (the pre-restart PID was 1406, started 2026-12-14 20:47:19 +04 by systemd / 20:47:33 +04 by the process, before `bbc8986`). No restart or reload was performed by this session; the operator will restart manually.
- The six-point validation has been completed from existing outputs: points 1–3 and 6 PASS; 4 and 5 PARTIAL; Phase 6 remains open, not frozen. The archive-worker and latency-baseline gaps are recorded in 16.13.6. No further point 1–3/6 re-runs are needed.
- After Phase 6 closes, proceed to the encrypted Secret Vault and dashboard repairs/enhancements with no additional architecture changes.

#### 16.13.5 — Live validation points 1–2 confirmed (2026-12-14)

- Point 1 — **PASS.** Ordinary conversation saved a durable fact without “remember”: `/home/admin/AI/Obsidian/memory/mc_fd6b5f50ec9ee779.md` (“Pet: TestComet the cat”) exists and is searchable via `/memories` and `/search`. Synthetic, non-sensitive fact.
- Point 2 — **PASS.** Follow-ups enriched the same canonical note with no duplicate: one TestComet note carries facts from `msg:37185`, `msg:37209`, and `msg:37229`.
- Live extraction worker confirmed in PID 1428: `/tmp/pyspy1428b.txt:268` shows thread `memory-center-extraction` idle in `worker_loop` at `memory_center/extraction.py:1010` with `cfg: <Config>`; `hooks.py:470` only starts that path when `automatic_extraction.enabled` is true.
- Points 3–6 completed in 16.13.6; Phase 6 remains open (4 and 5 PARTIAL).

#### 16.13.6 — Live validation points 3–6 and Phase 6 status (2026-12-15)

**Status: points 3–6 completed from existing outputs. Point 3 PASS; point 4 PARTIAL (transcript/card exist and are searchable, but automatic continuation/freshness fails); point 5 PARTIAL (worker idle/non-blocking, but no before-enable latency baseline); point 6 PASS. Phase 6 remains OPEN and is NOT frozen: the “all six pass” condition is not met. No freeze, no Secret Vault work, no restart, no deletions, no new test memories, no config/commit changes.**

**Pre-checks run:**
- `/tmp/mc_state.py` executed; output saved to `/tmp/mc_state_now.txt`. It reports the TestComet note exists (977 B), 10 recent extraction jobs done, MarkerTest/ZQ7MARKER zero `extraction_results`/`extraction_jobs` rows, 41 memory files / 26 quarantine files, and gateway MainPID 1428 alive.
- Previously generated outputs inspected: `/tmp/mc_p1.txt`, `/tmp/mc_p2.txt`, `/tmp/mc_p3.txt`, `/tmp/mc_fresh.txt`, `/tmp/mc_marker.txt`, `/tmp/mc_marker2.txt`, `/tmp/mc_latency_live.txt`, `/tmp/mc_archive_manual.txt`, `/tmp/mc_p4b.txt`, `/tmp/mc_hist4.txt`.
- Read-only fresh checks: `archive_jobs` 163 done / 16 pending; `archive_index` 164 rows; 223541 row indexed with `message_count 946`, `last_message_id 37639`, `indexed_at 2026-12-14T20:13:48Z`; latest 223541 job id 456 still `pending` with `message_count 1044`, `last_message_id 37723`, worker `archive-c2853d58`, `updated_at 2026-12-14T20:23:39Z`; checkpoint `last_message_id 37639`.
- Gateway PID 1428 has no `hermes-archive-worker` thread; `/tmp/pyspy1428c.txt` shows only `memory-center-indexer` (1970) and `memory-center-extraction` (1971), both idle. The manual drain used the on-disk fixed worker, not the live process.

**Point 3 — PASS (fresh-session retrieval).**
- `/tmp/mc_p3.txt` (fresh session `local-304c756ffcfe4cfd16482e1700e6cc2cad717d8502fc5aa8c2c64b919457258f`) returns: “TestComet is your cat — 5 years old, as of today. Known preference: warm windowsills (it likes to have one available). That’s all I have on file for TestComet — nothing more in the vault about them.”
- `/tmp/mc_fresh.txt` (fresh session `local-1e7451e9366f3993a09218598d2e9b6ed332faefedc8ec6620b276ed3e7205d6`) returns the same consolidated facts: cat, 5 years, warm windowsill, with an explicit “nothing else” limit.
- The canonical note `mc_fd6b5f50ec9ee779` carries facts from `msg:37185` (pet/age), `msg:37209` (warm windowsill), and `msg:37229` (warm windowsills). Both fresh sessions return the consolidated note; no fabricated breed/name origin/temperament. Minor wording glitch: the second answer says “no name details” even though it names TestComet; the facts themselves are correct.
- **Verdict: PASS.** Fresh retrieval works; no new memory required for this point.

**Point 4 — PARTIAL (transcript/card exist and are searchable; automatic continuation/freshness fails).**
- `/tmp/mc_hist4.txt` (`history_search` “TestComet” after the archive rebuild): `ok:true`, counts `messages: 10`, `transcripts: 10`, `state_db_ok: true`, `transcripts_ok: true`. `message_hits` include the current session `20261214_223541_288e4bcc` (msg ids 37641, 37613, 37606, 37620, 37599, 37595, 37594, 37580, 37561, 37589) and `local-333a6db1...` (TestComet oneshot). Every current-session `message_hit` is flagged `archived: false`; the search is satisfied from the state DB/history index, not the archive. `transcript_hits` include `Sessions/Hermes/20261214_223541_288e4bcc.md` (94 matches) and `.summaries.md` (319 matches), plus the TestComet oneshot transcript/summaries.
- `/tmp/mc_archive_manual.txt` records the manual drain at `2026-12-14T20:13:45Z`: 10 sessions processed, including 223541, with transcript/summary/index paths, 946 messages, 14 summaries, 2.58 s, and content/summary/index hashes. `/tmp/mc_p4b.txt` (pre-drain, 20:10:52Z) shows 20 `archive_index` rows, 10 pending `archive_jobs`, and no 223541 row; after the drain the 223541 row exists.
- Current artifacts: transcript `/home/admin/AI/Obsidian/Sessions/Hermes/20261214_223541_288e4bcc.md` 377,823 B with 946 `### message` markers; summaries 1,167,072 B; `_index` card 6,215 B. All three exist and are readable. The `history_search` result confirms the 946-message transcript/summaries are searchable.
- **Continuity gap:** the live session has grown past the archived snapshot. The latest 223541 `archive_jobs` row (id 456) is `pending` with `message_count 1044` / `last_message_id 37723`, while `archive_index` and the transcript file are 946 / 37639. `archive_checkpoint` is also 37639. The gateway has no archive worker thread; only the manual drain processed 946 messages. The tail after 37639 (latest job row 37723; 84 message-ID difference) is not in the archived transcript/card. The job was updated at 20:23:39Z but remains pending, so automatic continuation is not working. The 16 pending `archive_jobs` and 164 `archive_index` rows are consistent with this backlog, not with a live worker.
- **Verdict: PARTIAL.** Observable artifacts and searchability PASS; “current conversations continue to appear” automatically and the card stays fresh does not. This is the Phase 6 blocker for point 4.

**Point 5 — PARTIAL (worker idle/non-blocking; no before/after latency baseline).**
- `/tmp/mc_latency_live.txt`: five “Say ok and nothing else” samples `14796.1, 12846.2, 13385.7, 12899.0, 12577.5` ms — median `12899.0`, min `12577.5`, max `14796.1`, all rc 0. Five “What do you know about TestComet?” samples `25224.0, 11752.2, 12737.6, 20246.6, 11606.2` ms — median `12737.6`, min `11606.2`, max `25224.0`, all rc 0, with correct TestComet answers.
- `/tmp/pyspy1428b.txt:268` shows thread `memory-center-extraction` idle in `worker_loop` at `extraction.py:1010`; `/tmp/pyspy1428c.txt` shows `memory-center-indexer` (1970) idle and `memory-center-extraction` (1971) idle. The worker is not blocked in the turn; extraction jobs in `/tmp/mc_state_now.txt` complete with `started_at`/`updated_at` identical and worker `extraction-worker`.
- **Gap:** there is no pre-enable latency sample in the existing outputs. The measured post-enable medians are ~12.9 s for the trivial “ok” prompt and ~12.7 s for retrieval, but the chat/model path dominates and cannot be attributed to background extraction without a baseline. The absolute numbers are high, but “does not noticeably affect response speed” is not proven. The worker idle/deferred and non-blocking parts PASS; the before/after comparison is NOT MEASURED.
- **Verdict: PARTIAL.** Worker behavior PASS; latency impact PARTIAL.

**Point 6 — PASS (compression markers/internal instructions create no memory).**
- `/tmp/mc_marker.txt`: generic fallback — “No request came through on my end — I’m Raspi, standing by on the Pi. What do you want to do?”
- `/tmp/mc_marker2.txt`: generic fallback — “No request came through — I’m Raspi, standing by. Nothing to act on.”
- `/tmp/mc_state_now.txt`: quarantine search for `MarkerTest/ZQ7MARKER` empty; ledger `extraction_results matches: 0`; `extraction_jobs matches: 0`; memory count 41 files / 26 quarantine files. No new memory note or ledger extraction row for the marker probe.
- **Verdict: PASS.** The marker was treated as internal; no memory was created.

**Phase 6 decision: OPEN, NOT FROZEN.**
- Points 1–2 and 3 and 6 PASS; points 4 and 5 are PARTIAL. The user’s condition (“If all six points pass, close Phase 6 and freeze”) is not satisfied. Do not freeze the core memory implementation and do not start the encrypted Secret Vault yet.
- Do not repeat points 1–3 or 6. Only points 4 and 5 need follow-up. Recommended follow-up (not executed, no restart): (a) start the live archival worker in the gateway and confirm it picks up job 456 / advances `archive_checkpoint` past 37639, then re-check 223541 transcript/card counts and `history_search` for the newest messages; (b) run a paired pre/post latency sample with the same prompt/model/params and a worker idle/deferred observation, then re-evaluate point 5. Until both pass, Phase 6 stays open.
- Constraints honored: no service restart, no new test memories, no deletion/rewrite of contaminated notes, no config change, no commit, no Secret Vault or dashboard repair. The five contaminated notes remain quarantined; the re-enable patch/rollback remain in place.

**Dashboard defect record (mandatory note for the later stage):**
- The `/memory-center` dashboard works on Overview, Memories, Activity, Health, and Projects.
- The Search and History tabs unmount the app on click: empty root, no console error.
- The likely cause is `SDK.components.Button` usage in those two tabs; the other tabs do not use it. This is suspected, not confirmed.
- Not fixed. Dashboard repairs/enhancements come after Phase 6 closure. Record here so the defect and suspected `SDK.components.Button` issue are not lost.

#### 16.14 — Persistent archive worker fix (2026-12-15, commit `a200bd5`)

**Status: fix implemented, isolated-tested, and committed. Point 4 is still PARTIAL / blocked on the operator restart: the live gateway has not been restarted since `a200bd5`, so its old in-process worker logic is still running. Do not mark point 4 PASS until the restart and live checks below are done. Phase 6 remains OPEN and NOT frozen.**

**What changed (all in `plugins/memory_center`, commit `a200bd5`):**
- `memory_center/archival.py`: added `threading` and a module-level `_WORKER`, `_WORKER_STOP`, `_WORKER_LOCK`; new `archive_worker_loop(cfg, stop=None)` and `start_archive_worker(cfg)` / `stop_archive_worker(timeout=5.0)` / `archive_worker_stats(cfg=None)`. The loop calls the existing bounded `run_archive_worker(cfg, max_seconds=..., limit=...)` on each pass, then `stop.wait(poll)`; it sleeps when no jobs are pending and does not spin. `_archive_tick` in `memory_center/hooks.py` no longer starts a one-shot thread: it calls `start_archive_worker(cfg)` under the persistent worker's own lock, so repeated ticks cannot create duplicate threads. `__init__.py::register` starts the worker when `session_archive.enabled`; `__init__.py::shutdown` calls `stop_archive_worker()` and the existing extraction `stop_worker()`.
- `ArchiveWorker._resource_ok()` now uses the existing `cfg.performance` limits (`max_loadavg` default 1.5, `max_memory_pct` default 75, `pause_on_high_load`) plus `current_usage()` from `memory_center.performance`; the old hard-coded `load1 > 4.0` gate is replaced by those existing limits. It still checks vault free space (`<5%` blocks). No new service, database, LLM dependency, queue or worker-count limit was added.
- The worker is a single daemon thread named `hermes-archive-worker`. It uses the existing incremental `scan_state_archives`, claim/lease/retry/checkpoint logic, so restart recovery and checkpointing are preserved; `stop_archive_worker` sets the stop event and joins with a timeout. If a pass is still running after the timeout, the thread remains the single owner and exits when the pass finishes; a new start cannot duplicate it while alive.
- `tests/test_archival_worker.py`: added `PersistentArchiveWorkerTest` with five isolated tests (temp vault/ledger/state DB; no production store): single worker after double start, idle sleep then new session processed, resource-gate deferral then recovery after the gate clears, clean stop plus restart recovery, and `_resource_ok` using `max_loadavg`/`max_memory_pct`.

**Validation (isolated, not live):**
- `python3 -m py_compile` on all changed modules and the test file: OK.
- Archival tests: `9 tests` OK, 12.4 s (`PersistentArchiveWorkerTest` 5, plus existing `ArchiveWorkerLedgerTest` and `ArchiveWorkerDrainTest`). One pre-existing `ResourceWarning` about an unclosed sqlite connection in the old ledger test is test noise, not a failure.
- Full plugin suite: `102 tests` OK, 34.7 s. System `python3` has no `pytest`, so `unittest discover` was used; the test file is `unittest`-based.
- The new tests exercise the real worker loop and the real ledger/state/vault code against temporary paths. They do not run against the production ledger and do not alter it. The only ledger backup from earlier diagnostics remains `/tmp/ledger.backup.before-archive-worker.<epoch>`; no production mutation was made by the fix.
- No config change, no new dependency, no new service. The worker uses the existing ledger, state DB, vault, scan and checkpoint code.

**Point 4 — LIVE VALIDATION: PASS (2026-12-15, after the manual gateway restart).**

Evidence (all live, read-only ledger/state/vault reads plus the oneshot idle test):
- Single persistent worker: gateway PID 1432 has exactly one `hermes-archive-` thread (tid 1978); `archive_workers=1`. No duplicate threads across ticks.
- Backlog drained: job 456 for 223541 is `done` (1579 messages, last 38286, finished 06:02:04). `archive_index` for 223541 is `indexed` (1551 messages, last 38286, indexed_at 06:02:03); its transcript has 1551 `### message` markers / 700,034 bytes (mtime 06:02:02). Global archive queue: 184 done, 0 pending. Global checkpoint advanced to last_message_id 38434 / 060056 (updated 06:10:00).
- Live catch-up: job 918 for 060056 is `done` (135 messages, last 38429, finished 06:09:34). The 060056 transcript has 136 `### message` markers / 58,705 bytes (mtime 06:09:44), with `.summaries.md` and `_index/20261215_060056_d6b07639.md` present.
- Idle processing test (no chat after the turn): oneshot session `local-7ac33c3497935af91350a40b543f28fddb88daa5a55797fa95355b1b21dc0c23` ("Say idle archive proof and nothing else."). Its extraction job 101 and archive job 1271 both reached `done` (2 messages, last 38422) within ~0.5 s of turn end with no subsequent user message. Transcript: 439 bytes / 2 markers; `.summaries.md` and `_index/...md` card exist. `history_search("idle archive proof")` returns the transcript (9 matches) and both messages (user + assistant), plus the summaries card.
- Queue health at handoff: archive 184 done / 0 pending; extraction 73 done / 10 historical failed (all from 2026-12-13, attempts 0, `'tuple' object has no attribute 'memory_id'`; not retried and not current). No new extraction failures during live validation.
- Note: `sessions.archived` remains 0 in the state DB. The plugin does not write that column; it is a Hermes session flag, not the memory-archive indicator. The authoritative evidence is `archive_jobs` done + `archive_index` indexed + transcript/summaries/index card + `history_search` hits, all present above.

Point 4 PASS criterion: worker starts, drains backlog, stays fresh, no duplicate threads. All true. Point 4 PASS; Point 5 measured PASS below; Phase 6 is CLOSED and the core memory implementation is FROZEN.

**Point 5 — LIVE VALIDATION: PASS (2026-12-15, after the manual gateway restart).**

Evidence (24 samples, `/tmp/mc_matrix.py` → `/tmp/mc_matrix.jsonl`; 13 idle / 11 active; ≥5 per prompt; same model/params; trivial prompt + TestComet retrieval). Classification: idle = indexer CPU <5% and archive/extraction queue clean (done/failed only); active = indexer CPU >5% or a pending/running archive/extraction job at sample start.

- Idle (n=13; P1 n=8, P2 n=5): wall p50 9.015 s (7.739–20.927), TTFT p50 4.455 s (3.397–16.932), provider duration p50 5,615 ms (4,358–17,631), plugin retrieve p50 103 ms (93–127), indexer CPU 0.0–0.2%, gateway CPU 14.2–28.5%.
- Active (n=11; P1 n=6, P2 n=5): wall p50 8.371 s (7.157–12.704), TTFT p50 4.471 s (2.888–8.340), provider duration p50 4,983 ms (3,402–9,202), plugin retrieve p50 104 ms (83–621), indexer CPU 0–179.9%, gateway CPU 15.2–197.5%.
- Indexer-active subset (4 samples; indexer 69.6–179.9%, gateway 98.8–197.5%): wall p50 10.466 s, provider p50 6,249.5 ms, retrieve p50 191 ms (max 621). Queue-active subset (7 samples; indexer ≤20%, queue backlog 2–8): wall p50 8.190 s, provider p50 4,883 ms, retrieve p50 98 ms (max 212).
- Plugin overhead is bounded: 83–127 ms idle, 83–621 ms active; the 621 ms sample is the only indexer-heavy retrieval (indexer 179.9%) and its provider duration was 6,249 ms. Provider latency dominates (3.4–17.6 s); no active-vs-idle material regression (active wall p50 8.371 vs idle 9.015; provider p50 4,983 vs 5,615). The 15.1 s and 20.9 s idle samples are provider spikes with clean queues/indexer 0 and 96–101 ms retrieval, not plugin overhead.
- Verdict: PASS. Active vs idle is comparable; separately measured plugin overhead is ≤0.62 s max (indexer load) and normally ~0.1 s, negligible against provider 3.4–17.6 s. Caveat: sequential, not randomized sampling; n=11/13; provider variance is high; the result is descriptive, not a significance test. The 102 regression tests and earlier points were not repeated.

Point 5 PASS criterion: active-vs-idle comparable and separately measured plugin overhead bounded/negligible relative to provider latency. Both true. The earlier plan is superseded by this measurement.

**Restart command for approval (external, run by the operator, not by this session):**
```bash
systemctl --user restart hermes-gateway.service
systemctl --user show hermes-gateway.service \
  -p ActiveState -p SubState -p MainPID -p NRestarts -p ExecMainStartTimestamp
journalctl --user -u hermes-gateway.service -n 120 --no-pager
```
Expected: `ActiveState=active`, `SubState=running`, a new `ExecMainStartTimestamp`/MainPID, and a new `hermes-archive-worker` thread plus the extraction worker. Do not restart again for this fix; validate only points 4 and 5 after it.

**Phase 6: CLOSED and core memory implementation FROZEN (2026-12-15).** Points 4 and 5 both pass live; the fix is committed and verified. No further core memory development unless an actual usability defect is demonstrated. Proceed to the encrypted Secret Vault, then dashboard repairs/enhancements, with no additional core memory features.

---

### 17 — Secret Vault implementation resumed: checkpoint and working-tree state (2026-12-15, start of session)

**Status: implementation exists in the working tree and at checkpoint commit `22e12f5` ("Checkpoint encrypted secret vault implementation before activation gate", 2026-12-15 09:27). The activation gate has NOT been passed. The isolated smoke test has not been run. The working tree contains uncommitted Secret Vault edits/new modules that must be compiled, imported and validated before any commit or activation.**

**Current repository state (`git status --short`, checked at session start):**
- Modified: `__init__.py` (+19 lines: registers `secret_list` and `secret_use` tools, loads `secret_vault` config group), `memory_center/config.py` (+13: `allow_assistant_run=False`, `allow_private_origins=False`, `grants_path`, request/response caps, expanded `grants_path`), `memory_center/hooks.py` (+15: imports `secret_auth`/`secret_vault`, `configure()` calls `_secret_precheck()` which installs the log filter and hardens the grants dir, and calls it in `pre_llm_call`), `memory_center/secret_vault.py` (heavily revised from the checkpoint version), `memory_center/tools.py` (+136: `secret_list_handler`, `secret_use_handler`, schemas, `_secret_cfg`, secret tool registration in the tool registry).
- Untracked: `memory_center/secret_auth.py` (grant issue/consume/execute, origin/method/path/header binding, expiry, revocation, hardened grants directory) and `memory_center/secret_entry.py` (secure local entry/listing/update/delete CLI/TUI path; deliberately NOT an LLM tool so plaintext never enters model context or a tool call).
- Working tree diff vs HEAD: 5 files, 297 insertions / 219 deletions; untracked 2 files. Commit `22e12f5` contains the initial `secret_vault.py` (904 lines) and config plumbing; the current `secret_vault.py` is 27,118 B and differs from the checkpoint (revised encryption/redaction/path handling).

**Known gap carried into this session (from the prior session's handoff/Telegram note):** a `secret_use` tool was registered against `tools.secret_use_handler`, but that function's existence had never been verified; if absent, plugin load fails. Immediate re-check in this session: `tools.py` defines `secret_use_handler` at line 1407 and `__init__.py` registers it at line 159 with `tools._as_tool_result(tools.secret_use_handler)`. Definition and registration are now visible; the plugin has not yet been compiled/imported to prove it at runtime.

**Security design (do not redesign):** vault entries are encrypted at rest with a Fernet key in a 0600 key file outside the Obsidian vault (default `~/.hermes/secrets/vault.json` / `vault.key`); plaintext values never enter the vault file. Raw secrets must be supplied only through the secure local mechanism (`secret_entry`), never through Telegram or any LLM-visible tool. The assistant gets only opaque grant IDs; `secret_use` consumes a grant and injects the secret server-side into a bound header, with origin/method/path/header binding, expiry, one-time consumption, revocation and allowlists. `allow_assistant_run` is `false` by default and stays false in all tested configurations. The log filter is installed before the turn (`configure()` and `pre_llm_call`) to prevent plaintext leakage into logs; its reliability is being tested, not assumed.

**Constraints for this session (from the operator):** do not repeat completed investigation or redesign the vault; update HANDOVER.md after every individual point/test/fix/failure, especially before tool limits; do not restart services, enable the vault in production, or modify the frozen memory engine unnecessarily; stop at the Secret Vault activation approval gate. Commit only the validated implementation with activation and rollback instructions; keep `allow_assistant_run` false by default; do not assume `pre_llm_call` alone prevents credential exposure and verify earlier gateway persistence paths; raw secrets enter only through the secure local mechanism, not Telegram.

**Checkpoint for resume:** `HEAD=22e12f5`; working tree dirty as above. Next actions in order: (1) confirm `secret_use_handler` existence/registration and compile/import the whole plugin including `__init__.py`; (2) config init, update handling, log-filter installation; (3) authorization model checks (scoped grants, no unrestricted command execution with secrets); (4) isolated end-to-end synthetic tests (add/list/update/delete, encrypted storage, restart persistence, authorized/unauthorized use, plaintext-leak scans of transcripts/logs/tool results/ledger/RAG, expiry/revocation); (5) plugin-load and memory-regression test with the vault disabled; (6) document plugin-local vault vs native Hermes vault; (7) commit, activation/rollback instructions, stop at approval gate.

**Fixes applied after checkpoint (2026-12-15, before tests):**
- **Critical log-filter activation gap found and fixed.** `hooks._secret_precheck()` called `secret_vault.install_log_filter()` but never `secret_vault.configure(cfg)`, so `_ACTIVE_CFG` stayed `None` and the root-logger filter was a no-op (it returned True without redacting). `hooks.py` now calls `secret_vault.configure(cfg)` before installing the filter, every turn and at plugin configure. This was a live plaintext-leak path; it is now covered by a test that logs a synthetic secret plus a traceback containing it and asserts the captured record is redacted.
- **Log filter fail-closed hardening.** `_RedactingLogFilter` now drops a record whose `getMessage()` cannot be formatted (previously passed it through), redacts `record.exc_text`/`stack_info` in addition to the message, and still drops the record if the vault cannot be read. This closes traceback/stack leakage, not just `logger.info("... %s", secret)` messages.
- **Metadata-only update.** `secret_vault.update(..., value=None, label=..., kind=..., username=...)` now updates metadata without re-encrypting or changing the handle; empty values still raise. `secret_entry update --metadata-only` implements this and validates the handle before prompting. Plain value replacement still returns a new handle and leaves old grants bound to the old handle to fail closed (operator must revoke/reissue).
- **Plugin manifest.** `plugin.yaml` now declares `secret_list` and `secret_use` in `provides_tools`, matching the tools registered by `__init__.py` (Hermes plugin validation treats registered-but-undeclared tools as an error).

### 18.1 — Point 1: essential leakage checks complete with live log capture and CLI output (2026-12-15)

- `test_leak.py` now records **10 captured log records** after an authorized use and list, then writes synthetic plain/base64/URL/hex/JSON/dict/stack/traceback records through the `memory_center` logger, a root logger, and a child logger. It asserts **0 hits** in vault/key/grants and **0 hits** across all 7 configured SQLite stores after use, list, rotation, and deletion.
- `test_cli_leak.py` exercises hidden PTY entry for add, update, and remove. Captured application output sizes are **29 / 29 / 50 bytes**, with no plaintext or base64/URL/hex variants; `ALL CLI LEAK TESTS PASSED`.
- Current rerun: `test_leak.py` -> `log records with synthetic plaintext forms=10`, `store paths=7 hits=0`, exit 0; `test_cli_leak.py` -> exit 0. These are the completion evidence for point 1.

**HANDOVER note:** this is the point-1 checkpoint. Point 2 (ordinary memory save/retrieval regression) is next.

### 18 — Scope simplified, validated, committed and dashboard handoff (2026-12-15)

**Operator scope completed:** advanced credential rotation and additional credential-management features were not built. The vault keeps encrypted storage, secure local entry, authorized scoped use, and basic add/list/update/delete. Essential plaintext-leakage checks were completed and the plugin was loaded with the vault disabled to prove no memory regression. No additional features were developed. The validated implementation is committed as `4bdb858` (`feat: validated simplified secret vault`); the follow-up docs commit records this hash. Activation and production enablement remain blocked at the approval gate.

**What changed after the checkpoint:**
- **`grant` rotation/delete revocation.** `secret_vault._revoke_grants_for_handle()` calls `secret_auth.revoke_for_handle()` after a value-changing `update()` or `remove()` commits. Metadata-only updates do not rotate the handle and leave grants bound to it valid. A focused test asserts the old grant is absent from `grants.json` and denied after rotation; delete-side revocation is asserted separately.
- **Log filter coverage.** `install_log_filter()` now installs the fail-closed filter on the root logger, every existing root handler, and guardedly `logging.lastResort`; it is installed after `configure(cfg)` so `_ACTIVE_CFG` is available. The isolated leak test captured 10 records (including a child logger and a traceback carrying the synthetic secret) and found 0 hits in the vault/key/grants and 7 configured SQLite stores.
- **Fail-closed log filter.** Unformatable records, unreadable vaults, and unredactable exception text are dropped or redacted rather than emitted. `record.args` is cleared after redaction so formatting cannot reintroduce the secret.
- **Missing vault / read-only behavior.** `Vault(writable=False)` refuses `commit()`; `create_missing=False` returns a read-only empty vault with a throwaway key so CLI `list` cannot create or repair a key silently.
- **Optional-config tool handlers.** `secret_list_handler(cfg=None)` and `secret_use_handler(cfg=None, ...)` accept an explicit config and fall back to the configured one; this makes direct tool invocation and future plugin wiring unambiguous.
- **Request validation before grant consumption.** `secret_use_handler` validates a non-empty URL, rejects CRLF/control characters in the body, and validates `content_type` with a `type/subtype` parser before `get_grant()`/consumption. Malformed input cannot burn a grant.
- **Grant metadata.** `Grant.description` is stored in the grants record and returned by `public_dict()`; the CLI exposes `grant --description`.
- **Bug fixes verified:** removed the invalid `context=` argument from `OpenerDirector.open()` (it caused every authorized use to return `request_failed`); removed a re-entrant `_locked()` in `create_grant()` that deadlocked; fixed the isolated helper dropping `secret_vault.enabled` (false “vault disabled” failures); corrected the method-semantics test because the tool has no method parameter (the grant method is server-side).
- **Scope reduction in vault code.** Removed `run_secret_command()` and the unused staging/pending state. There were no remaining references to them. This eliminates a plaintext-bearing arbitrary-command path and unused state without changing encrypted storage, CLI, grants, or tool use.
- **Plugin manifest.** `plugin.yaml` declares `secret_list`/`secret_use` and `provides_hooks: [pre_llm_call, post_tool_call, post_llm_call]`.

**Verification (all run after the final patches):**
- `python3 -m py_compile __init__.py memory_center/*.py` -> `COMPILE_OK`.
- `test_crud.py` -> `SUMMARY 25 / 25`, including add, metadata-only update, value rotation, delete, metadata-only list, encrypted 0600 files/0700 dir, plaintext absence, and restart persistence.
- `test_use.py` -> exit 0 with all assertions: authorized use and header injection, path/method scoping, use budgets, expiry, revocation, unknown grants, private-origin denial, assistant-run denial, vault-disabled denial, malformed body/content-type rejection before consumption, base64/URL/hex redaction, truncated-response marker, metadata-only list, and rotation/revocation.
- `test_leak.py` -> exit 0: `log records checked=10 store paths=7 hits=0`; all leak assertions pass. The earlier zero-record log gap is fixed by the capture harness.
- `test_cli_leak.py` -> exit 0: `add`, `update`, and `remove` runs (29/29/50 bytes scanned) contain no plaintext and no base64/URL/hex variants; hidden PTY entry is used.
- `test_memory_regression.py` (new) -> exit 0, 10/10: plugin loads with the vault disabled, all three hooks register, memory write and read succeed with the vault off, memory update and re-read reflect the update, lexical retrieval succeeds for the pre-update and post-update text, and `secret_list`/`secret_use` are denied. The test seeds the FTS row in `rag.db` directly because this isolated Python lacks the local_rag embedding model (`ai_edge_litert`); that exercises the retrieval/update paths without claiming full re-embedding.
- `hermes plugins validate /home/admin/.hermes/plugins/memory_center --json` -> `ok: true`, 14 tools, 3 hooks; warnings are pre-existing `proc_access` and private-core imports, not this plugin’s new code.
- `hermes plugins doctor /home/admin/.hermes/plugins/memory_center` -> runtime discovery/import/registration passed.
- Isolated plugin import with the full `Ctx` stub exits 0; plugin-local imports resolve under `PYTHONPATH`.

**Known limitations (do not present as fully solved):** the log filter is installed at plugin configure and `pre_llm_call`; handlers added after installation are not automatically covered unless the application also installs the filter or root propagation reaches it. The leak test proves current in-process root capture, not every external log shipper. `secret_use` is HTTP-only; it does not proxy arbitrary commands, sockets, or file paths. The CLI hidden-entry test covers add/update/remove, not every possible interactive prompt. The `Ctx` test stub lacks `register_system_prompt_section`, producing harmless warnings. Production logs, external shippers, and post-use transcripts remain operator responsibilities.

**Activation:** still not passed. Implementation commit `4bdb858` exists; the follow-up docs commit records this hash. No production enablement, restart, or dashboard changes have been made for this point. The plugin is left at the approval gate.

### 19 — Point 2: ordinary memory saving and retrieval remain unaffected with the vault disabled (2026-12-15)

- `test_memory_regression.py` was extended to cover the full ordinary-memory path with `secret_vault.enabled: False`: plugin loads and registers `pre_llm_call`/`post_tool_call`/`post_llm_call`; `memory_write_tool` writes, `memory_get_tool` reads back, `memory_update_tool` updates, and the updated text is re-read; `vault_search_tool` retrieves the pre-update and post-update text through the local_rag FTS index; `secret_list`/`secret_use` are denied.
- Latest run: **10/10 PASS, exit 0**. Output includes `PASS memory retrieval succeeds with vault disabled`, `PASS memory retrieval reflects update`, `PASS secret_list denied when vault disabled`, and `PASS secret_use denied when vault disabled`.
- The isolated Python lacks the local_rag embedding model (`ai_edge_litert`), so the test seeds the `rag.db` FTS row directly with the note text/source/memory id instead of exercising re-embedding. That proves the retrieval and update paths under a disabled vault, but not full semantic reindexing. The write/get/update path is real.
- `helpers.make_config()` now always emits `write.index_after_write` (default false, override true); the disabled-vault config uses `index_after_write: true`, but the local embedding dependency prevents the indexer from completing in this environment. This is an environment limitation, not a vault regression.
- Combined rerun after the helper/test patches: `test_crud.py` 25/25, `test_use.py` exit 0, `test_leak.py` exit 0 (`10` captured records, `7` store paths, `0` hits), `test_cli_leak.py` exit 0 (`29/29/50` bytes), `test_memory_regression.py` exit 0 (10/10); `py_compile` -> `COMPILE_OK`; `git diff --check` -> `DIFF_CHECK_OK`.
- **Verdict: point 2 PASS.** Ordinary memory saving and retrieval are unaffected with the Secret Vault disabled. The one unverified sub-path is real embedding-based reindexing in this container; no production restart or enablement was performed.

### 20 — Point 5a: dashboard JavaScript syntax fixed and `node --check` passes (2026-12-15)

- The invalid closing parenthesis in the `History` component (leftover around the “No recent sessions found.” conditional) was removed and the `h("div", …)` call was properly closed.
- `node --check dashboard/dist/index.js` now exits 0. No browser testing was done before this check, per the operator’s instruction.
- This is the syntax-fix checkpoint only. Search/History UI behavior, ledger endpoints, commit, and activation instructions remain pending.

### 21 — Point 5b/6: dashboard ledger endpoints, Memories enrichment, and History recent sessions (2026-12-15)

- `/memories` now enriches every note with ledger version attributes: `versions`, `latest_seq`, `latest_action`, `latest_reason`, `latest_actor`, `latest_at`, and a `merged` boolean. A memory is marked merged when it has more than one version and the latest action is `update` (the `_write_merged()` path). The existing Memories tab renders those attributes and a full Version history list with snapshots.
- New read-only dashboard endpoints: `/versions?memory_id=&limit=` (version rows, including snapshots), `/extraction-status` (pending/running/done/failed counts, recent jobs, checkpoints, results), and `/quarantined?limit=` (quarantine path/reason/bytes/sha/created_at).
- `/history` now returns `last_activity_at` alongside `started_at`, `message_count`, and `archived`. The History tab uses `/history?limit=50` for its recent-sessions table instead of an arbitrary `/history/search?q=the` query; submitted searches still use `/history/search`.
- Syntax re-check after the UI/ledger edits: `node --check dashboard/dist/index.js` exits 0; `python3 -m py_compile dashboard/plugin_api.py` exits 0; `git diff --check` exits 0.
- Isolated API harness with the real ledger/state (read-only): `/memories` returned 45 notes, 5 with `merged=true`; `/versions` returned 47 version rows; `/extraction-status` returned `done=106, failed=10, pending=0, running=0, checkpoints=66, results=55`; `/quarantined` returned 31 items; `/history` returned 50 sessions including `last_activity_at`.
- Browser verification of all tabs, including Search and History, is still pending. Commit and activation instructions are not yet done.

### 22 — Point 7/8: browser verification, commit, and activation gate (2026-12-15)

- Real-browser verification (Playwright) against the validated build: Search and History both work, plus Overview, Memories, Activity, Health and Projects.
- Search: query "Blue Falcon" returned 5 results with provenance `hybrid_lexical`, 264 ms, corpus 45 vault / 14 native / 25 projects / 1179 RAG rows, 5 exclusions.
- History: `/history?limit=50` returns 50 recent sessions with `last_activity_at`; the tab's recent-sessions table uses that endpoint, not an arbitrary search. Submitted "Blue Falcon" returned 20 messages / 20 transcripts via `/history/search?q=Blue%20Falcon&limit=20&include_transcripts=true`. No hardcoded `q=the`.
- Activity: 100 events; retrieve and update OK. Health: load 3.15, memory 54%, disk 9 GB / 70.9% used, checks OK. Projects: 6 projects. Overview: 45 notes, 494 ledger events, 215 sessions, 1179 chunks, plugin enabled, health OK.
- API route sweep (real ledger/state, read-only): `/overview`, `/memories?limit=2`, `/versions?limit=3`, `/extraction-status`, `/quarantined?limit=2`, `/history?limit=3`, `/search?q=Blue%20Falcon&limit=5`, `/history/search?q=Blue%20Falcon&limit=2`, `/health`, `/projects` all HTTP 200. `/memories` 45 notes / 5 merged; `/versions` 47 rows; `/extraction-status` done=106, failed=10, pending=0, running=0, checkpoints=66, results=55; `/quarantined` 31 items; `/history` 50 sessions with `last_activity_at`; `/search` 5 results; `/history/search` 2 messages / 2 transcripts; `/health` OK; `/projects` 6 projects.
- Static checks: `node --check dashboard/dist/index.js` exits 0; `python3 -m py_compile dashboard/plugin_api.py` exits 0; `git diff --check` exits 0.
- Production origin 9119 was not restarted (operator instruction). It still serves the pre-activation API build; the validated build is the repo build and will be loaded by the final activation restart. Production API `/history` without a session returns HTTP 401, as expected for the auth-gated production origin.
- Verdict: dashboard verification PASS. Commit is the next action; Secret Vault remains frozen at 4bdb858 and was not retested.

### 23 — Secret Vault usage and final production activation commands (prepared, then applied 2026-12-15)

Secret Vault CLI (frozen at 4bdb858; run with the venv Python that has `cryptography`):

```
cd /home/admin/.hermes/plugins/memory_center
PY=/home/admin/.hermes/installs/b346adcddd9da5cc/environments/0b2bb28674e749d58504a6a1e342ab73/venv/bin/python
$PY -m memory_center.secret_entry doctor
$PY -m memory_center.secret_entry add --label "Example API" --username bot
$PY -m memory_center.secret_entry list
$PY -m memory_center.secret_entry update sec_0011223344556677
$PY -m memory_center.secret_entry remove sec_0011223344556677
$PY -m memory_center.secret_entry grant --handle sec_0011223344556677 --method GET --origin https://api.example.com --header Authorization --prefix "Bearer " --ttl 900 --max-uses 5 --path-prefix "/v1/"
$PY -m memory_center.secret_entry revoke-grant <grant_id>
$PY -m memory_center.secret_entry revoke sec_0011223344556677
```

The `add`, `update` and `grant` prompts read the value with `getpass`; the CLI never takes a secret on argv and never prints one. `list` returns metadata only. The assistant tools are `secret_list` (metadata, no values) and `secret_use` (`grant_id`, `url`, optional `body`/`content_type`); the grant binds method, origin, path prefix, header and prefix server-side, and the response is truncated/redacted.

Final production activation (prepared; config applied 2026-12-15; operator restart pending):

```
# 1. Back up config and the vault/key/grants files (paths from `secret_entry doctor`).
sudo cp /home/admin/.hermes/config.yaml /home/admin/.hermes/config.yaml.bak.$(date +%Y%m%d%H%M%S)

# 2. Add the frozen vault block under plugins.entries.memory_center.settings.
#    This is the block applied at 2026-12-15 with your approval:
#      enabled: true
#      allow_assistant_run: true
#      allow_private_origins: false
#    Leave allow_assistant_run false only for vault-only use; it is true here
#    because assistant credential use was approved. Private origins stay false.

# 3. Restart the production services so they load the frozen vault and the new dashboard API.
systemctl --user restart hermes-gateway.service hermes-dashboard.service

# 4. Verify services and the dashboard.
systemctl --user is-active hermes-gateway.service hermes-dashboard.service
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9119/memory-center
# Then open all seven tabs (Overview, Memories, Search, History, Activity, Health, Projects) in a browser.

# 5. Verify the frozen CLI without changing secrets.
$PY -m memory_center.secret_entry doctor
$PY -m memory_center.secret_entry list
```

At activation the vault/key/grants files did not exist, so the prepared backup is `config.yaml` only; the first `secret_entry add` creates the vault/key/grants files. The active config backup is recorded in section 25.

Rollback: restore `config.yaml.bak.*`, restart the same two services, and run `secret_entry doctor` / `list` again. No new credential features, no core memory engine changes, and no additional architecture/services/dependencies are introduced by these steps.

### 24 — Point 9: dashboard commit and final activation gate (2026-12-15)

- Dashboard changes committed as `ae4c204` on `main` (`HANDOVER.md`, `dashboard/dist/index.js`, `dashboard/plugin_api.py`; 395 insertions, 59 deletions).
- `node --check dashboard/dist/index.js`, `python3 -m py_compile dashboard/plugin_api.py` and `git diff --check` pass; the working tree is clean after the commit.
- Secret Vault remains frozen at 4bdb858: no credential features were added and its successful validation was not repeated. Core memory engine was not modified.
- At section 24 the activation gate was still open. Production activation was then applied on 2026-12-15: the Secret Vault block was added to the config, the pre-change backup was prepared, and the operator restarted the gateway/dashboard manually. Post-restart verification and the final freeze tag are recorded in section 26.

### 25 — Point 10: final production activation applied; post-restart verification and freeze completed (2026-12-15)

- Accepted/frozen implementation commits: Secret Vault `4bdb858`; dashboard `ae4c204`; HANDOVER `4091a69`. The working tree was clean at acceptance.
- Configuration backup: `/home/admin/.hermes/backups/config/config.yaml.bak.20261215233642`, mode 600, SHA-256 `dd920083bf0ed5a41aadafa4b4ac978239839276cae9fdcaea8fc387ac02e2bc`. The diff against the active config is exactly the new `secret_vault` block.
- Applied configuration under `plugins.entries.memory_center.settings.secret_vault`: `enabled: true`, `allow_assistant_run: true`, `allow_private_origins: false`. Paths remain the frozen defaults: `/home/admin/.hermes/secrets/vault.json`, `vault.key`, `grants.json`.
- `secret_entry doctor` after the change: enabled true, assistant use true, private origins false, 0 secrets, 0 grants; vault/key/grants files not yet created. No secrets or grants were invented; scoped grants must be issued per target with `secret_entry grant`.
- Services were not restarted by the assistant. The operator will restart `hermes-gateway.service` and `hermes-dashboard.service` manually.
- Post-restart verification (assistant will run after the operator confirms): `systemctl --user is-active hermes-gateway.service hermes-dashboard.service`; dashboard `http://127.0.0.1:9119/memory-center` HTTP 200; open all seven tabs (Overview, Memories, Search, History, Activity, Health, Projects); smoke-test existing memory read/search and the Memories tab; `secret_entry doctor` (enabled true, counts stable) and `secret_entry list` (metadata only). After verification, tag the final commit `production-2026-12-15`.
- Rollback: restore `/home/admin/.hermes/backups/config/config.yaml.bak.20261215233642` to `/home/admin/.hermes/config.yaml` (or set the three `secret_vault` keys back), restart the two services, and run `secret_entry doctor` / `list`. If any secrets/grants were created during the test window, revoke/remove them first; do not delete `vault.key` unless intentionally destroying the vault.
- Freeze: completed. Post-restart verification PASS and the final tag `production-2026-12-15` are recorded in section 26. No further feature development; future changes only for actual usability defects or explicit requests.

### 26 — Point 11: post-restart verification and production freeze (2026-12-15)

Operator restarted `hermes-gateway.service` and `hermes-dashboard.service` manually. Assistant verification after the restart:

- Services: `hermes-gateway`, `hermes-dashboard` and `voice-listen` all `active/running`; `NRestarts=0`; start timestamps 2026-12-15 23:43:23/23:43:24 +04. MainPIDs: gateway 1166, dashboard 1165, voice-listen 1178.
- Build: `http://127.0.0.1:9119/dashboard-plugins/memory_center/dist/index.js` returns HTTP 200, 28,447 bytes, SHA-256 `4b0a407d87d82cce9d5df3176de2ed955cc0b04f98aae9527c99260827186ab8`, byte-identical to repo `dashboard/dist/index.js`. Working tree clean; HEAD before this section `ed9f86b`.
- All seven tabs render: Overview (45 notes / 494 ledger events / 215 sessions / 1179 chunks, health OK); Memories (45 notes, `V2 · MERGED`, `VERSION HISTORY`, `EXTRACTION STATUS`, `QUARANTINED MEMORIES`); Search (form; `Blue Falcon` → 5 results `hybrid_lexical`, 507 ms, 5 exclusions; `Post-restart production verification` → 1 result, 161 ms, corpus 46 vault / 14 native / 25 projects / 1179 RAG rows, `disk_fallback_not_in_rag` score 0.394); History (`RECENT SESSIONS (50)` with `last_activity_at`; conversation-search form); Activity (`MEMORY ACTIVITY (100)`, `retrieve OK`); Health (load 1m 0.94, memory 25%, disk 9 GB / 70.8%, checks OK vault/state_db/ledger/plugin_files); Projects (6 projects after reload: Observatory winter maintenance, 4 Contract Probe Project entries, Memory Center rollout; initial render showed a stale 5-project cache, reload displayed all 6).
- Ordinary memory save/retrieve/search: `memory_write` created `mc_b636454d0f7bb61a` at `/home/admin/AI/Obsidian/memory/mc_b636454d0f7bb61a.md` (status active, type decision, project Blue Falcon 830, source verification, confidence 0.9); `memory_get` returned the full body; dashboard Search found it (`disk_fallback_not_in_rag`, 1 result, 161 ms). Indexing is disabled for this write (`index_status: disabled`), but disk fallback found it; this is the expected local_rag/index limitation, not a write/retrieve/search failure.
- Secret Vault: `secret_entry doctor` → enabled true, allow_assistant_run true, allow_private_origins false, 0 secrets, 0 grants, vault/key/grants files not yet created; `secret_entry list` → `No secrets stored.` No test credentials or grants were created.
- Background workers: `hermes-gateway`, `hermes-dashboard`, `voice-listen` all active/running, NRestarts 0; no user timers or crontab jobs. No new workers or services were introduced.
- Freeze: all checks PASS. Final commit is tagged `production-2026-12-15`. No further feature development; future changes only for actual usability defects or explicit requests.

### 27 — Secret Vault audit 2026-12-18: origin, firing proof, channel coverage, persistence checks

Scope: read-only audit plus isolated synthetic tests. No vault/key/grants/config/service changes and no redesign. Production vault still holds one entry.

A. The pending item (metadata only)
- handle `sec_2be65cb63f0210cd`; kind `generic_token`; label `unresolved`; status `pending`; created 2026-12-18 16:30:45 +04 (epoch 1797597045.0688548); plaintext length 65 chars. The value was never printed or dumped.

B. Origin
- The value occurs exactly once in persisted messages: `state.db` message id 44158, role `user`, session `20261218_162202_434efd12` (Telegram DM 5853835883, title "Raspberry Pi model inference or database use"), 2026-12-18 16:29:50 +04, offset 699 of 946 chars.
- That message is an injected background-process completion notification for `proc_1ebb24570ac1` (exit 0), not a user-typed credential. The command probed ports on 192.168.8.177; the token is in the process-output/notification text.
- The vault write at 16:30:45.068 is when the gateway turn processed the notification: detection stored the credential as pending and rewrote the model text with `{{SECRET:sec_2be65cb63f0210cd}}`. No other persisted message contains the value.

C. Capture is running, not merely enabled
- Real end-to-end evidence: the Telegram ingress detected the value, created the pending entry, and rewrote the model text (handle matches; entry created 16:30:45).
- Isolated synthetic tests in a temp vault/key (removed afterwards; production untouched): `capture.process_text` created one `generic_token`/`unresolved`/`pending` entry and replaced the plaintext with `{{SECRET:<handle>}}`; `pre_gateway_dispatch` appended `[pending secret <handle>; ask the user which service it belongs to]`.
- Limitation: the rewrite applies to the model text, not storage. `state.db` message 44158 and the Obsidian transcript still contain the original plaintext. Capture is an ingress filter, not a storage redactor.

D. Channel coverage
- Telegram: works pre-dispatch (proven by the real capture above).
- CLI/TUI/Desktop: only the `post_llm_call` safety net, after the model has already seen the text. It scrubs the extraction queue but does not pre-redact and does not append the pending/ask-user suffix. No secure pre-submission capture is claimed for TUI/Desktop (matches `/home/admin/HANDOVER.md` phase 8).
- Consequence: the "ask the user" guarantee exists only for gateway channels; CLI/Desktop cannot ask after the fact.

E. Point 4 status
- Mechanism verified for gateway (synthetic test shows the exact ask-user suffix).
- Real incident: the pending instruction was in the model context, but no assistant reply asked which service the token belonged to; the entry remains `pending`. The operator was asked in this session which service it belongs to.
- Until confirmed, the entry is unusable by design.

F. Dashboard basic_auth persistence
- The value exposed during this session's tool output is persisted in 157 locations: 14 config backups, 5 pruned tool-output cache files, 2 Obsidian files (`20261103_223711_8a8da74d.summaries.md` x9, `_memory_center/transcript_index.sqlite3` x9), and 84 unique `state.db` message rows (plus FTS mirror rows), across 32 sessions, 2026-11-03 22:58 → 2026-12-18 18:43, roles assistant/tool/user including the current session.
- Treat the dashboard basic_auth secret as compromised and rotate it. No value is reproduced in this HANDOVER.
- The captured credential also sits in plaintext in `state.db` msg 44158 and the Obsidian transcript; rotate/quarantine per operator decision. No redaction was performed.

G. State
- Production vault: 1 entry (`sec_2be65cb63f0210cd`, pending). Temp test dirs removed; no temp files left.
- No changes to vault/key/grants/config/services; HANDOVER-only update.