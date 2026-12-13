#!/usr/bin/env bash
# Install Memory Center into a Hermes plugin directory.
#
# Usage: scripts/install.sh --source PATH --target PATH [options]
#
# Default target: $HERMES_HOME/plugins/memory_center (or ~/.hermes/plugins/memory_center)
# Default source: the repository containing this script (or --source).
#
# The script:
#   - stages Git-tracked files (or the working tree when dirty/non-git),
#   - checks the environment read-only,
#   - backs up an existing target before replacing it,
#   - writes install.json and MANIFEST.sha256,
#   - optionally initializes runtime databases from a config,
#   - never edits Hermes config.yaml and never pip-installs dependencies.
#
# It is idempotent: an identical commit/manifest is a no-op.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

TARGET="${HERMES_HOME:-$HOME/.hermes}/plugins/memory_center"
SOURCE="$REPO_ROOT"
CONFIG=""
LOCAL_RAG="${MEMORY_CENTER_LOCAL_RAG_PLUGIN:-}"
PYTHON="${PYTHON:-python3}"
DRY_RUN=0
BACKUP=1
INIT_RUNTIME=0
ALLOW_MISSING_DEPS=0

usage() {
  cat <<'EOF'
Install Memory Center.

Usage:
  scripts/install.sh [--source PATH] [--target PATH] [--config PATH]
                     [--local-rag PATH] [--python PATH] [--dry-run]
                     [--no-backup] [--init-runtime] [--allow-missing-deps]
                     [--help]

Options:
  --source PATH         Plugin source (default: repository of this script)
  --target PATH         Install directory (default: $HERMES_HOME/plugins/memory_center)
  --config PATH         Config for optional runtime initialization (--init-runtime)
  --local-rag PATH      local_rag package or parent directory
  --python PATH         Python interpreter (default: python3 or $PYTHON)
  --dry-run             Show actions without writing the target
  --no-backup           Replace an existing target without a backup (not recommended)
  --init-runtime        Run scripts/init_runtime.py --apply with --config after install
  --allow-missing-deps  Continue after a required environment check failure
  --help                Show this help

Exit status: 0 on success/no-op, 1 on failure, 2 on usage error.
EOF
}

die() { printf 'install.sh: error: %s\n' "$*" >&2; exit 1; }
info() { printf 'install.sh: %s\n' "$*"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) [[ $# -ge 2 ]] || die "--source requires a value"; SOURCE="$2"; shift 2 ;;
    --target) [[ $# -ge 2 ]] || die "--target requires a value"; TARGET="$2"; shift 2 ;;
    --config) [[ $# -ge 2 ]] || die "--config requires a value"; CONFIG="$2"; shift 2 ;;
    --local-rag) [[ $# -ge 2 ]] || die "--local-rag requires a value"; LOCAL_RAG="$2"; shift 2 ;;
    --python) [[ $# -ge 2 ]] || die "--python requires a value"; PYTHON="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-backup) BACKUP=0; shift ;;
    --init-runtime) INIT_RUNTIME=1; shift ;;
    --allow-missing-deps) ALLOW_MISSING_DEPS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (try --help)" ;;
  esac
done

[[ -f "$SCRIPT_DIR/check_env.py" ]] || die "check_env.py not found next to install.sh"
[[ -f "$SCRIPT_DIR/init_runtime.py" ]] || die "init_runtime.py not found next to install.sh"
[[ -d "$SOURCE" ]] || die "source directory not found: $SOURCE"
command -v "$PYTHON" >/dev/null 2>&1 || die "Python interpreter not found: $PYTHON"

# Resolve symlinks for the target so a symlinked plugin directory is handled.
if [[ -L "$TARGET" ]]; then
  TARGET="$(readlink -f -- "$TARGET")"
fi

# Source layout: Git archive when clean, working tree when dirty/non-git.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/memory-center-install.XXXXXX")"
cleanup() { rm -rf -- "$STAGE"; }
trap cleanup EXIT

SOURCE_IS_GIT=0
if [[ -d "$SOURCE/.git" ]] && command -v git >/dev/null 2>&1; then
  SOURCE_IS_GIT=1
  if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then
    info "source has uncommitted changes; installing the working tree (not git archive)"
  else
    info "staging Git-tracked files at $(git -C "$SOURCE" rev-parse --short HEAD)"
    git -C "$SOURCE" archive HEAD | tar -x -C "$STAGE"
  fi
else
  info "staging working tree from $SOURCE"
  # Non-Git source (e.g. a bare release archive or a copied tree): stage the
# working tree but never generated release output, archives, caches or runtime
# data. This is the same boundary the release builder enforces.
  (cd "$SOURCE" && tar \
    --exclude=.git \
    --exclude=dist \
    --exclude='*.tar.gz' --exclude='*.tgz' --exclude='*.sha256' \
    --exclude='__pycache__' --exclude='*.pyc' --exclude='*.pyo' \
    --exclude='*.db' --exclude='*.sqlite3' --exclude='*.sqlite3-*' \
    --exclude='*.lock' --exclude='*.bak' --exclude='*.orig' \
    --exclude='*.egg-info' --exclude='.pytest_cache' \
    --exclude='.mypy_cache' --exclude='.ruff_cache' \
    --exclude='.env' --exclude='auth.json' \
    -cf - .) | tar -x -C "$STAGE"
fi

if [[ ! -f "$STAGE/plugin.yaml" ]]; then
  die "staged source does not contain plugin.yaml"
fi

# Manifest of staged payload files (excluding the manifest itself and install.json).
(
  cd "$STAGE"
  find . -type f ! -name 'MANIFEST.sha256' ! -name 'install.json' -print0 \
    | sort -z | xargs -0 sha256sum > MANIFEST.sha256
)
MANIFEST_HASH="$(sha256sum "$STAGE/MANIFEST.sha256" | awk '{print $1}')"
if [[ "$SOURCE_IS_GIT" == 1 ]]; then
  COMMIT="$(git -C "$SOURCE" rev-parse HEAD)"
  if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then COMMIT="$COMMIT-dirty"; fi
else
  COMMIT="working-tree"
fi

# Existing target / idempotency.
OLD_MANIFEST_HASH=""
OLD_COMMIT=""
if [[ -f "$TARGET/install.json" ]]; then
  OLD_MANIFEST_HASH="$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("manifest_sha256",""))' "$TARGET/install.json" 2>/dev/null || true)"
  OLD_COMMIT="$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("commit",""))' "$TARGET/install.json" 2>/dev/null || true)"
fi
if [[ "$OLD_MANIFEST_HASH" == "$MANIFEST_HASH" && "$OLD_COMMIT" == "$COMMIT" ]]; then
  if [[ $INIT_RUNTIME -eq 0 || -z "$CONFIG" ]]; then
    info "already installed at commit $COMMIT with an identical manifest; nothing to do"
    exit 0
  fi
  info "already installed; applying runtime initialization to the existing target"
  if [[ $DRY_RUN -eq 1 ]]; then
    info "dry run: would run init_runtime --apply --config $CONFIG"
  else
    "$PYTHON" "$TARGET/scripts/init_runtime.py" --config "$CONFIG" --apply --json
  fi
  exit 0
fi
if [[ -d "$TARGET" && "$TARGET" == "$(cd -- "$SOURCE" && pwd -P)" ]]; then
  info "target is the source repository; not replacing it (use a different --target)"
  exit 0
fi

info "source: $SOURCE ($COMMIT)"
info "target: $TARGET"
if [[ $DRY_RUN -eq 1 ]]; then
  info "dry run: no target writes"
else
  if [[ -d "$TARGET" ]]; then
    if [[ $BACKUP -eq 1 ]]; then
      BACKUP_DIR="${TARGET}.backup.$(date -u +%Y%m%dT%H%M%SZ)"
      mv -- "$TARGET" "$BACKUP_DIR"
      info "backup: $BACKUP_DIR"
    else
      BACKUP_DIR="${TARGET}.removed.$(date -u +%Y%m%dT%H%M%SZ)"
      mv -- "$TARGET" "$BACKUP_DIR"
      info "warning: replaced without a backup; previous tree at $BACKUP_DIR"
    fi
  fi
  # Ensure the target's parent exists: the default ~/.hermes/plugins does, but a
# custom --target may not, and mv would otherwise fail after the old target
# has been moved aside.
mkdir -p -- "$(dirname -- "$TARGET")"

mv -- "$STAGE" "$TARGET"
  chmod +x -- "$TARGET/scripts/install.sh" "$TARGET/scripts/upgrade.sh" "$TARGET/scripts/uninstall.sh" 2>/dev/null || true
  chmod +x -- "$TARGET/scripts/check_env.py" "$TARGET/scripts/init_runtime.py" 2>/dev/null || true

  cat > "$TARGET/install.json" <<JSON
{
  "schema": 1,
  "plugin": "memory_center",
  "commit": "$COMMIT",
  "manifest_sha256": "$MANIFEST_HASH",
  "installed_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "target": "$(cd -- "$TARGET" && pwd -P)",
  "source": "$(cd -- "$SOURCE" && pwd -P)",
  "python": "$PYTHON",
  "local_rag": "${LOCAL_RAG:-}",
  "config": "${CONFIG:-}",
  "initialized": $INIT_RUNTIME
}
JSON
  info "installed: $TARGET"
fi

# Environment check (read-only).
CHECK_ARGS=(--plugin-dir "$TARGET")
if [[ -n "$LOCAL_RAG" ]]; then CHECK_ARGS+=(--local-rag "$LOCAL_RAG"); fi
if [[ -n "$CONFIG" ]]; then CHECK_ARGS+=(--target "$TARGET"); fi
if [[ $DRY_RUN -eq 1 ]]; then
  info "dry run: skipping environment check"
else
  if ! "$PYTHON" "$TARGET/scripts/check_env.py" "${CHECK_ARGS[@]}"; then
    if [[ $ALLOW_MISSING_DEPS -eq 1 ]]; then
      info "warning: environment checks failed; continuing because --allow-missing-deps was given"
    else
      die "environment checks failed. Fix the reported items or rerun with --allow-missing-deps. Backup/install rollback: see the message above."
    fi
  fi
fi

# Optional runtime initialization.
if [[ $INIT_RUNTIME -eq 1 ]]; then
  [[ -n "$CONFIG" ]] || die "--init-runtime requires --config PATH"
  if [[ $DRY_RUN -eq 1 ]]; then
    info "dry run: would run init_runtime --apply --config $CONFIG"
  else
    info "initializing runtime databases from $CONFIG"
    "$PYTHON" "$TARGET/scripts/init_runtime.py" --config "$CONFIG" --apply --json
  fi
fi

if [[ $DRY_RUN -eq 1 ]]; then
  info "dry run complete"
  exit 0
fi

cat <<EOF

Memory Center installed at: $TARGET
Commit: $COMMIT
Manifest: $TARGET/MANIFEST.sha256

Enable it in Hermes config (the installer does not edit config.yaml):
  plugins:
    enabled:
      - memory_center
    entries:
      memory_center:
        enabled: true
        settings:
          # see examples/config.example.yaml

If this is a new environment, install/provide local_rag 1.6.0 first and point
MEMORY_CENTER_LOCAL_RAG_PLUGIN at it if it is not in the default plugins directory.
EOF
exit 0