# Dependencies and Local RAG compatibility

This document is the authoritative dependency manifest for Memory Center. The machine-readable copy is [`dependencies.json`](dependencies.json).

## 1. Scope and packaging policy

Memory Center is a Hermes plugin, not a standalone application. It depends on the host Hermes installation and on the external `local_rag` package for indexing and local semantic retrieval. It does **not** vendor either one, and it does not ship or download embedding models or architecture-specific binaries.

- The plugin repository contains source, tests, documentation, and a compiled dashboard bundle only.
- Installation and upgrade scripts check the environment; they do not pip-install dependencies by default.
- A clean installation uses upstream `hermes-local-rag` v1.6.0, unmodified. Memory Center's `MEMORY_CENTER_LOCAL_RAG_PLUGIN` compatibility adapter handles the one operational difference (renames) without requiring a custom local RAG build.
- The live dependency at `$HOME/.hermes/plugins/local_rag` is upstream 1.6.0 plus eight local patches. It works with Memory Center, but it is **not** the clean-install dependency. See [Section 3](#3-customized-local-rag-v160-analysis).

## 2. Runtime dependencies

### 2.1 Memory Center core

| Component | Required | Version / source | Notes |
|---|---|---|---|
| Python standard library | Yes | >=3.10 for core; >=3.11 effective with local_rag 1.6.0 | Uses `sqlite3`, `pathlib`, `json`, `hashlib`, `threading`, `subprocess`, `tempfile`, `shutil`, `fnmatch`, `re` |
| SQLite with FTS5 | Yes | Bundled with Python/OS | Required by ledger/vault indexes and local_rag. `check_env.py` verifies `ENABLE_FTS5` |
| Hermes core | Yes | Host-provided | Plugin manager, tool/hook/system-prompt APIs, config loading. Hermes core is not modified |
| PyYAML | No | >=6,<7 when present | Only `init_runtime.py --config` and standalone YAML tooling need it. Core tools use Hermes config loading |
| FastAPI / Starlette | Conditional | Host-provided | Dashboard only. The router is read-only |
| httpx / Starlette TestClient | Test-only | Test environment | Used by the clean-install dashboard check, not runtime |
| uvicorn | Optional | Host-provided | Only if serving the dashboard outside the Hermes host |

### 2.2 External RAG dependencies (upstream local_rag 1.6.0)

| Component | Required | Version range | Notes |
|---|---|---|---|
| `hermes-local-rag` (`local_rag`) | Yes for indexing/semantic retrieval | 1.6.0, upstream | MIT. Installed as a Hermes plugin or made importable. Override with `MEMORY_CENTER_LOCAL_RAG_PLUGIN` |
| `numpy` | Yes (local_rag) | >=2.0,<3 | Vectors and scoring |
| `tokenizers` | Yes (local_rag) | >=0.22,<1 | SentencePiece tokenizer |
| `Pillow` | Yes (local_rag) | >=11,<13 | Image ingestion |
| `onnxruntime` | Yes (local_rag) | >=1.20,<2 | Runtime for model inference |
| `ai-edge-litert` | Yes (local_rag, Linux/macOS) | >=2.1,<3 | LiteRT interpreter on Linux/macOS |
| `huggingface-hub` | Yes (local_rag) | >=0.34,<2 | Model/tokenizer resolution |
| `jsonschema` | Yes (local_rag) | >=4,<5 | Schema validation |
| EmbeddingGemma TFLite assets | For semantic indexing/retrieval | EmbeddingGemma 300M seq512 mixed-precision (default) | External asset, normally `$HERMES_HOME/models/embeddinggemma-litert`, override with `HERMES_EMBEDDINGGEMMA_DIR`. Not distributed or downloaded by Memory Center. Lexical-only use can proceed without it, but indexing/semantic retrieval cannot |

`local_rag` 1.6.0 also declares build tooling (hatchling) for source installs; that is a build-time dependency of the upstream package, not a Memory Center runtime dependency.

### 2.3 Platform matrix

| Target | Status | Evidence |
|---|---|---|
| Linux ARM64 (Raspberry Pi 4 / 64-bit Pi OS) | **Tested** | Clean-room run on ARM64 with upstream 1.6.0, Python 3.14.9, stub embedder, 12/12 tool contracts, DB init, save/retrieval, background indexing, renames/deletes, importer dry runs, dashboard, install/upgrade/uninstall |
| Linux x86_64 (Ubuntu, other distributions) | **Theoretical / not executed** | Pure Python, no architecture-specific code or binaries; path/arch detection supports it. No x86_64 execution is claimed |
| WSL2 Ubuntu | **Theoretical / not executed** | Same as x86_64; Linux kernel path and `/proc/version` detection, SQLite/FTS5, and pure-Python code apply. Not executed |

Do not read the x86_64/WSL rows as validated compatibility. The code has no platform-specific binaries, but the clean-room evidence is ARM64 only.

## 3. Customized Local RAG v1.6.0 analysis

The live dependency (`$HOME/.hermes/plugins/local_rag`) is upstream v1.6.0 plus local patches in `store.py`, `inference.py`, and `service.py`. `plugin.yaml` still reports version 1.6.0; the patches are uncommitted local modifications, not a released build.

For each logical change: purpose, whether Memory Center requires it, whether upstream configuration or code can replace it, and compatibility risk. The recommendation is standard upstream 1.6.0 for new installations.

| ID | File / change | Purpose | MC requires? | Upstream/config replacement | Compatibility risk | Decision |
|---|---|---|---|---|---|---|
| LR-1 | `store.py`: default `semantic_threshold` 0.30 → 0.25 | Lower the semantic admission floor on a separate synthetic calibration split | No | No upstream config exposes this default. Memory Center's `vault_search` uses `memory_center.retriever`, not local_rag search. A future MC setting could expose it; none is needed | Changes local_rag search recall/precision globally if any client searches; MC does not depend on it; an upgrade can reset it | Revert for standard upstream; keep the adapter independent of the value |
| LR-2 | `store.py`: add `self.score_floor = 0.30`; replace hardcoded `score >= 0.34` with `score < self.score_floor`; refactor the score expression | Return more candidates by lowering the final score floor | No | No upstream config exposes the floor; the formula weights otherwise match upstream | More lower-relevance results and slightly more search work; MC retrieval is not routed through this gate | Revert. If a configurable floor is a product need, add it to Memory Center explicitly, not in local_rag |
| LR-3 | `store.py`: add `MemoryStore.move_source(namespace, old_source, new_source, *, metadata_path=None)` | Re-point chunks on rename without re-embedding; update `metadata.path` | No | Upstream 1.6.0 has no such method. Memory Center's indexer has a `delete_then_index` compatibility adapter, so renames remain correct; the custom method only avoids re-embedding | Custom schema UPDATE path; a future signature change could break the direct call. Current adapter catches `AttributeError`; extend to `TypeError` for signature changes | Do not require. Keep the adapter. Zero-reembed renames are an optimization, not correctness. No vendored patch |
| LR-4 | `store.py`: relax `_scope_predicate`: `project=None/''` means no project filter; `session_id=''` drops the session clause; scoped rows can be returned without a session identity | Keep legacy unscoped rows and avoid empty-identity filtering in the live daemon | No | Memory Center writes rows with no scope/project/session metadata. Upstream's predicate already includes scope NULL/global rows when project/session are empty; it excludes explicitly scoped rows. No MC config can change this | **Privacy/security broadening:** scoped project/session rows may be visible to a search with an empty session | Revert. Keep upstream scope semantics; add a test that unscoped MC rows still index/search with upstream |
| LR-5 | `store.py`: add `DEBUG: print` statements in the search loop and summary | Diagnostics for threshold/floor tuning | No | No; debug output is not a configuration option | stdout pollution in the daemon/tool path, per-row formatting cost, accidental log leakage of IDs/scores (not text) | Remove with the revert; use logging behind an explicit flag if diagnostics are needed |
| LR-6 | `store.py`: score parenthesization, `SearchResult` keyword arguments, and a duplicate unreachable `continue` after the threshold check | Refactor; the duplicate is dead code | No | No behavioral requirement; the duplicate is a defect | None functionally; dead code/confusion. If the duplicate was intended as a guard, it is unreachable | Revert; remove dead code |
| LR-7 | `inference.py`: set `PYTHONPATH` to the parent `plugins/` directory for the daemon subprocess launched with `cwd=plugins/local_rag` | Make the `local_rag` package importable by the daemon in a plugin-directory layout | No | A clean install with upstream 1.6.0 and a normal plugin layout works (verified). The proper fix is a correct installation/launch environment, not a mutation inside `inference.py` | Mutates the child environment and depends on the `plugins/` parent layout; can mask an install/path problem | Revert. If a nonstandard launch needs it, set `PYTHONPATH` at launch or install the package properly |
| LR-8 | `service.py`: assign `session_id = self.session_id` and pass it; comment claims an empty string preserves legacy rows. The value passed is the same as upstream | Intended to preserve legacy unscoped rows, but the code is a no-op relative to upstream | No | No. Behavior is identical to upstream; the comment is misleading | None functionally; misleading maintenance signal. If the intent was to force `''`, that belongs with LR-4 and is not needed by MC | Revert; remove the misleading comment |

### 3.1 Summary

- Eight logical changes across `store.py`, `inference.py`, and `service.py`. None is required by Memory Center.
- The only local_rag capability Memory Center would like (`move_source`) has an in-plugin delete-then-index adapter, so the clean-install dependency is unmodified upstream v1.6.0.
- Recommended: run Memory Center against pristine upstream 1.6.0. Keep the live customized dependency only if an operator deliberately wants the tuning/debug behavior, after backing it up.
- Do not vendor the whole local_rag plugin and do not replace it with a patched copy inside Memory Center. If a future upstream change breaks the adapter, the compatibility adapter is the place to update, with a version check against upstream.

### 3.2 Verification of the live customized dependency

The clean-room test installs Memory Center from Git-tracked files and points `MEMORY_CENTER_LOCAL_RAG_PLUGIN` at pristine upstream v1.6.0. It exercises the same 12 tool contracts, database initialization, save/retrieval, background indexing, renames/deletes, importer dry runs, dashboard, and install/upgrade/uninstall paths. The live customized dependency remains available for production, but new clean installs and upgrades use upstream unless the operator explicitly opts into the live path. `check_env.py` reports custom-modification markers and distinguishes "upstream 1.6.0" from "customized local_rag".

## 4. Installation and upgrade behavior

- `scripts/install.sh` stages Git-tracked files (or the repository if not a Git checkout), checks the environment, installs to a configurable target (default `$HERMES_HOME/plugins/memory_center`), backs up before replacing an existing install, writes an install manifest, and optionally initializes runtime databases from a sanitized config. It does not edit Hermes `config.yaml` and does not pip-install dependencies.
- `scripts/upgrade.sh` re-stages the new source, backs up the old plugin, replaces tracked files while preserving unknown files, verifies the new manifest, runs environment checks, and optionally applies runtime initialization with the existing config. It preserves ledger, projects, local RAG, vault, and native-memory data. It prints the backup path and a rollback command.
- `scripts/uninstall.sh` moves the plugin out of the Hermes plugin directory and leaves runtime data by default. Purging data is explicit, manual, and documented; the script never deletes the vault. Disable/remove the plugin entry in Hermes config before or after uninstalling as described in the script output.
- All scripts support `--source`, `--target`, `--config`, `--dry-run`, `--help`, and configurable paths. They are idempotent; repeated installs/upgrades report no changes and do not create duplicate backups.
- Runtime initialization (`scripts/init_runtime.py`) creates directories and SQLite schemas, writes a manifest, and never imports, embeds, or deletes user data. It is safe to rerun.

## 5. Clean-room validation

See [`scripts/test_clean_install.py`](scripts/test_clean_install.py). The clean-room environment contains only:

1. the current Git-tracked Memory Center files (extracted from `git archive HEAD`),
2. declared external dependencies (upstream local_rag 1.6.0, Hermes core, and the selected Python environment),
3. the sanitized example configuration (with paths redirected into the isolated workspace),
4. synthetic test data (no production memories, databases, or vaults).

It verifies plugin discovery/registration, all 12 tool contracts, database initialization, memory save/retrieval, background indexing, ChatGPT/DeepSeek importer dry runs, dashboard availability, install/upgrade/repeated-install safety, and uninstall/keep-data behavior. It uses a deterministic stub embedder for pipeline logic and, when a model directory is supplied, a real EmbeddingGemma smoke test. Results are reported as tested/untested per platform.

**Current result:** PASS (13 passed, 0 failed, 1 skipped) — clean-room run
on 2026-12-13 from a clean Git checkout (`/tmp/mc-clean-src`, commit
`0db00a5`) with pristine upstream `local_rag` 1.6.0, Python 3.14.9 (ARM64),
and the deterministic stub embedder; the real EmbeddingGemma smoke test was
skipped by explicit `--skip-real-model`. Harness: `scripts/test_clean_install.py`
with `--work /tmp/mc_clean_room_phase4e --force --local-rag
/tmp/upstream-lr160/local_rag --hermes-agent $HOME/.hermes/hermes-agent
--python <arm64 Python 3.14.9> --skip-real-model`; report
`/tmp/mc_clean_room_phase4e/clean-report.json`, log `/tmp/mc_clean_run_phase4e.log`.
The earlier phase3j/phase3k runs also passed 13/0/1 at commits `f47626b` /
`74b2b8b`. The harness covers install from a Git archive, runtime initialization,
all 12 tool contracts through the real plugin loader, DB initialization and
retrieval, background worker indexing, ChatGPT/DeepSeek importer dry runs,
upgrade with selective deletion and user-data preservation, runtime-data/retrieval
preservation after upgrade, idempotent repeated install, dashboard
health/overview/projects, uninstall with data kept, reinstall with data kept,
and 12/12 tool contracts after reinstall. The stub embedder is deterministic
(token hash, L2-normalized) so retrieval results are reproducible; the real
model smoke test is a separate isolated run and is not part of this stub result.

### 5.1 Phase 4 real-model validation (isolated, not the clean-room stub)

The real EmbeddingGemma validation ran in an isolated runtime (`/tmp/mc_phase4_real`)
against the installed plugin and pristine upstream `local_rag` 1.6.0, with the
EmbeddingGemma 300M seq512 mixed-precision asset, 768 dimensions, and 2 threads.
No production memory, gateway restart, or external publish was involved.

Measured results:

- Model load **9.387 s**; initial index of four notes **27.528 s**; update one
  note and re-index **15.117 s**; unchanged re-index after the version-exclusion
  change **0.038 s**.
- Retrieval **6.739–8.410 s per query** across five queries; every query returned
  the expected current source. The corrected `phase4-alpha` note (hash
  `927d4070…`) is top; the superseded version is not returned after the fix.
- Final run: wall **49.431 s**, CPU **85.23 s user + 0.82 s system = 86.05 s**,
  peak RSS **457.0 MB**.
- Ledger after update: **4 sources / 5 versions** (versions retained for
  audit/rollback); disk payload: data **316,410 bytes / 9 files**, vault
  **2,158 bytes / 5 files**.
- Restart persistence: model reload **10.375–11.955 s**; retrieval remained
  correct. The pre-fix restart check showed the superseded `phase4-alpha`
  version; the post-fix final run shows the current note.
- The version-exclusion commit is `5ddaeb3` (`Exclude superseded memory versions
  from semantic index`); it adds `**/versions/**` to `DEFAULT_EXCLUDES`. Snapshots
  remain for audit/rollback but are not indexed as current context.

These are measurements from one isolated Pi run, not a benchmark suite or a
guarantee for other hardware/loads. Retrieval latency is high for this Pi
configuration; no performance change was made here. x86_64/WSL2 remain
untested; see `docs/CROSS_PLATFORM.md`.

The harness was hardened during Phase 3: it loads the nested
`plugins.entries.memory_center.settings` before indexing, parses JSON output
from the whole stdout/last line, matches the upgraded source for reinstall
checks, walks the upgrade backup directory when carrying unknown files, and
pins the dashboard smoke to the clean-room runtime paths with environment
overrides. Direct-mode indexing is retrieval-only in this harness; the
background worker and the upgrade-data check are the ledger-saving paths.

## 6. Unresolved issues / limitations

- x86_64 native and WSL2 execution have not been performed; treat them as theoretical until tested on those targets.
- The live customized local_rag remains a nonstandard build. It is not the clean-install dependency; replacing it with upstream 1.6.0 is recommended, with a backup and regression run.
- The clean-room test uses the external model asset only for an optional smoke test. If the model is absent, semantic tests fall back to a deterministic stub and the report says so; that is not a real-model validation.
- The dashboard is a router, not a standalone server; uvicorn is optional. The Hermes host owns the dashboard process.
- Local_rag upgrades may change schema or APIs; `check_env.py` reports version/marker changes and the clean-room test should be re-run after any local_rag upgrade. The Memory Center adapter has fallback paths for missing `move_source` and unsupported config shapes, but it cannot compensate for a breaking schema change.
- The example configuration is sanitized; operator-specific paths are placeholders. It intentionally does not include real credentials, vault contents, or production database paths.