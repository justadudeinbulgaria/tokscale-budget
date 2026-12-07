#!/usr/bin/env bash
set -euo pipefail

# Tokscale Budget installer for macOS, Linux, and WSL
# Handles normal user, sudo-elevated user, and direct root Antigravity CLI installations safely.

REPO_URL_DEFAULT="https://github.com/justadudeinbulgaria/tokscale-budget"
PLUGIN_NAME="tokscale-budget"

SCOPE="auto"          # auto | user | root
EXPLICIT_USER=""
EXPLICIT_HOME=""
SOURCE_ARG=""
INSTALL_STATUSLINE=1
STACK_WITH_DEFAULT=1
INSTALL_TITLE=0
INSTALL_SHIM=1
PREWARM_TOKSCALE=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Tokscale Budget Installer (macOS / Linux / WSL)

Usage:
  ./install.sh [options]
  curl -fsSL https://raw.githubusercontent.com/justadudeinbulgaria/tokscale-budget/main/install.sh | bash -s -- [options]

Options:
  --scope <auto|user|root>  Installation profile scope (default: auto)
                            - auto: detects whether agy runs under your user or root
                            - user: install into non-root user profile (preserves ownership under sudo)
                            - root: install into root profile (/var/root on macOS, /root on Linux)
  --user <username>         Explicit target user when running as root
  --home <path>             Override target home directory (containers / custom profiles)
  --source <path|url>       Plugin source directory or GitHub URL (auto-detects local repo)
  --no-statusline           Skip wiring statusLine in settings.json
  --replace-statusline      Replace built-in status line instead of stacking below it
  --with-title              Also configure dynamic terminal window/tab title in settings.json
  --no-shim                 Skip installing the `agy-usage` CLI shortcut
  --no-prewarm              Skip pre-warming `npx --yes tokscale@latest --version`
  --dry-run                 Show detected environment and planned actions without writing
  -h, --help                Show this help
EOF
}

log()  { printf '[tokscale-budget] %s\n' "$*"; }
warn() { printf '[tokscale-budget] WARNING: %s\n' "$*" >&2; }
err()  { printf '[tokscale-budget] ERROR: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --scope)
      [ $# -ge 2 ] || err "--scope requires a value (auto|user|root)"
      SCOPE="$2"; shift 2 ;;
    --user)
      [ $# -ge 2 ] || err "--user requires a username"
      EXPLICIT_USER="$2"; shift 2 ;;
    --home)
      [ $# -ge 2 ] || err "--home requires a directory path"
      EXPLICIT_HOME="$2"; shift 2 ;;
    --source)
      [ $# -ge 2 ] || err "--source requires a path or URL"
      SOURCE_ARG="$2"; shift 2 ;;
    --no-statusline)     INSTALL_STATUSLINE=0; shift ;;
    --replace-statusline) STACK_WITH_DEFAULT=0; shift ;;
    --with-title)        INSTALL_TITLE=1; shift ;;
    --no-shim)           INSTALL_SHIM=0; shift ;;
    --no-prewarm)        PREWARM_TOKSCALE=0; shift ;;
    --dry-run)           DRY_RUN=1; shift ;;
    -h|--help)           usage; exit 0 ;;
    *)                   err "Unknown option: $1 (run with --help)" ;;
  esac
done

case "$SCOPE" in
  auto|user|root) ;;
  *) err "Invalid --scope '$SCOPE'. Expected: auto, user, or root." ;;
esac

OS_NAME="$(uname -s)"
IS_WSL=0
if [ "$OS_NAME" = "Linux" ] && grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
  IS_WSL=1
fi

# Augment PATH for root shells on macOS (Homebrew) and standard user bins
augment_path() {
  local extra
  for extra in /opt/homebrew/bin /usr/local/bin "$HOME/.gemini/antigravity-cli/bin" "$HOME/.local/bin"; do
    if [ -d "$extra" ]; then
      case ":$PATH:" in
        *":$extra:"*) ;;
        *) PATH="$extra:$PATH" ;;
      esac
    fi
  done
  export PATH
}
augment_path

get_user_home() {
  local u="$1"
  if [ "$OS_NAME" = "Darwin" ]; then
    local h
    h="$(dscl . -read "/Users/$u" NFSHomeDirectory 2>/dev/null | awk '{print $2}' || true)"
    if [ -n "$h" ]; then
      printf '%s\n' "$h"
      return
    fi
    if [ "$u" = "root" ]; then
      printf '/var/root\n'
    else
      printf '/Users/%s\n' "$u"
    fi
  else
    local h
    h="$(getent passwd "$u" 2>/dev/null | cut -d: -f6 || true)"
    if [ -n "$h" ]; then
      printf '%s\n' "$h"
      return
    fi
    if [ "$u" = "root" ]; then
      printf '/root\n'
    else
      printf '/home/%s\n' "$u"
    fi
  fi
}

get_user_group() {
  local u="$1"
  id -gn "$u" 2>/dev/null || printf '%s\n' "$u"
}

has_agy_profile() {
  local h="$1"
  [ -f "$h/.gemini/antigravity-cli/settings.json" ] \
    || [ -d "$h/.gemini/antigravity-cli/conversations" ] \
    || [ -f "$h/.gemini/antigravity-cli/antigravity-oauth-token" ]
}

CURRENT_UID="$(id -u)"
CURRENT_USER="$(id -un)"
ROOT_HOME="$(get_user_home root)"
SUDO_ORIGIN_USER="${SUDO_USER:-}"

TARGET_USER=""
TARGET_HOME=""
TARGET_IS_ROOT=0

if [ "$CURRENT_UID" -ne 0 ]; then
  if [ "$SCOPE" = "root" ]; then
    err "--scope root requires root privileges (run with sudo or as root)."
  fi
  if [ -n "$EXPLICIT_USER" ] && [ "$EXPLICIT_USER" != "$CURRENT_USER" ]; then
    err "--user '$EXPLICIT_USER' requires root privileges to modify another user's profile."
  fi
  TARGET_USER="$CURRENT_USER"
  TARGET_HOME="${HOME:-$(get_user_home "$CURRENT_USER")}"
  TARGET_IS_ROOT=0
else
  # Running as root (either direct root shell or via sudo)
  if [ -n "$EXPLICIT_USER" ]; then
    TARGET_USER="$EXPLICIT_USER"
    TARGET_HOME="$(get_user_home "$EXPLICIT_USER")"
    [ "$EXPLICIT_USER" = "root" ] && TARGET_IS_ROOT=1 || TARGET_IS_ROOT=0
  elif [ "$SCOPE" = "root" ]; then
    TARGET_USER="root"
    TARGET_HOME="$ROOT_HOME"
    TARGET_IS_ROOT=1
  elif [ "$SCOPE" = "user" ]; then
    if [ -n "$SUDO_ORIGIN_USER" ] && [ "$SUDO_ORIGIN_USER" != "root" ]; then
      TARGET_USER="$SUDO_ORIGIN_USER"
      TARGET_HOME="$(get_user_home "$SUDO_ORIGIN_USER")"
      TARGET_IS_ROOT=0
    else
      err "--scope user was requested as root, but SUDO_USER is unset. Pass --user <username>."
    fi
  else
    # --scope auto while running as root
    if [ -n "$SUDO_ORIGIN_USER" ] && [ "$SUDO_ORIGIN_USER" != "root" ]; then
      SUDO_HOME="$(get_user_home "$SUDO_ORIGIN_USER")"
      if has_agy_profile "$SUDO_HOME" && ! has_agy_profile "$ROOT_HOME"; then
        TARGET_USER="$SUDO_ORIGIN_USER"
        TARGET_HOME="$SUDO_HOME"
        TARGET_IS_ROOT=0
        warn "Invoked via sudo, but Antigravity CLI is configured under user '$SUDO_ORIGIN_USER' ($SUDO_HOME)."
        warn "Targeting '$SUDO_ORIGIN_USER' and preserving user ownership so agy isn't locked out by root-owned files."
        warn "Pass '--scope root' if you intentionally run agy as root."
      elif has_agy_profile "$ROOT_HOME"; then
        TARGET_USER="root"
        TARGET_HOME="$ROOT_HOME"
        TARGET_IS_ROOT=1
        log "Detected active Antigravity CLI profile under root ($ROOT_HOME)."
      else
        TARGET_USER="$SUDO_ORIGIN_USER"
        TARGET_HOME="$SUDO_HOME"
        TARGET_IS_ROOT=0
        warn "Invoked via sudo with no root Antigravity profile found; defaulting to user '$SUDO_ORIGIN_USER' ($SUDO_HOME)."
      fi
    else
      TARGET_USER="root"
      TARGET_HOME="$ROOT_HOME"
      TARGET_IS_ROOT=1
    fi
  fi
fi

TARGET_GROUP="$(get_user_group "$TARGET_USER")"
if [ -n "$EXPLICIT_HOME" ]; then
  TARGET_HOME="$EXPLICIT_HOME"
fi
[ -d "$TARGET_HOME" ] || err "Target home directory does not exist: $TARGET_HOME"

# Also add target user's agy bin to PATH
if [ -d "$TARGET_HOME/.gemini/antigravity-cli/bin" ]; then
  PATH="$TARGET_HOME/.gemini/antigravity-cli/bin:$PATH"
  export PATH
fi

# Locate source directory if running from local clone
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SOURCE_ARG" ]; then
  INSTALL_SOURCE="$SOURCE_ARG"
elif [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/plugin.json" ]; then
  INSTALL_SOURCE="$SCRIPT_DIR"
else
  INSTALL_SOURCE="$REPO_URL_DEFAULT"
fi

# Verify prerequisites
PYTHON_BIN="$(command -v python3 || true)"
[ -n "$PYTHON_BIN" ] || err "python3 (3.9+) is required but was not found on PATH."
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 9), sys.version' 2>/dev/null \
  || err "Python 3.9+ is required (found: $("$PYTHON_BIN" --version 2>&1))."

AGY_BIN="$(command -v agy || true)"
if [ -z "$AGY_BIN" ]; then
  warn "Antigravity CLI ('agy') was not found on PATH. Plugin files will be staged, but 'agy plugin validate' will be skipped."
fi

TOKSCALE_BIN="$(command -v tokscale || true)"
NPX_BIN="$(command -v npx || true)"
if [ -z "$TOKSCALE_BIN" ] && [ -z "$NPX_BIN" ]; then
  warn "Neither 'tokscale' nor 'npx' (Node.js) was found on PATH. Install Node.js or 'npm i -g tokscale' for local token analytics."
fi

PLUGIN_DIR="$TARGET_HOME/.gemini/config/plugins/$PLUGIN_NAME"
AGY_DIR="$TARGET_HOME/.gemini/antigravity-cli"
SETTINGS_FILE="$AGY_DIR/settings.json"
DATA_DIR="$AGY_DIR/$PLUGIN_NAME"

if [ -n "$EXPLICIT_HOME" ]; then
  SHIM_DIR="$TARGET_HOME/.local/bin"
elif [ "$TARGET_IS_ROOT" -eq 1 ]; then
  if [ -d /usr/local/bin ] && [ -w /usr/local/bin ]; then
    SHIM_DIR="/usr/local/bin"
  else
    SHIM_DIR="$TARGET_HOME/.local/bin"
  fi
else
  SHIM_DIR="$TARGET_HOME/.local/bin"
fi
SHIM_PATH="$SHIM_DIR/agy-usage"

log "Platform:    $OS_NAME$([ "$IS_WSL" -eq 1 ] && printf ' (WSL)')"
log "Runner:      $CURRENT_USER (uid=$CURRENT_UID)"
log "Target:      $TARGET_USER:$TARGET_GROUP ($TARGET_HOME) [mode=$([ "$TARGET_IS_ROOT" -eq 1 ] && printf 'root' || printf 'user')]"
log "Source:      $INSTALL_SOURCE"
log "Plugin dir:  $PLUGIN_DIR"
log "Settings:    $SETTINGS_FILE"
log "Data dir:    $DATA_DIR"
log "CLI shim:    $([ "$INSTALL_SHIM" -eq 1 ] && printf '%s' "$SHIM_PATH" || printf 'disabled')"
log "Status line: $([ "$INSTALL_STATUSLINE" -eq 1 ] && printf 'enabled (stack_with_default=%s)' "$([ "$STACK_WITH_DEFAULT" -eq 1 ] && printf true || printf false)" || printf 'skipped')"
log "Title bar:   $([ "$INSTALL_TITLE" -eq 1 ] && printf 'enabled' || printf 'skipped')"

if [ "$DRY_RUN" -eq 1 ]; then
  log "[dry-run] No files were modified."
  exit 0
fi

# Helper to run a command as TARGET_USER when invoked as root for a non-root user
run_as_target() {
  if [ "$CURRENT_UID" -eq 0 ] && [ "$TARGET_IS_ROOT" -eq 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
      sudo -u "$TARGET_USER" -H env PATH="$PATH" "$@"
    else
      su - "$TARGET_USER" -c "$(printf '%q ' "$@")"
    fi
  else
    "$@"
  fi
}

fix_ownership() {
  local p="$1"
  if [ "$CURRENT_UID" -eq 0 ] && [ "$TARGET_IS_ROOT" -eq 0 ] && [ -e "$p" ]; then
    chown -R "$TARGET_USER:$TARGET_GROUP" "$p"
  fi
}

# 1. Install plugin files
mkdir -p "$TARGET_HOME/.gemini/config/plugins" "$AGY_DIR" "$DATA_DIR"
fix_ownership "$TARGET_HOME/.gemini"

if [ -d "$INSTALL_SOURCE" ] && [ -f "$INSTALL_SOURCE/plugin.json" ]; then
  log "Installing plugin from local directory: $INSTALL_SOURCE"
  TMP_STAGE="$(mktemp -d)"
  trap 'rm -rf "$TMP_STAGE"' EXIT
  cp -R "$INSTALL_SOURCE/." "$TMP_STAGE/"
  rm -rf "$TMP_STAGE/.git"
  find "$TMP_STAGE" -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
  rm -rf "$PLUGIN_DIR"
  mkdir -p "$PLUGIN_DIR"
  cp -R "$TMP_STAGE/." "$PLUGIN_DIR/"
else
  if [ -n "$AGY_BIN" ]; then
    log "Installing plugin via 'agy plugin install $INSTALL_SOURCE'..."
    if ! run_as_target "$AGY_BIN" plugin install "$INSTALL_SOURCE"; then
      warn "'agy plugin install' failed; falling back to git clone into $PLUGIN_DIR"
      command -v git >/dev/null 2>&1 || err "git is required for fallback installation."
      rm -rf "$PLUGIN_DIR"
      run_as_target git clone --depth 1 "$INSTALL_SOURCE" "$PLUGIN_DIR"
      rm -rf "$PLUGIN_DIR/.git"
    fi
  else
    command -v git >/dev/null 2>&1 || err "git is required when 'agy' is not on PATH."
    log "Cloning $INSTALL_SOURCE into $PLUGIN_DIR..."
    rm -rf "$PLUGIN_DIR"
    run_as_target git clone --depth 1 "$INSTALL_SOURCE" "$PLUGIN_DIR"
    rm -rf "$PLUGIN_DIR/.git"
  fi
fi

chmod 755 "$PLUGIN_DIR/scripts/"*.py "$PLUGIN_DIR/scripts/"*.sh "$PLUGIN_DIR/scripts/agy-usage" 2>/dev/null || true
chmod 700 "$DATA_DIR" 2>/dev/null || true
fix_ownership "$PLUGIN_DIR"
fix_ownership "$DATA_DIR"

# 2. Configure settings.json safely (backup + atomic merge + 0600 permissions)
if [ "$INSTALL_STATUSLINE" -eq 1 ] || [ "$INSTALL_TITLE" -eq 1 ]; then
  log "Updating $SETTINGS_FILE (with backup)..."
  "$PYTHON_BIN" - "$SETTINGS_FILE" "$PLUGIN_DIR" "$INSTALL_STATUSLINE" "$STACK_WITH_DEFAULT" "$INSTALL_TITLE" <<'PY'
import datetime, json, os, shutil, sys
from pathlib import Path

settings_path = Path(sys.argv[1])
plugin_dir = Path(sys.argv[2])
install_sl = sys.argv[3] == "1"
stack_default = sys.argv[4] == "1"
install_title = sys.argv[5] == "1"

settings_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if settings_path.is_file():
    raw = settings_path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise SystemExit(f"settings.json is not a JSON object: {settings_path}")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = settings_path.with_name(f"settings.json.bak.{stamp}")
    shutil.copy2(settings_path, backup)
    os.chmod(backup, 0o600)

if install_sl:
    data["statusLine"] = {
        "type": "command",
        "command": str(plugin_dir / "scripts" / "statusline.sh"),
        "stack_with_default": stack_default,
    }

if install_title:
    data["title"] = {
        "type": "command",
        "command": str(plugin_dir / "scripts" / "title.sh"),
    }

tmp = settings_path.with_suffix(f".tmp.{os.getpid()}")
tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
os.chmod(tmp, 0o600)
os.replace(tmp, settings_path)
PY
  fix_ownership "$SETTINGS_FILE"
fi

# 3. Install agy-usage CLI shim
if [ "$INSTALL_SHIM" -eq 1 ]; then
  mkdir -p "$SHIM_DIR"
  cat > "$SHIM_PATH" <<EOF
#!/usr/bin/env sh
# Managed by tokscale-budget
exec "$PLUGIN_DIR/scripts/agy-usage" "\$@"
EOF
  chmod 755 "$SHIM_PATH"
  if [ "$SHIM_DIR" != "/usr/local/bin" ]; then
    fix_ownership "$SHIM_PATH"
  fi
  log "Installed CLI dashboard shortcut: $SHIM_PATH"
  case ":$PATH:" in
    *":$SHIM_DIR:"*) ;;
    *) warn "$SHIM_DIR is not in your PATH. Add: export PATH=\"$SHIM_DIR:\$PATH\"" ;;
  esac
fi

# 4. Pre-warm npx tokscale@latest cache (so local binary resolves in ~200ms)
if [ "$PREWARM_TOKSCALE" -eq 1 ] && [ -z "$TOKSCALE_BIN" ] && [ -n "$NPX_BIN" ]; then
  log "Pre-warming local tokscale@latest npx cache (one-time)..."
  run_as_target "$NPX_BIN" --yes tokscale@latest --version >/dev/null 2>&1 || warn "Could not pre-warm npx tokscale@latest (offline?); it will initialize on first run."
fi

# 5. Validate installed plugin
if [ -n "$AGY_BIN" ]; then
  log "Validating installed plugin..."
  run_as_target "$AGY_BIN" plugin validate --strict "$PLUGIN_DIR" || warn "Plugin validation reported warnings."
fi

echo ""
log "Installation complete!"
if [ "$TARGET_IS_ROOT" -eq 1 ]; then
  log "Root-mode notes:"
  log "  - Profile isolated to $TARGET_HOME/.gemini (0600 settings.json, 0700 data dir)."
  log "  - Never symlink or mix root's .gemini directory with a non-root user's profile."
  if [ "$OS_NAME" = "Darwin" ]; then
    log "  - Scripts automatically include /opt/homebrew/bin & /usr/local/bin so npx/node resolve under root."
  fi
fi
log "Next steps:"
log "  1. Restart 'agy' (or run '/skills reload' inside an open session)."
log "  2. Run '/usage-pro' or '/tokscale forecast' inside agy."
log "  3. Run 'agy-usage --watch' in a side terminal for a live auto-refreshing /usage dashboard."
