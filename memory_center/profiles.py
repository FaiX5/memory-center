"""Profile-aware config and state discovery for memory_center.

Hermes profiles each own ``~/.hermes/profiles/<name>/config.yaml`` and a
profile-local ``state.db``.  memory_center must resolve those explicitly: if
the raspicoder profile (or any profile) silently falls back to
``~/.hermes/state.db``, that profile's session history is read from and
extracted against the default profile's database.

This module deliberately has no plugin imports so it can be used by config,
archival, extraction and the native job scripts without cycles.

Rules
-----
* An explicitly configured ``state_db`` (anything that is not the default
  placeholder) is used verbatim.
* The default placeholder (``""``, ``@hermes@/state.db``, ``~/.hermes/state.db``
  or the resolved default path) resolves to ``<profile_root>/state.db`` when
  the profile has one, else to ``<hermes_home>/state.db``.  A profile-local
  state.db is therefore never bypassed silently.
* Session identifiers for new jobs/records carry their profile as a prefix:
  ``<profile>:<session_id>``.  Lookup helpers accept both prefixed and raw ids
  so existing records keep working.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

DEFAULT_PROFILE = "default"
SESSION_REF_SEPARATOR = ":"

# Placeholders that mean "use the Hermes default state.db".
_DEFAULT_PLACEHOLDERS = {
    "",
    "@hermes@/state.db",
    "@hermes@/memory-center/state.db",
    "~/state.db",
    "~/.hermes/state.db",
}

_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


_HERMES_HOME_OVERRIDE: Path | None = None


def hermes_home() -> Path:
    """Return the active Hermes home directory."""
    if _HERMES_HOME_OVERRIDE is not None:
        return _HERMES_HOME_OVERRIDE
    raw = os.environ.get("HERMES_HOME") or "~/.hermes"
    return Path(raw).expanduser()


def profile_root(profile: str | None = None) -> Path:
    """Return the directory that owns a profile's config/state files."""
    name = (profile or DEFAULT_PROFILE).strip() or DEFAULT_PROFILE
    if name == DEFAULT_PROFILE:
        return hermes_home()
    return hermes_home() / "profiles" / name


def profile_exists(profile: str | None = None) -> bool:
    """True when the profile has a config or state.db (default always exists)."""
    name = (profile or DEFAULT_PROFILE).strip() or DEFAULT_PROFILE
    if name == DEFAULT_PROFILE:
        return True
    root = profile_root(name)
    return (root / "config.yaml").exists() or (root / "state.db").exists()


def _parse_profile_name(path: Path) -> str | None:
    """Read ``name:`` from profile.yaml without requiring PyYAML."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        match = re.match(r"^\s*name\s*:\s*['\"]?([^'\"#\s]+)", line)
        if match:
            return match.group(1).strip()
    return None


def current_profile() -> str:
    """Return the active profile name.

    Order: ``HERMES_PROFILE`` env, ``profile.yaml`` name, then ``default``.
    """
    env = os.environ.get("HERMES_PROFILE", "").strip()
    if env:
        return env
    name = _parse_profile_name(hermes_home() / "profile.yaml")
    if name:
        return name
    return DEFAULT_PROFILE


def _expand_path(value: str, *, profile: str | None = None) -> str:
    """Expand ``@hermes@`` and ``~`` against the active/profile Hermes home."""
    text = str(value or "").strip()
    if not text:
        return ""
    home = hermes_home()
    if text.startswith("@hermes@"):
        text = str(home / text[len("@hermes@") :].lstrip("/"))
    elif text.startswith("@profile@"):
        text = str(profile_root(profile) / text[len("@profile@") :].lstrip("/"))
    return os.path.expanduser(text)


def _is_default_placeholder(configured: str, profile: str | None) -> bool:
    """True when ``configured`` asks for the default state.db implicitly."""
    text = str(configured or "").strip()
    if text.lower() in _DEFAULT_PLACEHOLDERS:
        return True
    if not text:
        return True
    expanded = _expand_path(text, profile=profile)
    default = str(hermes_home() / "state.db")
    return os.path.normpath(expanded) == os.path.normpath(default)


def resolve_state_db(
    profile: str | None = None,
    configured: str | None = None,
    *,
    home: str | os.PathLike[str] | None = None,
) -> str:
    """Resolve the state.db path for ``profile``.

    Explicit paths win.  The default placeholder prefers a profile-local
    ``state.db`` so a profile never silently reads another profile's history.
    ``home`` is a test seam that overrides the Hermes home directory.
    """
    profile = (profile or current_profile()).strip() or DEFAULT_PROFILE
    if home is not None:
        global _HERMES_HOME_OVERRIDE
        _HERMES_HOME_OVERRIDE = Path(home).expanduser()
        try:
            return _resolve_state_db(profile, configured)
        finally:
            _HERMES_HOME_OVERRIDE = None
    return _resolve_state_db(profile, configured)


def _resolve_state_db(profile: str, configured: str | None) -> str:
    configured_text = str(configured or "").strip()
    if configured_text and not _is_default_placeholder(configured_text, profile):
        return _expand_path(configured_text, profile=profile)
    root = profile_root(profile)
    local = root / "state.db"
    if local.exists():
        return str(local)
    return str(hermes_home() / "state.db")


def resolve_ledger_path(
    profile: str | None = None,
    configured: str | None = None,
) -> str:
    """Resolve the ledger path.

    The ledger is deliberately shared (it holds the cross-profile queue and
    history) but an explicit per-profile ledger is honoured when configured.
    """
    profile = (profile or current_profile()).strip() or DEFAULT_PROFILE
    text = str(configured or "").strip()
    if text:
        return _expand_path(text, profile=profile)
    return str(hermes_home() / "memory-center" / "ledger.sqlite3")


def session_ref(profile: str | None, session_id: str) -> str:
    """Return the stored session identifier including its profile tag."""
    name = (profile or current_profile()).strip() or DEFAULT_PROFILE
    sid = str(session_id or "")
    if not sid:
        return ""
    if sid.startswith(f"{name}{SESSION_REF_SEPARATOR}"):
        return sid
    return f"{name}{SESSION_REF_SEPARATOR}{sid}"


def split_session_ref(ref: str) -> tuple[str, str]:
    """Split ``<profile>:<session_id>`` into ``(profile, session_id)``.

    Unknown/legacy ids without a known profile prefix are returned as
    ``(default, ref)`` so historical rows keep resolving.
    """
    text = str(ref or "")
    if not text:
        return DEFAULT_PROFILE, ""
    if SESSION_REF_SEPARATOR not in text:
        return DEFAULT_PROFILE, text
    head, rest = text.split(SESSION_REF_SEPARATOR, 1)
    if head == DEFAULT_PROFILE and rest:
        return DEFAULT_PROFILE, rest
    if _PROFILE_NAME_RE.match(head) and profile_exists(head):
        return head, rest
    # Not a known profile tag: treat the whole string as the session id.
    return DEFAULT_PROFILE, text


def session_lookup_ids(session_id: str) -> list[str]:
    """Return identifiers that may reference ``session_id`` (prefixed first)."""
    sid = str(session_id or "")
    if not sid:
        return []
    profile, rest = split_session_ref(sid)
    refs = [sid]
    if profile != DEFAULT_PROFILE:
        refs.append(session_ref(profile, rest))
    if rest != sid:
        refs.append(rest)
    # De-duplicate while preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for item in refs:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def known_profiles() -> list[str]:
    """List profile names under ``~/.hermes/profiles`` (plus default)."""
    root = hermes_home() / "profiles"
    try:
        if not root.is_dir():
            return [DEFAULT_PROFILE]
        names = sorted(p.name for p in root.iterdir() if p.is_dir())
    except OSError:
        return [DEFAULT_PROFILE]
    return [DEFAULT_PROFILE, *names]


def profile_config_path(profile: str | None = None) -> Path:
    """Return the profile's config.yaml path (may not exist)."""
    return profile_root(profile) / "config.yaml"


def profile_config_block(profile: str | None = None) -> dict[str, Any]:
    """Return the ``plugins.entries.memory_center`` block from a profile config.

    Returns {} when PyYAML is unavailable or the key is absent so callers can
    fall back to defaults without failing.
    """
    path = profile_config_path(profile)
    try:
        import yaml  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - PyYAML is optional at import time
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    entries = data.get("plugins") or {}
    if not isinstance(entries, dict):
        return {}
    entries_map = entries.get("entries") or {}
    if not isinstance(entries_map, dict):
        return {}
    block = entries_map.get("memory_center")
    return block if isinstance(block, dict) else {}


def describe_profile(profile: str | None = None) -> dict[str, str]:
    """Return a small, loggable description of profile resolution."""
    name = (profile or current_profile()).strip() or DEFAULT_PROFILE
    root = profile_root(name)
    return {
        "profile": name,
        "profile_root": str(root),
        "config_path": str(root / "config.yaml"),
        "state_db": resolve_state_db(name),
        "profile_exists": "true" if profile_exists(name) else "false",
    }


__all__ = [
    "DEFAULT_PROFILE",
    "SESSION_REF_SEPARATOR",
    "current_profile",
    "describe_profile",
    "known_profiles",
    "profile_exists",
    "profile_root",
    "profile_config_block",
    "profile_config_path",
    "resolve_ledger_path",
    "resolve_state_db",
    "session_lookup_ids",
    "session_ref",
    "split_session_ref",
]