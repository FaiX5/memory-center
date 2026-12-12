# Memory Center — Consolidation Plan (Phase 2 executed)

**Date:** 2026-12-12 (UTC+04)
**Live plugin root (unchanged):** `$HOME/.hermes/plugins/memory_center/`
**Status:** Phase 1 complete. Phase 2 implementation, regression, and local Git are complete. No Phase 3, semantic retrieval enhancement, dashboard redesign, or unrelated feature work was undertaken. No remote repository, publish, data relocation, or gateway restart was performed.

> **Publication note:** sanitized 2026-12-12. Machine-specific paths are shown as `$HOME`; no private transcript identifier remains. Keep this internal unless a public review is approved.

> **Scope freeze:** No semantic retrieval enhancements, dashboard redesign, or other unrelated feature development. The dashboard bundle remains compiled output; its original source/build configuration was not located and was not reconstructed.

---

## 1. Principles

1. **One live plugin.** The plugin stays at `$HOME/.hermes/plugins/memory_center/`. No second active copy; the stale `$HOME/.hermes/memory-center/memory_center/` is not a plugin and is not used.
2. **Data stays outside the plugin.** The vault, ledger, projects DB, RAG DB, index manifest, native memory, and `state.db` remain runtime data, not repository contents.
3. **External dependencies stay external.** `local_rag` v1.6.0 and Hermes core are not vendored; they are documented with versions and required APIs.
4. **Behind a gate.** Every later phase has a verification gate. Nothing in Phase 2+ runs until the current phase passes and the user approves the phase.
5. **Reversible.** Each phase is a discrete commit/tag with a rollback path. No migrations that rewrite originals.

---

## 2. Phase plan

| Phase | Scope | Files touched | Gate to next phase |
|---|---|---|---|
| **1 — Audit + plan** (done) | Inventory, classification, findings, consolidation plan, handover | New: `docs/AUDIT.md`, `docs/CONSOLIDATION_PLAN.md`, `HANDOVER.md`; append to `$HOME/HANDOVER.md` | User review of this plan |
| **2 — Packaging hygiene + portable paths + validation** (done) | Importers, packaging, path parameterization, privacy/synthetic fixtures, bounded `history_search`, regression, local Git | New: `memory_center/importers.py`, `scripts/import_chatgpt_export.py`, `scripts/unify_obsidian_sessions.py`, `tests/test_importers.py`, `README.md`, `LICENSE`, `.gitignore`, `docs/DEPENDENCIES.md`, `docs/DEPLOYMENT.md`; modified: `config.py`, `retriever.py`, `_local_rag.py`, `tools.py`, root `__init__.py`, `dashboard/plugin_api.py`, `plugin.yaml`, `scripts/validate_10_scenarios.py`, `scripts/test_tool_contract.py`, `tests/test_memory_center.py`, `tests/test_redaction.py`, `HANDOVER.md`, `docs/AUDIT.md` | 50/50 tests, 10/10 scenarios, tool contract 12/12 with 0 failures, production snapshot unchanged, clean Git at `84f3532` |
| **3 — Maintainability / future enhancements** (not undertaken) | Dashboard source/build, semantic retrieval enhancement, unrelated features | — | Requires a new decision and approval; out of scope for this phase |
| **4 — Publish / portable** (not undertaken) | Git init, private repo first, clean-room install test, optional live switch | Git commits `62ad82c`/`84f3532`; no remote | Requires explicit approval; no remote or publish |

**Not in any phase without a new decision:** rewriting the retrieval algorithm, changing the ledger schema, migrating existing data, rotating credentials, or changing the enabled/disabled state.

---

## 3. Exact source → proposed destination

### 3.1 Keep in place (live plugin)

| Source | Proposed destination | Action | Phase |
|---|---|---|---|
| `$HOME/.hermes/plugins/memory_center/` | same | Keep as the single live root | — |
| `$HOME/.hermes/plugins/memory_center/memory_center/config.py` | same | Replace six absolute defaults with `HERMES_HOME`-relative/env-overridable paths; preserve effective live values | 2 |
| `$HOME/.hermes/plugins/memory_center/memory_center/retriever.py` | same | Remove literal vault/native/projects/RAG defaults; require values from `Config` | 2 |
| `$HOME/.hermes/plugins/memory_center/memory_center/_local_rag.py` | same | Replace fixed `$HOME/.hermes/plugins/local_rag` with env/plugin discovery; generic error | 2 |
| `$HOME/.hermes/plugins/memory_center/dashboard/plugin_api.py` | same | Read vault from config/`HERMES_HOME`; keep ledger/state under `HERMES_HOME` | 2 |
| `$HOME/.hermes/plugins/memory_center/__init__.py` | same | Generate guidance text with the configured vault path instead of a literal | 2 |
| `$HOME/.hermes/plugins/memory_center/scripts/test_tool_contract.py` | same | Add `--plugin-src/--hermes-agent/--work` and env defaults; no hard-coded `$HOME` | 2 |
| `$HOME/.hermes/plugins/memory_center/scripts/validate_10_scenarios.py` | same, or move to `scripts/private/` | Add `--fixture`; synthetic transcript by default; real-transcript scenario opt-in via env and never the default | 2 (or 3) |
| `$HOME/.hermes/plugins/memory_center/plugin.yaml` | same | Add license/author/repository **only if** the Hermes plugin schema supports them (verify against Hermes docs before editing) | 2 |
| `$HOME/.hermes/plugins/memory_center/tests/test_redaction.py` | same | Replace the synthetic `$HOME/AI/Obsidian` sample with a relative placeholder | 2 |

### 3.2 New files (proposed)

| Source (none) | Proposed destination | Purpose | Phase |
|---|---|---|---|
| — | `$HOME/.hermes/plugins/memory_center/README.md` | Install, requirements, configuration, data paths, verification commands | 2 |
| — | `$HOME/.hermes/plugins/memory_center/LICENSE` | License choice (decision required; see §4) | 2 |
| — | `$HOME/.hermes/plugins/memory_center/.gitignore` | `__pycache__/`, `*.pyc`, `.env`, local DBs, scratch | 2 |
| — | `$HOME/.hermes/plugins/memory_center/docs/DEPENDENCIES.md` | `local_rag` 1.6.0 API, Hermes core requirements, FastAPI, model provenance/license | 2 |
| — | `$HOME/.hermes/plugins/memory_center/docs/DEPLOYMENT.md` | Portable install, paths, backups, restore, what must stay private | 2 |
| — | `$HOME/.hermes/plugins/memory_center/docs/ARCHITECTURE.md` | Component map and data flow (can reuse `docs/AUDIT.md` §3) | 3 |
| — | `$HOME/.hermes/plugins/memory_center/dashboard/src/...` + build config | Frontend source; `dist/` becomes build output | 3 |
| — | `$HOME/.hermes/plugins/memory_center/tests/fixtures/...` | Synthetic transcript/note fixtures | 3 |

### 3.3 Outside the plugin (do not move into the repo)

| Source | Proposed destination | Action | Phase |
|---|---|---|---|
| `$HOME/.hermes/memory-center/ledger.sqlite3` | unchanged | Runtime data; document only | — |
| `$HOME/.hermes/memory-center/projects.sqlite3` | unchanged | Runtime data | — |
| `$HOME/.hermes/memory-center/localrag-vault-index.json` | unchanged | Runtime manifest | — |
| `$HOME/.hermes/memory-center/native-sync.json` | unchanged | Runtime manifest | — |
| `$HOME/.hermes/local-rag/memory.db` | unchanged | RAG data | — |
| `$HOME/.hermes/memories/` | unchanged | Native memory | — |
| `$HOME/.hermes/state.db` | unchanged | Conversation archive | — |
| `$HOME/AI/Obsidian/` | unchanged | Vault (private) | — |
| `$HOME/.hermes/plugins/local_rag` | unchanged | External dependency v1.6.0 | — |
| `$HOME/.hermes/memory-center/backups/staging-2026-12-11` | unchanged | Frozen verified backup — **do not modify** | — |
| `$HOME/.hermes/memory-center/quarantine/` | unchanged | Restricted data — **do not modify** | — |
| `$HOME/.hermes/memory-center/scripts/` | unchanged | Private operational tooling; not part of the plugin repo | — |

### 3.4 Delete/prune (temporary or obsolete)

| Source | Action | Phase |
|---|---|---|
| `$HOME/.hermes/plugins/memory_center/**/__pycache__/` (5 dirs, ~900 KB) | Delete; add to `.gitignore` | 2 |
| `$HOME/.hermes/memory-center/memory_center/__pycache__/` (stale 3.13-only copy) | Delete; it is not the live package | 2 |
| `$HOME/.hermes/memory-center/localrag-sessions-index.json.bak-1797095048` | Delete or archive outside the repo | 2 |
| `$HOME/.hermes/memory-center/localrag-vault-index.json.lock` | Remove when idle; add ignore | 2 |
| `$HOME/.hermes/cache/scratch/mc_contract/` | Prune after the next tool-contract run | 2 |
| `$HOME/.hermes/memory-center/manifests/batch-d-sessions.json` | Prune or archive | 2 |

---

### 3.5 Phase 2 execution record — relocations and files

**Relocations: none.** No file was moved into or out of the plugin. Phase 2 was in-place edits plus new files under `$HOME/.hermes/plugins/memory_center/`.

New: `memory_center/importers.py`, `scripts/import_chatgpt_export.py`, `scripts/unify_obsidian_sessions.py`, `tests/test_importers.py`, `README.md`, `LICENSE`, `.gitignore`, `docs/DEPENDENCIES.md`, `docs/DEPLOYMENT.md`, `docs/AUDIT.md` (Phase 1 + remediation), `docs/CONSOLIDATION_PLAN.md` (this plan + execution record), and `HANDOVER.md` (plugin-level closure).

Modified in place: `memory_center/config.py`, `memory_center/retriever.py`, `memory_center/_local_rag.py`, `memory_center/tools.py`, root `__init__.py`, `dashboard/plugin_api.py`, `plugin.yaml`, `scripts/validate_10_scenarios.py`, `scripts/test_tool_contract.py`, `tests/test_memory_center.py`, `tests/test_redaction.py`.

External files left in place and not re-run: `/home/admin/scripts/import_chatgpt_sessions.py`, `/home/admin/scripts/batch_d_sessions.py`, `/home/admin/scripts/unify_obsidian_sessions.py`. The frozen staging backup and `/home/admin/.hermes/memory-center/PHASE2_BASELINE.txt` were not modified.

### 4. Decisions adopted in Phase 2

1. **License:** MIT, subject to upstream compatibility verification. `LICENSE` was added; no third-party code was vendored, and `local_rag`/models remain external.
2. **Dashboard:** keep the compiled bundle; do not rebuild or redesign. Original source/build configuration was not located. No dashboard redesign was undertaken.
3. **`history_search`:** expose it as a controlled, explicitly invoked, config-gated, read-only, snippet-only, bounded plugin tool. Automatic retrieval never calls it.
4. **Validator:** synthetic fixtures by default. Private transcripts are not required for public tests; the real transcript was not re-imported or re-indexed.
5. **Vendor `local_rag`?** No — keep it external at v1.6.0, documented with required APIs and observed custom modifications.
6. **Git:** local Git initialized after sanitization; commits `62ad82c` and `84f3532`; clean tree; no remote. No push/publish.

## 5. Verification gates (actual results)

1. **License:** Apache-2.0, MIT, or all-rights-reserved/proprietary. This determines the `LICENSE` file and any plugin metadata. (Recommendation: Apache-2.0 if this will be shared; MIT if it is a small internal tool.)
2. **Dashboard:** rebuild from source (Phase 3) or keep the compiled bundle and document it as generated. (Recommendation: source + build, because a compiled bundle cannot be reviewed or maintained.)
3. **`history_search`:** expose it as a 12th plugin tool, or remove it and document the external batch script as the only path. (Recommendation: expose it, with read-only limits and a cap.)
4. **Validator:** synthetic fixture by default with the real-transcript scenario behind an explicit opt-in, or move the real-data validator out of the repository entirely. (Recommendation: synthetic default + private opt-in; never commit the real path.)
5. **Vendor `local_rag`?** Recommendation: no — keep it an external dependency pinned to 1.6.0 and document the required API.
6. **Git:** when to `git init` and whether the first remote is private. Phase 4 only.

---

## 5. Verification gates (reusable)

For every phase after 1:

1. `python3 -m unittest tests.test_redaction tests.test_projects tests.test_performance tests.test_resource_gate_lifecycle` → 22 tests, OK.
2. `scripts/test_tool_contract.py` with isolated work → 11/11 registered, 23 dispatches, zero failures (if the real dispatcher is available).
3. Import the package with a disabled config; confirm no side effects.
4. Reload config and confirm the effective paths equal the live paths (path parameterization must not move data).
5. Confirm no writes outside the intended temp/isolated paths.
6. Only then consider the phase complete; report what passed and what remains.

Phase 4 adds: clean-room clone with no private data, isolated vault/ledger/RAG, the same gates, and a documented rollback (stop plugin, restore previous checkout/config).

---

## 6. Immediate next step (after your approval)

Phase 2 only: create `README.md`, `LICENSE` (per your choice), `.gitignore`, `docs/DEPENDENCIES.md`, `docs/DEPLOYMENT.md`; parameterize the six hardcoded path groups; add `.gitignore`d cleanup; then run gate 1–5. No data migration, no service restart, no publish.