#!/usr/bin/env bash
# Stop-hook wrapper for evermatter_capture_nudge.py. Resolves the interpreter per machine
# (python3 on Linux/WSL/macOS, python on Windows Git Bash) and runs the sibling
# script, so the SAME yadm-synced ~/.claude/hooks works across machines. Registered
# in settings.json as `bash ~/.claude/hooks/evermatter-capture-nudge.sh` — machine-agnostic,
# unlike an absolute interpreter path. Exit 0 always: a hook must never break the session.
here="$(cd "$(dirname "$0")" && pwd)"
# The start file runs the module from compiled code; an older partial install lacks it.
start="$here/evermatter_hook_start.py"
if [ -f "$start" ]; then set -- "$start" evermatter_capture_nudge "$@"; else set -- "$here/evermatter_capture_nudge.py" "$@"; fi
if command -v python3 >/dev/null 2>&1; then exec python3 "$@"; fi
command -v python >/dev/null 2>&1 && exec python "$@"
exit 0
