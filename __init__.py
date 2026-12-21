"""Memory Center plugin (disabled by default).

Enable by setting enabled: true in the plugin's config block (for example in
config.yaml under plugins.entries.memory_center.settings):

    plugins:
      enabled: [memory_center]
      entries:
        memory_center:
          settings:
            enabled: true

The plugin writes only memory/ notes and version snapshots under
_memory_center/versions. It never edits MEMORY.md, USER.md, transcripts or
INDEX.md and never reads the request dump. Credentials typed by the user are
captured into the encrypted Secret Vault (if enabled) and replaced by opaque
handles before dispatch/extraction; nothing is stored in plaintext memory.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .memory_center import hooks, tools
from .memory_center.config import load_config
from .memory_center.types import SearchHit

log = logging.getLogger("memory_center")

_config: "object | None" = None

_DURABLE_FACTS_GUIDANCE = """Memory Center guidance (durable facts). Obsidian is the primary long-term memory: {vault_root}/memory. During an ordinary conversation, save durable information yourself with memory_center:memory_write; do not ask the user to say "remember this" and do not wait for a later prompt.

Write when the fact is durable and likely to matter later: project goals, decisions and their reasons, corrections to earlier statements, constraints, names/IDs/dates, technical facts, and preferences that belong in the vault. Keep the body self-contained and factual; one fact or one tightly related decision per note. Use a specific title, a short project label when one applies, source such as "chat" or "telegram", confidence 0.8-0.9, and a few tags.

Do not write: casual chat, temporary plans, deadlines or messages that will expire, guesses, secrets or credentials, or anything the user marks as private/not for memory. If unsure, skip.

Before writing, call vault_search with the topic and project. If an active note already covers it, call memory_get for its current content_hash and use memory_update to correct it; do not create a second note. memory_write is idempotent per source/title/body and returns already_exists for an identical body; treat that as success. If memory_write returns ok, the fact is saved.

Call memory_write with memory_type="fact" (or another valid type), title, body, project, source, confidence and tags. The required parameter is "body"; "content" is not accepted. If a call fails, retry once with the correct parameters; do not inspect Hermes core files or use terminal to work around a tool error.

Do not edit native MEMORY.md or USER.md, Hermes core files, or memory_center source files. Native files are only for essential persistent facts/preferences. For structured project status, milestones or decisions use the project_* tools; use memory_write for facts about them. Do not wait for indexing: the note is immediately readable, and the local index updates in the background."""


def _wrap(fn):
    def handler(args: dict[str, Any], **kwargs: Any):
        if _config is None or not _config.enabled:
            return json.dumps({"ok": False, "error": "memory_center is disabled", "enabled": False}, ensure_ascii=False, separators=(",", ":"))
        try:
            result = fn(_config, **args)
        except Exception as exc:  # noqa: BLE001 - tool errors must stay JSON strings
            return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, separators=(",", ":"))
        return tools._json_tool_result(result)

    return handler


def _settings(ctx: Any) -> dict:
    raw: dict = {}
    for key in ("enabled", "vault_root", "memory_dir", "ledger_path", "versions_dir",
                "local_rag_db", "namespace"):
        try:
            value = ctx.get_config(key)
        except Exception:
            value = None
        if value is not None:
            raw[key] = value
    for group in ("pre_llm", "write", "indexer", "history_search", "automatic_extraction", "session_archive", "secret_vault"):
        try:
            value = ctx.get_config(group)
        except Exception:
            value = None
        if isinstance(value, dict):
            raw[group] = value
    for key in ("projects_db", "state_db", "native_memory_dir"):
        try:
            value = ctx.get_config(key)
        except Exception:
            value = None
        if value is not None:
            raw[key] = value
    return raw


def register(ctx: Any) -> dict:
    """Register tools and hooks. Safe to call without enabling: handlers no-op
    with an explicit disabled error, and hooks return empty results."""
    global _config
    _config = load_config(_settings(ctx))
    hooks.configure(_config)  # type: ignore[arg-type]
    if _config.enabled:
        try:
            tools._get_indexer(_config).start_worker()
        except Exception as exc:  # noqa: BLE001 - the plugin must still register
            log.warning("indexer worker not started: %s", exc)

    ctx.register_tool(
        name="vault_search",
        toolset="memory_center",
        schema=tools.SCHEMA_VAULT_SEARCH,
        handler=_wrap(tools.vault_search_tool),
        description="Search the memory vault namespace (FTS5). Active notes only unless include_archives.",
        emoji="🔎",
    )
    ctx.register_tool(
        name="memory_write",
        toolset="memory_center",
        schema=tools.SCHEMA_MEMORY_WRITE,
        handler=_wrap(tools.memory_write_tool),
        description="Create a new active memory note from durable conversation facts. Parameters: memory_type, title, body (not content), project, source, confidence, tags. Idempotent per source/title/body. Never overwrites.",
        emoji="🧠",
    )
    ctx.register_tool(
        name="memory_update",
        toolset="memory_center",
        schema=tools.SCHEMA_MEMORY_UPDATE,
        handler=_wrap(tools.memory_update_tool),
        description="Update a memory note with its current content_hash. Versioned in the ledger.",
        emoji="✏️",
    )
    ctx.register_tool(
        name="memory_propose",
        toolset="memory_center",
        schema=tools.SCHEMA_MEMORY_PROPOSE,
        handler=_wrap(tools.memory_propose_tool),
        description="Create a memory note in proposed status for review. Excluded from active retrieval.",
        emoji="📨",
    )
    ctx.register_tool(
        name="memory_get",
        toolset="memory_center",
        schema=tools.SCHEMA_MEMORY_GET,
        handler=_wrap(tools.memory_get_tool),
        description="Read one memory note by id, including metadata and body.",
        emoji="📄",
    )

    ctx.register_tool(
        name="history_search",
        toolset="memory_center",
        schema=tools.SCHEMA_HISTORY_SEARCH,
        handler=_wrap(tools.history_search_tool),
        description="Explicitly invoke bounded lexical search over conversation messages and optional vault transcripts. Read-only; snippets only, capped by config. Automatic retrieval never calls this.",
        emoji="🔎",
    )

    ctx.register_tool(
        name="secret_list",
        toolset="memory_center",
        schema=tools.SCHEMA_SECRET_LIST,
        handler=_wrap(tools.secret_list_handler),
        description="List encrypted secret metadata (labels, usernames, handles, timestamps). Never returns secret values.",
        emoji="🔐",
    )
    ctx.register_tool(
        name="secret_use",
        toolset="memory_center",
        schema=tools.SCHEMA_SECRET_USE,
        handler=_wrap(tools.secret_use_handler),
        description="Make one request with an operator-issued grant. The grant id is opaque; the secret is injected server-side into the bound header. Response bodies are truncated and redacted.",
        emoji="🔐",
    )

    def _project_schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
        params: dict = {"type": "object", "properties": properties}
        if required:
            params["required"] = required
        return {"name": name, "description": description, "parameters": params}

    ctx.register_tool(
        name="project_create",
        toolset="memory_center",
        schema=_project_schema(
            "project_create",
            "Create a project with persistent progress tracking.",
            {"name": {"type": "string"}, "summary": {"type": "string"}},
            ["name"],
        ),
        handler=tools._as_tool_result(tools.project_create_handler),
        description="Create a project with persistent progress tracking.",
        emoji="📌",
    )
    ctx.register_tool(
        name="project_update",
        toolset="memory_center",
        schema=_project_schema(
            "project_update",
            "Update a project status (active|paused|blocked|done) or summary.",
            {
                "project_id": {"type": "string"},
                "status": {"type": "string"},
                "summary": {"type": "string"},
            },
            ["project_id"],
        ),
        handler=tools._as_tool_result(tools.project_update_handler),
        description="Update a project status (active|paused|blocked|done) or summary.",
        emoji="🔧",
    )
    ctx.register_tool(
        name="project_milestone",
        toolset="memory_center",
        schema=_project_schema(
            "project_milestone",
            "Add a milestone to a project.",
            {
                "project_id": {"type": "string"},
                "title": {"type": "string"},
                "due": {"type": "string"},
                "done": {"type": "boolean"},
            },
            ["project_id", "title"],
        ),
        handler=tools._as_tool_result(tools.project_milestone_handler),
        description="Add a milestone to a project.",
        emoji="✅",
    )
    ctx.register_tool(
        name="project_decision",
        toolset="memory_center",
        schema=_project_schema(
            "project_decision",
            "Record a decision and its rationale for a project.",
            {
                "project_id": {"type": "string"},
                "text": {"type": "string"},
                "rationale": {"type": "string"},
            },
            ["project_id", "text"],
        ),
        handler=tools._as_tool_result(tools.project_decision_handler),
        description="Record a decision and its rationale for a project.",
        emoji="🧠",
    )
    ctx.register_tool(
        name="project_get",
        toolset="memory_center",
        schema=_project_schema(
            "project_get",
            "Fetch a project with its milestones and decisions.",
            {"project_id": {"type": "string"}},
            ["project_id"],
        ),
        handler=tools._as_tool_result(tools.project_get_handler),
        description="Fetch a project with its milestones and decisions.",
        emoji="📖",
    )
    ctx.register_tool(
        name="project_list",
        toolset="memory_center",
        schema=_project_schema(
            "project_list",
            "List projects, optionally filtered by status.",
            {"status": {"type": "string", "description": "active|paused|blocked|done"}},
            [],
        ),
        handler=tools._as_tool_result(tools.project_list_handler),
        description="List projects, optionally filtered by status.",
        emoji="📋",
    )

    ctx.register_hook("pre_llm_call", hooks.pre_llm_call)
    ctx.register_hook("pre_gateway_dispatch", hooks.pre_gateway_dispatch)
    ctx.register_hook("post_tool_call", hooks.post_tool_call)
    ctx.register_hook("post_llm_call", hooks.post_llm_call)

    if _config.enabled and (_config.automatic_extraction or {}).get("enabled", False):
        try:
            from .memory_center.extraction import start_worker

            start_worker(_config)
        except Exception as exc:  # noqa: BLE001 - extraction must not block registration
            log.warning("extraction worker not started: %s", exc)

    if _config.enabled and (_config.session_archive or {}).get("enabled", False):
        try:
            from .memory_center.archival import start_archive_worker

            start_archive_worker(_config)
        except Exception as exc:  # noqa: BLE001 - archival must not block registration
            log.warning("archive worker not started: %s", exc)

    if _config.enabled:
        try:
            ctx.register_system_prompt_section(
                "memory_center_durable_facts",
                _DURABLE_FACTS_GUIDANCE.format(vault_root=_config.vault_root),
                position="after_memory",
                max_chars=3000,
            )
        except Exception as exc:  # noqa: BLE001 - guidance is best-effort
            log.warning("could not register memory guidance section: %s", exc)

    return {
        "plugin": "memory_center",
        "enabled": bool(_config.enabled),
        "tools": ["vault_search", "memory_write", "memory_update", "memory_propose", "memory_get", "history_search"],
        "hooks": ["pre_llm_call", "post_tool_call", "post_llm_call"],
        "scope": "memory notes + version snapshots only; disabled by default",
    }


def shutdown(ctx: Any | None = None) -> None:
    """Stop persistent workers so a gateway restart has no orphan threads."""
    global _config
    try:
        from .memory_center.archival import stop_archive_worker

        stop_archive_worker()
    except Exception as exc:  # noqa: BLE001 - shutdown must not raise
        log.debug("archive worker shutdown skipped: %s", exc)
    try:
        from .memory_center.extraction import stop_worker

        stop_worker()
    except Exception as exc:  # noqa: BLE001 - shutdown must not raise
        log.debug("extraction worker shutdown skipped: %s", exc)
    _config = None
