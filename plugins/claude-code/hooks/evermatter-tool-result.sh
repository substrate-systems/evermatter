#!/usr/bin/env bash
# PostToolUse-hook wrapper for evermatter_tool_result.py. Resolves the interpreter per machine
# (python3 on Linux/WSL/macOS, python on Windows Git Bash) and runs the sibling script, so the same
# synced hook directory works across machines. Exit 0 always: a hook must never break the session.
here="$(cd "$(dirname "$0")" && pwd)"
py="$here/evermatter_tool_result.py"
if command -v python3 >/dev/null 2>&1; then exec python3 "$py" "$@"; fi
command -v python >/dev/null 2>&1 && exec python "$py" "$@"
exit 0
