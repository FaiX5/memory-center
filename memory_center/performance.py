"""Batch I: resource and cost controls for memory operations.

The controls are intentionally conservative and fail-closed. Automatic memory
operations stay off until an operator explicitly sets
`performance.auto_memory_ops: allow`. Indexing never includes archives, the
engineering notebook or unreviewed proposals by default.

Usage:
  python3 batch_i_performance.py --check
  python3 batch_i_performance.py --check --json
  python3 batch_i_performance.py --apply-limits --index-memory-mb 1024
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
from pathlib import Path
from typing import Any

DEFAULT_LIMITS: dict[str, Any] = {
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
}


def _read_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                info[key.strip()] = int(rest.split()[0])
    except (OSError, ValueError):
        pass
    return info


def _read_load() -> float:
    try:
        with open("/proc/loadavg", encoding="utf-8") as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def evaluate(load1: float, mem_used_pct: float, limits: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pure policy check; easy to unit-test without touching the host."""
    lim = {**DEFAULT_LIMITS, **(limits or {})}
    reasons: list[str] = []
    if lim["auto_memory_ops"] != "allow":
        reasons.append("automatic memory operations are disabled (auto_memory_ops=off)")
    if load1 > float(lim["max_loadavg"]):
        reasons.append(f"load1 {load1:.2f} exceeds max_loadavg {lim['max_loadavg']}")
    if mem_used_pct > float(lim["max_memory_pct"]):
        reasons.append(f"memory used {mem_used_pct:.1f}% exceeds max_memory_pct {lim['max_memory_pct']}")
    if lim["index_archives"]:
        reasons.append("indexing archives is enabled (not allowed by default)")
    if lim["include_notebook"]:
        reasons.append("including the engineering notebook is not allowed by default")
    if lim["include_proposed"]:
        reasons.append("including proposed/unreviewed notes is not allowed by default")
    ok = not reasons
    resource_ok = load1 <= float(lim["max_loadavg"]) and mem_used_pct <= float(lim["max_memory_pct"]) \
        and not lim["index_archives"] and not lim["include_notebook"] and not lim["include_proposed"]
    policy_ok = lim["auto_memory_ops"] == "allow" and not lim["index_archives"] \
        and not lim["include_notebook"] and not lim["include_proposed"]
    return {
        "ok": ok,
        "blocked": not ok,
        "resource_ok": resource_ok,
        "policy_ok": policy_ok,
        "reasons": reasons,
        "load1": load1,
        "memory_used_pct": round(mem_used_pct, 1),
        "limits": {
            "auto_memory_ops": lim["auto_memory_ops"],
            "max_loadavg": lim["max_loadavg"],
            "max_memory_pct": lim["max_memory_pct"],
            "index_archives": lim["index_archives"],
            "include_notebook": lim["include_notebook"],
            "include_proposed": lim["include_proposed"],
        },
    }


def current_usage() -> dict[str, Any]:
    mem = _read_meminfo()
    total = int(mem.get("MemTotal", 0))
    available = int(mem.get("MemAvailable", 0))
    used_pct = round(100.0 * (total - available) / total, 1) if total else 0.0
    return {
        "load1": _read_load(),
        "mem_total_mb": round(total / 1024, 1),
        "mem_available_mb": round(available / 1024, 1),
        "memory_used_pct": used_pct,
        "cpu_count": os.cpu_count() or 1,
    }


def guard(limits: dict[str, Any] | None = None, usage: dict[str, Any] | None = None) -> dict[str, Any]:
    limits = limits or DEFAULT_LIMITS
    usage = usage or current_usage()
    result = evaluate(float(usage.get("load1", 0.0)), float(usage.get("memory_used_pct", 0.0)), limits)
    result["usage"] = usage
    return result


def apply_process_limits(index_memory_mb: int = 1024, max_threads: int = 2) -> dict[str, Any]:
    """Set an address-space ceiling and thread cap for the current process.

    Thread caps are advisory on Linux; the address-space limit is enforced.
    Call this at the start of a long indexing job, never inside a web server.
    """
    limit_bytes = int(index_memory_mb) * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, limit_bytes))
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": f"cannot set RLIMIT_AS: {exc}"}
    if max_threads:
        try:
            os.environ["OPENBLAS_NUM_THREADS"] = str(max_threads)
            os.environ["OMP_NUM_THREADS"] = str(max_threads)
            os.environ["MKL_NUM_THREADS"] = str(max_threads)
        except OSError:
            pass
    return {"ok": True, "rlimit_as_bytes": limit_bytes, "max_threads": max_threads}


def _print_report(result: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, sort_keys=True))
        return
    print(f"ok={result['ok']}")
    print(f"load1={result.get('usage', {}).get('load1', result.get('load1', 0)):.2f}")
    print(f"memory_used_pct={result.get('usage', {}).get('memory_used_pct', result.get('memory_used_pct', 0)):.1f}")
    for reason in result.get("reasons", []):
        print(f"- {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Batch I memory operation resource gate")
    parser.add_argument("--check", action="store_true", help="evaluate current load/memory and the policy")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--apply-limits", action="store_true", help="set process limits for this invocation")
    parser.add_argument("--index-memory-mb", type=int, default=1024)
    parser.add_argument("--max-threads", type=int, default=2)
    args = parser.parse_args(argv)

    if args.apply_limits:
        applied = apply_process_limits(args.index_memory_mb, args.max_threads)
        print(json.dumps({"applied": applied}, sort_keys=True))
        if not applied.get("ok"):
            return 2

    if not args.check:
        parser.print_help()
        return 2

    result = guard()
    _print_report(result, args.json)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())