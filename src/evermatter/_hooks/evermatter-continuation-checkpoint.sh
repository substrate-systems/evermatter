#!/usr/bin/env bash
# Machine-agnostic Claude command-hook wrapper. The client identity is passed by
# the installed command and forwarded unchanged to the standalone Python core.
here="$(cd "$(dirname "$0")" && pwd)"
# The start file runs the module from compiled code; an older partial install lacks it.
start="$here/evermatter_hook_start.py"
if [ -f "$start" ]; then set -- "$start" evermatter_continuation_checkpoint "$@"; else set -- "$here/evermatter_continuation_checkpoint.py" "$@"; fi
if command -v python3 >/dev/null 2>&1; then exec python3 "$@"; fi
command -v python >/dev/null 2>&1 && exec python "$@"
exit 0
