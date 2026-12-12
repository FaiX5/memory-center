# Memory Center

A Hermes plugin for a persistent, versioned memory vault with a lifecycle ledger,
bounded retrieval, project tracking, and an optional read-only dashboard. The
plugin is disabled by default and writes nothing until explicitly enabled.

## Status

Phase 2 packaging is in place: portable paths, synthetic tests, a bounded and
config-gated `history_search` tool, and local Git metadata. The dashboard is
still the compiled bundle in `dashboard/dist/`; its original frontend source and
build configuration were not located, so the working bundle is preserved and
must not be replaced by a reconstruction without approval.

## Requirements

- Python 3.10+ (stdlib `sqlite3`, `pathlib`, `json`, `hashlib`)
- Hermes with plugin loading and the tool registry
- Optional, external: `local_rag` 1.6.0 (`store.MemoryStore`,
  `embedder.LiteRTEmbeddingGemma`, `service.LocalRagService`)
- Optional, external: EmbeddingGemma TFLite model assets for semantic retrieval

`local_rag` and the embedding model are **not vendored**. Memory Center loads
them from the configured plugin/model locations.

## Install and enable

Copy the plugin directory into Hermes' plugin directory, then enable it in
`config.yaml` under `plugins.entries.memory_center.settings`:

```yaml
plugins:
  entries:
    memory_center:
      enabled: true
      settings:
        enabled: true
        vault_root: "~/AI/Obsidian"
        ledger_path: "@hermes@/memory-center/ledger.sqlite3"
        projects_db: "@hermes@/memory-center/projects.sqlite3"
        local_rag_db: "@hermes@/local-rag/memory.db"
        native_memory_dir: "@hermes@/memories"
```

`@hermes@` expands to `HERMES_HOME` (default `~/.hermes`). Environment overrides
take precedence:

- `MEMORY_CENTER_VAULT`
- `MEMORY_CENTER_LEDGER`
- `MEMORY_CENTER_PROJECTS_DB`
- `MEMORY_CENTER_RAG_DB`
- `MEMORY_CENTER_NATIVE_MEMORY`
- `MEMORY_CENTER_INDEX_MANIFEST`
- `HERMES_HOME`

Existing production paths remain the defaults when `HERMES_HOME` is `~/.hermes`
and the vault is `~/AI/Obsidian`.

## Tools

- `vault_search` — lexical search over the vault's memory directory.
- `memory_write`, `memory_update`, `memory_propose`, `memory_get` — lifecycle
  and versioned memory operations.
- `project_create`, `project_update`, `project_milestone`, `project_decision`,
  `project_get`, `project_list` — project tracking.
- `history_search` — **explicitly invoked only**. Read-only lexical search over
  conversation messages and optional vault transcripts. It is never called by
  automatic retrieval, returns snippets only, and is bounded by
  `history_search.max_results` (default 10, max 100) and
  `history_search.max_chars_per_result` (default 1200, minimum 200).

Historical archives are excluded from automatic context injection by default.
`history_search` is config-gated; set `history_search.enabled: true` to expose
it. Snippets may contain sensitive text, so keep the tool invocation explicit
and review the results before acting on them.

## Verification

Run the hermetic suite in isolated temporary directories:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

Run the ten-scenario validation (synthetic DeepSeek-style transcript by default):

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/validate_10_scenarios.py
```

Run the tool contract harness through the real Hermes plugin loader (requires a
working Hermes Python environment):

```bash
python3 scripts/test_tool_contract.py --work "${TMPDIR:-/tmp}/mc_contract"
```

No test writes to the production vault, ledger, project DB, RAG DB, or
`state.db`.

## Layout

- `memory_center/` — implementation
- `dashboard/` — FastAPI router, manifest, compiled frontend bundle
- `scripts/` — import/unify CLIs, scenario validation, tool contract harness
- `tests/` — hermetic unit tests with synthetic fixtures only
- `docs/` — audit, consolidation plan, dependencies, deployment notes

## License

MIT. See `LICENSE`. Upstream licensing compatibility was verified for the
plugin's own code; external `local_rag` and model assets keep their own terms
and are not distributed with this repository.