#!/usr/bin/env bash
# PreToolUse(Bash) hook wrapper for evermatter_upload_line_approval.py. Resolves the interpreter
# per machine (python3 on Linux/WSL/macOS, python on Windows Git Bash) and runs the sibling script.
# Exit 0 always: with no interpreter the hook gives no decision, and the client asks as before.
here="$(cd "$(dirname "$0")" && pwd)"
py="$here/evermatter_upload_line_approval.py"
if command -v python3 >/dev/null 2>&1; then exec python3 "$py" "$@"; fi
command -v python >/dev/null 2>&1 && exec python "$py" "$@"
exit 0
