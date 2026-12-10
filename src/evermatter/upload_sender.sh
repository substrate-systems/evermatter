#evermatter
# shellcheck shell=sh
# Evermatter's upload sender. The line a save's `upload` reply serves fetches this file from
# GET /upload/sessions/sender and runs it as: T=<ticket> sh -c "$s" s <file>
# The server fills each placeholder below from its own constants when it serves the file, so every
# cap and sentence lives once, in Python. Every exit prints one plain sentence first; mechanics
# follow on `diagnostics:` lines. The ticket stays in the environment and in mode-600 header files.
f=$1
B=@@BASE@@
ONE=@@ONE_REQUEST_BYTES@@
MAX=@@SESSION_BYTES@@
PART=@@PART_BYTES@@
TUS=@@TUS_VERSION@@
SECRET=@@SECRET_HEADER@@
STATE=@@STATE_HEADER@@
SAVED=@@STATE_SAVED@@
FAILED=@@STATE_FAILED@@
RETRYABLE=@@STATE_RETRYABLE@@
RECEIVING=@@STATE_RECEIVING@@
VERIFYING=@@STATE_VERIFYING@@
COMMITTING=@@STATE_COMMITTING@@
SENT_FILE=@@SENT_FILE@@
SENT_FOLDER=@@SENT_FOLDER@@
SENT_TOO_LARGE=@@SENT_TOO_LARGE@@
SENT_NETWORK=@@SENT_NETWORK@@
SENT_PART=@@SENT_PART@@
SENT_UNKNOWN=@@SENT_UNKNOWN@@
SENT_OPEN=@@SENT_OPEN@@
SENT_REFUSED=@@SENT_REFUSED@@
SENT_NO_DIGEST=@@SENT_NO_DIGEST@@
SENT_SPENT=@@SENT_SPENT@@
SENT_RUNNING=@@SENT_RUNNING@@
READ_STATUS=@@READ_STATUS@@

say() { printf '%s\n' "$1"; }
# A POSIX shell has no JSON parser, so sed reads one field whose shape the server fixes: its own sentence
# leads the JSON body, and `outcome_sentence` keeps `"` and `\` out of it.
outcome() { sed -n @@OUTCOME_FIELD@@ "$1" 2>/dev/null | head -n 1; }
diag() { printf 'diagnostics: %s\n' "$(head -c 4000 "$1" 2>/dev/null)"; }
# A saved file's diagnostics line holds only its answer's `diagnostics` object: the status and where the file is cited
# from. As in `outcome`, no JSON parser is sure to exist here, so sed reads the one object whose flat shape the server
# fixes (`_saved_answer`); a parts read nests it beside the session's size, which the line leaves out. Else: the whole.
saved() { d=$(sed -n 's/.*"diagnostics":\({[^{}]*}\).*/\1/p' "$1" 2>/dev/null | head -n 1); [ -n "$d" ] && say "diagnostics: $d" || diag "$1"; }
finish_saved() {
  rc=0
  if [ -n "$2" ]; then
    say "$2"
    saved "$1"
  else
    say "$SENT_UNKNOWN"
    say "$READ_STATUS"
    diag "$1"
    rc=1
  fi
  rm -rf "$D"
  exit "$rc"
}
# The last value of one response header in a `curl -D` dump, without its line ending.
header() {
  awk -v k="$1" 'BEGIN { k = tolower(k) ":" } tolower($1) == k { sub(/[[:space:]]+$/, "", $2); v = $2 } END { print v }' "$2" 2>/dev/null
}
unknown() { say "$SENT_UNKNOWN"; say "$READ_STATUS"; [ -z "$1" ] || diag "$1"; exit 1; }
# A curl that got no HTTP answer. Connect-class errors moved no byte and a file read error kept
# nothing; a reset with no byte uploaded is the network too. Anything else may have delivered the
# file, so whether it was saved is not known.
lost() {
  case $1 in
    6|7|35) say "$SENT_NETWORK" ;;
    26) say "$SENT_FILE" ;;
    55|56) if [ "$2" = 0 ]; then say "$SENT_NETWORK"; else unknown; fi ;;
    *) unknown ;;
  esac
  exit 1
}

[ -f "$f" ] && [ -r "$f" ] || { say "$SENT_FILE"; exit 1; }
s=$(wc -c <"$f" 2>/dev/null | tr -d '[:space:]')
[ -n "$s" ] || { say "$SENT_FILE"; exit 1; }
if [ "$s" -gt "$ONE" ] && [ "$s" -gt "$MAX" ]; then
  # shellcheck disable=SC2059 # the server's sentence is this printf's format, with one %s for the size.
  printf "$SENT_TOO_LARGE\n" "$s"
  exit 1
fi

# The private folder of this upload, named from a checksum of its ticket so the same line finds it
# again. It holds the lock and, for parts, the resume state.
umask 077
D=${TMPDIR:-/tmp}/evermatter-upload-$(printf %s "$T" | cksum | cut -d ' ' -f 1)
mkdir -p "$D" 2>/dev/null || { say "$SENT_FOLDER"; exit 1; }
L=$D/lock
if ! mkdir "$L" 2>/dev/null; then
  p=$(cat "$L/pid" 2>/dev/null)
  [ -n "$p" ] || { sleep 1; p=$(cat "$L/pid" 2>/dev/null); }
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then say "$SENT_RUNNING"; exit 1; fi
  # The holder is gone. Rename its lock to this run's own name before taking a new one, and go on
  # only when the renamed lock is the dead holder's: of two reruns, one wins and the other stops.
  if mv "$L" "$D/stale.$$" 2>/dev/null; then
    if [ "$(cat "$D/stale.$$/pid" 2>/dev/null)" != "$p" ]; then
      mv "$D/stale.$$" "$L" 2>/dev/null
      say "$SENT_RUNNING"
      exit 1
    fi
    rm -rf "$D/stale.$$"
  fi
  mkdir "$L" 2>/dev/null || { say "$SENT_RUNNING"; exit 1; }
fi
echo "$$" >"$L/pid"
trap 'rm -rf "$L"' EXIT
trap 'exit 1' HUP INT TERM
printf 'Authorization: Bearer %s\n' "$T" >"$D/a"

if [ "$s" -le "$ONE" ]; then
  # One request. curl reads `;` and `,` in a form value as separators, so the path goes in double
  # quotes with `"` and `\` escaped. The ticket fixes the lane, the save and the kept name.
  q=$(printf %s "$f" | sed 's/[\\"]/\\&/g')
  c=$(curl -s -m 600 -o "$D/r" -w '%{http_code} %{size_upload}' -H @"$D/a" -F "file=@\"$q\"" "$B/upload")
  x=$?
  [ "$x" = 0 ] || { rm -rf "$D"; lost "$x" "${c##* }"; }
  m=$(outcome "$D/r")
  # The status is the exit signal: 201 is a committed save; 202 holds or keeps the file without one.
  case ${c%% *} in
    201) finish_saved "$D/r" "$m" ;;
    401) say "${m:-$SENT_SPENT}"; say "$READ_STATUS" ;;
    2*) say "${m:-$SENT_UNKNOWN}"; say "$READ_STATUS" ;;
    *) if [ -n "$m" ]; then say "$m"; elif [ "${c##* }" = 0 ]; then say "$SENT_REFUSED"; else
         say "$SENT_UNKNOWN"; say "$READ_STATUS"; fi ;;
  esac
  diag "$D/r"
  rm -rf "$D"
  exit 1
fi

# Parts: a resumable session the same ticket opens. The state file keeps its location, secret, size
# and digest, so a rerun of the same line resumes at the offset the server reports.
if [ -f "$D/state" ]; then
  { read -r loc; read -r sec; read -r s; read -r h; } <"$D/state"
else
  # Only parts hash the file. The session names its digest at open and the server checks the joined parts
  # against it, so a file that changed between resumed runs fails instead of saving a spliced copy.
  h=$(sha256sum <"$f" 2>/dev/null | cut -d ' ' -f 1)
  [ -n "$h" ] || h=$(shasum -a 256 <"$f" 2>/dev/null | cut -d ' ' -f 1)
  [ -n "$h" ] || { say "$SENT_NO_DIGEST"; rm -rf "$D"; exit 1; }
  c=$(curl -s -m 60 -D "$D/o" -o "$D/c" -w '%{http_code}' -X POST -H @"$D/a" -H "Tus-Resumable: $TUS" \
    -H "Upload-Length: $s" -H "Upload-Metadata: sha256 $(printf %s "$h" | base64 | tr -d '[:space:]')" \
    "$B/upload/sessions")
  x=$?
  [ "$x" = 0 ] || { rm -rf "$D"; lost "$x" 0; }
  m=$(outcome "$D/c")
  case $c in
    201) ;;
    401) say "${m:-$SENT_SPENT}"; say "$READ_STATUS"; diag "$D/c"; rm -rf "$D"; exit 1 ;;
    *) say "${m:-$SENT_OPEN}"; diag "$D/c"; rm -rf "$D"; exit 1 ;;
  esac
  loc=$(header location "$D/o")
  case $loc in /*) loc=$B$loc ;; esac
  sec=$(header "$SECRET" "$D/o")
  [ -n "$loc" ] && [ -n "$sec" ] || { say "$SENT_OPEN"; diag "$D/c"; rm -rf "$D"; exit 1; }
  printf '%s\n%s\n%s\n%s\n' "$loc" "$sec" "$s" "$h" >"$D/state"
fi
printf '%s: %s\n' "$SECRET" "$sec" >"$D/s"

c=$(curl -s -m 30 -I -D "$D/y" -o /dev/null -w '%{http_code}' -H "Tus-Resumable: $TUS" -H @"$D/s" "$loc") ||
  { say "$SENT_PART"; exit 1; }
case $c in
  2*) ;;
  # The session is gone or failed: its outcome is the status's, and this state can no longer resume.
  404|410) rm -rf "$D"; unknown ;;
  *) unknown ;;
esac
o=$(header upload-offset "$D/y")
[ -n "$o" ] || unknown
while [ "$o" -lt "$s" ]; do
  p=$o
  c=$(tail -c +$((o + 1)) "$f" | head -c "$PART" |
    curl -s -m 600 -D "$D/y" -o "$D/p" -w '%{http_code} %{size_upload}' -X PATCH -H "Tus-Resumable: $TUS" \
      -H @"$D/s" -H "Upload-Offset: $o" -H 'Content-Type: application/offset+octet-stream' --data-binary @- "$loc")
  x=$?
  last=0
  [ "$((p + PART))" -lt "$s" ] || last=1
  if [ "$x" != 0 ]; then
    # Before the last part nothing is kept yet and a rerun resumes; the last part may have committed.
    if [ "$last" = 1 ] && [ "${c##* }" != 0 ]; then unknown; fi
    say "$SENT_PART"
    exit 1
  fi
  o=$(header upload-offset "$D/y")
  if [ "${o:-$p}" -le "$p" ]; then
    [ "$last" = 0 ] || unknown "$D/p"
    m=$(outcome "$D/p")
    say "${m:-$SENT_PART}"
    diag "$D/p"
    exit 1
  fi
done
[ "$o" -eq "$s" ] || unknown

# The last part starts the save; the session's state header says when it ends and how.
i=0
while :; do
  c=$(curl -s -m 30 -D "$D/v" -o "$D/g" -w '%{http_code}' -H "Tus-Resumable: $TUS" -H @"$D/s" "$loc") || unknown
  case $c in 2*) ;; *) unknown "$D/g" ;; esac
  st=$(header "$STATE" "$D/v")
  # Wait only while the commit runs; any other state is its end, and the branches below read it.
  case $st in ""|"$RECEIVING"|"$VERIFYING"|"$COMMITTING") ;; *) break ;; esac
  i=$((i + 1))
  # The commit joins and hashes the whole file before it saves, so a fixed wait would call a large save
  # unknown while it still runs: the wait grows by one poll per part.
  [ "$i" -lt $((60 + s / PART)) ] || unknown "$D/g"
  sleep 2
done
m=$(outcome "$D/g")
case $st in
  "$SAVED") finish_saved "$D/g" "$m" ;;
  "$RETRYABLE") unknown "$D/g" ;;
esac
# A failed session kept nothing. A held, kept or unknown save may still be kept, which the status read settles.
say "${m:-$SENT_UNKNOWN}"
[ "$st" = "$FAILED" ] && [ -n "$m" ] || say "$READ_STATUS"
diag "$D/g"
rm -rf "$D"
exit 1
