# HANDOVER — Memory Center (Phase 5 complete, 2026-12-13)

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
2/27 ledger rows that the repair utility corrects on `/tmp` copies. No restart,
deploy, publish, sync, or production write.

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
Clean tree; no remote configured.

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