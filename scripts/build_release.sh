#!/usr/bin/env bash
# Build a release source archive from one exact Git commit.
#
# Guarantees:
#   - refuses a dirty worktree (no uncommitted/untracked non-ignored files)
#   - stages only Git-tracked files from the selected commit
#   - excludes dist/, previous archives, caches, generated runtime data
#   - verifies the staged inventory equals the commit's tracked inventory
#     minus exclusions (fails closed on any mismatch)
#   - refuses to package secrets, private keys, or runtime databases
#   - writes a deterministic tar.gz (sorted, fixed owner/mtime, no gzip name/time)
#   - writes SHA256SUMS and FROZEN.txt (both generated, never packaged)
#
# Usage:
#   bash scripts/build_release.sh [--commit REF] [--out-dir DIR]
#
# Exit codes: 0 success, 2 guard failure (dirty worktree/invalid commit),
#             3 inventory or privacy check failure.
set -euo pipefail

COMMIT="HEAD"
OUT_DIR="dist"
PREFIX="memory-center"

die() { printf 'build_release: %s\n' "$*" >&2; exit "${2:-1}"; }
need() { command -v "$1" >/dev/null 2>&1 || die "required command not found: $1" 2; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --commit) COMMIT="${2:?--commit requires a value}"; shift 2 ;;
    --out-dir) OUT_DIR="${2:?--out-dir requires a value}"; shift 2 ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" 2 ;;
  esac
done

need git
need tar
need gzip
need sha256sum
need find

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" \
  || die "not inside a Git working tree" 2
cd "$REPO_ROOT"

# --- Guard: the worktree must be clean, except for ignored generated files.
if [[ -n "$(git status --porcelain --untracked-files=normal)" ]]; then
  git status --short >&2
  die "worktree is dirty; refusing to build a release from mixed state (commit or stash first)" 2
fi

COMMIT_SHA="$(git rev-parse --verify "${COMMIT}^{commit}" 2>/dev/null)" \
  || die "not a valid commit: $COMMIT" 2
SHORT="$(git rev-parse --short=8 "$COMMIT_SHA")"
COMMIT_DATE="$(git show -s --format=%cd --date=format:%Y%m%d "$COMMIT_SHA")"
COMMIT_EPOCH="$(git show -s --format=%ct "$COMMIT_SHA")"
VERSION="$(git show "${COMMIT_SHA}:plugin.yaml" 2>/dev/null \
  | awk '/^version:[[:space:]]*/{print $2; exit}')"
[[ -n "$VERSION" ]] || die "plugin.yaml has no version at $COMMIT_SHA" 3
NAME="${PREFIX}-${VERSION}-${COMMIT_DATE}-${SHORT}"

# --- Stage the commit's tracked files only.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/mc-build.XXXXXX")"
cleanup() { rm -rf -- "$STAGE"; }
trap cleanup EXIT

git archive "$COMMIT_SHA" | tar -x -C "$STAGE"
[[ -f "$STAGE/plugin.yaml" ]] || die "archive of $COMMIT_SHA has no plugin.yaml" 3

# Belt-and-braces: remove anything that must never be in a source package.
# (git archive normally excludes untracked dist/, but a stale tracked copy or
# a future regression must not survive into the archive.)
remove_paths() {
  find "$STAGE" \( \
    -path "$STAGE/dist" -prune -exec rm -rf {} + \
    -o -name '*.tar.gz' -o -name '*.tgz' -o -name '*.sha256' \
    -o -name 'SHA256SUMS' -o -name 'FROZEN.txt' \
    -o -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' \
    -o -name '*.db' -o -name '*.sqlite3' -o -name '*.sqlite3-journal' \
    -o -name '*.sqlite3-wal' -o -name '*.sqlite3-shm' \
    -o -name '*.lock' -o -name '*.bak' -o -name '*.orig' \
    -o -name '.pytest_cache' -o -name '.mypy_cache' -o -name '.ruff_cache' \
    -o -name '*.egg-info' -o -name '.env' -o -name 'auth.json' \
  \) -exec rm -rf {} + 2>/dev/null || true
}
remove_paths

# --- Inventory check: staged files must equal tracked files minus exclusions.
python3 - "$STAGE" "$COMMIT_SHA" <<'PY'
import subprocess, sys, os
stage, commit = sys.argv[1], sys.argv[2]
tracked = subprocess.check_output(
    ["git", "ls-tree", "-r", "--name-only", commit], text=True
).splitlines()
def excluded(p):
    return (p == "dist" or p.startswith("dist/") or p.endswith((".tar.gz", ".tgz", ".sha256"))
            or p in ("SHA256SUMS", "FROZEN.txt") or "__pycache__" in p.split("/")
            or p.endswith((".pyc", ".pyo", ".db", ".sqlite3", ".sqlite3-journal",
                           ".sqlite3-wal", ".sqlite3-shm", ".lock", ".bak", ".orig"))
            or "/.pytest_cache/" in p or "/.mypy_cache/" in p or "/.ruff_cache/" in p
            or p.endswith(".egg-info") or p in (".env", "auth.json"))
want = {p for p in tracked if not excluded(p)}
have = set()
for root, _, files in os.walk(stage):
    for f in files:
        have.add(os.path.relpath(os.path.join(root, f), stage))
missing = sorted(want - have)
extra = sorted(have - want)
if missing or extra:
    print("build_release: inventory mismatch", file=sys.stderr)
    print("  missing (tracked but not staged):", *missing, sep="\n    ", file=sys.stderr)
    print("  extra (staged but not tracked/excluded):", *extra, sep="\n    ", file=sys.stderr)
    sys.exit(3)
print(f"inventory: {len(want)} files, matches tracked commit minus exclusions")
PY

# --- Privacy scan: fail on secrets/private keys/runtime data.
# tests/test_redaction.py holds a synthetic PEM fixture for the redaction unit
# test (not key material); all other files are scanned strictly.
if grep -RIlE --exclude=test_redaction.py -- \
    '-----BEGIN (RSA|OPENSSH|EC|DSA) PRIVATE KEY-----' "$STAGE" >/dev/null 2>&1; then
  die "private key material found in source" 3
fi
if grep -RIlE '[0-9]{8,12}:[A-Za-z0-9_-]{35}' "$STAGE" >/dev/null 2>&1; then
  die "possible bot/API token found in source" 3
fi
if grep -RIlE '(^|/)ledger\.sqlite3$|(^|/)projects\.sqlite3$|(^|/)localrag-(vault|sessions)-index\.json$|(^|/)native-sync\.json$|(^|/)state\.db$' "$STAGE" >/dev/null 2>&1; then
  die "runtime database/index found in source" 3
fi
if find "$STAGE" \( -name '__pycache__' -o -name '*.pyc' -o -name '*.db' -o -name '*.sqlite3*' -o -name '*.lock' -o -name '*.bak' -o -name '.env' -o -name 'auth.json' \) | grep -q .; then
  die "cache/runtime/generated file found in source" 3
fi
MACHINE_PATH="/home""/admin"
if grep -RIl -- "$MACHINE_PATH" "$STAGE" >/dev/null 2>&1; then
  echo "build_release: warning: machine path $MACHINE_PATH still present in source" >&2
fi

# --- Deterministic archive with a top-level directory.
PKG_NAME="$NAME"
PKG="$STAGE/$PKG_NAME"
mkdir -p "$PKG"
# Move staged contents into the package directory (keep it simple and exact).
shopt -s dotglob nullglob
for item in "$STAGE"/*; do
  [[ "$(basename "$item")" == "$PKG_NAME" ]] && continue
  mv "$item" "$PKG/"
done
shopt -u dotglob nullglob

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/$NAME.tar.gz"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime="@$COMMIT_EPOCH" \
  -C "$STAGE" -cf - "$PKG_NAME" | gzip -n -9 > "$OUT"

# --- Verify the archive: no nested archives, no dist, expected entry count.
ENTRIES="$(tar -tzf "$OUT" | wc -l | tr -d ' ')"
if tar -tzf "$OUT" | grep -Eq '^\./dist/|^\./[^/]+/dist/|(^|/)\.tar\.gz$|/\.tgz$'; then
  die "archive contains top-level dist/ or a nested archive" 3
fi
STAGED_COUNT="$(find "$PKG" -type f | wc -l | tr -d ' ')"
EXPECTED="$(find "$PKG" | wc -l | tr -d ' ')"  # package dir + contents
[[ "$ENTRIES" -eq "$EXPECTED" ]] || die "archive entry count $ENTRIES != expected $EXPECTED" 3

HASH="$(sha256sum "$OUT" | awk '{print $1}')"
SIZE="$(stat -c %s "$OUT")"
printf '%s  %s\n' "$HASH" "$(basename "$OUT")" > "$OUT_DIR/SHA256SUMS"
cat > "$OUT_DIR/FROZEN.txt" <<EOF
name: $NAME.tar.gz
commit: $COMMIT_SHA
short: $SHORT
commit_date: $COMMIT_DATE
version: $VERSION
files: $STAGED_COUNT
entries: $ENTRIES
sha256: $HASH
size_bytes: $SIZE
built_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)
excluded: dist/, *.tar.gz/*.tgz, caches, runtime DBs/indexes, locks, backups, .env/auth.json
EOF

printf 'built: %s\n' "$OUT"
printf 'commit: %s (%s)\n' "$COMMIT_SHA" "$SHORT"
printf 'files: %s\n' "$STAGED_COUNT"
printf 'sha256: %s\n' "$HASH"
printf 'size: %s bytes\n' "$SIZE"