# Deployment and portability

This file is the single operational reference for controlled deployment,
validation evidence, backup/restore, and code-only rollback. Packaging rules
are in `DEVELOPMENT.md` §8 and `scripts/build_release.sh`.

## Path model

- `HERMES_HOME` defaults to `~/.hermes`.
- `@hermes@` in a path expands to `HERMES_HOME`.
- `~` expands to the current user's home directory.
- `MEMORY_CENTER_VAULT`, `MEMORY_CENTER_LEDGER`,
  `MEMORY_CENTER_PROJECTS_DB`, `MEMORY_CENTER_RAG_DB`,
  `MEMORY_CENTER_NATIVE_MEMORY`, and `MEMORY_CENTER_INDEX_MANIFEST` override
  the corresponding configuration values.
- Existing production paths work unchanged: vault `~/AI/Obsidian`, ledger and
  projects under `$HERMES_HOME/memory-center/`, RAG at
  `$HERMES_HOME/local-rag/memory.db`, and native memory at
  `$HERMES_HOME/memories/`.

The plugin does not relocate production data during install, tests, or upgrades.

## Runtime data that stays outside the repository

- Vault (`memory/`, `Sessions/`, `Archive/`, `_memory_center/`,
  `_backup_stubs/`, `memory.md`)
- `ledger.sqlite3` and `projects.sqlite3`
- `localrag-vault-index.json` and its lock/backup files
- `native-sync.json`
- `local-rag/memory.db`
- `$HERMES_HOME/memories/`
- Hermes `state.db`
- Any conversation archives or exports

These are private runtime data. Never copy them into a repository, release, or
public test fixture.

## Controlled deployment

Deployment is staged: build a release from one committed source, install it
into an isolated target, verify the installed artifact, and only then promote
it. The live gateway is not restarted from inside an agent session.

### 1. Freeze and build

1. Select one exact Git commit that contains the intended code and docs.
2. Build the archive from that commit, never from a dirty worktree:

   ```bash
   cd <plugin-repo>
   bash scripts/build_release.sh --commit <commit> --out-dir dist
   ```

   The builder refuses a dirty worktree, stages only Git-tracked files, excludes
   `dist/` and all previous archives/caches/generated runtime files, writes
   `dist/<name>.tar.gz` and `dist/SHA256SUMS`, and prints the file count and
   SHA-256. Record the commit and checksum in the release verification record.
3. Confirm the archive inventory equals the intended publishable file list and
   contains no `dist/`, no `.tar.gz`/`.tgz`, no `__pycache__`/`.pyc`, no
   `*.db`/`*.sqlite3`/lock/backup files, and no runtime data.

### 2. Stage an isolated install

Extract the archive into an isolated directory **without initializing Git**,
then install it with the real installer:

```bash
mkdir -p /tmp/mc-stage && tar -xzf <archive> -C /tmp/mc-stage
SOURCE=$(find /tmp/mc-stage -mindepth 1 -maxdepth 1 -type d | head -1)

bash scripts/install.sh \
  --source "$SOURCE" \
  --target /tmp/mc-stage/install/memory_center \
  --local-rag /path/to/pristine-local_rag-1.6.0 \
  --python python3 \
  --config /tmp/mc-stage/config.yaml \
  --init-runtime \
  --no-backup
```

The staging config must point `vault_root`, `ledger_path`, `projects_db`,
`local_rag_db`, `native_memory_dir`, and `indexer.manifest_path` at paths under
the staging root. `--init-runtime` runs `scripts/init_runtime.py --apply` so the
ledger/projects schemas and the RAG parent are created before use.

A bare tarball is not a Git working tree. `install.sh` then stages the working
tree (excluding `.git`, `__pycache__`, and bytecode) and records
`commit: working-tree`. That is expected for a bare archive.

### 3. Verify the installed artifact

Run these against the staged target, with every path redirected to the staging
root (never production):

1. **Install/result:** exit 0; `install.json` exists with the expected
   `manifest_sha256`; `plugin.yaml` is present; `ledger.sqlite3`,
   `projects.sqlite3`, and the RAG directory exist.
2. **Plugin discovery and tool registration:** run
   `scripts/test_tool_contract.py` against the installed copy with the Hermes
   Python and an isolated work directory. Expected: 12/12 tools registered,
   all JSON-string results with object roots, 0 failures, exit 0. This loads
   the plugin through the real `PluginManager` and dispatches through the real
   tool registry.
3. **Memory saving and retrieval:** the contract harness covers
   `memory_write` → `memory_get` → `memory_update` → `vault_search` on isolated
   data (written note is found by search, and the returned id resolves). For a
   manual check, write a synthetic note through `memory_write`, then confirm
   the vault file, a `sources` row, a RAG row, and a `vault_search` hit; the
   hit's `memory_id` must resolve via `memory_get`.
4. **Basic dashboard:** smoke `/health`, `/overview`, and `/projects` against
   the staged runtime with isolated paths. Expected 200, `ok: true`, ledger
   check true, and `memory_notes` ≥ the synthetic notes written.
5. **Environment:** `scripts/check_env.py --plugin-dir <target>` passes for the
   expected `local_rag` 1.6.0.

Only after all checks pass, promote the staged target by the operator's normal
process (swap/copy the verified tree into the live plugin path or enable the
already-installed copy). If the running gateway/dashboard serves older code,
restart/reload through the normal operator process from a separate shell:

```bash
hermes gateway restart
hermes gateway status
```

Do not run that from inside the active session.

### Harness precondition vs installation failure

`scripts/test_clean_install.py` is a clean-room harness that requires a Git
checkout with a clean worktree (it rejects a dirty tree and a non-Git source).
A bare tarball extracted without `git init` therefore fails that harness's
precondition before any installation step. That is a harness precondition, not
an installation failure. For a bare archive, use `scripts/install.sh` directly
as above and verify the installed artifact as listed. Use
`test_clean_install.py` on a Git checkout (clean worktree, pristine upstream
`local_rag` 1.6.0) when you want the full 13-check suite. Do not pass
`--allow-dirty` to make a dirty or non-committed source look clean.

### Promotion and rollback trigger

Promotion is reversible only at the code layer. If any verification check
fails, do not promote: remove or set aside the staged target and keep the
previous code/runtime state. If the live target was already replaced, use the
code-only rollback below; runtime data is not part of the code rollback.

## Validation evidence (existing; not re-run for this release)

These results were produced during Phases 3–5 and are reused as regression
evidence. The expensive real-model benchmark was not repeated.

| Check | Result | Scope |
|---|---|---|
| Hermetic suite | 57/57 OK, exit 0 | isolated temp vaults/DBs |
| Phase 5A existing-data compatibility | 24/24 on repaired isolated snapshot; 23/23 pre-repair with 2 legacy WARNs | isolated copy, read-only production backups |
| Phase 5B functional regression | 15/15 isolated | isolated copy, production ledger unchanged |
| Tool contract (real loader/registry) | 12/12 tools, 25 dispatches, 0 failures | isolated data |
| Clean-room install/upgrade/uninstall | 13 passed / 0 failed / 1 skipped (stub embedder) | isolated, Git checkout |
| Real EmbeddingGemma isolated run | model load 9.387 s, initial index 27.528 s, update 15.117 s, 5 queries 6.739–8.410 s, final wall 49.431 s, peak RSS 457.0 MB | isolated `/tmp/mc_phase4_real`; evidence preserved, not a benchmark |
| Security matrix / redaction | 9/9 PASS (dummy credentials); 11/11 redaction tests | isolated/dummy |

Remaining limitations: the clean-room uses a stub embedder; the real-model run
is one isolated Pi run, not a load/repeatability benchmark; retrieval latency
is high (6.7–8.4 s/query); x86_64 Linux and WSL2 are untested, so no
compatibility claim is made; the live customized `local_rag` is nonstandard
(upstream 1.6.0 is the clean-install dependency); synchronization is not
implemented.

## Backup and restore

Back up the vault and the runtime databases/manifests together before a
config change or upgrade. Restore them together so ledger versions, project
rows, index hashes, and native sync state remain consistent. A partial restore
can leave retrieval or indexing inconsistent; the plugin is not designed to
silently repair mismatched state.

## Code-only rollback

An upgrade writes a code-only backup to
`<target>/memory_center.backup.<timestamp>` before replacing the plugin.
Runtime data — vault, ledger/projects, local RAG index, native memory, and
Hermes state — lives outside the plugin and is not part of that backup.
Rollback restores plugin code only; it does not restore, move, or delete
runtime data, so memories and conversations created after the backup remain.

### Rollback after an upgrade

1. Identify the backup (the upgrade prints it; also
   `ls -dt <target>/memory_center.backup.* | head -1`).
2. Roll back the code only:
   `bash <current plugin>/scripts/upgrade.sh --target <target> --rollback <backup>`
   This restores the backed-up plugin tree and updates `install.json`; it
   leaves runtime data untouched.
3. If the backup is unavailable, restore code from the last known-good Git
   commit only — reinstall that commit with `scripts/install.sh`, or check it
   out into the target — then run `scripts/check_env.py`. Do not check out or
   restore runtime data, and do not run a data migration as part of the
   rollback.

### Rollback to a previous release archive or commit

To undo a promoted release without touching runtime data:

1. Identify the previous good code source: the prior frozen commit, or the
   previous release archive's recorded commit/checksum.
2. Install that code into a staging target with `scripts/install.sh`
   (`--source <git checkout of the commit | extracted previous archive>`), or
   use `upgrade.sh --rollback` when an upgrade backup exists.
3. Verify with the same staged checks as §3 (install result, 12/12 contract,
   memory write/search, dashboard smoke, `check_env.py`).
4. Promote the verified previous code only. Leave vault, ledger, projects,
   RAG, native memory, and Hermes state untouched.
5. If the failure is in runtime data rather than plugin code, rollback will not
   fix it. Use the documented vault + database backup/restore together and stop
   before deleting anything.

Verification after any code-only rollback:

- `check_env.py` passes for the rolled-back plugin and the expected local_rag
  version;
- `plugin.yaml` version matches the rollback target;
- ledger/projects tables and counts, vault files, and the RAG index are
  unchanged from before the rollback;
- memories/conversations created after the backup are present (spot-check a
  known note/ID and the vault);
- the dashboard/plugin health returns OK after the operator-approved reload.

Do not restart or reload the Hermes gateway without operator approval.
Restart/reload only through the normal operator process after verification; a
code swap does not imply a running-process reload.

## Tests and isolation

All bundled tests and the ten-scenario validator create temporary vaults,
ledgers, project DBs, and RAG files. They do not read or write production
paths. Run them with `PYTHONDONTWRITEBYTECODE=1` when the plugin directory is
read-only or when bytecode caches should not be created.

## Dashboard

The dashboard is served from the compiled bundle in `dashboard/dist/`. The
original frontend source and build configuration were not located. Preserve
the bundle; do not rebuild or replace it unless the source is recovered and
the build is verified. The backend router reads the configured vault and
runtime state through `dashboard/plugin_api.py`.

## Operational constraints

- Do not restart the gateway from inside an active agent session. Restart or
  reload Hermes through its normal operator process after changes.
- Do not re-import or re-index existing conversation history as part of a
  packaging change. Use a dry run and a separate output directory if a
  migration is genuinely required.
- Keep private implementation records and restricted data outside the
  publishable file inventory.