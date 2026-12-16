"""Automatic credential capture into the encrypted Secret Vault.

This module is the ingest side of the existing vault: it detects explicitly
supplied credentials in an inbound message, stores them (or a pending entry
when the service is ambiguous), and rewrites the text to opaque
``{{SECRET:handle}}`` placeholders so the plaintext never reaches the model,
the transcript, the extraction queue or an index.

Deliberately conservative:
  * Only explicit labelled values and known provider formats are detected.
  * A credential with no resolvable service is stored as ``pending`` and is
    not usable until an operator/assistant confirms the service.  Nothing is
    guessed into a real label.
  * If the vault cannot be written, the caller must refuse to dispatch; this
    module raises ``VaultError`` so the hook can fail closed instead of
    letting plaintext through.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from . import secret_vault
from .secret_vault import VaultError

_HANDLE_RE = re.compile(r"sec_[0-9a-f]{16}")

# Canonical service label -> aliases seen in ordinary messages.
_SERVICE_ALIASES: dict[str, tuple[str, ...]] = {
    "github": ("github", "gh", "github.com", "gh.com"),
    "gitlab": ("gitlab", "gitlab.com"),
    "openai": ("openai", "openai.com", "api.openai.com"),
    "anthropic": ("anthropic", "claude", "api.anthropic.com"),
    "aws": ("aws", "amazon web services", "amazon", "aws.amazon.com"),
    "google": ("google", "gmail", "google account", "accounts.google.com"),
    "slack": ("slack", "slack.com"),
    "notion": ("notion", "notion.so"),
    "hikvision": ("hikvision", "dahua", "ip camera", "cctv", "camera"),
    "docker": ("docker", "docker.io"),
    "postgres": ("postgres", "postgresql", "psql"),
    "mysql": ("mysql", "mariadb"),
    "redis": ("redis", "redis.io"),
    "nvidia": ("nvidia", "nvapi"),
    "azure": ("azure", "microsoft"),
    "cloudflare": ("cloudflare"),
    "npm": ("npm", "npmjs"),
    "pypi": ("pypi", "python package index"),
    "discord": ("discord", "discord.com"),
    "twitch": ("twitch"),
    "steam": ("steam"),
    "digitalocean": ("digitalocean", "digital ocean"),
}

_PLACEHOLDER_VALUES = {
    "redacted",
    "placeholder",
    "example",
    "changeme",
    "change-me",
    "none",
    "null",
    "todo",
    "xxx",
    "****",
    "********",
}

_EXPLICIT_SERVICE_RE = re.compile(
    r"(?i)\b(?:service|account|site|app|platform|provider)\s*(?:is|:|=)\s*"
    r"['\"]?([A-Za-z0-9][A-Za-z0-9 ._-]{1,40})['\"]?"
)
_FOR_SERVICE_RE = re.compile(
    r"(?i)\bfor\s+(?:the\s+)?(?:my\s+)?([A-Za-z0-9][A-Za-z0-9 ._-]{1,40}?)"
    r"\s+(?:account|login|password|passwd|token|api[_-]?key|credential|secret|access)\b"
)
_USERNAME_RE = re.compile(
    r"(?i)\b(?:username|user|login|account)\s*(?:is|:|=)\s*['\"]?([A-Za-z0-9._@+-]{2,64})['\"]?"
)
_URL_USER_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^:/@]+):")


def _canonical_service(label: str) -> str:
    key = re.sub(r"\s+", " ", label.strip().strip(".,;:)]")).lower().rstrip(".")
    if not key:
        return ""
    if key in _PLACEHOLDER_VALUES:
        return ""
    for canonical, aliases in _SERVICE_ALIASES.items():
        if key == canonical or key in aliases:
            return canonical
        if any(key.startswith(alias + ".") for alias in aliases):
            return canonical
    return ""


def _services_in(text: str) -> set[str]:
    found: set[str] = set()
    for canonical, aliases in _SERVICE_ALIASES.items():
        for alias in aliases:
            if re.search(rf"(?i)\b{re.escape(alias)}\b", text):
                found.add(canonical)
                break
    return found


def _resolve_service(text: str, start: int, end: int) -> str:
    window = text[max(0, start - 240) : min(len(text), end + 240)]
    labels: set[str] = set()
    for match in _EXPLICIT_SERVICE_RE.finditer(window):
        label = _canonical_service(match.group(1))
        if label:
            labels.add(label)
    if len(labels) == 1:
        return next(iter(labels))
    for match in _FOR_SERVICE_RE.finditer(window):
        label = _canonical_service(match.group(1))
        if label:
            labels.add(label)
    if len(labels) == 1:
        return next(iter(labels))
    whole = _services_in(text)
    if len(whole) == 1:
        return next(iter(whole))
    return ""


def _find_username(text: str, start: int, end: int) -> str:
    window = text[max(0, start - 240) : min(len(text), end + 240)]
    # Prefer a username declared before the credential, then after it.
    for match in _USERNAME_RE.finditer(window):
        candidate = match.group(1).strip(".,;:)")
        if candidate.lower() in _PLACEHOLDER_VALUES:
            continue
        return candidate
    return ""


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.strip().strip(".'\"").lower()
    return lowered in _PLACEHOLDER_VALUES or set(lowered) <= {"*", "!", "?", "-"}


def _plan_match(match: Any, text: str, cfg: dict) -> dict[str, str]:
    service = _resolve_service(text, match.start, match.end)
    username = _find_username(text, match.start, match.end)
    if match.kind == "url_credentials":
        url_user = _URL_USER_RE.match(match.value)
        if url_user and not username:
            username = url_user.group(1)
    status = "active" if service else "pending"
    return {
        "kind": match.kind,
        "label": service or "unresolved",
        "username": username,
        "status": status,
    }


def process_text(text: str, cfg: Any) -> tuple[str, list[dict[str, str]]]:
    """Detect, store and rewrite *text*.

    Returns ``(rewritten_text, records)``.  Records carry the opaque handle and
    non-secret metadata only.  Raises ``VaultError`` when a credential was
    found but could not be stored, so the caller can refuse to dispatch.
    """
    if not text or not cfg.secret_vault.get("enabled", False):
        return text, []
    matches = [
        m for m in secret_vault.detect_secrets(text, cfg.secret_vault)
        if not _looks_like_placeholder(m.value)
    ]
    if not matches:
        return text, []
    records: list[dict[str, str]] = []
    handles: dict[str, str] = {}
    for match in matches:
        plan = _plan_match(match, text, cfg.secret_vault)
        try:
            handle = secret_vault.add(
                cfg,
                match.value,
                label=plan["label"],
                kind=plan["kind"],
                username=plan["username"],
                status=plan["status"],
            )
        except VaultError:
            # Fail closed: never dispatch plaintext when it cannot be stored.
            raise
        handles[match.value] = handle
        records.append(
            {
                "handle": handle,
                "kind": plan["kind"],
                "label": plan["label"],
                "username": plan["username"],
                "status": plan["status"],
            }
        )
    if not handles:
        return text, []
    return secret_vault.replace_matches(text, matches, handles), records


def confirm_pending(text: str, cfg: Any) -> list[dict[str, str]]:
    """Confirm pending entries whose handle and service both appear in *text*.

    Returns the metadata of the entries that were promoted.  Unknown handles
    and ambiguous service mentions are ignored rather than guessed.
    """
    if not text or not cfg.secret_vault.get("enabled", False):
        return []
    handles = set(_HANDLE_RE.findall(text))
    if not handles:
        return []
    services = _services_in(text)
    if len(services) != 1:
        return []
    service = next(iter(services))
    confirmed: list[dict[str, str]] = []
    try:
        metas = secret_vault.list_meta(cfg)
    except Exception:
        return []
    for meta in metas:
        if meta.handle not in handles or getattr(meta, "status", "active") != "pending":
            continue
        try:
            secret_vault.update(cfg, meta.handle, label=service, status="active")
        except Exception:
            continue
        confirmed.append(
            {
                "handle": meta.handle,
                "kind": meta.kind,
                "label": service,
                "username": getattr(meta, "username", ""),
                "status": "active",
            }
        )
    return confirmed