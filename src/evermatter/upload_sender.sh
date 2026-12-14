#evermatter
# shellcheck shell=sh
# Evermatter's upload sender. The line a save's `upload` reply serves fetches this file from
# GET /upload/sessions/sender and runs it as: T=<ticket> sh -c "$s" s <file> <base>
# The base is an argument, so these bytes and their digest are the same for every login of a server.
# The server fills each placeholder below from its own constants when it serves the file, so every
# cap and sentence lives once, in Python. Every exit prints one plain sentence first; mechanics
# follow on `diagnostics:` lines. The ticket stays in the environment and in mode-600 header files, and so
# do the length and digest that reopen its session: no other user reads them in a process list.
# A Cloud cell serves the Cloud form, CLOUD=1: its gateway relays the state header and the tus headers only,
# so that form reads its verdict from the state and prints the gateway's own answers in sentences.
f=$1
B=$2
CLOUD=@@CLOUD@@
FOLDER=@@UPLOAD_FOLDER@@
COPY=@@KEPT_SENDER@@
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
SENT_CHANGED=@@SENT_CHANGED@@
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
RECEIPT=@@RECEIPT_HEADER@@
OUTCOME=@@OUTCOME_HEADER@@
REOPEN=@@RETRY_OPEN@@
ALREADY=@@STATE_ALREADY_SAVED@@
HELD=@@STATE_HELD@@
KEPT=@@STATE_KEPT@@
C_SAVED=@@CLOUD_SAVED@@
C_ALREADY=@@CLOUD_ALREADY_SAVED@@
C_RETAINED=@@CLOUD_RETAINED@@
C_ENDED=@@CLOUD_ENDED@@
NO_RERUN=@@NO_RERUN@@

say() { printf '%s\n' "$1"; }
# The save's verdict sentence: a personal server sends its own; on Cloud the state names the Cloud line's.
outcome() {
  if [ -z "$CLOUD" ]; then header "$OUTCOME" "$1"; return; fi
  case $(header "$STATE" "$1") in
    "$SAVED") say "$C_SAVED" ;;
    "$ALREADY") say "$C_ALREADY" ;;
    "$HELD"|"$KEPT") say "$C_RETAINED" ;;
  esac
}
# Cloud only: the gateway's own answers carry no state of the cell's, so they print the Cloud line's sentences
# and the status read. The server fills the arms from the table that the inline Cloud line also reads. A status
# that refuses the ticket or the file is the gateway's only on a request that carries them, which passes a
# second word.
# The fill is a whole command, so a shell linter can parse this template.
answer() { @@GATEWAY_ANSWERS@@; }
gateway() {
  [ -n "$CLOUD" ] || return 1
  answer "$1" "$2" || return 1
  say "$READ_STATUS"
}
# Cloud only: whether the gateway's own refusal ends this upload, given its status and its headers' file. The
# server fills the test from the table that the three-step open line also reads.
ended() { @@ENDED@@; }
diag() { printf 'diagnostics: %s\n' "$(head -c 4000 "$1" 2>/dev/null)"; }
finish_saved() {
  rc=0
  if [ -n "$2" ]; then
    say "$2"
    d=$(header "$RECEIPT" "$3")
    if [ -n "$d" ]; then say "diagnostics: $d"; else say "$READ_STATUS"; fi
  else
    say "$SENT_UNKNOWN"
    say "$READ_STATUS"
    diag "$1"
    rc=1
  fi
  clean_upload
  exit "$rc"
}
# The last value of one response header in a `curl -D` dump, without its line ending.
header() {
  awk -v k="$1" 'BEGIN { k = tolower(k) ":" } tolower($1) == k { sub(/^[^ \t]+[ \t]*/, ""); sub(/\r$/, ""); v = $0 } END { print v }' "$2" 2>/dev/null
}
unknown() { say "$SENT_UNKNOWN"; say "$READ_STATUS"; [ -z "$1" ] || diag "$1"; exit 1; }
unreadable() { say "$SENT_FILE"; say "$READ_STATUS"; exit 1; }
changed() { say "$SENT_CHANGED"; say "$READ_STATUS"; exit 1; }
no_workspace() { say "$SENT_FOLDER"; say "$READ_STATUS"; exit 1; }
clean_upload() {
  # Files stay anchored to the verified folder even if its parent is renamed or replaced.
  find . ! -name . -prune ! -name lock -exec rm -rf {} + 2>/dev/null
  rm -rf "$L"
  trap - EXIT
  rmdir "$workspace" 2>/dev/null || :
}
# A curl that got no HTTP answer. Connect-class errors moved no byte and a file read error kept
# nothing; a reset with no byte uploaded is the network too. Anything else may have delivered the
# file, so whether it was saved is not known.
lost() {
  case $1 in
    6|7|35) say "$SENT_NETWORK" ;;
    26) unreadable ;;
    55|56) if [ "$2" = 0 ]; then say "$SENT_NETWORK"; else unknown; fi ;;
    *) unknown ;;
  esac
  exit 1
}

[ -f "$f" ] && [ -r "$f" ] || unreadable
s=$({ wc -c <"$f"; } 2>/dev/null | tr -d '[:space:]')
[ -n "$s" ] || unreadable

# The private folder of this upload, named from the ticket's digest so the same line finds it
# again. It holds the lock and, for parts, the resume state.
umask 077
tmp=$(cd -P "${TMPDIR:-/tmp}" 2>/dev/null && pwd -P) || no_workspace
digest=$(printf %s "$T" | (sha256sum || shasum -a 256) 2>/dev/null) || no_workspace
workspace=${tmp%/}/$FOLDER${digest%% *}
mkdir "$workspace" 2>/dev/null || :
[ ! -L "$workspace" ] && cd -P "$workspace" 2>/dev/null && [ "$(pwd -P)" = "$workspace" ] || no_workspace
[ "$(find . -prune -type d -user "$(id -u)" -perm 700 -print 2>/dev/null)" = . ] || no_workspace
D=.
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
# The Cloud line passes the bytes it verified as S. Kept here under this upload's lock, they let a rerun resume
# after the handoff ends and a new fetch is refused; the final cleanup removes them with the rest.
if [ -n "$CLOUD" ] && [ -n "$S" ]; then
  { printf %s "$S" >"$D/$COPY.$$" && mv -f "$D/$COPY.$$" "$D/$COPY"; } 2>/dev/null
fi
resume=
if [ -f "$D/state" ]; then
  size_now=$s
  { read -r loc; read -r sec; read -r s; read -r h; } <"$D/state"
  [ "$size_now" = "$s" ] || changed
  resume=1
elif [ "$s" -gt "$ONE" ] && [ "$s" -gt "$MAX" ]; then
  # shellcheck disable=SC2059 # the server's sentence is this printf's format, with one %s for the size.
  printf "$SENT_TOO_LARGE\n" "$s"
  say "$READ_STATUS"
  clean_upload
  exit 1
fi
printf 'Authorization: Bearer %s\n' "$T" >"$D/a"

if [ "$s" -le "$ONE" ] && [ -z "$resume" ]; then
  # One request. curl reads `;` and `,` in a form value as separators, so the path goes in double
  # quotes with `"` and `\` escaped. The ticket fixes the lane, the save and the kept name.
  q=$(printf %s "$f" | sed 's/[\\"]/\\&/g')
  c=$(curl -s -m 600 -D "$D/v" -o "$D/r" -w '%{http_code} %{size_upload}' -H @"$D/a" -F "file=@\"$q\"" "$B/upload")
  x=$?
  [ "$x" = 0 ] || { clean_upload; lost "$x" "${c##* }"; }
  m=$(outcome "$D/v")
  # The status is the exit signal: 201 is a committed save; 202 holds or keeps the file without one.
  gateway "${c%% *}" file ||
  case ${c%% *} in
    201) finish_saved "$D/r" "$m" "$D/v" ;;
    401) say "${m:-$SENT_SPENT}"; say "$READ_STATUS" ;;
    2*) say "${m:-$SENT_UNKNOWN}"; say "$READ_STATUS" ;;
    *) if [ -n "$m" ]; then say "$m"; elif [ "${c##* }" = 0 ]; then say "$SENT_REFUSED"; say "$READ_STATUS"; else
         say "$SENT_UNKNOWN"; say "$READ_STATUS"; fi ;;
  esac
  diag "$D/r"
  clean_upload
  exit 1
fi

# Parts: a resumable session the same ticket opens. The state file keeps its location, secret, size
# and digest, so a rerun of the same line resumes at the offset the server reports.
# Rehash before resuming so the server's previously accepted prefix cannot hide a local change.
current=$(sha256sum <"$f" 2>/dev/null | cut -d ' ' -f 1)
[ -n "$current" ] || current=$(shasum -a 256 <"$f" 2>/dev/null | cut -d ' ' -f 1)
[ -n "$current" ] || { say "$SENT_NO_DIGEST"; exit 1; }
if [ -n "$resume" ]; then
  [ "$current" = "$h" ] || changed
else
  h=$current
  printf 'Upload-Length: %s\nUpload-Metadata: sha256 %s\n' "$s" "$(printf %s "$h" | base64 | tr -d '[:space:]')" >"$D/n"
  c=$(curl -s -m 60 -D "$D/o" -o "$D/c" -w '%{http_code}' -X POST -H @"$D/a" -H @"$D/n" -H "Tus-Resumable: $TUS" \
    "$B/upload/sessions")
  x=$?
  [ "$x" = 0 ] || { say "$SENT_OPEN"; say "$REOPEN"; clean_upload; exit 1; }
  m=$(outcome "$D/o")
  if gateway "$c" ticket; then diag "$D/c"; clean_upload; exit 1; fi
  case $c in
    201) ;;
    401) say "${m:-$SENT_SPENT}"; say "$READ_STATUS"; diag "$D/c"; clean_upload; exit 1 ;;
    # A rerun gets another answer only after a status that says to try later; any other refusal repeats.
    *) say "${m:-$SENT_OPEN}"; [ -n "$m" ] || case $c in @@RETRY_STATUSES@@) say "$REOPEN" ;; esac
       diag "$D/c"; clean_upload; exit 1 ;;
  esac
  loc=$(header location "$D/o")
  case $loc in /*) loc=$B$loc ;; esac
  sec=$(header "$SECRET" "$D/o")
  [ -n "$loc" ] && [ -n "$sec" ] || { say "$SENT_OPEN"; say "$REOPEN"; diag "$D/c"; clean_upload; exit 1; }
  printf '%s\n%s\n%s\n%s\n' "$loc" "$sec" "$s" "$h" >"$D/state"
fi
printf '%s: %s\n' "$SECRET" "$sec" >"$D/s"

c=$(curl -s -m 30 -I -D "$D/y" -o /dev/null -w '%{http_code}' -H "Tus-Resumable: $TUS" -H @"$D/s" "$loc") ||
  { say "$SENT_PART"; exit 1; }
case $CLOUD/$c in
  */2*) ;;
  # The session is gone or failed: its outcome is the status's, and this state can no longer resume.
  /404|/410) clean_upload; unknown ;;
  /*) unknown ;;
  # Cloud keeps this state through every refusal but the gateway's own end of the upload: its secret cannot be
  # recovered once its file is gone, and the ticket cannot open a second session. Only a bare 401, 404 or 410,
  # which the gateway may give for the moment, and a "try later" status can change on a rerun.
  *) if ended "$c" "$D/y"; then say "$C_ENDED"; say "$READ_STATUS"; clean_upload; exit 1; fi
     gateway "$c" && exit 1
     say "$SENT_UNKNOWN"; say "$READ_STATUS"
     case $c in @@RERUN_STATUSES@@) say "$REOPEN" ;; *) say "$NO_RERUN" ;; esac
     exit 1 ;;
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
    gateway "${c%% *}" && exit 1
    [ "$last" = 0 ] || unknown "$D/p"
    m=$(outcome "$D/y")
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
  case $c in 2*) ;; *) gateway "$c" && exit 1; unknown "$D/g" ;; esac
  st=$(header "$STATE" "$D/v")
  # Wait only while the commit runs; any other state is its end, and the branches below read it.
  case $st in ""|"$RECEIVING"|"$VERIFYING"|"$COMMITTING") ;; *) break ;; esac
  i=$((i + 1))
  # The commit joins and hashes the whole file before it saves, so a fixed wait would call a large save
  # unknown while it still runs: the wait grows by one poll per part.
  [ "$i" -lt $((60 + s / PART)) ] || unknown "$D/g"
  sleep 2
done
m=$(outcome "$D/v")
case $st in
  "$SAVED") finish_saved "$D/g" "$m" "$D/v" ;;
  "$RETRYABLE") unknown "$D/g" ;;
esac
# A failed session kept nothing. A held, kept or unknown save may still be kept, which the status read settles.
say "${m:-$SENT_UNKNOWN}"
[ "$st" = "$FAILED" ] && [ -n "$m" ] || say "$READ_STATUS"
diag "$D/g"
clean_upload
exit 1
