# HANDOVER — Memory Center (Phase 2, 2026-12-12)

**Status:** Phase 2 packaging, portable paths, synthetic fixtures, and the
`history_search` tool integration are implemented and smoke-tested. Final 2E
regression, production-baseline comparison, and local Git init/commit remain
gated. Nothing has been committed, pushed, or published.

**Live plugin root:** `$HOME/.hermes/plugins/memory_center/`
**Live enablement:** runtime `plugins.entries.memory_center` is enabled with
`auto_memory_ops: allow`; `plugin.yaml` defaults remain disabled-by-default.
This is documented production drift, not a code defect.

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

## 3. Verified

- 27/27 Python files parse (0 syntax errors).
- Full hermetic suite passes, including `test_importers` and
  `HistorySearchTests`; run with `PYTHONDONTWRITEBYTECODE=1`.
- Ten-scenario validation passes 10/10 with the synthetic transcript.
- Config smoke test: defaults resolve to `~/AI/Obsidian`,
  `@hermes@/memory-center/ledger.sqlite3`, etc.; disabled plugin raises
  `PermissionError`; env overrides redirect paths into a temp directory.
- No production data was written by these checks; all runs used isolated temp
  directories or read-only checks.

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
5. The tool contract harness requires a Hermes Python environment with
   `ruamel.yaml`; the system interpreter in this session lacks it, so the
   harness has not been re-run after the Phase 2 edits. The unit-level
   `history_search` and tool-schema tests pass.

## 5. Remaining 2E gate

Run the full suite, the ten-scenario validator, and the tool contract harness
(if the Hermes environment is available); verify archive counts/hashes and
ledger/projects counts against `PHASE2_BASELINE.txt`; confirm no production
writes; then initialize local Git after sanitization and commit without a
remote. Do not restart the gateway from inside this session.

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