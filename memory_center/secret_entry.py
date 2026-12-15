#!/usr/bin/env python3
"""Secure local entry point for the memory_center Secret Vault.

This is the only supported way to create, update or delete a secret.  It
never accepts a secret value on the command line (argv is visible in process
lists and shell history) and never prints a secret.  Values are read with
getpass(3) and are passed directly to the vault API in this process.

Examples
--------
    python -m memory_center.secret_entry add --label github --username me
    python -m memory_center.secret_entry list
    python -m memory_center.secret_entry update sec_0011223344556677
    python -m memory_center.secret_entry remove sec_0011223344556677
    python -m memory_center.secret_entry grant --handle sec_... --method GET \
        --origin https://api.example.com --header Authorization --prefix "Bearer "
    python -m memory_center.secret_entry doctor

All test values must be synthetic.  Do not use this tool with real production
credentials until the activation gate has been accepted.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import stat
import sys
from typing import Any, Optional

try:  # Package import (python -m memory_center.secret_entry)
    from .config import load_config
    from . import secret_auth, secret_vault
except ImportError:  # Direct script import fallback
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from memory_center.config import load_config  # type: ignore
    from memory_center import secret_auth, secret_vault  # type: ignore


def _load_cli_config() -> Any:
    """Load the operator plugin block from config.yaml when available.

    An explicit MEMORY_CENTER_CONFIG is authoritative: a missing or malformed
    file is a hard error, never a silent fallback to the default (possibly
    production) vault paths.  With no explicit override and no config file,
    the documented default paths are used.
    """
    explicit = bool(os.environ.get("MEMORY_CENTER_CONFIG"))
    path = os.environ.get("MEMORY_CENTER_CONFIG") or os.path.expanduser("~/.hermes/config.yaml")
    if not os.path.isfile(path):
        if explicit:
            print(f"MEMORY_CENTER_CONFIG is not a readable file: {path}", file=sys.stderr)
            raise SystemExit(3)
        return load_config()
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
        entries = (raw.get("plugins") or {}).get("entries") or {}
        if "memory_center" not in entries:
            return load_config()
        block = entries["memory_center"]
        if block is None:
            print(f"memory_center plugin block is null in {path}", file=sys.stderr)
            raise SystemExit(3)
        if not isinstance(block, dict):
            print(f"memory_center plugin block is not an object in {path}", file=sys.stderr)
            raise SystemExit(3)
        settings = block.get("settings", block)
        if not isinstance(settings, dict):
            print(f"memory_center settings is not an object in {path}", file=sys.stderr)
            raise SystemExit(3)
        return load_config(settings)
    except SystemExit:
        raise
    except Exception as exc:
        if explicit:
            print(f"cannot load MEMORY_CENTER_CONFIG {path}: {exc}", file=sys.stderr)
            raise SystemExit(3)
        # The default config exists but lacks a usable plugin block.  Fall back
        # to the documented defaults only in that case.
        return load_config()


def _prompt_new_value() -> str:
    try:
        value = getpass.getpass("Secret value (input hidden): ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.", file=sys.stderr)
        raise SystemExit(1)
    if not value:
        print("Refusing to store an empty secret.", file=sys.stderr)
        raise SystemExit(2)
    return value


def _confirm(message: str) -> bool:
    try:
        answer = input(f"{message} [type 'yes']: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer == "yes"


def _handle_arg(value: str) -> str:
    handle = (value or "").strip()
    if not handle.startswith("sec_"):
        print("Handle must start with sec_", file=sys.stderr)
        raise SystemExit(2)
    return handle


def cmd_add(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    value = _prompt_new_value()
    handle = secret_vault.add(
        cfg,
        value,
        label=args.label,
        kind=args.kind,
        username=args.username,
    )
    print(f"Stored secret: {handle}")
    print(f"label: {args.label or '(none)'}")
    print(f"username: {args.username or '(none)'}")
    print("The value is not echoed. It exists only in the encrypted vault.")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    handle = _handle_arg(args.handle)
    # Fail before prompting when the handle is unknown; never prompt for a
    # value that cannot be stored.
    if secret_vault.get(cfg, handle) is None:
        print("Unknown secret handle.", file=sys.stderr)
        return 1
    if args.metadata_only:
        if not (args.label or args.kind or args.username):
            print(
                "Nothing to update: pass --label/--kind/--username with --metadata-only.",
                file=sys.stderr,
            )
            return 2
        new_handle = secret_vault.update(
            cfg,
            handle,
            None,
            label=args.label,
            kind=args.kind,
            username=args.username,
        )
        print(f"Updated metadata: {new_handle}")
        return 0
    value = _prompt_new_value()
    new_handle = secret_vault.update(
        cfg,
        handle,
        value,
        label=args.label,
        kind=args.kind,
        username=args.username,
    )
    print(f"Updated secret: {new_handle}")
    if new_handle != handle:
        print("The handle changed because handles are HMACs of the value.")
        print("Revoke any old grants bound to the old handle and issue new ones.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    items = secret_vault.list_meta(cfg)
    if args.json:
        print(json.dumps([item.__dict__ for item in items], indent=2, default=str))
        return 0
    if not items:
        print("No secrets stored.")
        return 0
    print(f"{'HANDLE':20}  {'LABEL':24}  {'USERNAME':20}  {'UPDATED'}")
    for item in items:
        print(
            f"{item.handle:20}  {(item.label or '-')[:24]:24}  "
            f"{(item.username or '-')[:20]:20}  "
            f"{_fmt(item.updated_at)}"
        )
    print(f"\n{len(items)} secret(s). Values are never listed.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    handle = _handle_arg(args.handle)
    if not _confirm(f"Delete secret {handle}?"):
        print("Aborted.")
        return 1
    if not secret_vault.remove(cfg, handle):
        print("Unknown secret handle.", file=sys.stderr)
        return 1
    print(f"Deleted secret: {handle}")
    return 0


def cmd_grant(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    handle = _handle_arg(args.handle)
    grant = secret_auth.create_grant(
        cfg,
        handle=handle,
        method=args.method,
        origin=args.origin,
        header=args.header,
        prefix=args.prefix,
        ttl_seconds=args.ttl,
        max_uses=args.max_uses,
        path_prefix=args.path_prefix,
        description=args.description,
    )
    print("Grant issued.")
    print(f"  grant_id:   {grant.grant_id}")
    print(f"  handle:     {grant.handle}")
    print(f"  method:     {grant.method}")
    print(f"  origin:     {grant.origin}")
    print(f"  header:     {grant.header} {grant.prefix!r}")
    print(f"  path:       {grant.path_prefix}")
    print(f"  ttl/uses:   {grant.ttl_seconds}s / {grant.max_uses}")
    print("Use it only with: secret_use --grant-id <id> --url <url>")
    print("The grant id is a capability; keep it out of prompts and transcripts.")
    return 0


def cmd_revoke_grant(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    if not secret_auth.revoke_grant(cfg, args.grant_id):
        print("Unknown grant.", file=sys.stderr)
        return 1
    print(f"Revoked grant: {args.grant_id}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    handle = _handle_arg(args.handle)
    count = secret_auth.revoke_for_handle(cfg, handle)
    print(f"Revoked {count} grant(s) for {handle}.")
    return 0


def _mode(path: str) -> str:
    try:
        return oct(stat.S_IMODE(os.stat(path).st_mode))
    except OSError:
        return "missing"


def _fmt(timestamp: float) -> str:
    try:
        import datetime

        return datetime.datetime.fromtimestamp(timestamp).isoformat(timespec="seconds")
    except Exception:
        return str(timestamp)


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_cli_config()
    sv = cfg.secret_vault
    vault_path = sv.get("vault_path") or ""
    key_path = sv.get("key_path") or ""
    grants_path = sv.get("grants_path") or ""
    print("Secret Vault doctor (synthetic test values only)")
    print(f"  enabled:               {sv.get('enabled', False)}")
    print(f"  allow_assistant_run:   {sv.get('allow_assistant_run', False)}")
    print(f"  allow_private_origins: {sv.get('allow_private_origins', False)}")
    print(f"  vault:                 {vault_path} [{_mode(vault_path)}]")
    print(f"  key:                   {key_path} [{_mode(key_path)}]")
    print(f"  grants:                {grants_path} [{_mode(grants_path)}]")
    try:
        items = secret_vault.list_meta(cfg)
        print(f"  secrets:               {len(items)}")
    except Exception as exc:
        print(f"  secrets:               unavailable ({type(exc).__name__})")
    try:
        grants = secret_auth.list_grants(cfg)
        print(f"  grants:                {len(grants)}")
    except Exception as exc:
        print(f"  grants:                unavailable ({type(exc).__name__})")
    print("  note: values are never printed by this command.")
    if not sv.get("allow_assistant_run", False):
        print("  warning: assistant credential use is disabled (safe default).")
    if sv.get("enabled") and not sv.get("allow_assistant_run"):
        print("  note: the vault is inert for the assistant until allow_assistant_run is true.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memory_center.secret_entry", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="store a secret (prompts for the value)")
    add.add_argument("--label", default="")
    add.add_argument("--kind", default="manual")
    add.add_argument("--username", default="")
    add.set_defaults(func=cmd_add)

    upd = sub.add_parser("update", help="replace a secret value (prompts for the new value)")
    upd.add_argument("handle")
    upd.add_argument("--label", default=None)
    upd.add_argument("--kind", default=None)
    upd.add_argument("--username", default=None)
    upd.add_argument(
        "--metadata-only",
        action="store_true",
        help="update label/kind/username without changing the value or prompting",
    )
    upd.set_defaults(func=cmd_update)

    lst = sub.add_parser("list", help="list metadata only")
    lst.add_argument("--json", action="store_true")
    lst.set_defaults(func=cmd_list)

    rm = sub.add_parser("remove", help="delete a secret")
    rm.add_argument("handle")
    rm.set_defaults(func=cmd_remove)

    grant = sub.add_parser("grant", help="issue an operator-issued use grant")
    grant.add_argument("--handle", required=True)
    grant.add_argument("--method", default="GET")
    grant.add_argument("--origin", required=True, help="e.g. https://api.example.com")
    grant.add_argument("--header", default="Authorization")
    grant.add_argument("--prefix", default="", help="value prepended to the secret, e.g. 'Bearer '")
    grant.add_argument("--ttl", type=int, default=900)
    grant.add_argument("--max-uses", type=int, default=5)
    grant.add_argument("--path-prefix", default="/")
    grant.add_argument(
        "--description",
        default="",
        help="optional operator note stored with the grant",
    )
    grant.set_defaults(func=cmd_grant)

    rg = sub.add_parser("revoke-grant", help="revoke one grant id")
    rg.add_argument("grant_id")
    rg.set_defaults(func=cmd_revoke_grant)

    rv = sub.add_parser("revoke", help="revoke all grants for a secret handle")
    rv.add_argument("handle")
    rv.set_defaults(func=cmd_revoke)

    doctor = sub.add_parser("doctor", help="show configuration and file modes")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())