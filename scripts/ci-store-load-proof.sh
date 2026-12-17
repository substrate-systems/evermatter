#!/usr/bin/env bash
set -euo pipefail

case "$1" in
  run)
    name=$2
    shift 2
    if "$@" > "$RUNNER_TEMP/$name.log" 2>&1; then
      echo "Drill step passed."
    else
      status=$?
      echo "Drill step failed."
      if [[ -n "$REPORT_RECIPIENT" ]]; then
        echo "Check the encrypted log when the upload finishes."
      fi
      exit "$status"
    fi
    ;;
  seal)
    shift
    if [[ -z "$REPORT_RECIPIENT" ]]; then
      exit 0
    fi
    if ! command -v age >/dev/null; then
      scripts/ci-apt-install.sh age
    fi
    for path in "$@"; do
      if [[ -f "$path" ]]; then
        age --encrypt --recipient "$REPORT_RECIPIENT" --output "$path.age" "$path"
      fi
    done
    ;;
  *)
    echo "Expected run or seal." >&2
    exit 2
    ;;
esac
