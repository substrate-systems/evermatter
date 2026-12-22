"""The send line that an earlier release served, rebuilt for tests of the sender that this release keeps.

A line issued before a cell moves still fetches the sender and runs it, so the sender must keep working for the
rollout window (return-upload-values-not-commands D3). These builders are the earlier release's, unchanged: they
read the kept sender, its digest and its sentences from `upload_handoff`, and a test runs the line they return as
an agent of that release did. No server reply carries such a line any more.

Follow-up task 4.3 of return-upload-values-not-commands deletes the kept sender, its routes and its digest pin; it
deletes this module and every test that imports it in the same change.
"""

from __future__ import annotations

import hashlib
import re
import shlex

from evermatter import upload_sessions
from evermatter.upload_handoff import (
    _CLOUD_ALREADY_SAVED,
    _CLOUD_RETAINED,
    _CLOUD_SAVED,
    _NO_DIGEST,
    _NO_REACH,
    _NOT_KEPT,
    _READ_STATUS,
    _REFUSED,
    _SENT_FILE,
    _SENT_NETWORK,
    KEPT_SENDER,
    SENDER_PATH,
    SENT_UNKNOWN,
    UPLOAD_FOLDER,
    _gateway_arms,
    _sh,
    render_sender,
)

_NO_CURL = "this sandbox has no curl"
_UNFINISHED = "this sandbox could not complete its request to Evermatter"


def _shell_path(path: str) -> str:
    """The path as one single-quoted shell word that the egress scrubber leaves unchanged.

    The scrubber rewrites a run of `_ENTROPY_MIN_LEN` token characters that looks random, so an empty
    quoted string splits every such run; the shell joins the pieces back into the same path.
    """
    from evermatter.governance.scrubber import _ENTROPY_MIN_LEN, TOKEN_CHARACTER

    pieces, run = [], 0
    for character in path:
        if character == "'":
            pieces.append("'\\''")
            run = 0
            continue
        if re.fullmatch(TOKEN_CHARACTER, character):
            if run == _ENTROPY_MIN_LEN - 1:
                pieces.append("''")
                run = 0
            run += 1
        else:
            run = 0
        pieces.append(character)
    return "'" + "".join(pieces) + "'"


def sender_line(endpoint: str, path: str, credential: str, *, cloud: bool) -> str:
    """Fetch the sender, and run it on the file only when the fetch succeeded and its SHA-256 is the sender's.

    Piping the fetch into a shell would run an empty script after a failed fetch and half a script after
    a cut one. The pinned digest keeps a page or a sender this server did not render from running with the
    ticket. The line runs in a subshell, as the inline Cloud line does: its `exit` and its variables stay out of
    an agent's persistent shell. A failure prints `_NOT_KEPT` with its reason, then curl's exit code and the status
    read as diagnostics, and `! printf` fails the line.

    The Cloud form first runs the copy a cut run kept in the upload's folder, once its digest matches: the gateway
    refuses a fetch once the 900-second handoff has ended, while the session lives on. Otherwise it fetches with the
    ticket, which curl reads from standard input, and passes the bytes as S for the sender to keep.
    """
    base = endpoint.removesuffix("/upload")
    digest = hashlib.sha256(render_sender(cloud=cloud).encode("utf-8")).hexdigest()
    # The case reads curl's exit and the fetched file's digest together: 0 with the pinned digest runs it (both
    # tools print "<digest>  -"), 0 with no digest is a sandbox with no hash tool, 127 is a shell with no curl,
    # and 6, 7, 28, 35 and 56 (a proxy that refuses the tunnel) got no answer from the server. Only an HTTP
    # refusal (22 under -f) or a page that is not this sender is Evermatter's refusal: any other exit, such as 60
    # behind a proxy that inspects TLS, is the sandbox's request failing. curl's `2>&1` costs 7 characters fewer
    # than `2>/dev/null` in the 850-character personal line: `-s` prints nothing to stderr, and a shell's "not
    # found" that lands in the fetched text fails the digest, so it never runs.
    report = _sh(_NOT_KEPT + r"\ndiagnostics: curl exit %s\n%s\n")
    hashed = 'h=$(printf %s "$s"|(sha256sum||shasum -a 256)2>/dev/null)||h=;'
    if cloud:
        # The sender names this folder from the same ticket: the prefix and SHA-256 of the whole ticket string.
        kept = f'"${{TMPDIR:-/tmp}}"/{UPLOAD_FOLDER}{hashlib.sha256(credential.encode()).hexdigest()}/{KEPT_SENDER}'
        # The fetch writes its status after a `#`: a refusal's status picks the gateway's own sentence (as 22/429),
        # and the `#` comes off the sender's bytes before they are hashed.
        fetch = (f"T={_sh(credential)};k(){{ {hashed}}};s=$(cat {kept} 2>/dev/null);k;case $h in {digest}*);;*)"
                 f"s=$(printf 'Authorization: Bearer %s\\n' \"$T\"|curl -fsm60 -w'#%{{http_code}}' -H@- "
                 f"\"$b\"{SENDER_PATH} 2>&1)||x=$?;c=${{s##*#}};s=${{s%#*}};[ $x = 22 ]&&x=22/$c;k;esac;")
        run = f'S=$s T=$T sh -c "$s" s {_shell_path(path)} "$b"'
    else:
        fetch = f's=$(curl -fsm60 "$b"{SENDER_PATH} 2>&1)||x=$?;{hashed}'
        run = f'T={_sh(credential)} sh -c "$s" s {_shell_path(path)} "$b"'
    return (f"(b={_sh(base)};x=0;{fetch}case $x/$h in "
            f"0/{digest}*){run};exit;;"
            f"0/)m={_sh(_NO_DIGEST)};;127/*)m={_sh(_NO_CURL)};;[67]/*|28/*|35/*|56/*)m={_sh(_NO_REACH)};;"
            # On Cloud a gateway answer that is no refusal of the ticket or file, such as busy, takes its sentence from
            # the Cloud lines' one table; the refusals read as Evermatter's refusal below.
            + (_gateway_arms(lambda status, _: f"22/{status}/*", lambda answer: f"m={_sh(answer.sentence.rstrip('.'))}",
                             carried=False) if cloud else "")
            + f"0/*|22/*)m={_sh(_REFUSED)};;*)m={_sh(_UNFINISHED)};esac;"
            f"! printf {report} \"$m\" $x {_sh(_READ_STATUS)})")


def cloud_line(endpoint: str, path: str, cap: int, credential: str) -> str:
    """The inline Cloud line: one request with the file, its outcome first, the gateway's own answers in sentences.

    Only a cell whose session switch is off serves it; a session cell serves the sender line. The subshell lets
    the line `exit` without closing the agent's shell. The gateway validates the answer and relays the cell's
    upload verdict. A client without header write-out reads status.
    """
    over = _NOT_KEPT % f"the file is $s bytes, over Evermatter Cloud's limit of {cap:,} bytes"
    # curl reads `"` and `\` inside a quoted form value as escapes; only a path holding one pays for the sed.
    escape = any(character in path for character in '"\\')
    quoted = r"""q=$(printf %s "$f"|sed 's/[\\"]/\\&/g');""" if escape else ""
    return (
        f"(T={_sh(credential)};f={_shell_path(path)};j={_sh(_READ_STATUS)};"
        # `$s` stays unquoted in the test, so a `wc` that pads its count still compares as a number.
        f"[ -f \"$f\" ]&&s=$(wc -c 2>/dev/null<\"$f\")||{{ echo {_sh(_SENT_FILE)};echo \"$j\";exit 1;}};"
        f'[ $s -le {cap} ]||{{ echo "{over}";exit 1;}};{quoted}'
        r"""x=0;r=$(printf 'Authorization: Bearer %s\n' "$T"|curl -sm600 -H@- """
        # A `-w` value that starts with `@` names a file to read the format from, so the marker leads with `#`.
        f'-F"file=@\\"${"q" if escape else "f"}\\"" -w\'#%{{http_code}}/%header{{{upload_sessions.STATE_HEADER}}}\' '
        f'{shlex.quote(endpoint)} 2>/dev/null)||{{ x=$?;r=;}};'
        "b=${r%#*};"
        f"n={_sh(SENT_UNKNOWN)} e=1 k=1;case $x/${{r##*#}} in "
        f"0/201/{upload_sessions.STATE_SAVED})n={_sh(_CLOUD_SAVED)} e=0 k=;;"
        f"0/201/{upload_sessions.STATE_ALREADY_SAVED})n={_sh(_CLOUD_ALREADY_SAVED)} e=0 k=;;"
        f"0/202/{upload_sessions.STATE_HELD}|0/202/{upload_sessions.STATE_KEPT})n={_sh(_CLOUD_RETAINED)};;"
        f"[67]/*|35/*)n={_sh(_SENT_NETWORK)} k=;;"
        + _gateway_arms(lambda status, _: f"0/{status}/*",
                        lambda answer: f"n={_sh(answer.sentence)}" + ("" if answer.status_read else " k="))
        + "esac;"
        'echo "$n";[ -z "$k" ]||echo "$j";printf \'diagnostics: %s\\n\' "$b";exit "$e")'
    )


def earlier_line(send: dict, path: str, *, cloud: bool = False, inline_cap: int | None = None) -> str:
    """The line the earlier release served for a reply's `send` values and a file path.

    A personal server and a Cloud cell that serves sessions served the sender line. A Cloud cell with sessions off
    served the inline line, which `inline_cap` (the gateway's limit) selects.
    """
    if inline_cap is not None:
        return cloud_line(send["url"], path, inline_cap, send["ticket"])
    return sender_line(send["url"], path, send["ticket"], cloud=cloud)
