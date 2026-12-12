# Deployment and portability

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
  `$HERMES_HOME/local-rag/memory.db`, and native memory at `$HERMES_HOME/memories`.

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

## Backup and restore

Back up the vault and the runtime databases/manifests together before a
config change or upgrade. Restore them together so ledger versions, project
rows, index hashes, and native sync state remain consistent. A partial restore
can leave retrieval or indexing inconsistent; the plugin is not designed to
silently repair mismatched state.

## Code-only rollback (Phase 3)

An upgrade writes a code-only backup to `<target>/memory_center.backup.<timestamp>`
before replacing the plugin. Runtime data — vault, ledger/projects, local RAG
index, native memory, and Hermes state — lives outside the plugin and is not
part of that backup. Rollback restores plugin code only; it does not restore,
move, or delete runtime data, so memories and conversations created after the
backup remain.

1. Identify the backup (the upgrade prints it; also
   `ls -dt <target>/memory_center.backup.* | head -1`).
2. Roll back the code only:
   `bash <current plugin>/scripts/upgrade.sh --target <target> --rollback <backup>`
   This restores the backed-up plugin tree and updates `install.json`; it leaves
   runtime data untouched.
3. If the backup is unavailable, restore code from the last known-good Git
   commit only — reinstall that commit with `scripts/install.sh`, or check it
   out into the target — then run `scripts/check_env.py`. Do not check out or
   restore runtime data, and do not run a data migration as part of the
   rollback.
4. Verify before use:
   - `check_env.py` passes for the rolled-back plugin and the expected local_rag
     version;
   - `plugin.yaml` version matches the rollback target;
   - ledger/projects tables and counts, vault files, and the RAG index are
     unchanged from before the rollback;
   - memories/conversations created after the backup are present (spot-check a
     known note/ID and the vault).
5. Do not restart or reload the Hermes gateway without operator approval.
   Restart/reload only through the normal operator process after verification;
   a code swap does not imply a running-process reload.
6. If the failure is in runtime data rather than plugin code, rollback will not
   fix it. Use the documented vault + database backup/restore together and stop
   before deleting anything.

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