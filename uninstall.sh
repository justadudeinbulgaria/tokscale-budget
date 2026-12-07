#!/usr/bin/env bash
set -euo pipefail

# Tokscale Budget uninstaller for macOS, Linux, and WSL

PLUGIN_NAME="tokscale-budget"
SCOPE="auto"
EXPLICIT_USER=""
EXPLICIT_HOME=""
PURGE_DATA=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Tokscale Budget Uninstaller (macOS / Linux / WSL)

Usage:
  ./uninstall.sh [options]

Options:
  --scope <auto|user|root>  Target profile scope (default: auto)
  --user <username>         Explicit target user when running as root
  --home <path>             Override target home directory
  --purge-data              Also delete snapshot history & cache (tokscale-budget data dir)
  --dry-run                 Show planned removals without modifying files
  -h, --help                Show this help
EOF
}

log()  { printf '[tokscale-budget] %s\n' "$*"; }
warn() { printf '[tokscale-budget] WARNING: %s\n' "$*" >&2; }
err()  { printf '[tokscale-budget] ERROR: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --scope)      [ $# -ge 2 ] || err "--scope requires auto|user|root"; SCOPE="$2"; shift 2 ;;
    --user)       [ $# -ge 2 ] || err "--user requires a username"; EXPLICIT_USER="$2"; shift 2 ;;
    --home)       [ $# -ge 2 ] || err "--home requires a path"; EXPLICIT_HOME="$2"; shift 2 ;;
    --purge-data) PURGE_DATA=1; shift ;;
    --dry-run)    DRY_RUN=1; shift ;;
    -h|--help)    usage; exit 0 ;;
    *)            err "Unknown option: $1" ;;
  esac
done

OS_NAME="$(uname -s)"
get_user_home() {
  local u="$1"
  if [ "$OS_NAME" = "Darwin" ]; then
    dscl . -read "/Users/$u" NFSHomeDirectory 2>/dev/null | awk '{print $2}' || ([ "$u" = "root" ] && printf '/var/root\n' || printf '/Users/%s\n' "$u")
  else
    getent passwd "$u" 2>/dev/null | cut -d: -f6 || ([ "$u" = "root" ] && printf '/root\n' || printf '/home/%s\n' "$u")
  fi
}

CURRENT_UID="$(id -u)"
CURRENT_USER="$(id -un)"
ROOT_HOME="$(get_user_home root)"
SUDO_ORIGIN_USER="${SUDO_USER:-}"

if [ "$CURRENT_UID" -ne 0 ]; then
  [ "$SCOPE" != "root" ] || err "--scope root requires root privileges."
  TARGET_USER="$CURRENT_USER"
  TARGET_HOME="${HOME:-$(get_user_home "$CURRENT_USER")}"
  TARGET_IS_ROOT=0
elif [ -n "$EXPLICIT_USER" ]; then
  TARGET_USER="$EXPLICIT_USER"
  TARGET_HOME="$(get_user_home "$EXPLICIT_USER")"
  [ "$EXPLICIT_USER" = "root" ] && TARGET_IS_ROOT=1 || TARGET_IS_ROOT=0
elif [ "$SCOPE" = "root" ]; then
  TARGET_USER="root"
  TARGET_HOME="$ROOT_HOME"
  TARGET_IS_ROOT=1
elif [ "$SCOPE" = "user" ] || { [ -n "$SUDO_ORIGIN_USER" ] && [ "$SUDO_ORIGIN_USER" != "root" ] && [ ! -d "$ROOT_HOME/.gemini/config/plugins/$PLUGIN_NAME" ]; }; then
  [ -n "$SUDO_ORIGIN_USER" ] || err "SUDO_USER unset; pass --user <username>."
  TARGET_USER="$SUDO_ORIGIN_USER"
  TARGET_HOME="$(get_user_home "$SUDO_ORIGIN_USER")"
  TARGET_IS_ROOT=0
else
  TARGET_USER="root"
  TARGET_HOME="$ROOT_HOME"
  TARGET_IS_ROOT=1
fi

TARGET_GROUP="$(id -gn "$TARGET_USER" 2>/dev/null || printf '%s' "$TARGET_USER")"
if [ -n "$EXPLICIT_HOME" ]; then
  TARGET_HOME="$EXPLICIT_HOME"
fi
PLUGIN_DIR="$TARGET_HOME/.gemini/config/plugins/$PLUGIN_NAME"
SETTINGS_FILE="$TARGET_HOME/.gemini/antigravity-cli/settings.json"
DATA_DIR="$TARGET_HOME/.gemini/antigravity-cli/$PLUGIN_NAME"

log "Target: $TARGET_USER ($TARGET_HOME)"
log "Plugin: $PLUGIN_DIR"

if [ "$DRY_RUN" -eq 1 ]; then
  log "[dry-run] Would remove plugin dir, clean tokscale-budget statusLine/title from $SETTINGS_FILE, remove managed agy-usage shim$([ "$PURGE_DATA" -eq 1 ] && printf ', and purge %s' "$DATA_DIR")."
  exit 0
fi

# 1. Remove plugin directory
if [ -d "$PLUGIN_DIR" ]; then
  rm -rf "$PLUGIN_DIR"
  log "Removed $PLUGIN_DIR"
fi

# 2. Clean only tokscale-budget statusLine/title entries from settings.json
if [ -f "$SETTINGS_FILE" ] && command -v python3 >/dev/null 2>&1; then
  python3 - "$SETTINGS_FILE" <<'PY'
import datetime, json, os, shutil, sys
from pathlib import Path

p = Path(sys.argv[1])
raw = p.read_text(encoding="utf-8").strip()
if not raw:
    sys.exit(0)
data = json.loads(raw)
changed = False
for key in ("statusLine", "title"):
    val = data.get(key)
    if isinstance(val, dict) and "tokscale-budget" in str(val.get("command") or ""):
        del data[key]
        changed = True
if changed:
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = p.with_name(f"settings.json.bak.{stamp}")
    shutil.copy2(p, backup)
    os.chmod(backup, 0o600)
    tmp = p.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    print("[tokscale-budget] Removed tokscale-budget entries from settings.json")
PY
  if [ "$CURRENT_UID" -eq 0 ] && [ "$TARGET_IS_ROOT" -eq 0 ]; then
    chown "$TARGET_USER:$TARGET_GROUP" "$SETTINGS_FILE" 2>/dev/null || true
  fi
fi

# 3. Remove managed agy-usage shim
if [ -n "$EXPLICIT_HOME" ]; then
  SHIM_CANDIDATES=("$TARGET_HOME/.local/bin/agy-usage")
else
  SHIM_CANDIDATES=("/usr/local/bin/agy-usage" "$TARGET_HOME/.local/bin/agy-usage")
fi
for candidate in "${SHIM_CANDIDATES[@]}"; do
  if [ -f "$candidate" ] && grep -q "Managed by tokscale-budget" "$candidate" 2>/dev/null; then
    rm -f "$candidate"
    log "Removed shim: $candidate"
  fi
done

# 4. Optional data purge
if [ "$PURGE_DATA" -eq 1 ] && [ -d "$DATA_DIR" ]; then
  rm -rf "$DATA_DIR"
  log "Purged data directory: $DATA_DIR"
fi

log "Uninstall complete. Restart 'agy' for changes to take effect."
