# Memory Center — Phase 1 Audit

**Date:** 2026-12-12 (UTC+04)
**Artifact audited:** `$HOME/.hermes/plugins/memory_center/`
**Status:** Phase 1 complete (audit + consolidation plan). Read-only: no implementation file, data file, service, or configuration was modified. The verified pre-refactoring backup and the ChatGPT import/indexing were not repeated.

> **Publication note:** sanitized 2026-12-12. Machine-specific paths are shown as `$HOME`; the private transcript identifier is pseudonymized. Keep this internal unless a public review is approved.

---

## 0. Method and evidence

- **Inventory:** 27 files, 8,296 lines across 23 Python files, excluding `__pycache__`. There is no `.git` directory, so the plugin is not version-controlled.
- **Read:** `plugin.yaml`, root `__init__.py`, `memory_center/__init__.py`, `config.py`, `hooks.py`, `ledger.py`, `vault.py`, `types.py`, `native_sync.py`, `redaction.py`, `_local_rag.py`, `projects.py`, `tools.py`, `retriever.py`, `indexer.py`, `performance.py`, `dashboard/plugin_api.py`, `dashboard/manifest.json`, `dashboard/dist/index.js`, both scripts, and all five test modules.
- **Static checks:** AST parse of all 23 `.py` files (0 syntax errors); grep for `$HOME` (25 occurrences in 9 files), importer keywords, `TODO`/`pass`, worker/registration wiring, and hardcoded mount paths.
- **Dynamic checks (hermetic, isolated temp dirs only):** 22 tests pass — `test_redaction` 11, `test_projects` 4, `test_performance` 6, `test_resource_gate_lifecycle` 1. Run with `PYTHONDONTWRITEBYTECODE=1`; no production paths or data written.
- **Not run in Phase 1:** `scripts/validate_10_scenarios.py` (requires a private user transcript), `scripts/test_tool_contract.py` (requires the real Hermes runtime and a copy), `tests/test_memory_center.py` (not needed for the audit).
- **No changes:** no files created or modified outside the new `docs/` and plugin `HANDOVER.md`; no services restarted; nothing published; no data moved.

---

## 1. Verdict

The plugin is real, active, and functionally coherent: 11 tools and 2 hooks are registered, the indexer background worker starts when enabled, and 22 hermetic tests pass. It is **not yet portable or GitHub-ready**:

1. Defaults are absolute paths to this machine (`$HOME/...`), with no override for the vault, ledger, RAG DB, projects DB, or native memory dir.
2. There is no `LICENSE`, `README`, package metadata, `.gitignore`, or git repository.
3. The dashboard frontend exists only as a compiled bundle (`dist/index.js`) with no source or build configuration.
4. One validation script depends on a real, private user transcript (`Sessions/<deepseek-transcript-id>-deepseek-api-access.md`).
5. `history_search` is implemented but never exposed as a tool and is not in `plugin.yaml`.
6. There is no ChatGPT/DeepSeek importer anywhere in the plugin.
7. A stale copy of the package exists outside the plugin (`$HOME/.hermes/memory-center/memory_center/`), containing only `__pycache__`.

The plugin is **enabled in the live config** (`plugins.entries.memory_center.settings.enabled: true`, `auto_memory_ops: allow`), despite `plugin.yaml` and `config.py` documenting "disabled by default / Phase 4 gate". Runtime and documentation disagree.

---

## 2. Inventory: inside the plugin vs distributed elsewhere

### 2.1 Inside the plugin (27 files, all runtime/test/tooling code)

| File | Role |
|---|---|
| `__init__.py` | Plugin entry: loads config, registers 11 tools + 2 hooks, starts indexer worker, registers system-prompt guidance |
| `plugin.yaml` | Manifest: name/version/description, 11 provided tools, 2 hooks |
| `memory_center/__init__.py` | Package marker (`__version__ = 0.1.0`) |
| `memory_center/config.py` | Defaults, merge, path helpers, enabled guard |
| `memory_center/hooks.py` | `pre_llm_call` retrieval/injection, `post_tool_call` ledger/native sync |
| `memory_center/ledger.py` | SQLite ledger: versions, events, active version, snapshots |
| `memory_center/vault.py` | Vault read/write, memory/versions layout, frontmatter, hashes |
| `memory_center/types.py` | Candidate/dataclasses and result types |
| `memory_center/native_sync.py` | Native `MEMORY.md`/`USER.md` <-> vault sync with manifest + ledger |
| `memory_center/redaction.py` | Secret scrubbing, log filter, detail scrubbing |
| `memory_center/_local_rag.py` | Loads the sibling `local_rag` plugin classes at a fixed path |
| `memory_center/projects.py` | Projects, milestones, decisions, audit trail (SQLite) |
| `memory_center/tools.py` | 11 tool implementations + schemas + handlers + `history_search` |
| `memory_center/retriever.py` | Hybrid lexical/semantic retrieval, conflicts, dedupe, RAG staleness |
| `memory_center/indexer.py` | Vault scan/plan/drain, manifest, queue, worker, embeddings, moves/deletes |
| `memory_center/performance.py` | Resource gate (load/memory/threads) and policy checks |
| `dashboard/plugin_api.py` | FastAPI router: `/overview`, `/memories`, `/search`, `/history/search`, `/history`, `/activity`, `/health`, `/projects` |
| `dashboard/manifest.json` | Dashboard manifest (name/version/API/entry) |
| `dashboard/dist/index.js` | Compiled frontend bundle (no source) |
| `dashboard/dist/style.css` | Compiled/minified stylesheet |
| `scripts/test_tool_contract.py` | Tool-contract harness against the real dispatcher (isolated work dir) |
| `scripts/validate_10_scenarios.py` | 10-scenario end-to-end validator; **depends on a real private transcript** |
| `tests/test_memory_center.py` | Lifecycle/ledger/tools/hooks/wiring tests (synthetic vault) |
| `tests/test_performance.py` | Resource gate/policy tests |
| `tests/test_projects.py` | Projects CRUD/audit tests |
| `tests/test_redaction.py` | Redaction pattern tests (11) |
| `tests/test_resource_gate_lifecycle.py` | Gate lifecycle test |

### 2.2 Distributed elsewhere (same system, outside the plugin)

| Path | What it is | Category |
|---|---|---|
| `$HOME/.hermes/memory-center/ledger.sqlite3` | Version/event ledger (live) | Private runtime data |
| `$HOME/.hermes/memory-center/projects.sqlite3` | Projects/milestones/decisions (live) | Private runtime data |
| `$HOME/.hermes/memory-center/localrag-vault-index.json` | Indexer manifest, queue, run history (live) | Private runtime data |
| `$HOME/.hermes/memory-center/native-sync.json` | Native sync manifest (live) | Private runtime data |
| `$HOME/.hermes/memory-center/localrag-sessions-index.json` (+ `.bak`) | Session index (live/obsolete backup) | Private runtime data / temporary |
| `$HOME/.hermes/memory-center/manifests/batch-d-sessions.json` | Batch probe output | Temporary |
| `$HOME/.hermes/memory-center/reports/*` | Credential matrix, baseline, batch reports | Private runtime data |
| `$HOME/.hermes/memory-center/backups/staging-2026-12-11` | Verified pre-refactoring backup (142.7 MiB, 480 payload files) — **do not modify** | Frozen input |
| `$HOME/.hermes/memory-center/quarantine/` | Restricted request dump + redacted copy + policy | Private runtime data (do not modify) |
| `$HOME/.hermes/memory-center/policy.json` | Index/backup exclusion policy | Private runtime data |
| `$HOME/.hermes/memory-center/{PHASE1_STATUS,PHASE2_DRYRUN,IMPLEMENTATION_PROGRESS,AUTOMATIC_MEMORY_CHECKPOINTS,CHECKPOINTS}.md` | Project notes/progress | Documentation (outside plugin, private) |
| `$HOME/.hermes/memory-center/memory_center/__pycache__/*.pyc` | Stale 3.13 bytecode of an old package copy | Temporary/obsolete |
| `$HOME/.hermes/memory-center/scripts/*.py` | Operational helpers (`batch_*`, `llm_proxy.py`, probes) | Private runtime tooling (not plugin code) |
| `$HOME/.hermes/local-rag/memory.db` | RAG store used by the indexer (`namespace=vault`) | Private runtime data |
| `$HOME/.hermes/memories/` | Native memory directory (`MEMORY.md`, `USER.md`, entries) | Private runtime data |
| `$HOME/.hermes/state.db` | Hermes conversation archive (read by `history_search`) | Private runtime data |
| `$HOME/AI/Obsidian/` | Vault: `memory/`, `Sessions/`, `Archive/`, `_memory_center/`, `_backup_stubs/`, `memory.md` | Private runtime data |
| `$HOME/.hermes/plugins/local_rag` (v1.6.0) | External dependency: `store.MemoryStore`, `embedder.LiteRTEmbeddingGemma`, `service.LocalRagService` | External dependency |
| `$HOME/.hermes/models/embeddinggemma-litert/` | EmbeddingGemma TFLite model + tokenizer/sentencepiece | External dependency (model asset) |
| `$HOME/.hermes/hermes-agent` | Hermes core: plugin loader/registry/context/config | External dependency (host) |
| `$HOME/HANDOVER.md`, `$HOME/HANDOVER.history-20261212.md` | Project handover records | Documentation (outside plugin, private) |
| `$HOME/.hermes/cache/scratch/mc_contract/` | Temporary harness output | Temporary |

---

## 3. Component map (requested areas)

| Area | Where | Entry points | Audit finding |
|---|---|---|---|
| Automatic extraction and saving | `tools.py`, `hooks.py`, `ledger.py`, `vault.py` | `memory_write`, `memory_update`, `memory_propose`; `pre_llm_call` retrieves only | **No automatic extractor.** Saving is model-initiated. There is no LLM extraction pass, no background fact extractor, and no auto-write on conversation end. "Automatic" here means the agent is instructed to call `memory_write`, plus the resource gate. |
| Memory retrieval and context injection | `retriever.py`, `hooks.py`, `tools.py` | `retrieve()`, `pre_llm_call`, `vault_search` | Hybrid lexical + optional semantic (semantic needs a caller-supplied query vector; the hook does not supply one). Config currently 1 result / 1,200 chars / 0.5 s. RAG rows are checked against vault hashes and stale rows excluded; near-duplicates and same-title conflicts are dropped with reasons. |
| Correction, versioning, deduplication | `ledger.py`, `tools.py`, `retriever.py`, `indexer.py`, `native_sync.py` | `memory_update` (requires current `content_hash`), `ledger.add_version`, manifest `sha256`/`indexed_sha256`, retriever conflict/duplicate rules | Correction is versioned in the ledger with snapshots; update is blocked without the current hash. Dedupe happens at retrieval (content hash + 90% Jaccard) and at index time (hash manifest). Native sync has its own manifest. |
| Native memory synchronization | `native_sync.py`, `hooks.py` | `sync_native()`, `_sync_native()` from `post_tool_call` (1.0 s budget) | Two-way sync between `$HOME/.hermes/memories` and the vault `memory/` with a manifest and ledger records; budget-limited and non-fatal on failure. Not a separate daemon. |
| Obsidian integration | `vault.py`, `config.py`, `ledger.py` | `read_note`, `write_note`, versions under `_memory_center/versions` | Vault is the primary store for memory notes; ledger holds versions/events. The vault itself is private runtime data outside the plugin. |
| Local RAG integration and indexing | `_local_rag.py`, `indexer.py`, `retriever.py` | `Indexer.plan/drain/run_job/start_worker/stop_worker/status`, `store_class()` | Loads the sibling `local_rag` plugin classes from a hardcoded path. Indexes vault markdown (excluding `Sessions/`, stubs, `_memory_center/`, quarantine, etc.), scrubs secrets before embedding, tracks manifest hashes, moves renames, deletes missing, queues failures. RAG is used for retrieval freshness checks; retrieval itself is primarily lexical. |
| ChatGPT and DeepSeek importers | — | — | **Absent.** No importer module, no JSONL/conversation parser, no provider client. The only DeepSeek reference is a validation fixture that reads a real transcript and asserts on it. If importers are required, they are a new component, not an existing one. |
| Historical conversation search | `tools.py` (`history_search`), external `$HOME/.hermes/memory-center/scripts/batch_e_history_search.py` | `history_search(cfg, query)`; external batch script | Searches Hermes `state.db` messages (read-only) plus vault `Sessions/`/`Archive/` transcripts (lexical, term co-occurrence). **Not registered as a tool** and not in `plugin.yaml`, so the assistant cannot call it through the plugin; only the external script can. |
| Project and milestone management | `projects.py`, `tools.py`, `dashboard/plugin_api.py` | `project_create/update/milestone/decision/get/list`; `/projects` | SQLite projects DB with stable IDs, milestones, decisions, audit trail. Tested (4/4). |
| Dashboard frontend and backend | `dashboard/plugin_api.py`, `dashboard/manifest.json`, `dashboard/dist/index.js`, `dashboard/dist/style.css` | FastAPI router; `/api/plugins/memory_center/*` per the SPA | Backend is read-only over the ledger, projects DB, vault, and RAG. Frontend is a compiled bundle with no source/build config. API base in the bundle is `/api/plugins/memory_center`. |
| Background workers | `indexer.py`, `__init__.py` | `Indexer.start_worker/stop_worker`; called from `register()` when enabled | One daemon thread (`memory-center-indexer`) draining the queue and scanning every 300 s. Plus a per-call native sync (1.0 s budget). No other worker threads. |
| Security and credential filtering | `redaction.py`, `indexer.py`, `config.py`, `tools.py` | `scrub()`, log filter, `scrub_detail()`, pre-embed scrub | Patterns for AWS/GitHub/OpenAI/Bearer/private-key blocks and labelled assignments; 11/11 tests. Secrets are never read by config; ledger detail is scrubbed. **Host-level limitation (not plugin code):** the dashboard SPA exposes a session token in unauthenticated HTML (loopback-only, no TLS) per `$HOME/HANDOVER.md`. |

---

## 4. Classification of every component

### 4.1 Plugin implementation (27 files)
`__init__.py`, `plugin.yaml`, `memory_center/{__init__,config,hooks,ledger,vault,types,native_sync,redaction,_local_rag,projects,tools,retriever,indexer,performance}.py`, `dashboard/{plugin_api.py,manifest.json,dist/index.js,dist/style.css}`, `scripts/{test_tool_contract.py,validate_10_scenarios.py}`, `tests/*.py` (5).

### 4.2 External dependency
- Hermes core (`$HOME/.hermes/hermes-agent`): plugin loader, `PluginContext.register_tool/register_hook/register_system_prompt_section`, tool registry/dispatch, config loader.
- `local_rag` v1.6.0 (`$HOME/.hermes/plugins/local_rag`): `store.MemoryStore`, `embedder.LiteRTEmbeddingGemma`, `service.LocalRagService`; loaded from a hardcoded plugin path.
- FastAPI (dashboard router); sqlite3 (stdlib, but data is external).
- EmbeddingGemma TFLite model + tokenizer assets (`$HOME/.hermes/models/embeddinggemma-litert/`), used by `local_rag`, not directly by this plugin.

### 4.3 Private runtime data (must stay outside the GitHub repo)
`ledger.sqlite3`, `projects.sqlite3`, `localrag-vault-index.json`, `native-sync.json`, `localrag-sessions-index.json`, `local-rag/memory.db`, `$HOME/.hermes/memories/`, `state.db`, the Obsidian vault (`memory/`, `Sessions/`, `Archive/`, `_memory_center/`, `_backup_stubs/`, `memory.md`), `quarantine/`, `policy.json`, `reports/`, `manifests/batch-d-sessions.json`, `backups/staging-2026-12-11` (frozen, do not modify).

### 4.4 Documentation
**None inside the plugin.** Outside: `$HOME/HANDOVER.md`, `$HOME/HANDOVER.history-20261212.md`, `$HOME/.hermes/memory-center/{PHASE1_STATUS,PHASE2_DRYRUN,IMPLEMENTATION_PROGRESS,AUTOMATIC_MEMORY_CHECKPOINTS,CHECKPOINTS}.md`, `reports/*`. To be created: `docs/AUDIT.md` (this file), `docs/CONSOLIDATION_PLAN.md`, plugin `HANDOVER.md`.

### 4.5 Temporary or obsolete artifact
`__pycache__` directories inside the plugin (5 dirs, ~900 KB, mixed 3.13/3.14), `$HOME/.hermes/memory-center/memory_center/__pycache__` (stale 3.13-only copy), `localrag-sessions-index.json.bak-1797095048`, empty `localrag-vault-index.json.lock`, `$HOME/.hermes/cache/scratch/mc_contract/` (harness output), `manifests/batch-d-sessions.json`.

---

## 5. Findings

### F1 — Hardcoded machine paths (portability blocker)
`$HOME` appears 25 times in 9 files:
- `memory_center/config.py` (6): `vault_root`, `ledger_path`, `local_rag_db`, `projects_db`, `native_memory_dir`, `indexer.manifest_path` — all absolute defaults.
- `memory_center/retriever.py` (6): `vault_root`, `native_memory_dir`, `projects_db`, `rag_db` defaults plus comments.
- `dashboard/plugin_api.py` (2): `VAULT = $HOME/AI/Obsidian`; a second path in a comment/constant.
- `memory_center/tools.py` (1): `state.db` fallback/comment.
- `memory_center/_local_rag.py` (1): expected `local_rag` plugin path in the error message.
- `__init__.py` (1): guidance text embeds `$HOME/AI/Obsidian/memory`.
- `scripts/test_tool_contract.py` (3): Hermes agent path, plugin source path, default work dir.
- `scripts/validate_10_scenarios.py` (4): two real transcript paths plus references.
- `tests/test_redaction.py` (1): synthetic sample text.

Only `HERMES_HOME` is honored (for `state.db`, ledger, and dashboard paths); the vault and RAG DB are not overridable by environment.

### F2 — External dependencies and coupling
- Requires the sibling `local_rag` plugin at a fixed path; without it, `_local_rag.package()` raises `ImportError` with a machine-specific message. The plugin does not vendor it or declare a version constraint.
- Requires Hermes core plugin APIs and the real tool registry; unit tests use fakes.
- Dashboard requires FastAPI and a host that mounts plugin dashboards at `/api/plugins/memory_center`.
- Uses EmbeddingGemma through `local_rag`; model assets are external and undocumented in-tree.

### F3 — Licensing and package metadata (gap)
No `LICENSE`, `README`, `pyproject.toml`/`setup.py`, `.gitignore`, or license/author/repository fields in `plugin.yaml`. `local_rag` also has no license/author/repository fields, and the model directory has no license file. Redistribution rights and attribution are therefore undocumented for the plugin, the dependency, and the model.

### F4 — References to private information
- `scripts/validate_10_scenarios.py` hardcodes `$HOME/AI/Obsidian/Sessions/<deepseek-transcript-id>-deepseek-api-access.md` and its `_backup_stubs/` copy, copies the real file into a temp vault, asserts on its content, and checks its hash before/after. Committing this script leaks a conversation identifier and the existence/name of a private session, and makes the test non-reproducible elsewhere.
- `scripts/test_tool_contract.py` hardcodes `$HOME/.hermes/hermes-agent` and the plugin source path (machine-specific, not private content).
- `__init__.py` guidance text hardcodes the vault path.
- `tests/test_memory_center.py` is synthetic (2026-12-11/12 fixtures) and is safe to publish.

### F5 — Dead or inconsistent surface
- `history_search` is defined in `tools.py` but not registered in `__init__.py` or listed in `plugin.yaml`; it is only called by an external script. Either expose it as a tool or remove it and document the external script.
- `plugin.yaml` lists 11 tools; the root registers exactly those 11 plus 2 hooks. No mismatch, but the manifest has no license/version-control metadata.
- Semantic retrieval is a scaffold: `retrieve()` accepts a query vector and reports `semantic_unavailable_keyword_only`, but the hook passes none and `pre_llm.use_embeddings` is false. It must not be presented as a working feature.
- `dashboard/dist/index.js` is a compiled bundle with no source, lockfile, or build script; it cannot be reviewed or rebuilt from the repository as-is.
- `indexer.worker_enabled`/`queue_enabled` are real (worker starts in `register()`), not dead config.

### F6 — Runtime vs documented defaults
Live config has `enabled: true` and `auto_memory_ops: allow`; `plugin.yaml` says "Disabled by default; enable only at the Phase 4 gate", and `config.py` defaults to `enabled: false`, `auto_memory_ops: off`, `pre_llm` 3/4,800. Live `pre_llm` is 1 result/1,200 chars. This is intentional production drift but undocumented in the plugin; a portable install would silently differ.

### F7 — Duplicated/obsolete copies
`$HOME/.hermes/memory-center/memory_center/` contains only `__pycache__` (stale 3.13 bytecode) and is not the live package. `__pycache__` inside the plugin is build junk. A `localrag-sessions-index.json.bak` and an empty lock file exist. These should be cleaned and ignored, not shipped.

### F8 — Security posture (plugin-level vs host-level)
Plugin-level: scrubbing before indexing/embedding, redacted ledger details, no secret reads, read-only `state.db`/transcript access, resource gate. Host-level (reported, not re-verified here): dashboard session token in unauthenticated SPA HTML, loopback-only bind, no TLS; ledger/DB file modes (644 for data DBs, 600 for config/state). The plugin does not implement dashboard authentication.

---

## 6. Verification evidence

- 23/23 Python files parse; 0 syntax errors.
- 22/22 hermetic tests pass: redaction 11, projects 4, performance 6, resource gate 1.
- Registered surface matches the manifest: 11 tools, 2 hooks.
- Indexer worker wiring confirmed in `register()`; no background process was started or restarted during this audit.
- Not verified in Phase 1: the 10-scenario validator (private fixture), the tool-contract harness (real dispatcher), end-to-end live retrieval, dashboard HTTP behavior.

---

## 7. Non-changes (explicit)

No implementation file was edited. No data was moved or deleted. No service was restarted. Nothing was published, committed, or pushed. The backup and ChatGPT import/indexing were not repeated. Phase 1 deliverables are this audit, `docs/CONSOLIDATION_PLAN.md`, and plugin `HANDOVER.md`.

---

## 8. Phase 2 remediation and re-verification (2026-12-12)

This section records the Phase 2 state. Findings F1–F8 above remain historical observations; the remediation below is what is now true. The Phase 1 counts in sections 3 and 6 (22/22, 11 tools) are superseded by the Phase 2 results.

- **F1 — hardcoded paths:** centralized `HERMES_HOME`/`@hermes@`/`~` resolution and `MEMORY_CENTER_*` env overrides are implemented in `config.py`, `retriever.py`, `_local_rag.py`, `dashboard/plugin_api.py`, root `__init__.py`, and the scripts. No `/home/admin` literal remains in plugin code, tests, or public docs.
- **F2 — packaging:** MIT `LICENSE`, `README.md`, `.gitignore`, `docs/DEPENDENCIES.md`, and `docs/DEPLOYMENT.md` were added. The dashboard bundle is preserved; no source/build reconstruction was attempted.
- **F4 — private fixture:** `scripts/validate_10_scenarios.py` uses a synthetic DeepSeek-style transcript in a temp vault; `tests/test_memory_center.py` uses synthetic temp-vault content; `scripts/test_tool_contract.py` uses an isolated work directory. The ten-scenario validator passes 10/10.
- **F5 — history_search:** registered through the Hermes tool interface with `toolset="memory_center"`, config-gated, read-only, snippet-only, and bounded. Automatic retrieval never calls it; archives stay excluded by default.
- **F6 — runtime drift:** still documented; production remains enabled with `auto_memory_ops: allow`, while the manifest/defaults remain disabled-by-default. This is intentional drift, not a silent change.
- **F7 — duplicates/stale copies:** no runtime data, `__pycache__`, backups, locks or logs are staged in the plugin; `.gitignore` excludes them. Stale copies outside the plugin remain operational housekeeping.
- **F8 — security:** unchanged at plugin level. The host-level dashboard token/loopback/no-TLS exposure is still reported and was not remediated in this phase.

### Re-verification

- Full hermetic suite: exit 0, `OK`, 50 tests, including `test_importers` and `HistorySearchTests`.
- Ten-scenario validator: `10/10 passed`, JSON in a temp directory, synthetic transcript only.
- Tool contract: 12/12 tools registered, 25 dispatches, all JSON strings/object roots, 0 failures, exit 0. Empty query returns `ok:false`/`query required`; valid probe returns `ok:true` with `privacy.snippets_only=true`, `full_bodies=false`.
- Production snapshot before/after the full suite: ledger 27 sources/30 versions/205 events; projects 6/12/7/29; 34 top-level vault memory notes; 143 DeepSeek JSONs; 600 ChatGPT JSONs — identical. No production writes from isolated tests.
- Git: initialized after sanitization, commit `62ad82c` (Phase 2 implementation/docs), clean tree, no remote configured. No push or publish.
- No gateway restart; no re-import/re-index; no production relocation.