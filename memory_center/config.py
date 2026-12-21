"""Configuration for the memory_center plugin.

Defaults are inert: the plugin does nothing until an operator enables it in
config.yaml (plugins.entries.memory_center) and sets enabled: true.
No credential or secret value is ever read, logged or returned here.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from typing import Any

from . import profiles

# Central path resolution. Paths may be set with "~", absolute paths, or the
# "@hermes@" token (expanded against HERMES_HOME). Environment variables win
# over config.yaml and are documented per key:
#   MEMORY_CENTER_VAULT, MEMORY_CENTER_LEDGER, MEMORY_CENTER_PROJECTS_DB,
#   MEMORY_CENTER_RAG_DB, MEMORY_CENTER_NATIVE_MEMORY,
#   MEMORY_CENTER_INDEX_MANIFEST
HERMES_HOME_DEFAULT = "~/.hermes"


def _hermes_home() -> str:
    return os.path.expanduser(os.environ.get("HERMES_HOME", HERMES_HOME_DEFAULT))


def _expand_path(value: str) -> str:
    text = str(value)
    if text.startswith("@hermes@"):
        text = _hermes_home() + text[len("@hermes@"):]
    return os.path.expanduser(text)


# Port defaults: vault is a user directory, ledger/databases live under HERMES_HOME.
# Production paths are preserved because HERMES_HOME resolves to the same
# directory as before and the vault default is the same Obsidian folder.
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "vault_root": "~/AI/Obsidian",
    "memory_dir": "memory",
    "ledger_path": "@hermes@/memory-center/ledger.sqlite3",
    "versions_dir": "_memory_center/versions",
    "local_rag_db": "@hermes@/local-rag/memory.db",
    "namespace": "vault",
    "projects_db": "@hermes@/memory-center/projects.sqlite3",
    "state_db": "@hermes@/state.db",
    "performance": {
        "auto_memory_ops": "off",
        "index_archives": False,
        "include_notebook": False,
        "include_proposed": False,
        "max_file_mb": 50,
        "max_chars": 200000,
        "max_files_per_job": 2000,
        "embedding_batch": 32,
        "model_memory_mb": 1536,
        "index_memory_mb": 1024,
        "max_memory_pct": 75,
        "max_loadavg": 1.5,
        "max_threads": 2,
        "pause_on_high_load": True,
        "exclude_globs": [
            "**/.git/**",
            "**/node_modules/**",
            "**/archive/**",
            "**/_backup_stubs/**",
            "**/_memory_center/**",
            "**/quarantine/**",
        ],
    },
    "pre_llm": {
        "enabled": True,
        "max_results": 3,
        "max_chars": 4800,
        "include_archives": False,
        "include_notebook": False,
        "use_embeddings": False,
        "native_sync_budget_s": 1.0,
        "semantic_fallback": {
            "enabled": False,
            "embedder_url": "",
            "dimensions": 384,
            "document_prefix": "",
            "query_prefix": "",
            "min_lexical_score": 0.26,
            "min_semantic_score": 0.40,
            "max_results": 3,
            "timeout_ms": 2500,
            "max_memory_mb": 1536,
            "max_memory_pct": 85.0,
            "max_query_chars": 1000,
            "max_threads": 2,
            "max_loadavg": 1.5,
        },
        "exclude_globs": [
            "**/Sessions/**",
            "**/_backup_stubs/**",
            "**/_memory_center/**",
            "**/quarantine/**",
            "**/.obsidian/**",
            "**/request_dump*",
        ],
    },
    "write": {
        "index_after_write": False,
        "allow_update": True,
        "allow_delete": False,
    },
    "native_memory_dir": "@hermes@/memories",
    "native_sync": {
        "enabled": True,
        "max_entries": 200,
    },
    "indexer": {
        "manifest_path": "@hermes@/memory-center/localrag-vault-index.json",
        "queue_enabled": True,
        "worker_enabled": True,
        "drain_interval_seconds": 30,
        "scan_interval_seconds": 300,
        "max_queue_per_drain": 50,
        "max_files_per_job": 200,
        "max_retries": 5,
        "batch_size": 8,
        "max_batch_tokens": 768,
        "timeout_seconds": 180,
        "move_on_rename": True,
        "delete_missing": True,
        "allow_proposed": False,
        "max_file_mb": 5,
        "dimensions": 512,
        "embedding_backend": "litert",
        "embedder_url": "",
        "document_prefix": "",
        "query_prefix": "",
        "exclude_globs": [
            "**/Sessions/**",
            "**/_backup_stubs/**",
            "**/_memory_center/**",
            "**/quarantine/**",
            "**/.obsidian/**",
            "**/transcripts/**",
            "**/stubs/**",
        ],
    },
    "history_search": {
        "enabled": True,
        "max_results": 10,
        "max_chars_per_result": 1200,
        "include_transcripts": True,
        "fallback": {
            "enabled": False,
            "max_results": 2,
            "max_chars_per_result": 800,
            "include_transcripts": True,
        },
    },
    "automatic_extraction": {
        "enabled": False,
        "worker_enabled": True,
        "poll_seconds": 2.0,
        "max_jobs_per_minute": 5,
        "max_attempts": 5,
        "debounce_seconds": 2.0,
        "batch_turns": 1,
        "min_confidence": 0.55,
        "auto_write_confidence": 0.7,
        "max_facts_per_turn": 3,
        "state_db": "@hermes@/state.db",
        "defer_grace_seconds": 60,
        "max_pending": 500,
        "job_lease_seconds": 120,
    },
    "session_archive": {
            "enabled": False,
            "root": "Sessions/Hermes",
            "archive_dir": "Archive",
            "index_dir": "Sessions/Hermes/_index",
            "summary_suffix": ".summaries.md",
            "state_db": "@hermes@/state.db",
            "include_tool_output": False,
            "max_files_per_run": 20,
            "worker": {
                "enabled": False,
                "poll_seconds": 5.0,
                "max_sessions_per_run": 2,
                "max_seconds": 20.0,
                "lease_seconds": 180,
                "heartbeat_seconds": 15,
                "idle_after_seconds": 0,
            },
            "index": {
                "namespace": "hermes_archive",
                "manifest_path": "@hermes@/memory-center/sessions-index.json",
                "queue_enabled": True,
                "worker_enabled": False,
                "drain_interval_seconds": 30,
                "max_queue_per_drain": 20,
                "max_files_per_job": 50,
            },
            "indexer": {
                "manifest_path": "@hermes@/memory-center/sessions-index.json",
                "queue_enabled": True,
                "worker_enabled": False,
                "drain_interval_seconds": 30,
                "scan_interval_seconds": 300,
                "max_queue_per_drain": 20,
                "max_files_per_job": 50,
                "max_retries": 5,
                "max_file_mb": 20,
                "dimensions": 512,
                "exclude_globs": [
                    "**/.obsidian/**",
                    "**/_memory_center/**",
                    "**/quarantine/**",
                    "**/backup_stubs/**",
                    "**/transcripts/**",
                    "**/Sessions/Hermes/**",
                ],
            },
    },
    # Encrypted-at-rest secrets. Inert by default: the plugin must be enabled
    # and this block must set enabled: true. Values live outside the Obsidian
    # vault (default ~/.hermes/secrets) and are encrypted with a Fernet key in
    # a 0600 key file. Plaintext is never written to the vault file.
    "secret_vault": {
        "enabled": False,
        "vault_path": "@hermes@/secrets/vault.json",
        "key_path": "@hermes@/secrets/vault.key",
        "auto_capture": True,
        "detect_generic": True,
        "generic_min_length": 32,
        "generic_min_entropy": 4.0,
        "min_value_length": 1,
        "staging_ttl_seconds": 600,
        "pending_ttl_seconds": 120,
        "log_filter_refresh_seconds": 0,
        # Credential use: off by default.  An operator must set this to true
        # in the plugin block (never in a prompt) before the assistant may
        # consume a grant.  Grants are also origin/method/path/header bound.
        "allow_assistant_run": False,
        "allow_private_origins": False,
        "grants_path": "@hermes@/secrets/grants.json",
        "max_request_body_chars": 100000,
        "max_response_chars": 20000,
        "request_timeout_seconds": 15,
    },
}


_ENV_PATH_OVERRIDES = {
    "vault_root": "MEMORY_CENTER_VAULT",
    "ledger_path": "MEMORY_CENTER_LEDGER",
    "projects_db": "MEMORY_CENTER_PROJECTS_DB",
    "local_rag_db": "MEMORY_CENTER_RAG_DB",
    "native_memory_dir": "MEMORY_CENTER_NATIVE_MEMORY",
}


def _env_overrides() -> dict:
    """Environment overrides for paths; never secrets."""
    out: dict[str, Any] = {}
    for attr, variable in _ENV_PATH_OVERRIDES.items():
        value = os.environ.get(variable)
        if value:
            out[attr] = value
    return out


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(config: dict | None = None, profile: str | None = None) -> "Config":
    """Merge operator settings over defaults.

    ``config`` is the plugins.entries.memory_center block from config.yaml when
    loaded by Hermes; tests pass an explicit mapping.  When the block carries a
    ``settings`` mapping, that nested operator settings block is flattened for
    the merge; a flat mapping (the previous direct-call format) continues to
    work unchanged.  Missing sections are tolerated.  Path overrides also come
    from environment variables (see _ENV_PATH_OVERRIDES); no secret values are
    read.

    When ``config`` is omitted the active Hermes profile's
    ``plugins.entries.memory_center`` block is loaded, so a profile never runs
    the default profile's settings.  ``profile`` defaults to
    ``profiles.current_profile()``.
    """
    profile = (profile or profiles.current_profile()).strip() or profiles.DEFAULT_PROFILE
    if config is None:
        config = profiles.profile_config_block(profile)
    if isinstance(config, dict) and isinstance(config.get("settings"), dict):
        # Hermes passes the plugins.entries.memory_center block, whose operator
        # settings live under "settings".  Flatten that block so the nested
        # session_archive/automatic_extraction/indexer settings are actually
        # read, while keeping any top-level keys as overrides.  The flat
        # settings mapping used by older callers remains valid.
        base = {k: v for k, v in config.items() if k != "settings"}
        # Top-level keys are explicit overrides and must win over the nested
        # settings block; otherwise a mixed config silently ignores them.
        config = _deep_merge(config["settings"], base)
    raw = _deep_merge(DEFAULTS, config or {})
    raw.update(_env_overrides())
    manifest = os.environ.get("MEMORY_CENTER_INDEX_MANIFEST")
    if manifest:
        raw["indexer"] = _deep_merge(raw.get("indexer") or {}, {"manifest_path": manifest})
    cfg = Config.from_mapping(raw)
    cfg.profile = profile
    cfg.profile_root = str(profiles.profile_root(profile))
    cfg.profile_config = str(profiles.profile_config_path(profile))
    return cfg


@dataclass
class Config:
    enabled: bool = False
    vault_root: str = DEFAULTS["vault_root"]
    memory_dir: str = DEFAULTS["memory_dir"]
    ledger_path: str = DEFAULTS["ledger_path"]
    versions_dir: str = DEFAULTS["versions_dir"]
    local_rag_db: str = DEFAULTS["local_rag_db"]
    namespace: str = DEFAULTS["namespace"]
    projects_db: str = DEFAULTS["projects_db"]
    state_db: str = ""
    profile: str = profiles.DEFAULT_PROFILE
    profile_root: str = ""
    profile_config: str = ""
    performance: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["performance"]))
    pre_llm: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["pre_llm"]))
    write: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["write"]))
    indexer: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["indexer"]))
    native_memory_dir: str = DEFAULTS["native_memory_dir"]
    native_sync: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["native_sync"]))
    history_search: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["history_search"]))
    automatic_extraction: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["automatic_extraction"]))
    session_archive: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["session_archive"]))
    secret_vault: dict = field(default_factory=lambda: copy.deepcopy(DEFAULTS["secret_vault"]))

    def __post_init__(self) -> None:
        """Expand "~", HERMES_HOME placeholders and env-independent paths."""
        self.vault_root = _expand_path(self.vault_root)
        self.ledger_path = _expand_path(self.ledger_path)
        self.local_rag_db = _expand_path(self.local_rag_db)
        self.projects_db = _expand_path(self.projects_db)
        self.native_memory_dir = _expand_path(self.native_memory_dir)
        self.profile = (self.profile or profiles.DEFAULT_PROFILE).strip() or profiles.DEFAULT_PROFILE
        self.profile_root = _expand_path(self.profile_root) if self.profile_root else ""
        self.profile_config = _expand_path(self.profile_config) if self.profile_config else ""
        if self.state_db:
            self.state_db = _expand_path(self.state_db)
        self.indexer = copy.deepcopy(self.indexer)
        if self.indexer.get("manifest_path"):
            self.indexer["manifest_path"] = _expand_path(self.indexer["manifest_path"])
        self.session_archive = copy.deepcopy(self.session_archive)
        session_indexer = self.session_archive.get("indexer") or {}
        if session_indexer.get("manifest_path"):
            session_indexer["manifest_path"] = _expand_path(session_indexer["manifest_path"])
        self.secret_vault = copy.deepcopy(self.secret_vault)
        if self.secret_vault.get("vault_path"):
            self.secret_vault["vault_path"] = _expand_path(self.secret_vault["vault_path"])
        if self.secret_vault.get("key_path"):
            self.secret_vault["key_path"] = _expand_path(self.secret_vault["key_path"])
        if self.secret_vault.get("grants_path"):
            self.secret_vault["grants_path"] = _expand_path(self.secret_vault["grants_path"])
        self.history_search = copy.deepcopy(self.history_search)

    def state_db_path(self) -> str:
        """Resolved state.db for this config's profile.

        The default placeholder resolves to a profile-local ``state.db`` when
        the profile has one, so a profile never silently reads the default
        profile's history.
        """
        return profiles.resolve_state_db(
            self.profile or profiles.DEFAULT_PROFILE,
            self.state_db,
        )

    @property
    def ledger_path_resolved(self) -> str:
        return profiles.resolve_ledger_path(self.profile, self.ledger_path)

    @classmethod
    def from_mapping(cls, raw: dict) -> "Config":
        pre = raw.get("pre_llm") or {}
        write = raw.get("write") or {}
        return cls(
            enabled=bool(raw.get("enabled", False)),
            vault_root=str(raw.get("vault_root", DEFAULTS["vault_root"])),
            memory_dir=str(raw.get("memory_dir", DEFAULTS["memory_dir"])),
            ledger_path=str(raw.get("ledger_path", DEFAULTS["ledger_path"])),
            versions_dir=str(raw.get("versions_dir", DEFAULTS["versions_dir"])),
            local_rag_db=str(raw.get("local_rag_db", DEFAULTS["local_rag_db"])),
            namespace=str(raw.get("namespace", DEFAULTS["namespace"])),
            projects_db=str(raw.get("projects_db", DEFAULTS["projects_db"])),
            state_db=str(raw.get("state_db", DEFAULTS["state_db"])),
            profile=str(raw.get("profile") or profiles.current_profile()),
            profile_root=str(raw.get("profile_root") or ""),
            profile_config=str(raw.get("profile_config") or ""),
            performance=copy.deepcopy(_deep_merge(DEFAULTS["performance"], raw.get("performance") or {})),
            pre_llm=copy.deepcopy(_deep_merge(DEFAULTS["pre_llm"], raw.get("pre_llm") or {})),
            write=copy.deepcopy(_deep_merge(DEFAULTS["write"], raw.get("write") or {})),
            indexer=copy.deepcopy(_deep_merge(DEFAULTS["indexer"], raw.get("indexer") or {})),
            native_memory_dir=str(raw.get("native_memory_dir", DEFAULTS["native_memory_dir"])),
            native_sync=copy.deepcopy(_deep_merge(DEFAULTS["native_sync"], raw.get("native_sync") or {})),
            history_search=copy.deepcopy(
                _deep_merge(DEFAULTS["history_search"], raw.get("history_search") or {})
            ),
            automatic_extraction=copy.deepcopy(
                _deep_merge(DEFAULTS["automatic_extraction"], raw.get("automatic_extraction") or {})
            ),
            session_archive=copy.deepcopy(
                _deep_merge(DEFAULTS["session_archive"], raw.get("session_archive") or {})
            ),
            secret_vault=copy.deepcopy(
                _deep_merge(DEFAULTS["secret_vault"], raw.get("secret_vault") or {})
            ),
        )

    # -- paths -------------------------------------------------------------
    def memory_root(self) -> str:
        return os.path.join(self.vault_root, self.memory_dir)

    def versions_root(self) -> str:
        return os.path.join(self.vault_root, self.versions_dir)

    def note_path(self, memory_id: str) -> str:
        safe = str(memory_id).replace("/", "_").replace("\\", "_")
        return os.path.join(self.memory_root(), f"{safe}.md")

    # -- guards ------------------------------------------------------------
    def assert_enabled(self) -> None:
        if not self.enabled:
            raise PermissionError("memory_center is disabled; enable it by setting enabled: true")