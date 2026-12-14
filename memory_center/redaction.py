"""Secret detection and redaction.

Rules:
* Values are never read from the request dump, printed, or written to the
  ledger, job logs or exports.
* ``scrub`` replaces recognizable credential values with a placeholder.
* Detection is best-effort defense in depth. The authoritative controls are
  exclusion of dump/request files from indexing, display and backup scope, and
  the local LLM proxy that sits in front of external model calls.
* Patterns are deliberately conservative: they redact high-entropy secret
  forms and labelled assignments, not ordinary prose.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

# High-confidence provider token formats first. They are checked before the
# generic labelled-value pattern so the value is fully consumed.
_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|rk_live_[A-Za-z0-9]{16,}|pk_live_[A-Za-z0-9]{16,})\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{10,})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
        r".*?-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
        re.DOTALL,
    ),
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
        r"password|passwd|secret|client[_-]?secret|private[_-]?key)\b"
        r"(\s*[:=]\s*['\"]?)([^\s'\";,]{6,})"
    ),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(\S+)"),
    re.compile(r"(?i)\b([a-z][a-z0-9_]*(?:password|passwd|secret|token|api[_-]?key)[a-z0-9_]*)"
              r"(\s*[:=]\s*['\"]?)([^\s'\";,]{6,})"),
]


def scrub(value: str) -> str:
    if not isinstance(value, str):
        return value
    out = value
    # Replace whole matches: key names are not worth keeping, token values must never survive.
    for pattern in _PATTERNS:
        out = pattern.sub("<redacted>", out)
    # The LiteRT tokenizer has no vocabulary entry for these mathematical
    # double-angle brackets; embedding them raises "unknown token but unk_id
    # is missing".  Strip them before the embedder so quoted glyphs do not
    # break a card's index.
    for ch in ("\u27ea", "\u27eb", "\u27ec", "\u27ed"):
        out = out.replace(ch, "")
    return out


def scrub_detail(value: Any) -> Any:
    """Recursively redact strings in JSON-like data (dicts/lists/scalars)."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {str(k): scrub_detail(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_detail(v) for v in value]
    return value


def scrub_json(obj: Any) -> str:
    return json.dumps(scrub_detail(obj), ensure_ascii=False, sort_keys=True)


def fingerprint(value: str) -> str:
    """Short non-reversible identifier for logging values without exposing them."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


class RedactionFilter(logging.Filter):
    """Scrub every log record before formatting.

    Only message text and bound args are touched; exception tracebacks are
    scrubbed on their way out by the formatter installed alongside this filter.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = scrub(str(record.msg))
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: scrub_detail(v) for k, v in record.args.items()}
                else:
                    record.args = tuple(scrub_detail(a) for a in record.args)
        except Exception:
            # Never let redaction break logging; fail closed by suppressing the
            # record rather than emitting its unredacted text.
            return False
        return True


def install_root_filter(logger: logging.Logger | None = None) -> logging.Filter:
    """Install the scrub filter once on the root logger (idempotent)."""
    root = logger or logging.getLogger()
    for existing in list(root.filters):
        if isinstance(existing, RedactionFilter):
            return existing
    flt = RedactionFilter()
    root.addFilter(flt)
    return flt