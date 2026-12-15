"""Operator-issued grants for authorized credential use.

A grant binds one secret handle to one HTTP method, origin, optional path
prefix, header, value prefix, TTL and use budget.  The assistant/LLM receives
only the opaque grant id; it never receives the handle or the plaintext.
Grant records contain no secret values and are stored 0600 outside the vault
and outside the memory index.

The grant store is intentionally separate from the encrypted vault: grants are
capabilities, not secrets, and keeping them separate lets an operator revoke a
grant without re-encrypting the vault.  A grant is useless without the vault
key and the named handle.
"""

from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import secrets as _pysecrets
import socket
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from . import secret_vault

GRANT_VERSION = 1
GRANT_ID_PREFIX = "g_"
GRANT_ID_HEX = 32
ALLOWED_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}
DEFAULT_TTL_SECONDS = 900
MAX_TTL_SECONDS = 3600
DEFAULT_MAX_USES = 5
MAX_MAX_USES = 100
MAX_BODY_CHARS = 100_000
MAX_PREFIX_CHARS = 200
MAX_PATH_PREFIX_CHARS = 512
DENIED_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-connection",
    "upgrade",
    "te",
    "trailer",
    "expect",
}


class GrantError(RuntimeError):
    """Base class for grant validation/storage errors."""


class GrantDenied(GrantError):
    """The requested use is not authorized; message is safe to show."""


@dataclass
class Grant:
    grant_id: str
    handle: str
    method: str
    origin: str
    header: str
    prefix: str
    path_prefix: str
    ttl_seconds: int
    max_uses: int
    created_at: float
    expires_at: float
    used: int = 0
    last_used_at: Optional[float] = None
    description: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "handle": self.handle,
            "method": self.method,
            "origin": self.origin,
            "header": self.header,
            "path_prefix": self.path_prefix,
            "ttl_seconds": self.ttl_seconds,
            "max_uses": self.max_uses,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "used": self.used,
            "last_used_at": self.last_used_at,
            "description": self.description,
        }


def _cfg_dict(cfg: Any) -> dict:
    mapping = getattr(cfg, "secret_vault", None)
    if mapping is None:
        raise GrantError("config has no secret_vault block")
    result = dict(mapping)
    for key in ("vault_path", "key_path", "grants_path"):
        value = result.get(key)
        if value and str(value).startswith("@hermes@"):
            from .config import _expand_path

            result[key] = _expand_path(str(value))
        elif value:
            result[key] = os.path.expanduser(str(value))
    return result


def _grants_path(cfg: Any) -> str:
    return _cfg_dict(cfg)["grants_path"] or "@hermes@/secrets/grants.json"


def _lock_path(cfg: Any) -> str:
    return _grants_path(cfg) + ".lock"


class _grants_lock:
    def __init__(self, cfg: Any) -> None:
        self.path = _lock_path(cfg)
        self.fd: Optional[int] = None

    def __enter__(self) -> "_grants_lock":
        os.makedirs(os.path.dirname(self.path) or ".", mode=0o700, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


def _atomic_write(path: str, data: str, mode: int = 0o600) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".grants-", dir=directory)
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
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _normalise_origin(origin: str) -> str:
    text = (origin or "").strip()
    if not text:
        raise GrantError("origin is required")
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https"):
        raise GrantError("origin must use http or https")
    if parsed.username or parsed.password:
        raise GrantError("origin must not contain userinfo")
    if parsed.fragment:
        raise GrantError("origin must not contain a fragment")
    host = parsed.hostname
    if not host:
        raise GrantError("origin must include a host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise GrantError("origin has an invalid port") from exc
    default = 443 if parsed.scheme.lower() == "https" else 80
    if port is None:
        port = default
    host = host.lower()
    return f"{parsed.scheme.lower()}://{host}" + ("" if port == default else f":{port}")


def _normalise_path_prefix(value: str) -> str:
    text = (value or "/").strip()
    if not text:
        text = "/"
    if not text.startswith("/"):
        raise GrantError("path_prefix must start with /")
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise GrantError("path_prefix contains control characters")
    if "?" in text or "#" in text:
        raise GrantError("path_prefix must not contain a query or fragment")
    if ".." in text.split("/"):
        raise GrantError("path_prefix must not contain ..")
    if len(text) > MAX_PATH_PREFIX_CHARS:
        raise GrantError("path_prefix is too long")
    return text


def _validate_header(name: str, prefix: str) -> str:
    header = (name or "").strip()
    if not header or len(header) > 100:
        raise GrantError("header name is required and must be <= 100 chars")
    if not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", header):
        raise GrantError("header name is not a valid HTTP token")
    if header.lower() in DENIED_HEADERS:
        raise GrantError(f"header {header} is not allowed for credential injection")
    if len(prefix) > MAX_PREFIX_CHARS or any(ch in prefix for ch in ("\r", "\n", "\x00")):
        raise GrantError("header prefix is invalid")
    return header


def _parse_url(url: str) -> tuple[str, str, int, str]:
    """Return (origin, path, port, scheme) with validation."""
    text = (url or "").strip()
    if not text:
        raise GrantDenied("url is required")
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https"):
        raise GrantDenied("only http and https URLs are allowed")
    if parsed.username or parsed.password:
        raise GrantDenied("urls must not contain credentials")
    if parsed.fragment:
        raise GrantDenied("urls must not contain fragments")
    host = parsed.hostname
    if not host:
        raise GrantDenied("url must include a host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise GrantDenied("url has an invalid port") from exc
    default = 443 if parsed.scheme.lower() == "https" else 80
    if port is None:
        port = default
    origin = f"{parsed.scheme.lower()}://{host.lower()}" + ("" if port == default else f":{port}")
    return origin, parsed.path, port, parsed.scheme.lower()


def _host_is_public(host: str, port: int, allow_private: bool) -> None:
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise GrantDenied("host could not be resolved") from exc
    if not infos:
        raise GrantDenied("host did not resolve")
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]))
        except ValueError as exc:
            raise GrantDenied("host resolved to an invalid address") from exc
        if not ip.is_global:
            raise GrantDenied("origin resolves to a non-public address")


def _matches_path(prefix: str, path: str) -> bool:
    if prefix == "/":
        return True
    if path == prefix:
        return True
    return path.startswith(prefix + "/")


def _load_unlocked(cfg: Any) -> list[Grant]:
    path = _grants_path(cfg)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise GrantError("grant store is unreadable") from exc
    if not isinstance(data, dict) or data.get("v") != GRANT_VERSION or not isinstance(data.get("grants"), list):
        raise GrantError("grant store has an unsupported or malformed format")
    grants: list[Grant] = []
    for index, row in enumerate(data["grants"]):
        try:
            grant = Grant(
                grant_id=str(row["grant_id"]),
                handle=str(row["handle"]),
                method=str(row["method"]).upper(),
                origin=str(row["origin"]),
                header=str(row["header"]),
                prefix=str(row.get("prefix", "")),
                path_prefix=_normalise_path_prefix(str(row.get("path_prefix", "/"))),
                ttl_seconds=int(row["ttl_seconds"]),
                max_uses=int(row["max_uses"]),
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                used=int(row.get("used", 0)),
                last_used_at=(float(row["last_used_at"]) if row.get("last_used_at") is not None else None),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise GrantError(f"grant {index} is corrupt") from exc
        if not grant.grant_id.startswith(GRANT_ID_PREFIX):
            raise GrantError(f"grant {index} has an invalid id")
        grants.append(grant)
    return grants


def _save_unlocked(cfg: Any, grants: Iterable[Grant]) -> None:
    path = _grants_path(cfg)
    payload = {
        "v": GRANT_VERSION,
        "grants": [grant.__dict__ for grant in grants],
    }
    _atomic_write(path, json.dumps(payload, separators=(",", ":"), ensure_ascii=False), mode=0o600)


def harden_grants_dir(cfg: Any) -> bool:
    """Best-effort 0700/0600 for the grants file and its directory.

    Grants are capabilities, not secrets, but they should still be
    operator-only.  Never reads a grant value; failures are non-fatal.
    """
    path = _grants_path(cfg)
    directory = os.path.dirname(path)
    if directory and os.path.isdir(directory):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    if os.path.exists(path):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return True


def _cfg_allow_assistant_run(cfg: Any) -> bool:
    return bool(_cfg_dict(cfg).get("allow_assistant_run", False))


def _cfg_allow_private_origins(cfg: Any) -> bool:
    return bool(_cfg_dict(cfg).get("allow_private_origins", False))


def _cfg_max_body(cfg: Any) -> int:
    return max(1, int(_cfg_dict(cfg).get("max_request_body_chars", MAX_BODY_CHARS)))


def create_grant(
    cfg: Any,
    *,
    handle: str,
    method: str,
    origin: str,
    header: str,
    prefix: str = "",
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    max_uses: int = DEFAULT_MAX_USES,
    path_prefix: str = "/",
    description: str = "",
) -> Grant:
    """Issue a grant for an existing secret handle.

    The handle must already exist in the vault.  All values are validated
    before the grant is written; failures leave the store unchanged.
    """
    method = (method or "").strip().upper()
    if method not in ALLOWED_METHODS:
        raise GrantError("method is not allowed")
    origin = _normalise_origin(origin)
    header = _validate_header(header, prefix)
    prefix = prefix or ""
    path_prefix = _normalise_path_prefix(path_prefix)
    ttl_seconds = int(ttl_seconds)
    max_uses = int(max_uses)
    if not (1 <= ttl_seconds <= MAX_TTL_SECONDS):
        raise GrantError("ttl_seconds must be between 1 and 3600")
    if not (1 <= max_uses <= MAX_MAX_USES):
        raise GrantError("max_uses must be between 1 and 100")
    if not re.fullmatch(r"sec_[0-9a-f]{16}", handle or ""):
        raise GrantError("invalid secret handle")
    # Existence check without returning the plaintext.  secret_vault.get()
    # takes its own lock; do not wrap it in another lock here (same-process
    # flock is not reentrant and would deadlock).
    if secret_vault.get(cfg, handle) is None:
        raise GrantError("unknown secret handle")
    grant_id = GRANT_ID_PREFIX + _pysecrets.token_hex(GRANT_ID_HEX)
    now = time.time()
    grant = Grant(
        grant_id=grant_id,
        handle=handle,
        method=method,
        origin=origin,
        header=header,
        prefix=prefix,
        path_prefix=path_prefix,
        ttl_seconds=ttl_seconds,
        max_uses=max_uses,
        created_at=now,
        expires_at=now + ttl_seconds,
        description=description,
    )
    with _grants_lock(cfg):
        grants = _load_unlocked(cfg)
        grants.append(grant)
        _save_unlocked(cfg, grants)
    return grant


def _find(grants: Iterable[Grant], grant_id: str) -> Optional[Grant]:
    for grant in grants:
        if grant.grant_id == grant_id:
            return grant
    return None


def _validate_use(
    cfg: Any,
    grant: Grant,
    *,
    url: str,
    method: str,
    body: str,
) -> None:
    if not _cfg_allow_assistant_run(cfg):
        raise GrantDenied("credential usage is disabled; an operator must enable allow_assistant_run")
    if not _cfg_dict(cfg).get("enabled", False):
        raise GrantDenied("secret vault is disabled")
    if time.time() >= grant.expires_at:
        raise GrantDenied("grant has expired")
    if grant.used >= grant.max_uses:
        raise GrantDenied("grant has reached its use limit")
    if method.strip().upper() != grant.method:
        raise GrantDenied("request method does not match the grant")
    origin, path, port, _scheme = _parse_url(url)
    if origin != grant.origin:
        raise GrantDenied("request origin does not match the grant")
    if not _matches_path(grant.path_prefix, path):
        raise GrantDenied("request path is outside the grant")
    if len(body) > _cfg_max_body(cfg):
        raise GrantDenied("request body is too large")
    _host_is_public(
        urlsplit(url).hostname or "",
        port,
        _cfg_allow_private_origins(cfg),
    )


def consume_and_check(
    cfg: Any,
    *,
    grant_id: str,
    handle: str,
    url: str,
    method: str,
    body: str = "",
) -> Grant:
    """Authorize one use and atomically increment the grant's use counter.

    The check and increment are done under one exclusive lock so a max-uses
    grant cannot be raced into over-use.  Raises :class:`GrantDenied` with a
    generic, non-secret message when the use is not allowed.
    """
    method = (method or "").strip().upper()
    body = body or ""
    with _grants_lock(cfg):
        grants = _load_unlocked(cfg)
        grant = _find(grants, grant_id)
        if grant is None:
            raise GrantDenied("unknown grant")
        _validate_use(cfg, grant, url=url, method=method, body=body)
        if grant.handle != handle:
            # Callers should not pass a handle; this is a defence in depth
            # check if a future API does.
            raise GrantDenied("secret handle does not match the grant")
        grant.used += 1
        grant.last_used_at = time.time()
        _save_unlocked(cfg, grants)
        return grant


def list_grants(cfg: Any) -> list[Grant]:
    with _grants_lock(cfg):
        return _load_unlocked(cfg)


def get_grant(cfg: Any, grant_id: str) -> Optional[Grant]:
    with _grants_lock(cfg):
        return _find(_load_unlocked(cfg), grant_id)


def revoke_grant(cfg: Any, grant_id: str) -> bool:
    with _grants_lock(cfg):
        grants = _load_unlocked(cfg)
        remaining = [grant for grant in grants if grant.grant_id != grant_id]
        if len(remaining) == len(grants):
            return False
        _save_unlocked(cfg, remaining)
        return True


def revoke_for_handle(cfg: Any, handle: str) -> int:
    with _grants_lock(cfg):
        grants = _load_unlocked(cfg)
        remaining = [grant for grant in grants if grant.handle != handle]
        removed = len(grants) - len(remaining)
        if removed:
            _save_unlocked(cfg, remaining)
        return removed


def execute_granted_request(
    cfg: Any,
    grant: Grant,
    *,
    url: str,
    body: str = "",
    content_type: str = "application/json",
) -> dict[str, Any]:
    """Make one restricted HTTP request with the secret injected by the vault.

    The plaintext never appears in the returned mapping or in logs.  Redirects
    are not followed, environment proxies are bypassed, and response bodies
    are truncated and redacted before being returned.
    """
    import ssl
    import urllib.error
    import urllib.request

    from . import secret_vault as sv

    value = sv.get(cfg, grant.handle)
    if value is None:
        return {"ok": False, "error": "secret is no longer available"}

    method = grant.method
    headers = {
        "User-Agent": "Raspi-SecretVault/1.0",
        "Accept": "*/*",
        "Connection": "close",
        grant.header: f"{grant.prefix}{value}",
    }
    body_bytes: Optional[bytes] = None
    if body:
        if any(ch in body for ch in ("\r", "\n")):
            return {"ok": False, "error": "body contains control characters"}
        body_bytes = body.encode("utf-8")
        if not re.fullmatch(
            r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+/[!#$%&'*+\-.^_`|~0-9A-Za-z+]+"
            r"(?:[ \t]*;[ \t]*[!#$%&'*+\-.^_`|~0-9A-Za-z]+=[^;\r\n]*)*",
            content_type or "",
        ):
            return {"ok": False, "error": "invalid content type"}
        headers["Content-Type"] = content_type or "application/json"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ARG002
            raise GrantDenied("redirects are not allowed")

    class _HTTPS(urllib.request.HTTPSHandler):
        def __init__(self, context):
            super().__init__(context=context)

    opener = urllib.request.build_opener(
        _NoRedirect,
        urllib.request.ProxyHandler({}),
        _HTTPS(context=ssl.create_default_context()),
    )
    request = urllib.request.Request(
        url,
        data=body_bytes,
        method=method,
        headers=headers,
    )
    max_response = max(1, int(_cfg_dict(cfg).get("max_response_chars", 20000)))
    timeout = max(1.0, min(float(_cfg_dict(cfg).get("request_timeout_seconds", 15)), 120.0))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(max_response + 1)
            status = int(response.status)
            response_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(max_response + 1)
        except Exception:
            raw = b""
        status = int(exc.code)
        response_type = exc.headers.get("Content-Type", "") if exc.headers else ""
        ok = False
        error = "http_error"
    except (GrantDenied, urllib.error.URLError, TimeoutError, ssl.SSLError, OSError):
        return {"ok": False, "error": "request_failed"}
    except Exception:
        return {"ok": False, "error": "request_failed"}
    else:
        ok = 200 <= status < 300
        error = None

    charset = "utf-8"
    match = re.search(r"charset=\"?([A-Za-z0-9._-]+)\"?", response_type or "", re.I)
    if match:
        charset = match.group(1)
    try:
        text = raw.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        text = raw.decode("utf-8", errors="replace")
    if len(text) > max_response:
        text = text[:max_response] + "\n...[truncated]"
    entries = sv.all_values(cfg) + [(grant.handle, value)]
    redacted = sv.redact_text(text, entries)
    result: dict[str, Any] = {
        "ok": ok,
        "status": status,
        "content_type": response_type,
        "bytes": len(raw),
        "body": redacted,
        "redacted": True,
        "grant_id": grant.grant_id,
        "handle": grant.handle,
    }
    if not ok:
        result["error"] = error or "http_error"
    return result