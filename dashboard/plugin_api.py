"""Memory Center dashboard API.

Read-only by default: it lists notes, reads the ledger and state.db in read-only
mode, and runs lexical vault search. It never writes memories, the ledger or
the database. Long-running work stays in the Batch scripts.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query

_PLUGIN_PARENT = str(Path(__file__).resolve().parents[1])
if _PLUGIN_PARENT not in sys.path:
    sys.path.insert(0, _PLUGIN_PARENT)

from memory_center import projects as pt  # noqa: E402
from memory_center import retriever  # noqa: E402
from memory_center import tools  # noqa: E402
from memory_center import vault  # noqa: E402
from memory_center.config import Config, load_config  # noqa: E402
from memory_center.redaction import scrub  # noqa: E402

router = APIRouter()

ROOT = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()
STATE_DB_FALLBACK = ROOT / "state.db"


def _ledger_path() -> Path:
    return Path(_cfg().ledger_path).expanduser()


def _state_path() -> Path:
    cfg = _cfg()
    raw = getattr(cfg, "state_db", "") or ""
    return Path(raw).expanduser() if raw else STATE_DB_FALLBACK


def _vault_root() -> Path:
    """Vault from memory_center config (env/config overrides supported)."""
    try:
        return Path(_cfg().vault_root).expanduser()
    except Exception:
        return Path("~/AI/Obsidian").expanduser()


def _host_enabled() -> list[str] | None:
    """Plugin enable list from the Hermes config, without requiring PyYAML.

    The dashboard process runs with an isolated interpreter that may not have
    every optional dependency installed; the plugin API must mount even when
    PyYAML is absent. Hermes' own config loader is used instead.
    """
    try:
        from hermes_cli.config import cfg_get, load_config_readonly

        host_cfg = load_config_readonly() or {}
        host_plugins = cfg_get(host_cfg, "plugins", default={}) or {}
        enabled = host_plugins.get("enabled") or []
        return enabled if isinstance(enabled, list) else []
    except Exception:
        return None


def _plugin_settings() -> dict[str, Any]:
    """Read the Memory Center block from the host Hermes config.

    The dashboard must honor the same settings as the tools, including custom
    vault/runtime paths. When the host config is unavailable (standalone test),
    fall back to defaults and the MEMORY_CENTER_* environment overrides.
    """
    try:
        from hermes_cli.config import cfg_get, load_config_readonly

        host_cfg = load_config_readonly() or {}
        settings = cfg_get(
            host_cfg, "plugins", "entries", "memory_center", "settings"
        )
        return settings if isinstance(settings, dict) else {}
    except Exception:
        return {}


def _cfg() -> Config:
    try:
        cfg = load_config(_plugin_settings())
    except Exception:
        cfg = Config()
    # The plugin host owns enable/disable. The dashboard API loads its own
    # defaults, so mirror the Hermes plugin enable list here; otherwise the
    # UI reports the Memory Center as disabled even when it is active.
    host_enabled = _host_enabled()
    if host_enabled is None:
        # A mounted plugin API is only served for an enabled plugin, so the
        # config read failing must not hide an active Memory Center tab.
        cfg.enabled = True
    elif "memory_center" in host_enabled:
        cfg.enabled = True
    return cfg


def _ro(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _one(con: sqlite3.Connection, sql: str, params: tuple = ()) -> tuple | None:
    try:
        return con.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None


def _memory_notes(limit: int) -> list[dict[str, Any]]:
    cfg = _cfg()
    root = Path(cfg.memory_root())
    if not root.is_dir():
        return []
    notes = []
    for note in vault.iter_notes(str(root)):
        notes.append(
            {
                "id": note.memory_id,
                "path": note.path,
                "type": note.type,
                "title": scrub(note.title),
                "status": note.status,
                "trust": note.trust,
                "bytes": len(note.body.encode("utf-8")),
                "content_hash": note.content_hash[:16],
            }
        )
    notes.sort(key=lambda n: n["path"])
    return notes[:limit]


def _ledger_counts() -> dict[str, Any]:
    con = _ro(_ledger_path())
    if con is None:
        return {"present": False}
    try:
        counts = {}
        for name in ("sources", "versions", "events", "jobs", "quarantine"):
            row = _one(con, f"SELECT COUNT(*) FROM {name}")
            counts[name] = row[0] if row else 0
        return {"present": True, **counts}
    finally:
        con.close()


def _state_counts() -> dict[str, Any]:
    con = _ro(_state_path())
    if con is None:
        return {"present": False}
    try:
        return {
            "present": True,
            "sessions": (_one(con, "SELECT COUNT(*) FROM sessions") or (0,))[0],
            "messages": (_one(con, "SELECT COUNT(*) FROM messages") or (0,))[0],
        }
    finally:
        con.close()


def _rag_counts() -> dict[str, Any]:
    cfg = _cfg()
    con = _ro(Path(cfg.local_rag_db))
    if con is None:
        return {"present": False}
    try:
        counts = {}
        for ns in ("vault", "default:local"):
            row = _one(con, "SELECT COUNT(*) FROM memories WHERE namespace = ?", (ns,))
            counts[ns] = row[0] if row else 0
        counts["present"] = True
        return counts
    finally:
        con.close()


def _health() -> dict[str, Any]:
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
    mem: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            if key in ("MemTotal", "MemAvailable"):
                mem[key] = int(value.split()[0])
    except OSError:
        pass
    disk = None
    try:
        usage = shutil.disk_usage(str(ROOT))
        disk = {"total_gb": round(usage.total / 1e9, 1),
                "free_gb": round(usage.free / 1e9, 1),
                "used_pct": round((1 - usage.free / usage.total) * 100, 1)}
    except OSError:
        pass
    return {
        "load": [round(load[0], 2), round(load[1], 2), round(load[2], 2)],
        "memory_kb": mem,
        "disk": disk,
        "checks": {
            "vault": _vault_root().is_dir(),
            "state_db": _state_path().exists(),
            "ledger": _ledger_path().exists(),
            "plugin_files": (Path(__file__).resolve().parents[1] / "plugin.yaml").exists(),
        },
    }


@router.get("/overview")
def overview() -> dict[str, Any]:
    return {
        "ok": True,
        "plugin_enabled": _cfg().enabled,
        "api_marker": "mc-2026-12-12-unified-v1",
        "config_yaml": str(ROOT / "config.yaml"),
        "host_enabled": _host_enabled(),
        "cfg_enabled": _cfg().enabled,
        "memory_notes": len(_memory_notes(100000)),
        "ledger": _ledger_counts(),
        "state_db": _state_counts(),
        "rag": _rag_counts(),
        "health": _health(),
    }


@router.get("/memories")
def memories(limit: int = Query(200, ge=1, le=1000)) -> dict[str, Any]:
    return {"ok": True, "notes": _memory_notes(limit)}


@router.get("/search")
def search(
    q: str = Query("", min_length=1),
    limit: int = Query(10, ge=1, le=50),
    include_archives: bool = Query(False),
    include_proposed: bool = Query(False),
) -> dict[str, Any]:
    if not q.strip():
        return {"ok": False, "error": "query is required", "result": None}
    cfg = _cfg()
    try:
        result = retriever.retrieve(
            cfg,
            q,
            limit=limit,
            include_archives=include_archives,
            include_proposed=include_proposed,
        )
    except Exception as exc:  # noqa: BLE001 - dashboard must return a usable error
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "result": None}
    return {"ok": True, "query": q, "result": result}


@router.get("/history/search")
def history_search(
    q: str = Query("", min_length=1),
    limit: int = Query(20, ge=1, le=100),
    include_transcripts: bool = Query(True),
) -> dict[str, Any]:
    if not q.strip():
        return {"ok": False, "error": "query is required", "result": None}
    try:
        result = tools.history_search(
            _cfg(),
            q,
            limit=limit,
            include_transcripts=include_transcripts,
        )
    except Exception as exc:  # noqa: BLE001 - dashboard must return a usable error
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "result": None}
    return {"ok": True, "query": q, "result": result}


@router.get("/history")
def history(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    con = _ro(_state_path())
    if con is None:
        return {"ok": False, "error": "state.db not found", "sessions": []}
    try:
        rows = con.execute(
            """
            SELECT id, source, title, started_at, message_count, archived
            FROM sessions ORDER BY last_activity_at DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc), "sessions": []}
    finally:
        con.close()
    return {
        "ok": True,
        "sessions": [
            {
                "id": r[0],
                "source": r[1],
                "title": r[2],
                "started_at": r[3],
                "message_count": r[4],
                "archived": bool(r[5]),
            }
            for r in rows
        ],
    }


@router.get("/activity")
def activity(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    con = _ro(_ledger_path())
    if con is None:
        return {"ok": True, "present": False, "events": [],
                "status": "no ledger yet; it is created on first use"}
    try:
        rows = con.execute(
            """
            SELECT id, ts, action, actor, memory_id, project, status, detail
            FROM events ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        return {"ok": False, "error": str(exc), "events": []}
    finally:
        con.close()
    return {
        "ok": True,
        "present": True,
        "events": [
            {
                "id": r[0],
                "ts": r[1],
                "action": r[2],
                "actor": r[3],
                "memory_id": r[4],
                "project": r[5],
                "status": r[6],
                "detail": r[7],
            }
            for r in rows
        ],
    }


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, **_health()}


@router.get("/projects")
def projects() -> dict[str, Any]:
    try:
        result = pt.list_projects(_cfg().projects_db)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "projects": []}
    projects = result.get("projects") or []
    return {
        "ok": True,
        "count": len(projects),
        "projects": projects,
        "status": "Live project/task tracking (Batch F)." if projects else "No projects yet.",
    }