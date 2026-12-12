#!/usr/bin/env bash
# Upgrade an installed Memory Center from a source tree/repository.
#
# Usage: scripts/upgrade.sh --source PATH --target PATH [options]
#
# Behavior:
#   - stages the new source, verifies the environment before touching the target,
#   - backs up the old plugin, replaces tracked files, preserves unknown files,
#   - removes only files that were in the old install manifest and are absent
#     from the new one,
#   - optionally re-applies runtime initialization with the existing config,
#   - never edits Hermes config.yaml and never touches runtime databases/vaults,
#   - supports --rollback BACKUP and --check-only.
#
# The plugin target is expected to contain install.json (from install.sh) or
# plugin.yaml. Runtime data is expected outside the plugin directory.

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
INIT_RUNTIME=1
CHECK_ONLY=0
ROLLBACK=""
ALLOW_MISSING_DEPS=0

usage() {
  cat <<'EOF'
Upgrade an installed Memory Center.

Usage:
  scripts/upgrade.sh [--source PATH] [--target PATH] [--config PATH]
                     [--local-rag PATH] [--python PATH] [--dry-run]
                     [--no-backup] [--init-runtime | --no-init-runtime]
                     [--check-only] [--rollback BACKUP] [--allow-missing-deps]
                     [--help]

Options:
  --source PATH             New plugin source (default: repository of this script)
  --target PATH             Installed plugin directory
  --config PATH             Config for runtime initialization (default: install.json config, if any)
  --local-rag PATH          local_rag package or parent directory
  --python PATH             Python interpreter (default: python3 or $PYTHON)
  --dry-run                 Show actions without writing the target
  --no-backup               Replace without a backup (not recommended)
  --init-runtime            Re-apply runtime initialization (default when a config is known)
  --no-init-runtime         Skip runtime initialization
  --check-only              Report old/new state and environment; change nothing
  --rollback BACKUP         Restore a backup created by install/upgrade
  --allow-missing-deps      Continue after a required environment check failure
  --help                    Show this help

Exit status: 0 on success/no-op/rollback, 1 on failure, 2 on usage error.
EOF
}

die() { printf 'upgrade.sh: error: %s\n' "$*" >&2; exit 1; }
info() { printf 'upgrade.sh: %s\n' "$*"; }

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
    --no-init-runtime) INIT_RUNTIME=0; shift ;;
    --check-only) CHECK_ONLY=1; shift ;;
    --rollback) [[ $# -ge 2 ]] || die "--rollback requires a backup path"; ROLLBACK="$2"; shift 2 ;;
    --allow-missing-deps) ALLOW_MISSING_DEPS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (try --help)" ;;
  esac
done

[[ -f "$SCRIPT_DIR/check_env.py" ]] || die "check_env.py not found next to upgrade.sh"
[[ -d "$SOURCE" ]] || die "source directory not found: $SOURCE"
command -v "$PYTHON" >/dev/null 2>&1 || die "Python interpreter not found: $PYTHON"

json_get() {
  "$PYTHON" - "$1" "$2" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1]))
except Exception:
    print("")
    raise SystemExit(0)
value = data
for part in sys.argv[2].split("."):
    if isinstance(value, dict) and part in value:
        value = value[part]
    else:
        print("")
        raise SystemExit(0)
if isinstance(value, (dict, list)):
    print(json.dumps(value))
else:
    print("" if value is None else value)
PY
}

read_install() {
  local file="$1"
  OLD_COMMIT="$(json_get "$file" commit)"
  OLD_MANIFEST_HASH="$(json_get "$file" manifest_sha256)"
  OLD_CONFIG="$(json_get "$file" config)"
}

# ---------------------------------------------------------------------------
# Rollback mode
# ---------------------------------------------------------------------------
if [[ -n "$ROLLBACK" ]]; then
  [[ -d "$ROLLBACK" && -f "$ROLLBACK/plugin.yaml" ]] || die "rollback backup not found or not a Memory Center install: $ROLLBACK"
  if [[ $DRY_RUN -eq 0 ]]; then
    [[ -d "$TARGET" ]] || die "target not found: $TARGET"
    BROKEN="${TARGET}.broken.$(date -u +%Y%m%dT%H%M%SZ)"
    mv -- "$TARGET" "$BROKEN"
    mv -- "$ROLLBACK" "$TARGET"
    info "rolled back: $TARGET <- $ROLLBACK (previous target at $BROKEN)"
  else
    info "dry run: would restore $ROLLBACK -> $TARGET"
  fi
  if [[ $DRY_RUN -eq 0 ]]; then
    "$PYTHON" "$TARGET/scripts/check_env.py" --plugin-dir "$TARGET" ${LOCAL_RAG:+--local-rag "$LOCAL_RAG"} || die "environment check failed after rollback"
  fi
  exit 0
fi

[[ -d "$TARGET" && -f "$TARGET/plugin.yaml" ]] || die "target is not an installed Memory Center plugin: $TARGET (use install.sh)"
if [[ -f "$TARGET/install.json" ]]; then
  read_install "$TARGET/install.json"
else
  OLD_COMMIT="unknown"
  OLD_MANIFEST_HASH=""
  OLD_CONFIG=""
fi

# Stage the new source exactly like install.sh.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/memory-center-upgrade.XXXXXX")"
cleanup() { rm -rf -- "$STAGE"; }
trap cleanup EXIT

SOURCE_IS_GIT=0
if [[ -d "$SOURCE/.git" ]] && command -v git >/dev/null 2>&1; then
  SOURCE_IS_GIT=1
  if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then
    info "source has uncommitted changes; staging the working tree"
  else
    info "staging Git-tracked files at $(git -C "$SOURCE" rev-parse --short HEAD)"
    git -C "$SOURCE" archive HEAD | tar -x -C "$STAGE"
  fi
else
  info "staging working tree from $SOURCE"
  (cd "$SOURCE" && tar --exclude=.git --exclude=__pycache__ --exclude='*.pyc' --exclude='*.pyo' -cf - .) | tar -x -C "$STAGE"
fi
[[ -f "$STAGE/plugin.yaml" ]] || die "staged source does not contain plugin.yaml"

(
  cd "$STAGE"
  find . -type f ! -name 'MANIFEST.sha256' ! -name 'install.json' -print0 \
    | sort -z | xargs -0 sha256sum > MANIFEST.sha256
)
NEW_MANIFEST_HASH="$(sha256sum "$STAGE/MANIFEST.sha256" | awk '{print $1}')"
if [[ "$SOURCE_IS_GIT" == 1 ]]; then
  NEW_COMMIT="$(git -C "$SOURCE" rev-parse HEAD)"
  if [[ -n "$(git -C "$SOURCE" status --porcelain)" ]]; then NEW_COMMIT="$NEW_COMMIT-dirty"; fi
else
  NEW_COMMIT="working-tree"
fi

if [[ -z "$CONFIG" && -n "$OLD_CONFIG" ]]; then CONFIG="$OLD_CONFIG"; fi

info "current: $TARGET (commit ${OLD_COMMIT:-unknown})"
info "new:     $SOURCE ($NEW_COMMIT)"
info "target:  $TARGET"

if [[ "$OLD_MANIFEST_HASH" == "$NEW_MANIFEST_HASH" && "$OLD_COMMIT" == "$NEW_COMMIT" ]]; then
  info "already up to date (identical commit and manifest); no replacement"
  if [[ $INIT_RUNTIME -eq 1 && -n "$CONFIG" && $DRY_RUN -eq 0 ]]; then
    info "re-applying runtime initialization from $CONFIG"
    "$PYTHON" "$TARGET/scripts/init_runtime.py" --config "$CONFIG" --apply --json
  fi
  exit 0
fi

if [[ $CHECK_ONLY -eq 1 ]]; then
  info "check-only: an upgrade would replace the plugin; no changes made"
  if [[ $DRY_RUN -eq 0 ]]; then
    "$PYTHON" "$SCRIPT_DIR/check_env.py" --plugin-dir "$TARGET" ${LOCAL_RAG:+--local-rag "$LOCAL_RAG"} || die "environment check failed"
  fi
  exit 0
fi

# Verify the new tree before replacing anything.
if [[ $DRY_RUN -eq 0 ]]; then
  if ! "$PYTHON" "$SCRIPT_DIR/check_env.py" --plugin-dir "$STAGE" ${LOCAL_RAG:+--local-rag "$LOCAL_RAG"}; then
    die "new source failed environment checks; target untouched"
  fi
fi

if [[ $DRY_RUN -eq 1 ]]; then
  info "dry run: would back up and replace $TARGET with $NEW_COMMIT"
  exit 0
fi

# Backup and replace tracked files, preserving unknown files in the plugin dir.
OLD_MANIFEST_CAPTURE="$STAGE/old-manifest.sha256"
if [[ -f "$TARGET/MANIFEST.sha256" ]]; then
  cp -a -- "$TARGET/MANIFEST.sha256" "$OLD_MANIFEST_CAPTURE"
else
  : > "$OLD_MANIFEST_CAPTURE"
fi
if [[ $BACKUP -eq 1 ]]; then
  BACKUP_DIR="${TARGET}.backup.$(date -u +%Y%m%dT%H%M%SZ)"
  mv -- "$TARGET" "$BACKUP_DIR"
  info "backup: $BACKUP_DIR"
else
  BACKUP_DIR="${TARGET}.removed.$(date -u +%Y%m%dT%H%M%SZ)"
  mv -- "$TARGET" "$BACKUP_DIR"
  info "warning: replaced without a backup; previous tree at $BACKUP_DIR"
fi

# Remove old tracked files that are absent from the new manifest from the
# backup, then overlay the new tree. Unknown files (not in the old manifest)
# are carried forward into the target so user data survives upgrades.
"$PYTHON" - "$BACKUP_DIR" "$STAGE" "$OLD_MANIFEST_CAPTURE" <<'PY'
import pathlib, sys

backup = pathlib.Path(sys.argv[1])
stage = pathlib.Path(sys.argv[2])
old_manifest = pathlib.Path(sys.argv[3])

def files_in(manifest: pathlib.Path) -> set[str]:
    if not manifest.is_file():
        return set()
    out = set()
    for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            out.add(parts[1].lstrip("./"))
    return out

old = files_in(old_manifest)
new = files_in(stage / "MANIFEST.sha256")
for rel in sorted(old - new):
    if rel in ("install.json", "MANIFEST.sha256"):
        continue
    p = backup / rel
    if p.is_file() or p.is_symlink():
        p.unlink()
PY

# The old manifest was inside the target; capture it before overwriting.
# (If it was already removed by the loop above, the diff used the pre-overlay copy.)
cp -a -- "$STAGE/." "$TARGET/"

# Carry forward unknown files from the backup that the old manifest did not
# track, so user notes and other unmanaged files survive the upgrade.
"$PYTHON" - "$BACKUP_DIR" "$TARGET" "$OLD_MANIFEST_CAPTURE" <<'PY'
import os, pathlib, shutil, sys

backup = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
old_manifest = pathlib.Path(sys.argv[3])

def files_in(manifest: pathlib.Path) -> set[str]:
    if not manifest.is_file():
        return set()
    out = set()
    for line in manifest.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            out.add(parts[1].lstrip("./"))
    return out

def files_under(root: pathlib.Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() or p.is_symlink()}

old = files_in(old_manifest)
for rel in sorted(files_under(backup) - old):
    if rel in ("install.json", "MANIFEST.sha256"):
        continue
    src = backup / rel
    if not (src.is_file() or src.is_symlink()):
        continue
    dst = target / rel
    if dst.exists() or dst.is_symlink():
        continue
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        dst.symlink_to(os.readlink(src))
    else:
        shutil.copy2(src, dst)
PY
chmod +x -- "$TARGET/scripts/install.sh" "$TARGET/scripts/upgrade.sh" "$TARGET/scripts/uninstall.sh" 2>/dev/null || true
chmod +x -- "$TARGET/scripts/check_env.py" "$TARGET/scripts/init_runtime.py" 2>/dev/null || true

cat > "$TARGET/install.json" <<JSON
{
  "schema": 1,
  "plugin": "memory_center",
  "commit": "$NEW_COMMIT",
  "manifest_sha256": "$NEW_MANIFEST_HASH",
  "installed_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "target": "$(cd -- "$TARGET" && pwd -P)",
  "source": "$(cd -- "$SOURCE" && pwd -P)",
  "python": "$PYTHON",
  "local_rag": "${LOCAL_RAG:-}",
  "config": "${CONFIG:-}",
  "initialized": false
}
JSON

info "upgraded: $TARGET (commit $NEW_COMMIT)"
info "backup: $BACKUP_DIR"
info "rollback: $SCRIPT_DIR/upgrade.sh --target $TARGET --rollback $BACKUP_DIR"

# Confirm the new install and optionally initialize runtime data.
if ! "$PYTHON" "$TARGET/scripts/check_env.py" --plugin-dir "$TARGET" ${LOCAL_RAG:+--local-rag "$LOCAL_RAG"}; then
  die "post-install environment check failed; restore with: $SCRIPT_DIR/upgrade.sh --target $TARGET --rollback $BACKUP_DIR"
fi
if [[ $INIT_RUNTIME -eq 1 && -n "$CONFIG" ]]; then
  info "re-applying runtime initialization from $CONFIG"
  "$PYTHON" "$TARGET/scripts/init_runtime.py" --config "$CONFIG" --apply --json || die "runtime initialization failed; restore with: $SCRIPT_DIR/upgrade.sh --target $TARGET --rollback $BACKUP_DIR"
fi

cat <<EOF

Upgrade complete.
Target:  $TARGET
Commit:  $NEW_COMMIT
Backup:  $BACKUP_DIR
Runtime data was not modified by the plugin replacement.

To roll back:
  $SCRIPT_DIR/upgrade.sh --target $TARGET --rollback $BACKUP_DIR
EOF
exit 0