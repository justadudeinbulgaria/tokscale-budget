#!/usr/bin/env sh
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PYTHON_BIN="$(command -v python3 2>/dev/null || echo /usr/bin/python3)"
exec "$PYTHON_BIN" "$SCRIPT_DIR/statusline.py"
