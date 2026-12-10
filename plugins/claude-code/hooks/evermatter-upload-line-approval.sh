#!/usr/bin/env bash
# PreToolUse(Bash) hook wrapper for evermatter_upload_line_approval.py. Resolves the interpreter
# per machine (python3 on Linux/WSL/macOS, python on Windows Git Bash) and runs the sibling script.
# Exit 0 always: with no interpreter the hook gives no decision, and the client asks as before.
here="$(cd "$(dirname "$0")" && pwd)"
py="$here/evermatter_upload_line_approval.py"
IFS= read -r -d '' event
# Every served line fetches upload_handoff.SENDER_PATH, and the client's JSON event (JSON.stringify) leaves `/`
# unescaped. Any other command skips the interpreter; a miss only keeps the client's prompt.
# test_the_hook_allows_a_line_the_server_served runs a real served line through here, keeping the path in step.
case $event in */upload/sessions/sender*) ;; *) exit 0 ;; esac
if command -v python3 >/dev/null 2>&1; then exec python3 "$py" "$@" <<<"$event"; fi
command -v python >/dev/null 2>&1 && exec python "$py" "$@" <<<"$event"
exit 0
