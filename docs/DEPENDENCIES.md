# Dependencies

## Hermes core

Required host APIs:

- Plugin loading via `hermes_cli.plugins.PluginManager`
- `PluginContext.register_tool`, `register_hook`, and
  `register_system_prompt_section`
- Tool registry dispatch with JSON string results
- `load_config()` / `Config` for plugin settings

The plugin does not modify Hermes core files.

## local_rag (external, not vendored)

Version used: 1.6.0.

Required imports/classes:

- `store.MemoryStore` — SQLite-backed chunk store with FTS, embeddings,
  scope filtering, and source moves.
- `embedder.LiteRTEmbeddingGemma` — embedding query/document implementation.
- `service.LocalRagService` — service facade exposing `search`, `index_text`,
  and related operations.

Memory Center loads these classes from the local_rag plugin directory. The
directory may be overridden with `MEMORY_CENTER_LOCAL_RAG_PLUGIN` (a directory
containing `plugin.yaml` and `__init__.py`).

### Observed local modifications to local_rag 1.6.0

These are custom changes present in the live dependency, not upstream 1.6.0:

- `inference.py`: adds the parent `plugins/` directory to `PYTHONPATH` for the
  daemon launched with `cwd=plugins/local_rag`.
- `service.py`: passes an empty `session_id` string so legacy unscoped rows are
  kept, rather than `None`.
- `store.py`: lowers the default semantic threshold to `0.25`, adds a
  `score_floor` of `0.30`, adds `move_source()` to re-point chunks without
  re-embedding, relaxes the scope predicate for empty project/session
  filters, changes the score composition, and adds debug output in the search
  path.

Memory Center depends on the current behavior of these methods. Upgrading or
replacing `local_rag` requires re-running the ten-scenario validation and the
tool contract harness.

## Embedding model

EmbeddingGemma TFLite assets under `models/embeddinggemma-litert/` provide the
embedding model used by `local_rag`. They are external model assets with their
own terms; Memory Center does not redistribute them.

## Python packages

Memory Center itself uses the Python standard library. The optional dashboard
uses FastAPI through Hermes' existing environment. No third-party Python
package is required for the core tests.