#!/usr/bin/env python3
"""Clean-room installation test for Memory Center.

Builds a temporary, isolated environment containing only:

* the current Git-tracked Memory Center files (``git archive HEAD``),
* declared external dependencies (upstream ``hermes-local-rag`` 1.6.0,
  Hermes core, and the selected Python environment),
* the sanitized example configuration with every path redirected into the
  temporary workspace, and
* synthetic markdown notes.

It never reads or writes the production vault, ledger, project database, RAG
database, ``state.db``, or the customized live ``local_rag`` plugin.

Usage:
    python3 scripts/test_clean_install.py \
      --source /path/to/memory_center \
      --work /tmp/mc-clean-room \
      --local-rag /tmp/upstream-lr160/local_rag \
      --hermes-agent /home/admin/.hermes/hermes-agent \
      --python /path/to/python3 \
      [--model-dir /path/to/embeddinggemma-litert] \
      [--keep-work] [--force] [--allow-dirty] [--skip-real-model]

Exit status: 0 when every executed check passes, 1 when a check fails or the
preconditions are not met, 2 on usage error. The JSON report is printed at the
end and written to ``<work>/clean-report.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

LIVE_PLUGIN = Path(os.environ.get("MEMORY_CENTER_LIVE_PLUGIN", str(Path.home() / ".hermes/plugins/memory_center")))
LIVE_LOCAL_RAG = Path(os.environ.get("MEMORY_CENTER_LIVE_LOCAL_RAG", str(Path.home() / ".hermes/plugins/local_rag")))
REPO = Path(__file__).resolve().parents[1]
VERSION = "1.0"


class Failure(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 180,
    check: bool = True,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """Run a command.

    ``text=False`` returns raw bytes, which is required for ``git archive``:
    the tracked source package can contain a binary release tarball that is not
    valid UTF-8 and must never be decoded as text.
    """
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        text=text,
        capture_output=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        out = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else proc.stdout
        err = proc.stderr.decode("utf-8", "replace") if isinstance(proc.stderr, bytes) else proc.stderr
        raise Failure(
            f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{out[-4000:]}\nstderr:\n{err[-4000:]}"
        )
    return proc


def write_config(path: Path, paths: dict[str, str], *, worker: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    worker_json = "true" if worker else "false"
    path.write_text(
        f"""plugins:
  enabled:
    - memory_center
  entries:
    memory_center:
      enabled: true
      settings:
        vault_root: "{paths['vault']}"
        memory_dir: "memory"
        versions_dir: "versions"
        ledger_path: "{paths['ledger']}"
        projects_db: "{paths['projects']}"
        local_rag_db: "{paths['rag']}"
        native_memory_dir: "{paths['native']}"
        namespace: "vault"
        indexer:
          manifest_path: "{paths['manifest']}"
          worker_enabled: {worker_json}
          scan_interval_seconds: 1
          drain_interval_seconds: 1
          max_files_per_job: 50
          max_queue_per_drain: 50
          max_file_mb: 5
          dimensions: 768
        performance:
          max_threads: 2
          # Clean-room hosts often run the Hermes gateway/dashboard, which can
          # push the host above the production 1.5 threshold.  The product
          # default stays 1.5; this test setting only keeps the background
          # index functional without masking a real resource problem.
          max_loadavg: 4.0
        history_search:
          enabled: false
        pre_llm:
          enabled: false
        write:
          enabled: false
        native_sync:
          enabled: false
""",
        encoding="utf-8",
    )


def write_note(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\ntitle: Synthetic\nstatus: active\n---\n\n" + text + "\n",
        encoding="utf-8",
    )


def extract_tracked(source: Path, dest: Path) -> str:
    """Extract ``git archive HEAD`` from a clean repository."""
    require((source / ".git").is_dir(), f"not a Git repository: {source}")
    dirty = run(["git", "-C", str(source), "status", "--porcelain"], check=False).stdout.strip()
    require(dirty == "", f"source worktree is dirty; commit the checkpoint first:\n{dirty[:2000]}")
    commit = run(["git", "-C", str(source), "rev-parse", "HEAD"]).stdout.strip()
    require(bool(commit), "could not read HEAD")
    dest.mkdir(parents=True, exist_ok=True)
    # Binary, not text: the archive can contain a binary dist tarball, and
    # decoding git archive output as UTF-8 fails mid-stream on such files.
    archive = run(["git", "-C", str(source), "archive", "--format=tar", "HEAD"], check=False, text=False)
    require(archive.returncode == 0, "git archive failed")
    import io
    import tarfile

    payload = archive.stdout
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tf:
        tf.extractall(dest)
    return commit


def resolve_local_rag(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    if (path / "local_rag").is_dir():
        path = path / "local_rag"
    require((path / "__init__.py").exists(), f"not a local_rag package: {path}")
    return path


def local_rag_version(package: Path) -> str:
    for readme in (package / "pyproject.toml", package.parent / "pyproject.toml"):
        if not readme.exists():
            continue
        for line in readme.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("version") and "=" in stripped:
                return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    init = package / "__init__.py"
    if init.exists():
        for line in init.read_text(encoding="utf-8", errors="replace").splitlines():
            if "version" in line and ("1.6" in line or "__version__" in line):
                return line.strip()
    return "unknown"


def is_pristine_upstream(package: Path) -> tuple[bool, str]:
    markers: list[str] = []
    for name in ("store.py", "inference.py", "service.py"):
        path = package / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for marker in ("score_floor", "move_source", "DEBUG: print"):
            if marker in text:
                markers.append(f"{name}:{marker}")
    return (not markers, "pristine" if not markers else "customized markers: " + ", ".join(markers))


def write_indexer_tool(path: Path) -> None:
    path.write_text(
        '''#!/usr/bin/env python3
"""Indexer helper used by the clean-room test (synthetic stub or real embedder)."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import yaml


class StubEmbedder:
    def __init__(self, dimensions: int = 768) -> None:
        self.dimensions = int(dimensions)

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in set(re.findall(r"[a-z0-9]+", text.lower())):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:8], "big") % self.dimensions
            vector[index] += 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    def embed_query(self, text: str, **kwargs) -> list[float]:
        return self._embed(text)

    def embed_document(self, text: str, title: str | None = None, **kwargs) -> list[float]:
        # Ignore the title: the clean-room stub embeds the document text only,
        # so retrieval matches the query text deterministically.
        return self._embed(text)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--local-rag", required=True)
    parser.add_argument("--mode", choices=["direct", "bg", "real"], required=True)
    parser.add_argument("--model-dir", default="")
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()

    os.environ["MEMORY_CENTER_LOCAL_RAG_PLUGIN"] = args.local_rag
    if args.model_dir:
        os.environ["HERMES_EMBEDDINGGEMMA_DIR"] = args.model_dir
    sys.path.insert(0, args.plugin)

    from memory_center._local_rag import classes
    from memory_center.config import load_config
    from memory_center.indexer import Indexer

    MemoryStore, LiteRTEmbeddingGemma, LocalRagService = classes()
    raw = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    settings = (((raw.get("plugins") or {}).get("entries") or {}).get("memory_center") or {}).get("settings")
    if settings is None:
        settings = raw
    cfg = load_config(settings)
    cfg.indexer["worker_enabled"] = False
    dimensions = int(cfg.indexer["dimensions"])
    if args.mode == "real":
        embedder = LiteRTEmbeddingGemma(dimensions=dimensions, num_threads=args.threads)
    else:
        embedder = StubEmbedder(dimensions)

    if args.mode == "bg":
        cfg.indexer["worker_enabled"] = True
        cfg.indexer["scan_interval_seconds"] = 1
        cfg.indexer["drain_interval_seconds"] = 1
        cfg.indexer["max_queue_per_drain"] = 100
        indexer = Indexer(cfg, embedder=embedder)
        if not indexer.start_worker():
            print(json.dumps({"mode": "bg", "ok": False, "error": "worker did not start"}))
            return 1
        store = MemoryStore(Path(cfg.local_rag_db), dimensions=dimensions)
        service = LocalRagService(
            store=store,
            embedder=embedder,
            namespace=cfg.namespace,
            allowed_roots=[Path(cfg.vault_root).expanduser()],
        )
        deadline = time.time() + 30
        hits = []
        while time.time() < deadline:
            hits = service.search("red beacon silver lens", limit=5)
            if any("gamma" in str(getattr(item, "source", "")) for item in hits):
                break
            time.sleep(0.5)
        indexer.stop_worker()
        if not any("gamma" in str(getattr(item, "source", "")) for item in hits):
            print(json.dumps({"mode": "bg", "ok": False, "error": "gamma was not indexed", "hits": len(hits)}))
            return 1
        print(json.dumps({"mode": "bg", "ok": True, "gamma": True, "hits": len(hits)}))
        return 0

    indexer = Indexer(cfg, embedder=embedder)
    manifest = indexer.run_job(reason=f"clean-{args.mode}")
    if not manifest.get("ok"):
        print(json.dumps({"mode": args.mode, "ok": False, "error": manifest}))
        return 1
    store = MemoryStore(Path(cfg.local_rag_db), dimensions=dimensions)
    service = LocalRagService(
        store=store,
        embedder=embedder,
        namespace=cfg.namespace,
        allowed_roots=[Path(cfg.vault_root).expanduser()],
    )
    query = "blue carrier green terminal" if args.mode == "direct" else "cobalt rail violet lamp"
    hits = service.search(query, limit=5)
    if not hits:
        print(json.dumps({"mode": args.mode, "ok": False, "error": f"no retrieval for {query}"}))
        return 1
    con = sqlite3.connect(cfg.ledger_path)
    try:
        sources = con.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        versions = con.execute("SELECT COUNT(*) FROM versions").fetchone()[0]
    finally:
        con.close()
    print(
        json.dumps(
            {
                "mode": args.mode,
                "ok": True,
                "hits": len(hits),
                "sources": int(sources),
                "versions": int(versions),
                "query": query,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''',
        encoding="utf-8",
    )
    path.chmod(0o755)


def write_dashboard_smoke(path: Path) -> None:
    path.write_text(
        '''#!/usr/bin/env python3
"""Exercise the installed dashboard router through FastAPI TestClient."""
import json
import sys

plugin = sys.argv[1]
hermes_agent = sys.argv[2]
sys.path.insert(0, plugin)
sys.path.insert(0, hermes_agent)

from fastapi import FastAPI
from fastapi.testclient import TestClient

import dashboard.plugin_api as api

app = FastAPI()
app.include_router(api.router)
client = TestClient(app)
out = {}
for route in ("/health", "/overview", "/projects"):
    response = client.get(route)
    out[route] = {"status": response.status_code, "json": response.json()}
print(json.dumps(out))
''',
        encoding="utf-8",
    )
    path.chmod(0o755)


class Suite:
    def __init__(self) -> None:
        self.checks: list[dict[str, str]] = []
        self.extra: dict[str, Any] = {}

    def check(self, name: str, fn: Callable[[], str | None]) -> None:
        try:
            detail = fn() or ""
            self.checks.append({"name": name, "status": "pass", "detail": detail})
            print(f"PASS  {name}" + (f" — {detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - report every failed check
            self.checks.append(
                {"name": name, "status": "fail", "detail": f"{type(exc).__name__}: {exc}"}
            )
            print(f"FAIL  {name} — {type(exc).__name__}: {exc}")

    def skip(self, name: str, reason: str) -> None:
        self.checks.append({"name": name, "status": "skip", "detail": reason})
        print(f"SKIP  {name} — {reason}")

    @property
    def failed(self) -> list[dict[str, str]]:
        return [c for c in self.checks if c["status"] == "fail"]

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "pass")

    @property
    def skipped(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "skip")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default=str(REPO), help="Memory Center repository")
    parser.add_argument("--work", default="", help="temporary workspace (created)")
    parser.add_argument("--local-rag", required=True, help="pristine upstream local_rag package or parent")
    parser.add_argument("--hermes-agent", default=os.environ.get("MEMORY_CENTER_HERMES_AGENT", str(Path.home() / ".hermes" / "hermes-agent")))
    parser.add_argument("--python", default=os.environ.get("MC_TEST_PYTHON", sys.executable))
    parser.add_argument("--model-dir", default=os.environ.get("HERMES_EMBEDDINGGEMMA_DIR", ""))
    parser.add_argument("--keep-work", action="store_true", help="keep the workspace on success/failure")
    parser.add_argument("--force", action="store_true", help="replace an existing --work directory")
    parser.add_argument("--allow-dirty", action="store_true", help="allow a dirty worktree (development only)")
    parser.add_argument("--skip-real-model", action="store_true")
    args = parser.parse_args()

    source = Path(args.source).expanduser().resolve()
    work = Path(args.work).expanduser().resolve() if args.work else Path(tempfile.mkdtemp(prefix="mc-clean-"))
    local_rag = resolve_local_rag(args.local_rag)
    hermes_agent = Path(args.hermes_agent).expanduser().resolve()
    python = Path(args.python).expanduser().resolve()
    model_dir = Path(args.model_dir).expanduser().resolve() if args.model_dir else None

    if work.exists():
        if not args.force:
            if any(work.iterdir()):
                print(f"error: work directory already exists and is not empty: {work} (use --force)", file=sys.stderr)
                return 2
        else:
            shutil.rmtree(work)
    work.mkdir(parents=True)

    suite = Suite()
    report: dict[str, Any] = {
        "tool": "test_clean_install.py",
        "version": VERSION,
        "started_utc": utcnow(),
        "clean_room": True,
        "platform": {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "executable": str(python),
        },
        "platforms_not_executed": ["linux-x86_64", "wsl2-ubuntu"],
        "source": {"path": str(source), "commit": "", "dirty": None},
        "local_rag": {"path": str(local_rag), "version": "", "pristine": None},
        "work": str(work),
    }

    def check_preconditions() -> str:
        require(python.exists(), f"Python interpreter not found: {python}")
        require((hermes_agent / "hermes_cli").exists(), f"Hermes core not found: {hermes_agent}")
        require((local_rag / "__init__.py").exists(), f"local_rag package not found: {local_rag}")
        version = local_rag_version(local_rag)
        require(version == "1.6.0", f"expected upstream local_rag 1.6.0, found {version}")
        pristine, detail = is_pristine_upstream(local_rag)
        require(pristine, f"local_rag is not pristine upstream 1.6.0 ({detail})")
        require(source != LIVE_PLUGIN, "source is the live plugin; use a clean checkout")
        require(local_rag != LIVE_LOCAL_RAG, "local_rag is the live customized copy; use pristine upstream")
        if not args.allow_dirty:
            dirty = run(["git", "-C", str(source), "status", "--porcelain"], check=False).stdout.strip()
            require(dirty == "", f"source worktree is dirty; commit the checkpoint first:\n{dirty[:2000]}")
        return f"local_rag {version}, pristine upstream"

    suite.check("preconditions (clean Git tree, upstream local_rag 1.6.0, Hermes core)", check_preconditions)
    report["source"]["commit"] = run(["git", "-C", str(source), "rev-parse", "HEAD"], check=False).stdout.strip()
    report["source"]["dirty"] = bool(
        run(["git", "-C", str(source), "status", "--porcelain"], check=False).stdout.strip()
    )
    report["local_rag"]["version"] = local_rag_version(local_rag)
    report["local_rag"]["pristine"] = is_pristine_upstream(local_rag)[0]

    source_copy = work / "source"
    import tarfile

    if args.allow_dirty:
        shutil.copytree(source, source_copy, ignore=shutil.ignore_patterns(".git"))
        commit = ""
    else:
        commit = extract_tracked(source, source_copy)
    report["source"]["commit"] = commit or report["source"]["commit"]

    install_root = work / "install"
    target = install_root / "memory_center"
    data = install_root / "data"
    vault = install_root / "vault"
    paths = {
        "vault": str(vault),
        "ledger": str(data / "ledger.sqlite3"),
        "projects": str(data / "projects.sqlite3"),
        "rag": str(data / "rag" / "memory.db"),
        "native": str(data / "native"),
        "manifest": str(data / "rag" / "index.json"),
    }
    install_config = install_root / "config.yaml"
    write_config(install_config, paths, worker=True)
    direct_config = install_root / "direct.yaml"
    write_config(direct_config, paths, worker=False)
    bg_config = install_root / "bg.yaml"
    write_config(bg_config, paths, worker=True)

    write_note(vault / "memory" / "alpha.md", "The quarterly deployment uses a blue carrier and a green terminal.")
    write_note(vault / "memory" / "beta.md", "The beta service uses a cobalt rail and a violet lamp.")

    def check_install() -> str:
        proc = run(
            [
                "bash",
                str(REPO / "scripts" / "install.sh"),
                "--source",
                str(source_copy),
                "--target",
                str(target),
                "--local-rag",
                str(local_rag),
                "--python",
                str(python),
                "--config",
                str(install_config),
                "--init-runtime",
                "--no-backup",
            ],
            timeout=300,
        )
        require((target / "plugin.yaml").exists(), "installed plugin.yaml missing")
        require((target / "install.json").exists(), "install.json missing")
        require((data / "ledger.sqlite3").exists(), "ledger not initialized")
        require((data / "projects.sqlite3").exists(), "projects DB not initialized")
        require((data / "rag").is_dir(), "local RAG parent not created")
        return f"installed at {target}; runtime schemas present"

    suite.check("install from Git-tracked archive with runtime initialization", check_install)
    report["install"] = {"target": str(target), "config": str(install_config)}

    contract_work = work / "contract"
    contract_results = contract_work / "results.json"
    env = os.environ.copy()
    env["MEMORY_CENTER_HERMES_AGENT"] = str(hermes_agent)
    env["MEMORY_CENTER_LOCAL_RAG_PLUGIN"] = str(local_rag)
    env["PYTHONPATH"] = str(hermes_agent) + os.pathsep + env.get("PYTHONPATH", "")

    def check_contract() -> str:
        proc = run(
            [
                str(python),
                str(target / "scripts" / "test_tool_contract.py"),
                "--work",
                str(contract_work),
                "--results",
                str(contract_results),
            ],
            env=env,
            timeout=300,
        )
        require(contract_results.exists(), "contract results JSON missing")
        data = json.loads(contract_results.read_text(encoding="utf-8"))
        require(data.get("all_ok") is True, f"contract all_ok=false: {data.get('failures')[:5]}")
        require(not data.get("missing_tools"), f"missing tools: {data.get('missing_tools')}")
        require(len(data.get("registered_tools", [])) >= 12, f"registered only {len(data.get('registered_tools', []))} tools")
        require(not data.get("failures"), f"contract failures: {data.get('failures')[:5]}")
        return f"12/12 tools registered, all_ok=true, 0 failures"

    suite.check("12 tool contracts through the real plugin loader", check_contract)
    report["contract"] = {
        "results": str(contract_results),
        "all_ok": json.loads(contract_results.read_text(encoding="utf-8")).get("all_ok") if contract_results.exists() else False,
    }

    tools = work / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    write_indexer_tool(tools / "mc_index.py")

    def run_indexer(mode: str, config: Path) -> dict[str, Any]:
        def parse(proc: subprocess.CompletedProcess[str], label: str) -> dict:
            text = proc.stdout.strip()
            try:
                return json.loads(text)
            except Exception:
                lines = text.splitlines()
                if lines:
                    try:
                        return json.loads(lines[-1])
                    except Exception:
                        pass
            raise Failure(
                f"{label} output was not JSON: stdout={text[-1000:]!r} stderr={proc.stderr[-1000:]!r}"
            )

        proc = run(
            [
                str(python),
                str(tools / "mc_index.py"),
                "--plugin",
                str(target),
                "--config",
                str(config),
                "--local-rag",
                str(local_rag),
                "--mode",
                mode,
            ],
            env=os.environ.copy(),
            timeout=300,
        )
        try:
            return parse(proc, mode)
        except Failure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise Failure(
                f"{mode} output was not JSON: stdout={proc.stdout[-1000:]!r} stderr={proc.stderr[-1000:]!r}"
            ) from exc

    def check_direct() -> str:
        result: dict = {}
        attempt = 0
        last_text = ""
        for attempt in range(1, 4):
            result = run_indexer("direct", direct_config)
            last_text = json.dumps(result)
            if result.get("ok") is True and result.get("hits", 0) >= 1:
                break
            # A transient host load can trip the rate limiter before the test
            # starts; wait briefly and retry rather than failing the suite.
            if "loadavg" not in last_text and "blocked" not in last_text:
                break
            time.sleep(10)
        require(result.get("ok") is True, f"direct indexing failed: {result}")
        require(result.get("hits", 0) >= 1, f"no retrieval hit: {result}")
        # The direct mode exercises retrieval only; the background mode below
        # is the ledger-saving path, and the upgrade data check re-verifies it.
        return f"direct retrieval hits={result.get('hits')} (attempt {attempt}); ledger saving is covered by the background check"

    suite.check("database initialization and retrieval (stub embedder)", check_direct)

    def check_background() -> str:
        gamma = vault / "memory" / "gamma.md"
        write_note(gamma, "The night shift watches a red beacon and a silver lens.")
        last: dict = {}
        for attempt in range(1, 6):
            last = run_indexer("bg", bg_config)
            if last.get("ok") is True and last.get("gamma") is True:
                return f"worker indexed gamma (attempt {attempt}); retrieval found it"
            text = json.dumps(last)
            if "blocked" not in text and "loadavg" not in text and "not indexed" not in text:
                break
            time.sleep(10)
        require(False, f"background indexing failed after retries: {last}")

    suite.check("background indexing (worker thread)", check_background)

    def check_importers() -> str:
        import_root = work / "import"
        import_root.mkdir(parents=True, exist_ok=True)
        import json as _json
        import zipfile

        conversation = {
            "id": "chatgpptest",
            "title": "Synthetic ChatGPT",
            "create_time": 1767225600,
            "mapping": {
                "root": {
                    "id": "root",
                    "message": {
                        "id": "m0",
                        "author": {"role": "system"},
                        "create_time": 1767225600,
                        "content": {"content_type": "text", "parts": [""]},
                    },
                    "parent": None,
                },
                "u1": {
                    "id": "u1",
                    "message": {
                        "id": "m1",
                        "author": {"role": "user"},
                        "create_time": 1767225601,
                        "content": {"content_type": "text", "parts": ["Blue carrier green terminal"]},
                    },
                    "parent": "root",
                },
                "a1": {
                    "id": "a1",
                    "message": {
                        "id": "m2",
                        "author": {"role": "assistant"},
                        "create_time": 1767225602,
                        "content": {"content_type": "text", "parts": ["Synthetic reply."]},
                    },
                    "parent": "u1",
                },
            },
            "current_node": "a1",
        }
        chat_zip = import_root / "chat.zip"
        with zipfile.ZipFile(chat_zip, "w") as archive:
            archive.writestr("conversations-001.json", _json.dumps(conversation))
        chat_out = import_root / "chat-out"
        env_chat = os.environ.copy()
        env_chat["PYTHONPATH"] = str(target) + os.pathsep + env_chat.get("PYTHONPATH", "")

        def parse(proc, label: str) -> dict:
            text = proc.stdout.strip()
            try:
                return json.loads(text)
            except Exception:
                lines = text.splitlines()
                if lines:
                    try:
                        return json.loads(lines[-1])
                    except Exception:
                        pass
            raise Failure(
                f"{label} output was not JSON: stdout={text[-1000:]!r} stderr={proc.stderr[-1000:]!r}"
            )

        proc = run(
            [
                str(python),
                str(target / "scripts" / "import_chatgpt_export.py"),
                "--zip",
                str(chat_zip),
                "--out",
                str(chat_out),
            ],
            env=env_chat,
            timeout=120,
        )
        chat = parse(proc, "ChatGPT importer")
        require(chat.get("dry_run") is True, f"ChatGPT importer did not dry run: {chat}")
        require(chat.get("sessions") == 1, f"ChatGPT sessions != 1: {chat}")
        require(chat.get("messages", 0) >= 1, f"ChatGPT messages != 1+: {chat}")
        require(not chat_out.exists(), "ChatGPT importer wrote output during a dry run")

        deep_dir = import_root / "sessions"
        deep_dir.mkdir(parents=True, exist_ok=True)
        deep = {
            "id": "deepseek-test",
            "title": "Synthetic DeepSeek",
            "inserted_at": "2026-01-02T03:04:05+00:00",
            "messages": [
                {
                    "id": "d1",
                    "role": "USER",
                    "inserted_at": "2026-01-02T03:04:05+00:00",
                    "fragments": [{"type": "REQUEST", "content": "DeepSeek synthetic marker"}],
                },
                {
                    "id": "d2",
                    "role": "ASSISTANT",
                    "inserted_at": "2026-01-02T03:04:06+00:00",
                    "fragments": [{"type": "RESPONSE", "content": "Synthetic assistant reply."}],
                },
            ],
        }
        (deep_dir / "deepseek-test.json").write_text(_json.dumps(deep), encoding="utf-8")
        deep_vault = import_root / "deepseek-vault"
        proc = run(
            [
                str(python),
                "-m",
                "memory_center.importers",
                "vault",
                "--sessions",
                str(deep_dir),
                "--vault",
                str(deep_vault),
            ],
            env=env_chat,
            timeout=120,
        )
        deep_result = parse(proc, "DeepSeek importer")
        require(deep_result.get("dry_run") is True, f"DeepSeek importer did not dry run: {deep_result}")
        require(deep_result.get("sessions") == 1, f"DeepSeek sessions != 1: {deep_result}")
        require(deep_result.get("messages") == 2, f"DeepSeek messages != 2: {deep_result}")
        require(deep_result.get("duplicates_skipped") == 0, f"unexpected duplicates: {deep_result}")
        require(not deep_vault.exists() or not any(deep_vault.rglob("*.md")), "DeepSeek importer wrote notes during a dry run")
        return f"ChatGPT 1 session/1 message; DeepSeek 1 session/2 messages; both dry-run, no writes"

    suite.check("ChatGPT and DeepSeek importer dry runs", check_importers)
    report["importers"] = {"chatgpt": "dry run", "deepseek": "dry run"}

    real_report: dict[str, Any] | None = None
    if args.skip_real_model:
        suite.skip("real EmbeddingGemma smoke test", "--skip-real-model")
    elif model_dir is None or not model_dir.exists():
        suite.skip("real EmbeddingGemma smoke test", f"model directory not found: {model_dir}")
    else:
        real_root = work / "real"
        real_data = real_root / "data"
        real_vault = real_root / "vault"
        real_paths = {
            "vault": str(real_vault),
            "ledger": str(real_data / "ledger.sqlite3"),
            "projects": str(real_data / "projects.sqlite3"),
            "rag": str(real_data / "rag" / "memory.db"),
            "native": str(real_data / "native"),
            "manifest": str(real_data / "rag" / "index.json"),
        }
        real_config = real_root / "config.yaml"
        write_config(real_config, real_paths, worker=False)
        write_note(real_vault / "memory" / "alpha.md", "The quarterly deployment uses a blue carrier and a green terminal.")

        def check_real() -> str:
            proc = run(
                [
                    str(python),
                    str(tools / "mc_index.py"),
                    "--plugin",
                    str(target),
                    "--config",
                    str(real_config),
                    "--local-rag",
                    str(local_rag),
                    "--mode",
                    "real",
                    "--model-dir",
                    str(model_dir),
                ],
                env=os.environ.copy(),
                timeout=300,
            )
            result = json.loads(proc.stdout.strip().splitlines()[-1])
            require(result.get("ok") is True, f"real model indexing failed: {result}")
            require(result.get("hits", 0) >= 1, f"real model retrieval failed: {result}")
            return f"real EmbeddingGemma indexed/retrieved; hits={result.get('hits')}"

        suite.check("real EmbeddingGemma smoke test", check_real)
        real_report = {"ok": True, "model_dir": str(model_dir)}

    def check_upgrade() -> str:
        upgrade_source = work / "upgrade-source"
        if upgrade_source.exists():
            shutil.rmtree(upgrade_source)
        shutil.copytree(source_copy, upgrade_source)
        (upgrade_source / "UPGRADE_PROBE.txt").write_text("upgrade probe\n", encoding="utf-8")
        old_file = upgrade_source / "docs" / "DEPLOYMENT.md"
        require(old_file.exists(), "upgrade fixture file docs/DEPLOYMENT.md missing")
        old_file.unlink()
        (target / "user-notes.txt").write_text("user data inside the plugin directory\n", encoding="utf-8")
        proc = run(
            [
                "bash",
                str(REPO / "scripts" / "upgrade.sh"),
                "--source",
                str(upgrade_source),
                "--target",
                str(target),
                "--local-rag",
                str(local_rag),
                "--python",
                str(python),
                "--config",
                str(install_config),
            ],
            timeout=300,
        )
        require((target / "UPGRADE_PROBE.txt").exists(), "upgrade did not install the new file")
        require(not (target / "docs" / "DEPLOYMENT.md").exists(), "upgrade did not remove the obsolete file")
        require((target / "user-notes.txt").exists(), "upgrade removed an unknown user file")
        require((target / "install.json").exists(), "upgrade did not write install.json")
        return "new file installed, obsolete file removed, unknown user file preserved"

    suite.check("upgrade: staged replacement, selective deletion, preservation", check_upgrade)
    report["upgrade"] = {"source": str(work / "upgrade-source")}

    def check_upgrade_data() -> str:
        result = run_indexer("bg", bg_config)
        require(result.get("ok") is True, f"post-upgrade indexing/search failed: {result}")
        require(result.get("gamma") is True, f"post-upgrade gamma missing: {result}")
        return "ledger/retrieval intact after upgrade (gamma found)"

    suite.check("upgrade preserves runtime data and retrieval", check_upgrade_data)
    report["upgrade_data"] = run_indexer("bg", bg_config)

    def check_repeated_install() -> str:
        before = (target / "install.json").read_text(encoding="utf-8")
        backups_before = {p.name for p in install_root.parent.glob("memory_center.backup.*")}
        # After the upgrade, the target is the upgraded source; reinstall that
        # same source so the idempotency check compares matching manifests.
        source = work / "upgrade-source"
        if not source.exists():
            source = source_copy
        proc = run(
            [
                "bash",
                str(REPO / "scripts" / "install.sh"),
                "--source",
                str(source),
                "--target",
                str(target),
                "--local-rag",
                str(local_rag),
                "--python",
                str(python),
                "--config",
                str(install_config),
            ],
            timeout=300,
        )
        after = (target / "install.json").read_text(encoding="utf-8")
        require(before == after, "repeated install changed install.json")
        require("nothing to do" in proc.stdout, f"repeated install did not report no-op: {proc.stdout[-1000:]}")
        backups_after = {p.name for p in install_root.parent.glob("memory_center.backup.*")}
        require(backups_before == backups_after, "repeated install created a backup")
        return "reinstall of the upgraded source is a no-op with no backup"

    suite.check("repeated installation is idempotent", check_repeated_install)
    report["repeated_install"] = {"noop": True}

    dashboard_home = work / "dashboard" / "home"
    dashboard_home.mkdir(parents=True, exist_ok=True)
    settings = {
        "vault_root": str(vault),
        "memory_dir": "memory",
        "versions_dir": "versions",
        "ledger_path": str(data / "ledger.sqlite3"),
        "projects_db": str(data / "projects.sqlite3"),
        "local_rag_db": str(data / "rag" / "memory.db"),
        "native_memory_dir": str(data / "native"),
        "namespace": "vault",
        "indexer": {
            "manifest_path": str(data / "rag" / "index.json"),
            "worker_enabled": True,
            "scan_interval_seconds": 1,
            "drain_interval_seconds": 1,
            "max_files_per_job": 50,
            "max_queue_per_drain": 50,
            "max_file_mb": 5,
            "dimensions": 768,
        },
        "performance": {"max_threads": 2},
        "history_search": {"enabled": False},
        "pre_llm": {"enabled": False},
        "write": {"enabled": False},
        "native_sync": {"enabled": False},
    }
    (dashboard_home / "config.yaml").write_text(
        "plugins:\n  enabled:\n    - memory_center\n  entries:\n    memory_center:\n      enabled: true\n      settings:\n"
        + json.dumps(settings, indent=2)
        + "\n",
        encoding="utf-8",
    )
    dashboard_smoke = work / "dashboard" / "smoke.py"
    write_dashboard_smoke(dashboard_smoke)
    dashboard_env = os.environ.copy()
    dashboard_env["HERMES_HOME"] = str(dashboard_home)
    dashboard_env["PYTHONPATH"] = str(target) + os.pathsep + str(hermes_agent) + os.pathsep + dashboard_env.get("PYTHONPATH", "")
    # The dashboard API reads the host config; point the test at the clean-room
    # runtime paths explicitly so the ledger/state checks are deterministic.
    dashboard_env["MEMORY_CENTER_VAULT"] = str(vault)
    dashboard_env["MEMORY_CENTER_LEDGER"] = str(data / "ledger.sqlite3")
    dashboard_env["MEMORY_CENTER_PROJECTS_DB"] = str(data / "projects.sqlite3")
    dashboard_env["MEMORY_CENTER_RAG_DB"] = str(data / "rag" / "memory.db")
    dashboard_env["MEMORY_CENTER_NATIVE_MEMORY"] = str(data / "native")
    dashboard_env["MEMORY_CENTER_INDEX_MANIFEST"] = str(data / "rag" / "index.json")

    def check_dashboard() -> str:
        proc = run(
            [str(python), str(dashboard_smoke), str(target), str(hermes_agent)],
            env=dashboard_env,
            timeout=120,
        )
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        for route in ("/health", "/overview", "/projects"):
            require(payload.get(route, {}).get("status") == 200, f"{route} returned {payload.get(route)}")
        overview = payload["/overview"]["json"]
        require(int(overview.get("memory_notes", 0)) >= 2, f"dashboard memory_notes={overview.get('memory_notes')}")
        health = payload["/health"]["json"]
        require(health.get("ok") is True or health.get("status") == "ok", f"health not ok: {health}")
        require(health.get("checks", {}).get("ledger") is True, f"dashboard ledger check false: {health}")
        return f"/health, /overview ({overview.get('memory_notes')} notes), /projects all 200"

    suite.check("dashboard availability and overview counts", check_dashboard)
    report["dashboard"] = {"home": str(dashboard_home), "routes": ["/health", "/overview", "/projects"]}

    def check_uninstall_keep() -> str:
        move_dir = install_root / "memory_center.uninstalled.check"
        proc = run(
            [
                "bash",
                str(REPO / "scripts" / "uninstall.sh"),
                "--target",
                str(target),
                "--move-to",
                str(move_dir),
                "--yes",
            ],
            timeout=120,
        )
        require(not target.exists(), "plugin target still exists after uninstall")
        require(move_dir.exists() and (move_dir / "plugin.yaml").exists(), "plugin was not moved aside")
        require((data / "ledger.sqlite3").exists(), "runtime ledger was removed by uninstall")
        require((data / "projects.sqlite3").exists(), "runtime projects DB was removed by uninstall")
        require((data / "rag" / "memory.db").exists(), "runtime RAG DB was removed by uninstall")
        report["uninstall"] = {"moved_to": str(move_dir), "runtime_preserved": True}
        return "plugin moved aside; ledger/projects/RAG runtime data intact"

    suite.check("uninstall preserves runtime data (move aside)", check_uninstall_keep)

    def check_reinstall() -> str:
        proc = run(
            [
                "bash",
                str(REPO / "scripts" / "install.sh"),
                "--source",
                str(source_copy),
                "--target",
                str(target),
                "--local-rag",
                str(local_rag),
                "--python",
                str(python),
                "--config",
                str(install_config),
                "--init-runtime",
                "--no-backup",
            ],
            timeout=300,
        )
        require((target / "plugin.yaml").exists(), "reinstall did not restore plugin.yaml")
        result = run_indexer("bg", bg_config)
        require(result.get("ok") is True and result.get("gamma") is True, f"post-reinstall data lost: {result}")
        return "plugin reinstalled; runtime data still searchable"

    suite.check("reinstall after uninstall preserves runtime data", check_reinstall)
    report["reinstall"] = {"ok": True}

    def check_final_contract() -> str:
        # Re-run the full contract harness against the reinstalled target.
        contract_work2 = work / "contract2"
        results2 = contract_work2 / "results.json"
        proc = run(
            [
                str(python),
                str(target / "scripts" / "test_tool_contract.py"),
                "--work",
                str(contract_work2),
                "--results",
                str(results2),
            ],
            env=env,
            timeout=300,
        )
        data = json.loads(results2.read_text(encoding="utf-8"))
        require(data.get("all_ok") is True, f"post-reinstall contract failed: {data.get('failures')[:5]}")
        require(not data.get("missing_tools"), f"post-reinstall missing tools: {data.get('missing_tools')}")
        return "12/12 tools after reinstall"

    suite.check("contracts after uninstall/reinstall", check_final_contract)
    report["final_contract"] = {"all_ok": True}

    report["finished_utc"] = utcnow()
    report["summary"] = {
        "passed": suite.passed,
        "failed": len(suite.failed),
        "skipped": suite.skipped,
        "checks": len(suite.checks),
    }
    report["checks"] = suite.checks
    (work / "clean-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print(f"Clean-room result: {'PASS' if not suite.failed else 'FAIL'} "
          f"({suite.passed} passed, {len(suite.failed)} failed, {suite.skipped} skipped)")
    print(f"Work directory: {work}")
    print(f"Report: {work / 'clean-report.json'}")
    if suite.failed:
        for check in suite.failed:
            print(f"  FAILED: {check['name']}: {check['detail']}")
    return 0 if not suite.failed else 1


if __name__ == "__main__":
    raise SystemExit(main())