# Cross-platform readiness and platform dependency boundaries

Status: **ARM64 Linux validated. x86_64 Linux and WSL2 Ubuntu are NOT executed and no compatibility is claimed.** This document records what was tested, what was audited, and where the boundary is. It is a requirements/assessment document, not a compatibility guarantee.

## 1. Validation status

| Target | State | Evidence |
|---|---|---|
| Raspberry Pi 4, ARM64 Linux 6.12.75+rpt-rpi-v8, Python 3.14.9, Hermes 3.14 | Clean-room **13 passed / 0 failed / 1 skipped** at repo commit `0db00a5`; real EmbeddingGemma smoke run in an isolated runtime | `/tmp/mc_clean_room_phase4e/clean-report.json`, `/tmp/mc_clean_run_phase4e.log`; `/tmp/mc_phase4_real/final_timed.log` |
| Linux x86_64 (Ubuntu and other distributions) | **Not executed.** Pure-Python source and architecture detection only. No x86_64 execution claim. | `docs/DEPENDENCIES.md` platform rows; `scripts/check_env.py` |
| WSL2 Ubuntu | **Not executed.** Same caveats as x86_64. No WSL2 execution claim. | `docs/DEPENDENCIES.md` platform rows |

The clean-room run uses a deterministic stub embedder for pipeline logic. The real-model run uses the actual EmbeddingGemma assets and is reported separately. Neither run touches production memory, restarts the production gateway, or writes outside isolated `/tmp` workspaces.

## 2. Code versus platform dependencies versus configuration versus portable user data

### 2.1 Code

- 51 tracked files; no compiled plugin binaries, no architecture-specific `.so`/`.pyd`/`.whl`/`.tflite`/`.onnx`/`.gguf` files in the repository.
- Pure-Python core plus optional dependencies. `check_env.py` reports `platform.system()`/`platform.machine()` and maps `aarch64`/`arm64` to `linux-arm64`, `x86_64`/`amd64` to `linux-x86_64`; it does not branch core behavior on architecture.
- Operational paths are resolved through config, `~`, `$HERMES_HOME`, and `MEMORY_CENTER_*` environment overrides. Hard-coded `/home/admin` appears only in historical docs, the clean-room test's default `--hermes-agent` path (test-only), and documentation prose; it is not an operational default.
- The repository has no Git remote and no published artifact. The source package is built from `git archive`; it does not embed a remote URL or production paths.

### 2.2 Platform dependencies

- Core: Python 3.10+ for Memory Center core; Python 3.11+ is effective with local_rag 1.6.0. SQLite with FTS5 (bundled with the Python runtime/OS). Hermes core is host-provided.
- External: hermes-local-rag 1.6.0 plus its local patches; EmbeddingGemma TFLite assets (optional for the smoke test; required for real semantic retrieval); PyYAML (recommended); FastAPI/httpx/Starlette (dashboard/test-only, host-provided).
- No architecture-specific plugin binaries are shipped. LiteRT `.tflite` assets are model assets, not compiled plugin binaries; their availability is a model/runtime dependency, not a claim that every architecture has the same LiteRT build.
- The live customized local_rag is a nonstandard build; the clean-install dependency is upstream 1.6.0. Replacing the live build requires a backup and regression run.
- ARM64 was validated on the Pi 4. x86_64/WSL2 were not executed. `qemu-user-static` is available as a Debian package candidate, but no QEMU user-emulation test was run; `bwrap` is present but is a sandbox tool, not an x86_64 emulator. Treat x86_64/WSL2 as theoretical until tested on those targets.

### 2.3 Configuration

- YAML settings; paths are relative/expanded; operator-specific paths are placeholders.
- Environment overrides: `MEMORY_CENTER_VAULT`, `MEMORY_CENTER_LEDGER`, `MEMORY_CENTER_PROJECTS_DB`, `MEMORY_CENTER_RAG_DB`, `MEMORY_CENTER_NATIVE_MEMORY`, `MEMORY_CENTER_INDEX_MANIFEST`, `MEMORY_CENTER_LIVE_PLUGIN`, `MEMORY_CENTER_LIVE_LOCAL_RAG`, `MEMORY_CENTER_LOCAL_RAG_PLUGIN`, `HERMES_EMBEDDINGGEMMA_DIR`.
- The clean-room and isolated Phase 4 configs redirect every runtime path into `/tmp`; no production database, vault, or credential is read.
- Dashboard auth/port settings are configuration; no credentials are stored in the repository.

### 2.4 Portable user data

- Portable data: Obsidian vault (including `memory/` and `versions/`), ledger SQLite, projects SQLite, local-RAG SQLite/index, native memory directory, and any operator-added files.
- Install/upgrade/uninstall are code operations; runtime data is not rebuilt by install. Upgrade preserves unknown/user files and runtime data; code-only rollback restores code and `install.json` from a timestamped backup while leaving runtime data untouched.
- Version snapshots under `vault/versions/` are audit/rollback data. The default index excludes them (`**/versions/**`) so retrieval uses the current note per memory ID; the files remain for history/rollback.
- Data migration/synchronization is not implemented. Cross-installation memory synchronization requirements are in [`SYNC_REQUIREMENTS.md`](SYNC_REQUIREMENTS.md).

## 3. ARM64 resource measurements (isolated Phase 4 runtime)

Measured on the Pi 4 / ARM64 with the real EmbeddingGemma 300M seq512 mixed-precision asset, 768 dimensions, 2 threads, isolated `/tmp/mc_phase4_real`:

- Model load: **9.387 s**.
- Initial index of four notes: **27.528 s**.
- Update one note (new content hash, version 2) and re-index: **15.117 s**.
- Re-index after the version-exclusion change (unchanged content): **0.038 s**.
- Retrieval: **6.739–8.410 s per query** across five queries; every query returned the expected current source. The corrected `phase4-alpha` note (hash `927d4070…`) is the top result; the superseded version is not returned after the fix.
- Final full run: wall **49.431 s**, CPU **85.23 s user + 0.82 s system = 86.05 s**, peak RSS **457.0 MB**.
- Ledger after update: **4 sources / 5 versions** (versions retained for audit/rollback); disk payload: data **316,410 bytes / 9 files**, vault **2,158 bytes / 5 files**.
- Restart persistence: model reload **10.375–11.955 s** across restart checks; retrieval remained correct after restart. The pre-fix restart check showed the superseded version for `phase4-alpha`; the post-fix final run shows the current note.

These are measurements on one isolated Pi run, not a benchmark suite or a guarantee for other hardware/loads. The clean-room uses a stub embedder and a raised test-only `max_loadavg` of `4.0` (product default remains `1.5`) so host load from the Hermes gateway/dashboard does not cause a functional false failure; that configuration is not a load-test result.

## 4. Installation package

The package is a source tarball, not a binary:

```
dist/memory-center-0.1.0-20261213.tar.gz
dist/SHA256SUMS
```

It contains the Git-tracked source, install/upgrade/uninstall scripts, examples, tests, and this documentation. It contains no runtime databases, vault contents, credentials, or production paths. The installer detects and reports the platform and uses the Python environment/operator-selected `local_rag`; it does not ship a compiled extension.

**ARM64 Linux: validated by the clean-room and isolated real-model runs above. x86_64 Linux/WSL2: not tested; no compatibility claim.** An x86_64 user should treat installation as a separate test before relying on it. The package is architecture-neutral in the sense that it contains no platform-specific binaries, but architecture neutrality is not evidence that x86_64 execution has been validated.

## 5. Limitations and next steps

- x86_64 native and WSL2 remain untested; no claim is made. A separate x86_64 test matrix is required before any compatibility statement.
- The clean-room is a stub-embedder pipeline test; the real-model run is isolated and separate. The real-model run is not a performance guarantee or a load test.
- Retrieval latency is high on this Pi configuration (6.7–8.4 s per query); this may improve with more threads/hardware acceleration or a different backend, but no such change was made or measured here.
- The live customized local_rag is nonstandard; upstream 1.6.0 is the clean-install dependency.
- Synchronization is documented as requirements only; it is not implemented, and no external publish or production write occurred.