#!/usr/bin/env python3
"""Read-only environment compatibility check for Memory Center.

Checks the interpreter, SQLite/FTS5, Hermes core when available, the external
local_rag dependency (version and customization markers), optional model
assets, architecture-specific files, and target writability. It writes nothing.

Exit status: 0 when all required checks pass, 1 when a required check fails
(or any check fails with --strict), 2 on usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

ARCH_ALIASES = {
    "arm64": "linux-arm64",
    "aarch64": "linux-arm64",
    "x86_64": "linux-x86_64",
    "amd64": "linux-x86_64",
}
ARCH_LABEL = {
    "linux-arm64": "linux-arm64 (Raspberry Pi 64-bit / ARM64)",
    "linux-x86_64": "linux-x86_64 (Ubuntu/WSL2 and other distributions)",
}


class Result:
    def __init__(self, name: str, status: str, detail: str, required: bool = True) -> None:
        self.name = name
        self.status = status  # PASS / WARN / FAIL / INFO
        self.detail = detail
        self.required = required

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "required": self.required,
        }


def _read_version_file(path: Path) -> str | None:
    for name in ("__init__.py", "__version__.py"):
        candidate = path / name
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8", errors="replace")
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("__version__") and "=" in stripped:
                    return stripped.split("=", 1)[1].strip().strip("'\"")
    return None


def _parse_plugin_version(plugin_dir: Path) -> str | None:
    plugin_yaml = plugin_dir / "plugin.yaml"
    if plugin_yaml.is_file():
        text = plugin_yaml.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("version:"):
                return stripped.split(":", 1)[1].strip().strip("'\"")
    pyproject = plugin_dir / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        in_project = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped == "[project]":
                in_project = True
                continue
            if in_project and stripped.startswith("version"):
                return stripped.split("=", 1)[1].strip().strip("'\"")
    return _read_version_file(plugin_dir)


def _resolve_local_rag(path: Path) -> Path | None:
    """Return the directory that is the local_rag package (or None)."""
    if not path.exists():
        return None
    if (path / "__init__.py").is_file():
        return path
    nested = path / "local_rag"
    if (nested / "__init__.py").is_file():
        return nested
    return None


def _has_custom_markers(package_dir: Path) -> tuple[bool, list[str]]:
    markers: list[str] = []
    try:
        files = list(package_dir.rglob("*.py"))
    except OSError:
        return False, []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "def move_source" in text:
            markers.append(f"move_source ({path.relative_to(package_dir)})")
        if "self.score_floor" in text:
            markers.append(f"score_floor ({path.relative_to(package_dir)})")
        if "DEBUG: print" in text:
            markers.append(f"DEBUG prints ({path.relative_to(package_dir)})")
        if "PYTHONPATH" in text and "inference.py" in path.name:
            markers.append(f"PYTHONPATH hook ({path.relative_to(package_dir)})")
        if "session_id = self.session_id" in text:
            markers.append(f"no-op session_id ({path.relative_to(package_dir)})")
    return bool(markers), markers


def _check_python(results: list[Result]) -> None:
    version = sys.version_info
    ok = version >= (3, 10)
    results.append(
        Result(
            "python",
            "PASS" if ok else "FAIL",
            f"{platform.python_version()} at {sys.executable}"
            + ("" if ok else " (Memory Center core needs 3.10+)"),
            required=True,
        )
    )


def _check_sqlite(results: list[Result]) -> None:
    try:
        conn = sqlite3.connect(":memory:")
        try:
            version = sqlite3.sqlite_version
            options = {row[0] for row in conn.execute("PRAGMA compile_options")}
        finally:
            conn.close()
        fts5 = "ENABLE_FTS5" in options
        results.append(
            Result(
                "sqlite",
                "PASS" if fts5 else "FAIL",
                f"SQLite {version}; FTS5 {'present' if fts5 else 'MISSING'}",
                required=True,
            )
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        results.append(Result("sqlite", "FAIL", f"SQLite unavailable: {exc}", required=True))


def _check_yaml(results: list[Result], need_config: bool) -> None:
    try:
        import yaml  # type: ignore

        results.append(Result("pyyaml", "PASS", f"PyYAML {getattr(yaml, '__version__', 'unknown')}", required=False))
    except Exception:
        detail = "PyYAML not importable (only needed for init_runtime --config)"
        results.append(Result("pyyaml", "FAIL" if need_config else "WARN", detail, required=need_config))


def _check_hermes(results: list[Result], hermes_agent: Path | None) -> None:
    if hermes_agent is None:
        results.append(Result("hermes-core", "INFO", "not provided; run check_env with --hermes-agent in the target interpreter", required=False))
        return
    if not hermes_agent.is_dir():
        results.append(Result("hermes-core", "FAIL", f"Hermes agent path not found: {hermes_agent}", required=False))
        return
    sys.path.insert(0, str(hermes_agent))
    try:
        import hermes_cli  # type: ignore

        version = getattr(hermes_cli, "__version__", "unknown")
        results.append(Result("hermes-core", "PASS", f"Hermes agent importable at {hermes_agent} (version {version})", required=False))
    except Exception as exc:
        results.append(Result("hermes-core", "FAIL", f"Cannot import hermes_cli from {hermes_agent}: {exc}", required=False))


def _check_local_rag(results: list[Result], local_rag_arg: Path | None, require_160: bool) -> None:
    if local_rag_arg is None:
        results.append(Result("local-rag", "FAIL", "No local_rag path and MEMORY_CENTER_LOCAL_RAG_PLUGIN is not set", required=True))
        return
    package_dir = _resolve_local_rag(local_rag_arg)
    if package_dir is None:
        results.append(Result("local-rag", "FAIL", f"Not a local_rag package: {local_rag_arg}", required=True))
        return
    version = _parse_plugin_version(package_dir)
    if version is None:
        results.append(Result("local-rag-version", "WARN", f"Could not determine local_rag version at {package_dir}", required=False))
    else:
        if version == "1.6.0":
            results.append(Result("local-rag-version", "PASS", f"local_rag {version} at {package_dir}", required=True))
        elif require_160:
            results.append(Result("local-rag-version", "FAIL", f"local_rag {version}; this manifest targets 1.6.0", required=True))
        else:
            results.append(Result("local-rag-version", "WARN", f"local_rag {version}; tested baseline is 1.6.0", required=False))
    sys.path.insert(0, str(package_dir.parent))
    missing: list[str] = []
    imported: list[str] = []
    for module in ("local_rag.store", "local_rag.service", "local_rag.embedder"):
        try:
            __import__(module)
            imported.append(module)
        except Exception as exc:
            missing.append(f"{module}: {type(exc).__name__}: {exc}")
    if missing:
        results.append(Result("local-rag-import", "FAIL", "Missing modules/dependencies: " + " | ".join(missing), required=True))
    else:
        results.append(Result("local-rag-import", "PASS", "imported " + ", ".join(imported), required=True))
    custom, markers = _has_custom_markers(package_dir)
    if custom:
        results.append(
            Result(
                "local-rag-customization",
                "WARN",
                "customized markers found: " + "; ".join(markers) + " (live dependency only; clean install uses upstream 1.6.0)",
                required=False,
            )
        )
    else:
        results.append(Result("local-rag-customization", "PASS", "no known local_rag customization markers", required=False))


def _check_model(results: list[Result], model_dir: Path | None, require_model: bool) -> None:
    if model_dir is None:
        results.append(Result("embedding-model", "WARN", "no model directory and HERMES_EMBEDDINGGEMMA_DIR is unset", required=require_model))
        return
    tokenizer = model_dir / "tokenizer.json"
    models = sorted(model_dir.glob("*.tflite"))
    ok = tokenizer.is_file() and bool(models)
    if ok:
        results.append(Result("embedding-model", "PASS", f"assets at {model_dir} ({len(models)} .tflite, tokenizer present)", required=False))
    else:
        detail = f"missing tokenizer.json or .tflite in {model_dir}"
        results.append(Result("embedding-model", "FAIL" if require_model else "WARN", detail, required=require_model))


def _check_arch_specific_files(plugin_dir: Path) -> None:
    suffixes = (".so", ".pyd", ".dll", ".dylib", ".whl", ".tflite", ".onnx", ".bin")
    found: list[str] = []
    try:
        for path in plugin_dir.rglob("*"):
            if path.suffix.lower() in suffixes:
                found.append(str(path.relative_to(plugin_dir)))
    except OSError:
        pass
    return found


def _check_plugin_dir(results: list[Result], plugin_dir: Path) -> None:
    if not plugin_dir.is_dir():
        results.append(Result("plugin-dir", "FAIL", f"plugin directory not found: {plugin_dir}", required=True))
        return
    if not (plugin_dir / "plugin.yaml").is_file():
        results.append(Result("plugin-dir", "FAIL", f"plugin.yaml missing in {plugin_dir}", required=True))
    else:
        results.append(Result("plugin-dir", "PASS", f"plugin manifest found at {plugin_dir}", required=True))
    arch_files = _check_arch_specific_files(plugin_dir)
    if arch_files:
        results.append(Result("no-arch-binaries", "FAIL", f"architecture/model/binaries present in plugin: {', '.join(arch_files[:10])}", required=True))
    else:
        results.append(Result("no-arch-binaries", "PASS", "no shared objects, wheels, models, or binaries in the plugin", required=True))


def _check_writability(results: list[Result], target: Path | None) -> None:
    if target is None:
        return
    probe = target
    while probe and not probe.exists():
        probe = probe.parent
    if probe is None:
        results.append(Result("writability", "WARN", f"could not find an existing parent for {target}", required=False))
        return
    writable = os.access(probe, os.W_OK | os.X_OK)
    results.append(
        Result(
            "writability",
            "PASS" if writable else "FAIL",
            f"parent {probe} is {'writable' if writable else 'NOT writable'} for target {target}",
            required=True,
        )
    )


def _check_disk(results: list[Result], path: Path) -> None:
    try:
        usage = shutil.disk_usage(path)
        free_gb = usage.free / (1024 ** 3)
        status = "PASS" if free_gb >= 1.0 else "WARN"
        results.append(Result("disk-space", status, f"{free_gb:.1f} GiB free on {path}", required=False))
    except OSError as exc:
        results.append(Result("disk-space", "WARN", f"could not read disk usage: {exc}", required=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--local-rag", type=Path, default=None, help="local_rag package or its parent")
    parser.add_argument("--hermes-agent", type=Path, default=None, help="path to hermes-agent for host API import check")
    parser.add_argument("--model-dir", type=Path, default=None, help="EmbeddingGemma asset directory")
    parser.add_argument("--target", type=Path, default=None, help="install target to check writability")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--strict", action="store_true", help="exit 1 on warnings")
    parser.add_argument("--require-model", action="store_true", help="treat a missing model as a failure")
    parser.add_argument("--require-160", action="store_true", help="require local_rag 1.6.0")
    args = parser.parse_args(argv)

    if args.local_rag is None:
        env_value = os.environ.get("MEMORY_CENTER_LOCAL_RAG_PLUGIN")
        args.local_rag = Path(env_value).expanduser() if env_value else None
    if args.model_dir is None:
        env_value = os.environ.get("HERMES_EMBEDDINGGEMMA_DIR")
        args.model_dir = Path(env_value).expanduser() if env_value else None
    if args.model_dir is None:
        home = os.environ.get("HERMES_HOME")
        if home:
            args.model_dir = Path(home).expanduser() / "models" / "embeddinggemma-litert"

    results: list[Result] = []
    _check_python(results)
    _check_sqlite(results)
    _check_yaml(results, need_config=False)
    _check_hermes(results, args.hermes_agent)
    _check_local_rag(results, args.local_rag, require_160=args.require_160)
    _check_model(results, args.model_dir, require_model=args.require_model)
    _check_plugin_dir(results, args.plugin_dir)
    _check_writability(results, args.target)
    _check_disk(results, args.plugin_dir)

    failed = [r for r in results if r.status == "FAIL"]
    warned = [r for r in results if r.status == "WARN"]
    status = "FAIL" if failed else ("WARN" if warned else "PASS")
    exit_code = 1 if failed or (args.strict and warned) else 0

    if args.json:
        print(
            json.dumps(
                {
                    "status": status,
                    "exit_code": exit_code,
                    "platform": {
                        "system": platform.system(),
                        "release": platform.release(),
                        "machine": platform.machine(),
                        "arch": ARCH_LABEL.get(ARCH_ALIASES.get(platform.machine().lower(), "unknown"), "unknown"),
                        "wsl": "microsoft" in platform.release().lower() or "microsoft" in platform.version().lower(),
                    },
                    "python": platform.python_version(),
                    "checks": [r.as_dict() for r in results],
                },
                indent=2,
            )
        )
    else:
        print(f"Memory Center environment check: {status}")
        print(f"Platform: {platform.system()} {platform.release()} ({platform.machine()})"
              + (" [WSL]" if "microsoft" in platform.release().lower() or "microsoft" in platform.version().lower() else ""))
        print(f"Python: {platform.python_version()} at {sys.executable}")
        print("")
        for result in results:
            print(f"[{result.status:<4}] {result.name}: {result.detail}")
        print("")
        print(f"Summary: {len(results)} checks, {len(failed)} failed, {len(warned)} warnings")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())