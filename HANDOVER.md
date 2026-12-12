# HANDOVER — Memory Center (Phase 3 complete, 2026-12-13)

**Status:** Phase 2 implementation, portable paths, synthetic fixtures, bounded
`history_search`, packaging, regression, and local Git are complete and validated.
No remote repository, publish, re-import/re-index, data relocation, or gateway
restart was performed.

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
**Local Git:** commits `62ad82c` and `84f3532`; clean tree at `84f3532`; no
remote configured.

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
  `dependencies.json`, and no hard-coded `/home/admin` in operational paths.
- Documentation: clean-room PASS, backup/restore, and code-only rollback
  (Phase 3) sections in `docs/DEPENDENCIES.md`; this handover.

Validation matrix (all clean-room): install/upgrade/uninstall; 12/12 tool
contracts; direct retrieval; background indexing/save; importer dry runs;
upgrade data; repeated install; dashboard; uninstall/reinstall; contracts after
reinstall. Real-model smoke is optional and was not run; x86_64/WSL2 remain
theoretical.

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

Git: code validated at `f47626b`; closure commit `844f622` (docs-only) re-ran
clean 13/13/0/1 (phase3k: report `/tmp/mc_clean_room_phase3k/clean-report.json`,
log `/tmp/mc_clean_run_k.log`). This amendment is docs-only and does not change
code. If a later change is required, make a new incremental commit and re-run
the clean-room harness rather than reverting completed work.