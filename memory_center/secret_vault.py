"""Encrypted-at-rest secret vault for the memory_center plugin.

The vault is a JSON file whose items are Fernet-encrypted blobs.  A separate
0600 key file holds the Fernet key and an HMAC key used to derive stable
handles (``sec_<16 hex>``).  Handles are deterministic, so a value that is
already stored can reuse its handle instead of creating a duplicate.

The module deliberately keeps plaintext out of the vault file and out of
normal log records: :func:`redact_text` replaces known values with
``{{SECRET:handle}}`` placeholders, and a logging filter scrubs them from
records before they reach a handler.

Threat model / limits:
  * Protects the vault at rest if the host filesystem is compromised only
    partially (the key must also be stolen).
  * The value is available to any process running as the same user while the
    gateway is running (environment of a child process).
  * The assistant/LLM must not be told the plaintext.  Tools accept a handle
    and run a command with the value in an isolated environment; tool results
    and LLM output are redacted before they are returned.
  * CLI/TUI traffic does not go through the gateway hooks, so the vault is
    not applied there.  Use the gateway for automatic capture.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import datetime as _dt
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets as _pysecrets
import shutil
import stat
import tempfile
import threading
import time
from typing import Any, Iterable, Optional, Sequence

try:  # pragma: no cover - cryptography is a hard dependency of the plugin
    from cryptography.fernet import Fernet, InvalidToken
except ImportError as exc:  # pragma: no cover
    raise SystemExit("memory_center: cryptography is required for the secret vault") from exc


VAULT_VERSION = 1
HANDLE_PREFIX = "sec_"
HANDLE_HEX = 16
DEFAULT_VAULT_NAME = "vault.json"
DEFAULT_KEY_NAME = "vault.key"

# Matches are (start, end, value, kind).  End is exclusive.
class SecretMatch:
    __slots__ = ("start", "end", "value", "kind")

    def __init__(self, start: int, end: int, value: str, kind: str) -> None:
        self.start = start
        self.end = end
        self.value = value
        self.kind = kind

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"SecretMatch({self.start!r}, {self.end!r}, {self.value!r}, {self.kind!r})"


class VaultError(RuntimeError):
    """Raised when the vault cannot be opened, written, or decrypted."""


@dataclasses.dataclass
class SecretItem:
    handle: str
    kind: str
    label: str
    value: str
    created_at: float
    updated_at: float
    last_used_at: Optional[float]
    use_count: int


@dataclasses.dataclass
class SecretMeta:
    handle: str
    kind: str
    label: str
    created_at: float
    updated_at: float
    last_used_at: Optional[float]
    use_count: int


def _now() -> float:
    return time.time()


def _iso(ts: Optional[float]) -> str:
    if ts is None:
        return "-"
    return _dt.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(value)
    return -sum((n / length) * (__import__("math").log2(n / length)) for n in counts.values())


def _is_probably_secret_token(token: str, cfg: dict) -> bool:
    """Conservative generic-token heuristic.

    Requires mixed case + digit, a minimum length, and high Shannon entropy.
    This intentionally rejects plain words, UUIDs (no uppercase), and short
    hashes; provider-specific prefixes are caught by the explicit patterns.
    """
    if len(token) < int(cfg.get("generic_min_length", 32)):
        return False
    if not re.search(r"[a-z]", token) or not re.search(r"[A-Z]", token):
        return False
    if not re.search(r"\d", token):
        return False
    # Reject tokens that are mostly repeated characters (e.g. "aaaa...").
    if len(set(token)) < max(8, len(token) // 4):
        return False
    return _entropy(token) >= float(cfg.get("generic_min_entropy", 4.0))


# Explicit, high-confidence patterns.  Group 1 (where present) is the value.
_SECRET_PATTERNS: Sequence[tuple[re.Pattern[str], str, Optional[int]]] = (
    (
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
        "github_token",
        None,
    ),
    (
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
        "openai_key",
        None,
    ),
    (
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        "aws_key_id",
        None,
    ),
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"
            r"[\s\S]*?"
            r"-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"
        ),
        "private_key",
        None,
    ),
    (
        re.compile(r"\b(?:xox[baprs])_[A-Za-z0-9-]{10,}\b"),
        "slack_token",
        None,
    ),
    (
        # user:pass@host in a URL.  Capture the whole credential-bearing URL.
        re.compile(r"\bhttps?://[^\s'\"<>]*:[^\s'\"<>]*@[^\s'\"<>]*\b", re.I),
        "url_credentials",
        None,
    ),
    (
        re.compile(r"\b(?:bearer|basic)\s+([A-Za-z0-9._~+/=-]{8,})", re.I),
        "auth_header",
        1,
    ),
    (
        # Labelled assignment.  Catches api_key / token / password / client_secret
        # and similar; requires a value of at least 8 characters.
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|secret|token|passwd|password|"
            r"client[_-]?secret|access[_-]?key|private[_-]?key|auth[_-]?token)\b"
            r"\s*(?::|=)\s*['\"]?([^'\"\s;,]{8,})"
        ),
        "labelled_secret",
        2,
    ),
)


def _merge_matches(matches: Iterable[SecretMatch]) -> list[SecretMatch]:
    ordered = sorted(matches, key=lambda m: (m.start, -(m.end - m.start)))
    kept: list[SecretMatch] = []
    for match in ordered:
        if not kept or match.start >= kept[-1].end:
            kept.append(match)
            continue
        previous = kept[-1]
        # If the new match covers the previous one, replace it.  On equal
        # length keep the earlier/higher-priority match.
        if (match.end - match.start) > (previous.end - previous.start):
            kept[-1] = match
    return kept


def detect_secrets(text: str, cfg: dict) -> list[SecretMatch]:
    """Return non-overlapping secret candidates in *text*."""
    if not text:
        return []
    matches: list[SecretMatch] = []
    for pattern, kind, group in _SECRET_PATTERNS:
        for m in pattern.finditer(text):
            if group is None:
                start, end, value = m.start(), m.end(), m.group(0)
            else:
                start, end, value = m.start(group), m.end(group), m.group(group)
            if value:
                matches.append(SecretMatch(start, end, value, kind))

    if cfg.get("detect_generic", True):
        generic_min = int(cfg.get("generic_min_length", 32))
        for m in re.finditer(r"[A-Za-z0-9+/=_-]{24,}", text):
            token = m.group(0)
            if _is_probably_secret_token(token, cfg):
                matches.append(SecretMatch(m.start(), m.end(), token, "generic_token"))

    merged = _merge_matches(matches)
    min_len = int(cfg.get("min_value_length", 1))
    return [m for m in merged if len(m.value) >= min_len]


def replace_matches(
    text: str,
    matches: Sequence[SecretMatch],
    handles: dict[str, str],
) -> str:
    """Replace *matches* with ``{{SECRET:handle}}`` placeholders.

    *handles* maps the exact secret value to its handle.  Missing handles are
    a programming error; the caller must stage every match first.
    """
    if not matches:
        return text
    pieces: list[str] = []
    cursor = 0
    for match in sorted(matches, key=lambda m: m.start):
        if match.start < cursor:
            raise VaultError("overlapping secret matches cannot be replaced safely")
        pieces.append(text[cursor : match.start])
        try:
            handle = handles[match.value]
        except KeyError as exc:  # pragma: no cover - caller bug
            raise VaultError(f"no handle for secret at offset {match.start}") from exc
        pieces.append(f"{{{{SECRET:{handle}}}}}")
        cursor = match.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _encode_variants(value: str) -> Iterable[str]:
    """Common transformations that expose a stored value in tool output."""
    if len(value) < 8:
        return
    seen = {value}
    candidates = [
        base64.b64encode(value.encode("utf-8")).decode("ascii"),
        base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii"),
        # URL-quoted, with the default safe set removed.
        __import__("urllib.parse", fromlist=["quote"]).quote(value, safe=""),
        value.encode("utf-8").hex(),
    ]
    for candidate in candidates:
        if candidate and candidate not in seen and len(candidate) >= 8:
            seen.add(candidate)
            yield candidate


def redact_text(
    text: str,
    entries: Sequence[tuple[str, str]],
    min_length: int = 0,
) -> str:
    """Replace *entries* (handle, value) in *text* with placeholders.

    Common encodings (base64, URL-safe base64, URL-quoted, hex) are included
    so a tool that re-encodes a secret does not leak it.  Values shorter than
    *min_length* are skipped to avoid mangling short identifiers.
    """
    if not text or not entries:
        return text
    variants: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for handle, value in entries:
        if len(value) < max(1, min_length):
            continue
        for candidate in (value, *_encode_variants(value)):
            key = (candidate, handle)
            if key in seen:
                continue
            seen.add(key)
            variants.append(key)
    if not variants:
        return text
    # Longest first so a short encoding does not shadow a longer literal.
    variants.sort(key=lambda item: len(item[0]), reverse=True)
    lookup = dict(variants)
    # Bound the regex size for very large vaults; the most valuable/longest
    # values are kept, which are the ones most likely to be leaked in full.
    if len(variants) > 1500:
        variants = variants[:1500]
        lookup = dict(variants)
    pattern = re.compile("|".join(re.escape(value) for value, _ in variants), re.DOTALL)

    def _sub(match: re.Match[str]) -> str:
        return f"{{{{SECRET:{lookup[match.group(0)]}}}}}"

    return pattern.sub(_sub, text)


def _handle_for_key(hmac_key: bytes, value: str) -> str:
    digest = hmac.new(hmac_key, value.encode("utf-8"), hashlib.sha256).hexdigest()
    return HANDLE_PREFIX + digest[:HANDLE_HEX]


class Vault:
    """In-memory decrypted view of one vault file.  All writes are locked."""

    def __init__(
        self,
        fernet: Fernet,
        hmac_key: bytes,
        items: list[SecretItem],
        vault_path: str,
        key_path: str,
    ) -> None:
        self.fernet = fernet
        self.hmac_key = hmac_key
        self.items = items
        self.vault_path = vault_path
        self.key_path = key_path

    def handle_for(self, value: str) -> str:
        return _handle_for_key(self.hmac_key, value)

    def by_handle(self, handle: str) -> Optional[SecretItem]:
        for item in self.items:
            if item.handle == handle:
                return item
        return None

    def by_value(self, value: str) -> Optional[SecretItem]:
        return self.by_handle(self.handle_for(value))

    def commit(self) -> None:
        blobs = []
        for item in self.items:
            payload = json.dumps(dataclasses.asdict(item), separators=(",", ":"), ensure_ascii=False)
            blobs.append(self.fernet.encrypt(payload.encode("utf-8")).decode("ascii"))
        _atomic_write(
            self.vault_path,
            json.dumps({"v": VAULT_VERSION, "items": blobs}, separators=(",", ":")),
            mode=0o600,
        )


def _lock_path(cfg: dict) -> str:
    return os.path.join(os.path.dirname(cfg["vault_path"]), ".vault.lock")


@contextlib.contextmanager
def _locked(cfg: dict):
    os.makedirs(os.path.dirname(cfg["vault_path"]) or ".", mode=0o700, exist_ok=True)
    fd = os.open(_lock_path(cfg), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write(path: str, data: str, mode: int = 0o600) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".vault-", dir=directory)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_key(key_path: str) -> tuple[Fernet, bytes]:
    try:
        st = os.lstat(key_path)
    except FileNotFoundError as exc:
        raise VaultError(f"secret vault key not found: {key_path}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise VaultError(f"secret vault key is not a regular file: {key_path}")
    if st.st_mode & 0o077:
        raise VaultError(
            f"secret vault key permissions are too permissive ({oct(st.st_mode & 0o777)}); "
            f"run: chmod 600 {key_path}"
        )
    try:
        with open(key_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise VaultError(f"cannot read secret vault key: {exc}") from exc
    try:
        fernet_key = data["fernet"]
        hmac_key_b64 = data["hmac"]
        fernet = Fernet(fernet_key)
        hmac_key = base64.urlsafe_b64decode(hmac_key_b64 + "==")
    except (KeyError, TypeError, ValueError, InvalidToken) as exc:
        raise VaultError("secret vault key is malformed") from exc
    if len(hmac_key) != 32:
        raise VaultError("secret vault key has an invalid HMAC key length")
    return fernet, hmac_key


def _create_key(key_path: str) -> tuple[Fernet, bytes]:
    os.makedirs(os.path.dirname(key_path) or ".", mode=0o700, exist_ok=True)
    fernet_key = Fernet.generate_key().decode("ascii")
    hmac_key = os.urandom(32)
    payload = {
        "v": 1,
        "fernet": fernet_key,
        "hmac": base64.urlsafe_b64encode(hmac_key).decode("ascii"),
    }
    _atomic_write(key_path, json.dumps(payload, separators=(",", ":")), mode=0o600)
    return Fernet(fernet_key), hmac_key


def _load_unlocked(cfg: dict, *, create_missing: bool = False) -> Vault:
    vault_path = cfg["vault_path"]
    key_path = cfg["key_path"]
    if not os.path.exists(vault_path):
        if not create_missing:
            # A missing vault is an empty store.  The key may still be absent;
            # callers that need a read can use this, callers that need to write
            # should pass create_missing=True or call add() first.
            return Vault(Fernet(b""), b"\x00" * 32, [], vault_path, key_path)
    if not os.path.exists(key_path):
        if not create_missing:
            raise VaultError(f"secret vault key not found: {key_path}")
        fernet, hmac_key = _create_key(key_path)
    else:
        fernet, hmac_key = _read_key(key_path)
    if not os.path.exists(vault_path):
        return Vault(fernet, hmac_key, [], vault_path, key_path)
    try:
        with open(vault_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise VaultError(f"cannot read secret vault: {exc}") from exc
    if data.get("v") != VAULT_VERSION or not isinstance(data.get("items"), list):
        raise VaultError("secret vault has an unsupported or malformed format")
    items: list[SecretItem] = []
    for index, blob in enumerate(data["items"]):
        try:
            payload = fernet.decrypt(blob.encode("ascii"))
            item = dataclasses.dataclasses.decode(SecretItem, json.loads(payload))
        except (InvalidToken, ValueError, KeyError, TypeError) as exc:
            raise VaultError(f"secret vault item {index} is corrupt or undecryptable") from exc
        if not item.handle.startswith(HANDLE_PREFIX):
            raise VaultError(f"secret vault item {index} has an invalid handle")
        items.append(item)
    return Vault(fernet, hmac_key, items, vault_path, key_path)


def _cfg_dict(cfg: Any) -> dict:
    """Return the plain secret_vault mapping from a plugin Config."""
    mapping = getattr(cfg, "secret_vault", None)
    if mapping is None:
        raise VaultError("plugin config has no secret_vault block")
    result = dict(mapping)
    # Config.__post_init__ already expanded @hermes@/~; be forgiving for
    # callers that pass the raw mapping.
    if "vault_path" in result and result["vault_path"].startswith("@hermes@"):
        from .config import _expand_path

        result["vault_path"] = _expand_path(result["vault_path"])
    if "key_path" in result and result["key_path"].startswith("@hermes@"):
        from .config import _expand_path

        result["key_path"] = _expand_path(result["key_path"])
    return result


def _load(cfg: Any, *, create_missing: bool = False) -> Vault:
    return _load_unlocked(_cfg_dict(cfg), create_missing=create_missing)


def add(
    cfg: Any,
    value: str,
    *,
    label: str = "",
    kind: str = "manual",
) -> str:
    """Store *value* and return its handle.  Idempotent per value."""
    if not value:
        raise VaultError("cannot store an empty secret")
    with _locked(_cfg_dict(cfg)):
        vault = _load(cfg, create_missing=True)
        handle = vault.handle_for(value)
        existing = vault.by_handle(handle)
        if existing is not None:
            existing.label = label or existing.label
            existing.kind = kind or existing.kind
            existing.updated_at = _now()
            if existing.last_used_at is None:
                existing.last_used_at = existing.updated_at
            existing.use_count += 1
            vault.commit()
            return handle
        item = SecretItem(
            handle=handle,
            kind=kind or "manual",
            label=label or "",
            value=value,
            created_at=_now(),
            updated_at=_now(),
            last_used_at=None,
            use_count=0,
        )
        vault.items.append(item)
        vault.commit()
        return item.handle


def get(cfg: Any, handle: str) -> Optional[str]:
    """Return the plaintext for *handle*, or None if it is not stored."""
    with _locked(_cfg_dict(cfg)):
        vault = _load(cfg)
        item = vault.by_handle(handle)
        return item.value if item is not None else None


def list_meta(cfg: Any) -> list[SecretMeta]:
    """Return metadata for every secret, never the plaintext."""
    with _locked(_cfg_dict(cfg)):
        vault = _load(cfg)
        return [
            SecretMeta(
                handle=item.handle,
                kind=item.kind,
                label=item.label,
                created_at=item.created_at,
                updated_at=item.updated_at,
                last_used_at=item.last_used_at,
                use_count=item.use_count,
            )
            for item in vault.items
        ]


def remove(cfg: Any, handle: str) -> bool:
    """Delete one secret by handle.  Returns False if it was not present."""
    with _locked(_cfg_dict(cfg)):
        vault = _load(cfg)
        before = len(vault.items)
        vault.items = [item for item in vault.items if item.handle != handle]
        if len(vault.items) == before:
            return False
        vault.commit()
        return True


def all_values(cfg: Any) -> list[tuple[str, str]]:
    """Return (handle, value) for every stored secret.

    Intended for redaction caches and log filtering, not for exposing values.
    """
    with _locked(_cfg_dict(cfg)):
        vault = _load(cfg)
        return [(item.handle, item.value) for item in vault.items]


# ---------------------------------------------------------------------------
# Log filtering
# ---------------------------------------------------------------------------

_ACTIVE_CFG: Any = None
_LOG_CACHE: dict[str, Any] = {"key": None, "entries": [], "at": 0.0}
_LOG_LOCK = threading.Lock()
_LOG_FILTER_INSTALLED = False


def configure(cfg: Any) -> None:
    """Remember the active config and refresh the log-redaction cache."""
    global _ACTIVE_CFG
    _ACTIVE_CFG = cfg
    with _LOG_LOCK:
        _LOG_CACHE["key"] = None
        _LOG_CACHE["entries"] = []
        _LOG_CACHE["at"] = 0.0


def _cache_key(cfg_dict: dict) -> tuple:
    vault_path = cfg_dict["vault_path"]
    key_path = cfg_dict["key_path"]
    try:
        vault_mtime = os.path.getmtime(vault_path)
    except OSError:
        vault_mtime = None
    return (vault_path, key_path, vault_mtime)


def _log_entries(cfg: Any) -> list[tuple[str, str]]:
    cfg_dict = _cfg_dict(cfg)
    if not cfg_dict.get("enabled", False):
        return []
    refresh = float(cfg_dict.get("log_filter_refresh_seconds", 60))
    key = _cache_key(cfg_dict)
    now = time.monotonic()
    with _LOG_LOCK:
        cached = _LOG_CACHE
        if (
            cached["key"] == key
            and now - float(cached["at"]) < refresh
        ):
            return list(cached["entries"])
    try:
        entries = all_values(cfg)
    except Exception:
        # Fail closed: a logging filter that cannot redact must suppress the
        # record rather than emit it unredacted.
        raise
    with _LOG_LOCK:
        _LOG_CACHE["key"] = key
        _LOG_CACHE["entries"] = entries
        _LOG_CACHE["at"] = now
    return entries


class _VaultLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if _ACTIVE_CFG is None:
            return True
        cfg_dict = _cfg_dict(_ACTIVE_CFG)
        if not cfg_dict.get("enabled", False):
            return True
        try:
            entries = _log_entries(_ACTIVE_CFG)
            text = record.getMessage()
            redacted = redact_text(text, entries)
            if redacted != text:
                record.msg = redacted
                record.args = ()
            return True
        except Exception:
            # Fail closed: do not emit a record we cannot redact.
            return False


def install_log_filter(logger: Optional[logging.Logger] = None) -> None:
    global _LOG_FILTER_INSTALLED
    if _LOG_FILTER_INSTALLED:
        return
    import logging

    target = logger or logging.getLogger()
    target.addFilter(_VaultLogFilter())
    _LOG_FILTER_INSTALLED = True


# ---------------------------------------------------------------------------
# Staging / pending state for gateway interception
# ---------------------------------------------------------------------------

_STAGING: dict[tuple[str, str, str], dict[str, Any]] = {}
_PENDING: dict[tuple[str, str], dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()


def _prune_staging(ttl: float) -> None:
    now = time.monotonic()
    with _STATE_LOCK:
        for key in [k for k, v in _STAGING.items() if float(v.get("expires", 0)) <= now]:
            _STAGING.pop(key, None)
        while len(_STAGING) > 200:
            # Evict the oldest expiry.
            oldest = min(_STAGING, key=lambda k: _STAGING[k].get("expires", 0))
            _STAGING.pop(oldest, None)


def _prune_pending(ttl: float) -> None:
    now = time.monotonic()
    with _STATE_LOCK:
        for key in [k for k, v in _PENDING.items() if float(v.get("expires", 0)) <= now]:
            _PENDING.pop(key, None)


def stage(
    key: tuple[str, str, str],
    values: Sequence[tuple[str, str, str]],
    ttl_seconds: float = 600,
) -> None:
    """Store intercepted secrets keyed by (platform, chat_id, message_id)."""
    _prune_staging(ttl_seconds)
    with _STATE_LOCK:
        _STAGING[key] = {
            "values": list(values),
            "expires": time.monotonic() + float(ttl_seconds),
        }


def pop_staged(key: tuple[str, str, str]) -> Optional[list[tuple[str, str, str]]]:
    _prune_staging(0)
    with _STATE_LOCK:
        entry = _STAGING.pop(key, None)
    if entry is None:
        return None
    if float(entry.get("expires", 0)) <= time.monotonic():
        return None
    return entry.get("values")  # type: ignore[return-value]


def commit_staged(cfg: Any, key: tuple[str, str, str]) -> bool:
    """Add all staged values to the vault, then remove the staging entry.

    If any write fails, the staging entry is restored so the caller can retry.
    """
    values = pop_staged(key)
    if values is None:
        return False
    try:
        for handle, value, kind in values:
            add(cfg, value, label=handle, kind=kind or "manual")
    except Exception:
        # Restore for a retry; the entry's original expiry is lost but the
        # staging window is still short and bounded.
        stage(key, values, ttl_seconds=60)
        raise
    return True


def set_pending(
    chat_key: tuple[str, str],
    name: str,
    ttl_seconds: float = 120,
) -> None:
    _prune_pending(ttl_seconds)
    with _STATE_LOCK:
        _PENDING[chat_key] = {
            "name": name,
            "expires": time.monotonic() + float(ttl_seconds),
        }


def pop_pending(chat_key: tuple[str, str]) -> Optional[str]:
    """Return the pending secret label, consuming it.  The value is the next
    message text supplied by the caller."""
    _prune_pending(0)
    with _STATE_LOCK:
        entry = _PENDING.pop(chat_key, None)
    if entry is None:
        return None
    if float(entry.get("expires", 0)) <= time.monotonic():
        return None
    return str(entry.get("name", ""))


def peek_pending(chat_key: tuple[str, str]) -> Optional[str]:
    _prune_pending(0)
    with _STATE_LOCK:
        entry = _PENDING.get(chat_key)
    if entry is None:
        return None
    if float(entry.get("expires", 0)) <= time.monotonic():
        with _STATE_LOCK:
            _PENDING.pop(chat_key, None)
        return None
    return str(entry.get("name", ""))


def clear_pending(chat_key: tuple[str, str]) -> None:
    with _STATE_LOCK:
        _PENDING.pop(chat_key, None)


# ---------------------------------------------------------------------------
# Tool helpers
# ---------------------------------------------------------------------------

def redact_tool_result(result: Any) -> Any:
    """Redact a tool result, returning the original object when unchanged."""
    if isinstance(result, str):
        text = result
    else:
        try:
            text = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(result)
    cfg = _ACTIVE_CFG
    if cfg is None:
        return result
    try:
        entries = _log_entries(cfg)
    except Exception:
        # Fail closed: a tool result we cannot redact is replaced.
        return "{{SECRET:redacted}}"
    redacted = redact_text(text, entries)
    if redacted == text:
        return result
    return redacted


def run_secret_command(
    cfg: Any,
    handle: str,
    command: str,
    *,
    timeout: int = 30,
    cwd: Optional[str] = None,
) -> dict:
    """Run *command* with one secret in an isolated environment.

    The command sees ``MEMORY_CENTER_SECRET`` (and, for JSON values,
    ``MEMORY_CENTER_SECRET_<KEY>``).  Output is redacted before it is returned.
    """
    import subprocess

    if not re.fullmatch(r"sec_[0-9a-f]{16}", handle or ""):
        return {"ok": False, "error": "invalid secret handle"}
    try:
        value = get(cfg, handle)
    except Exception as exc:
        return {"ok": False, "error": f"cannot read secret: {exc}"}
    if value is None:
        return {"ok": False, "error": "unknown secret handle"}
    if not command or not command.strip():
        return {"ok": False, "error": "empty command"}

    env = {
        "PATH": os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
        "HOME": os.environ.get("HOME", "/root"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
        "TERM": os.environ.get("TERM", "dumb"),
        "MEMORY_CENTER_SECRET": value,
        "MEMORY_CENTER_SECRET_HANDLE": handle,
    }
    # For JSON values, expose individual keys.  This is convenient for
    # ``curl -H "Authorization: Bearer $MEMORY_CENTER_SECRET_API_KEY"``.
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        for key, item in parsed.items():
            if isinstance(item, str):
                env_name = "MEMORY_CENTER_SECRET_" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper()
                env[env_name] = item

    try:
        completed = subprocess.run(
            ["/bin/bash", "-c", command],
            env=env,
            cwd=cwd or None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=max(1, min(int(timeout), 120)),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "command timed out", "handle": handle}
    except Exception as exc:
        return {"ok": False, "error": f"command failed: {exc}", "handle": handle}

    output = (completed.stdout or "") + (("\n" + completed.stderr) if completed.stderr else "")
    redacted = redact_text(output, all_values(cfg))
    return {
        "ok": completed.returncode == 0,
        "handle": handle,
        "exit_code": completed.returncode,
        "stdout": redacted if completed.returncode == 0 else "",
        "stderr": "" if completed.returncode == 0 else redacted,
        "output": redacted,
        "duration_ms": 0,  # filled by the tool wrapper if useful
    }