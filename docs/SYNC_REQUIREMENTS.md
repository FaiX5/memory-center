# Cross-installation memory synchronization — requirements only

Status: **requirements only. No synchronization code, transport, daemon, or migration is implemented.** This document defines what a future synchronization feature would need to satisfy so that memories and conversations remain correct, deduplicated, and recoverable across installations. It does not authorize production changes, external publishing, or a sync implementation.

## 1. Goals and non-goals

Goals:

- Preserve every user memory and conversation across installs without silent loss.
- Deduplicate the same content/content-version across machines.
- Resolve conflicts deterministically and visibly, not by arbitrary overwrite.
- Keep indexes consistent with synced content and avoid re-embedding unchanged content unnecessarily.
- Remain compatible with existing IDs, metadata, source references, vault data, ledger, projects DB, and local-RAG data.

Non-goals for this phase:

- No sync protocol, server, CLI, or migration.
- No change to production behavior, the dashboard, retrieval, or memory IDs.
- No external publication or network transfer without explicit approval.

## 2. Identity and versioning

1. **Stable memory identity.** Preserve the existing memory ID as the primary key. A synchronized copy must not create a new ID for the same logical memory.
2. **Content identity.** Store a deterministic content hash (canonical serialization: stable key order, normalized whitespace/encoding policy) alongside metadata. Hash includes only user-visible content and controlled fields, not volatile sync timestamps or machine-local paths.
3. **Version history.** Retain prior versions per memory (the existing `versions/` and ledger version records) with parent/version ordering. A sync update must create a new version, not overwrite history.
4. **Tombstones/retire.** Deleting or retiring a memory must propagate a tombstone that wins over a stale resurrect of older content, with an explicit policy for restoring from backup.
5. **Schema version.** Include a schema/format version and feature flags. Reject or quarantine unsupported versions rather than silently ignoring fields.
6. **Machine identity.** Each installation gets a persistent, non-secret installation ID (separate from any API key). Duplicate installation IDs are detected and rejected or re-keyed explicitly.

## 3. Ordering and causality

7. **Per-memory sequence.** Each memory/version has a monotonic sequence or logical timestamp plus source/install ID. Total order is not assumed; conflicts are resolved by policy.
8. **Transaction boundary.** A sync unit (one memory/version or a small batch) is applied atomically where the storage permits. Partial application must be detectable and reversible/quarantined.
9. **Idempotency.** Reapplying the same operation must not duplicate versions, notes, or events. Use an operation ID/content hash + source + sequence; the ledger records applied operations.
10. **Delivery semantics.** At-least-once delivery with idempotent apply is acceptable; exactly-once is not assumed. Offline queues must persist across restarts and survive process death.
11. **Ordering across machines.** Concurrent updates to the same memory must not lose an update silently. Detect concurrency and report/conflict; last-writer-wins only where explicitly configured and logged.
12. **Index consistency.** After applying content, invalidate/rebuild affected index entries before retrieval returns results. A sync must not expose stale embeddings for replaced content. The existing version-exclusion rule (`**/versions/**`) must keep superseded snapshots out of the current index.

## 4. Conflict resolution

13. **Explicit policy.** Define per-scope/default policy: field-level merge, whole-record LWW with timestamp/sequence, manual conflict, or append-only for conversations. The policy must be documented and testable.
14. **Conflict report.** On unresolved conflict, keep both versions/records, create a conflict marker/report, and require an explicit resolution. Do not drop data.
15. **Determinism.** Given the same inputs and policy, the result must be byte-stable for canonical serialization (so hashes/indexes agree).
16. **Deletion semantics.** Deletion vs update, delete vs delete, and delete vs sync in flight need defined precedence and tombstone propagation; restore must be possible from backup/version history.

## 5. Integrity and security

17. **Checksums/authentication.** Transport and payload integrity: checksums per message/batch; authenticated transport (TLS) and authenticated peers. Do not put credentials/secrets in sync payloads or logs. Optional end-to-end encryption with key rotation.
18. **Privacy/permissions.** Tags, projects, native memory, and vault content may have different sensitivity. Define sync scope and ACL/redaction behavior; do not sync private data by default. Audit log entries should not contain full private transcripts unless explicitly configured.
19. **Restore safety.** Synchronization must be testable against backups: restore order (code → databases → vault/index), checksums, and a post-restore validation (counts, IDs, retrieval smoke). A failed sync must not destroy local data; quarantine and rollback paths must exist.
20. **Observability.** Report sync status per peer/scope: queued/applied/failed/conflicted counts, lag, last successful sync, errors, and schema versions. Operators must be able to reconcile without guessing.

## 6. Compatibility and test matrix

21. **Hermes/local_rag/schema compatibility.** Support/define compatibility with supported Hermes core versions, local_rag 1.6.0 plus patches, Memory Center schema versions, and Python/SQLite/FTS5. Document which components must be upgraded together.
22. **Platform matrix.** Test ARM64 Linux (Raspberry Pi 4), x86_64 Ubuntu, and WSL2 Ubuntu separately; x86_64/WSL2 remain untested for the current build. Include path differences (`/proc`, mounts, case sensitivity), SQLite/FTS5 behavior, and model/runtime availability.
23. **Data migration.** Existing vaults, ledgers, projects DBs, local-RAG indexes, and imported conversation archives must remain readable. Provide a dry-run/backup migration path; no in-place destructive migration without a verified backup.
24. **Performance/resource budgets.** Define acceptable sync latency, batch size, retry/backoff, and Pi resource impact. Re-indexing must not require re-embedding unchanged content unless the embedding model/dimensions change; model version/dimensions must be pinned and validated.
25. **Acceptance criteria.** A sync trial must demonstrate: no duplicate IDs/versions for repeated delivery; no lost concurrent updates without a conflict report; deterministic hashes; index/content agreement; restart resilience; restore/rollback; and explicit pass/fail per platform. Production data is not used for trials.

## 7. Explicit boundary

This document is a requirements list only. Implementing any item, choosing a transport, or exposing a sync command is a separate change with its own isolated tests, backup/rollback plan, and user approval. No sync implementation, external publish, production write, or gateway restart was performed.