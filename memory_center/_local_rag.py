"""Scoped loader for the ``local_rag`` plugin used by the memory indexer.

The plugin is a normal Hermes directory plugin.  Hermes loads it as
``hermes_plugins.local_rag`` with the plugin directory on the package ``__path__``,
so its relative imports resolve without putting the plugin root on ``sys.path``.

Memory Center is a library consumer inside the Hermes process, not the plugin
host, so it cannot rely on ``import local_rag``.  This adapter asks Hermes'
manifest discovery for the winning plugin and loads that exact directory under
the same ``hermes_plugins.local_rag`` namespace.  A ``local_rag.previous``
backup is deliberately not selected: it is a copy of an older release, not a
separate plugin, and Hermes' last-manifest-wins rule would otherwise pick it
over the current plugin.

The loaded package is cached in ``sys.modules`` exactly like a plugin import, so
repeated calls do not execute the package twice or load a second embedding
model.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import types
from pathlib import Path
from typing import Any

_PLUGIN_NAME = "local_rag"
_SCOPED_NAME = f"hermes_plugins.{_PLUGIN_NAME}"
_NAMESPACE = "hermes_plugins"


def _scoped_modules() -> list[str]:
    return [name for name in list(sys.modules) if name == _SCOPED_NAME or name.startswith(_SCOPED_NAME + ".")]


def _evict_scoped() -> None:
    for name in _scoped_modules():
        del sys.modules[name]


def _manifest_path(manifest: Any) -> Path:
    return Path(manifest.path).expanduser().resolve()


def _env_manifest() -> Any | None:
    """Explicit override: a directory containing plugin.yaml and __init__.py."""
    raw = os.environ.get("MEMORY_CENTER_LOCAL_RAG_PLUGIN")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if (path / "plugin.yaml").is_file():
        return types.SimpleNamespace(path=str(path))
    return None


def _local_rag_manifest() -> Any | None:
    """Return the winning non-backup local_rag manifest, if discoverable."""
    env_manifest = _env_manifest()
    if env_manifest is not None:
        return env_manifest
    try:
        from hermes_cli.plugins_discovery import collect_directory_manifests, resolve_manifest_winners
        from hermes_cli.plugins_manifest import manifest_key
    except Exception:  # noqa: BLE001 - a clear import error is better than a hidden fallback
        return None

    candidates = [m for m in collect_directory_manifests() if manifest_key(m) == _PLUGIN_NAME]
    if not candidates:
        return None

    # Ignore explicit ".previous" backup directories.  They carry the same
    # manifest key as the live plugin, so the generic last-wins resolver can
    # select the backup instead of the release that is actually installed.
    live = [m for m in candidates if ".previous" not in _manifest_path(m).name.lower()]
    pool = live or candidates
    winners = resolve_manifest_winners(pool)
    for key, manifest in winners.items():
        if manifest_key(manifest) == _PLUGIN_NAME:
            return manifest
    return None


def _load_manifest(manifest: Any) -> types.ModuleType:
    plugin_dir = _manifest_path(manifest)
    init = plugin_dir / "__init__.py"
    if not init.is_file():
        raise ImportError(f"local_rag plugin manifest {manifest.path} has no __init__.py")

    _evict_scoped()
    if _NAMESPACE not in sys.modules:
        namespace = types.ModuleType(_NAMESPACE)
        namespace.__path__ = []
        namespace.__package__ = _NAMESPACE
        sys.modules[_NAMESPACE] = namespace

    spec = importlib.util.spec_from_file_location(
        _SCOPED_NAME,
        init,
        submodule_search_locations=[str(plugin_dir)],
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"cannot create a module spec for {init}")

    module = importlib.util.module_from_spec(spec)
    module.__package__ = _SCOPED_NAME
    module.__path__ = [str(plugin_dir)]
    sys.modules[_SCOPED_NAME] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        _evict_scoped()
        raise
    return module


def package() -> types.ModuleType:
    """Load and return the local_rag package under its Hermes plugin name."""
    manifest = _local_rag_manifest()
    if manifest is not None:
        plugin_dir = _manifest_path(manifest)
        current = sys.modules.get(_SCOPED_NAME)
        current_path = Path(getattr(current, "__file__", "")).resolve().parent if current else None
        if current is not None and current_path == plugin_dir:
            return current
        return _load_manifest(manifest)

    # No manifest (for example a pip-installed copy outside Hermes' plugin dirs).
    # Reuse an already imported top-level module if one exists.
    existing = sys.modules.get(_PLUGIN_NAME)
    if existing is not None:
        return existing
    try:
        return importlib.import_module(_PLUGIN_NAME)
    except ImportError as exc:
        raise ImportError(
            "local_rag is not installed or not discoverable as a Hermes plugin. "
            "Set MEMORY_CENTER_LOCAL_RAG_PLUGIN to a plugin directory containing "
            "plugin.yaml and __init__.py."
        ) from exc


def submodule(name: str) -> types.ModuleType:
    """Import ``local_rag.<name>`` from the scoped plugin package."""
    pkg = package()
    try:
        return importlib.import_module(f"{pkg.__name__}.{name}")
    except ImportError as exc:
        raise ImportError(f"local_rag.{name} is unavailable: {exc}") from exc


def classes() -> tuple[type, type, type]:
    """Return (MemoryStore, LiteRTEmbeddingGemma, LocalRagService)."""
    return (
        submodule("store").MemoryStore,
        submodule("embedder").LiteRTEmbeddingGemma,
        submodule("service").LocalRagService,
    )


def store_class() -> type:
    """Return the local_rag MemoryStore class."""
    return submodule("store").MemoryStore