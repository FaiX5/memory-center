#!/usr/bin/env bash
# Uninstall Memory Center while preserving runtime data by default.
#
# Usage: scripts/uninstall.sh --target PATH [options]
#
# Default: move the plugin directory to <target>.uninstalled.<timestamp> and
# leave every runtime database, vault, ledger, projects store, and model path
# untouched. Print the config removal instructions. Nothing is deleted.
#
# --purge-runtime --runtime-config PATH is explicit and moves runtime files to
# a backup directory (never deletes them). It requires --yes. If you want data
# gone, delete the backup directory manually after verifying it is unnecessary.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HERMES_HOME:-$HOME/.hermes}/plugins/memory_center"
MOVE_TO=""
PURGE_RUNTIME=0
RUNTIME_CONFIG=""
RUNTIME_BACKUP=""
YES=0

usage() {
  cat <<'EOF'
Uninstall Memory Center (runtime data preserved by default).

Usage:
  scripts/uninstall.sh [--target PATH] [--move-to PATH] [--purge-runtime]
                       [--runtime-config PATH] [--yes] [--help]

Options:
  --target PATH            Installed plugin directory (default: $HERMES_HOME/plugins/memory_center)
  --move-to PATH           Move the plugin to this path instead of <target>.uninstalled.<timestamp>
  --purge-runtime          Move runtime DBs/dirs named in --runtime-config to a backup directory
                          (requires --runtime-config and --yes; nothing is deleted)
  --runtime-config PATH    YAML config used with --purge-runtime
  --yes                    Do not prompt for confirmation
  --help                   Show this help

The plugin is moved, not deleted, so it can be restored by moving it back.
Runtime data is left in place unless --purge-runtime is used explicitly.
EOF
}

die() { printf 'uninstall.sh: error: %s\n' "$*" >&2; exit 1; }
info() { printf 'uninstall.sh: %s\n' "$*"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) [[ $# -ge 2 ]] || die "--target requires a value"; TARGET="$2"; shift 2 ;;
    --move-to) [[ $# -ge 2 ]] || die "--move-to requires a value"; MOVE_TO="$2"; shift 2 ;;
    --purge-runtime) PURGE_RUNTIME=1; shift ;;
    --runtime-config) [[ $# -ge 2 ]] || die "--runtime-config requires a value"; RUNTIME_CONFIG="$2"; shift 2 ;;
    --yes) YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (try --help)" ;;
  esac
done

if [[ -L "$TARGET" ]]; then
  TARGET="$(readlink -f -- "$TARGET")"
fi

if [[ ! -d "$TARGET" ]]; then
  info "nothing to uninstall: $TARGET is not a directory"
  exit 0
fi
if [[ ! -f "$TARGET/plugin.yaml" ]]; then
  die "$TARGET is not a Memory Center plugin (plugin.yaml missing); refusing to move it"
fi
if [[ "$(cd -- "$TARGET" && pwd -P)" == "$(cd -- "$SCRIPT_DIR/.." && pwd -P)" ]]; then
  die "refusing to uninstall the plugin source repository; use a copy or a separate --target"
fi

if [[ $PURGE_RUNTIME -eq 1 ]]; then
  [[ -n "$RUNTIME_CONFIG" ]] || die "--purge-runtime requires --runtime-config PATH"
  [[ $YES -eq 1 ]] || die "--purge-runtime requires --yes (explicit data relocation)"
  [[ -f "$RUNTIME_CONFIG" ]] || die "runtime config not found: $RUNTIME_CONFIG"
  command -v python3 >/dev/null 2>&1 || die "python3 is required for --purge-runtime"
fi

if [[ $YES -eq 0 && -t 0 ]]; then
  printf 'Move the Memory Center plugin out of %s?\nRuntime data will be %s.\n' "$TARGET" "$( [[ $PURGE_RUNTIME -eq 1 ]] && echo 'relocated to a backup directory' || echo 'left untouched' )"
  read -r -p "Continue? [y/N] " reply
  case "$reply" in y|Y|yes|YES) ;; *) info "aborted by user"; exit 1 ;; esac
fi

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
if [[ -n "$MOVE_TO" ]]; then
  DEST="$MOVE_TO"
else
  DEST="${TARGET}.uninstalled.${TIMESTAMP}"
fi
if [[ -e "$DEST" ]]; then
  die "destination already exists: $DEST"
fi

mv -- "$TARGET" "$DEST"
info "plugin moved: $TARGET -> $DEST"

if [[ $PURGE_RUNTIME -eq 1 ]]; then
  RUNTIME_BACKUP="${RUNTIME_BACKUP:-${TARGET}.runtime-backup.${TIMESTAMP}}"
  mkdir -p -- "$RUNTIME_BACKUP"
  python3 - "$RUNTIME_CONFIG" "$RUNTIME_BACKUP" <<'PY'
import os, pathlib, shutil, sys
import yaml

config_path = pathlib.Path(sys.argv[1])
backup_root = pathlib.Path(sys.argv[2])
cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
settings = {}
plugins = cfg.get("plugins") or {}
entries = plugins.get("entries") or {}
mc = entries.get("memory_center") or {}
settings = mc.get("settings") or {}

def first(*keys):
    for key in keys:
        if key in settings and settings[key] not in (None, "", {}):
            return settings[key]
    return None

paths = []
ledger = first("ledger_path", "ledger")
if ledger: paths.append(("ledger", ledger))
projects = first("projects_db", "projects")
if projects: paths.append(("projects", projects))
rag = first("local_rag_db", "local_rag")
if rag: paths.append(("local_rag_db", rag))
native = first("native_memory_dir", "native_memory")
if native: paths.append(("native_memory_dir", native))
versions = first("versions_dir", "versions")
if versions: paths.append(("versions_dir", versions))

moved = 0
for label, raw in paths:
    p = pathlib.Path(os.path.expanduser(str(raw)))
    if not p.exists():
        print(f"  {label}: not present ({p})")
        continue
    dest = backup_root / label
    if dest.exists():
        raise SystemExit(f"refusing to overwrite existing backup path: {dest}")
    shutil.move(str(p), str(dest))
    print(f"  {label}: moved {p} -> {dest}")
    moved += 1
if moved == 0:
    print("  no runtime paths found; nothing moved")
PY
  info "runtime files relocated to: $RUNTIME_BACKUP (nothing deleted)"
fi

if [[ $PURGE_RUNTIME -eq 1 ]]; then
  RUNTIME_NOTE="relocated to $RUNTIME_BACKUP (nothing deleted)"
else
  RUNTIME_NOTE="left untouched"
fi

cat <<EOF

Uninstall steps:
  1. Disable/remove the memory_center entry in Hermes config.yaml, for example:
       plugins:
         enabled:
           # - memory_center
         entries:
           memory_center:
             enabled: false
     (or remove the whole memory_center entry if you are sure no settings are needed)
  2. Restart/refresh Hermes as required by your deployment. This script does not
     restart the gateway or modify config.yaml.
  3. To restore, move the plugin directory back:
       mv -- "$DEST" "$TARGET"
  4. Runtime data was $RUNTIME_NOTE.
     Delete it manually only after verifying you no longer need it.

Reinstall later:
  scripts/install.sh --source /path/to/memory_center --target "$TARGET"
EOF
exit 0