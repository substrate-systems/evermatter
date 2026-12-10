## Context

An agent on a sandboxed client holds many of its files only as paths on disk. The existing path to custody is `upload_files` plus a second save call: a five-step sequence the skill spells out. This change builds on `keep-originals-until-disk-full` and `send-large-uploads-in-parts`. The machinery the one-step route needs mostly exists:

- A ticket record binds the lane, an expected digest, a byte cap, the issuing session and a declared file, and can carry an Evidence `destination` (`prepare_upload`, `status_name`, `update_status`, `read_status` in `src/evermatter/upload_handoff.py`).
- The send route parses a fixed multipart form (`file`, `lane`, `hold`, `filename`, `sha256`). It admits from `Content-Length` before the ticket is spent and saves on arrival for a destination ticket. A send refused before it kept anything leaves the ticket usable, up to `MAX_SENDS` sends (`_ticket_admission`, `_hold_ticket_upload`, `_receive_ticket_upload`, `_save_on_arrival` in `src/evermatter/server_transfer.py`; `restore_ticket` in `src/evermatter/upload_handoff.py`).
- A resumable session exists on every lane of a personal server, and a held session saves on arrival (`src/evermatter/upload_sessions.py`; `_commit_held_session` in `src/evermatter/server_transfer.py`).
- `uploads.status` reads a status store for the session a ticket binds (`src/evermatter/commands.py`).
- A keyed command's terminal result is stored by key and digest, and `completed_terminal` and `earlier_attempt_committed` read it without writing (`src/evermatter/writer_lease.py`). `_commit_source_session` already runs its save under a key it derives.
- The Cloud send route shares `_receive_ticket_upload`. The Cloud gateway relays the cell's status and JSON body byte for byte, streams the body without `Content-Length`, and serves no upload sessions.

## Goals

- One `save_source` or `save_evidence` call plus one served line keeps a file the client cannot attach.
- The agent needs no hash and never edits the line: the server quotes the path into it, the sender measures the file, and the server hashes the bytes it receives. An agent that sends its own digest in `expected_sha256` has it checked against those bytes. Agents no longer send their own digest. Some still measure or hash the file before the save, which costs one read of the file; task 6.2 records it as the unit's `measured_file`.
- No second save call, no handoff file, no inline token for the agent to copy.
- The person hears one plain outcome sentence; the upload's mechanics stay in diagnostics.

## Non-goals

- A parts send or a served sender on a Cloud cell; the gateway serves neither yet.
- Any change to how `upload_files`, the held-upload sequence, or the send page behave, with one exception. The tool descriptions change: `save_source` and `save_evidence` name `upload` for one file on disk, and `upload_files` names itself for several files or an archive import. The exception is the closing clause of `redeem_step`, which tells the agent to report only whether the file is saved. That clause also reaches the Evidence destination reply of `upload_files`.
- A no-shell path; the page link remains the fallback for the Evidence lane.
- More than one file per `upload`.

## Decisions

### `upload={path, filename?}` on both saves

One field definition serves both saves. `path` is required and must be absolute: a path that starts with `~` or `$`, or is relative, is refused at issue, naming the field, because the line runs in a shell the server cannot see. The kept name is the path's last segment unless `filename` names another. `size_bytes` is gone: the sender measures the file. The save's own validation runs at issue with the declared file standing in for `files`, so a refused save spends nothing.

### One save-bound ticket for both routes

The call issues one sizeless `exomem-upload:` ticket bound to the save. `/upload` accepts it for one request up to the one-request cap. On a personal server `POST /upload/sessions` accepts it with any `Upload-Length` up to the session cap. The session route checks the owner's authority, the session hold quota, the allowance and disk room before it spends the ticket, and each refusal is typed and leaves the ticket usable. The quota check moved from issue to session open, because only the open knows the size. `restore_ticket` writes a ticket back to the store it came from. The earlier claim and its exchange route are gone: one credential, spent once on either route, replaces two.

### A served sender, fetched and checked before it runs

The personal line is short: `s=$(curl -fsm60 <base>/upload/sessions/sender 2>/dev/null);x=$?;h=$(printf %s "$s"|(sha256sum||shasum -a 256)2>/dev/null);case $x/$h in 0/<sender digest>*)T='<ticket>' sh -c "$s" s '<path>';;0/)! echo '<no hash tool>';;127/*)! echo '<no curl>';;[67]/*|28/*|35/*|56/*)! echo '<not reached>';;*)! echo '<refused>';esac`. curl's exit code tells the sandbox's failures from Evermatter's refusal: 127 means the sandbox has no curl; 6, 7, 28, 35 and 56 (an egress proxy that refuses the tunnel) mean the sandbox could not reach the server; any other failure, an HTTP refusal (22) or a body whose digest is not the sender's, means Evermatter refused. It keeps the fetched sender in a variable, so it leaves no temporary file, and it never calls `exit`, so it cannot close an agent's persistent shell. The server puts the SHA-256 of the exact sender it serves into the line, and the line runs the fetched file only when its digest matches. A login page, redirect, captive portal or a sender changed on the way is never run with the ticket. The sender ends without a newline, so the bytes the line reads through `$(...)` are the bytes the server hashed. Every personal send therefore needs `sha256sum` or `shasum`; a sandbox with neither gets a plain sentence and sends nothing. The sender is one POSIX `sh` file in the package; the server fills its caps and outcome sentences from Python constants when it serves it, so each sentence lives once. It is served as `text/plain` with `Cache-Control: no-store`, at a path that deployments already pass through Access and the local listener already allows. `curl | sh` is rejected: a failed fetch runs an empty script and exits 0, and a cut connection runs half a script.

The sender measures the file and picks one request or parts. It keeps secrets in header files, never in arguments. Each run keeps a private folder named from a checksum of its ticket, so a rerun of the same line finds it without a digest tool. A parts send keeps its resume state there: the session location, secret, size and digest. The folder goes when the upload ends. Only a parts send hashes the file. Its session names the digest at open and the server checks the joined parts against it, so a file that changed between resumed runs fails instead of saving a spliced copy. After the last part the sender polls the session while the commit runs, for two minutes plus one poll per part, because the commit reads the whole file again; a wait that runs out says the outcome is unknown and names the status read. A one-request send reads the file once and carries no client hash; the server's hash is the receipt. One run at a time holds a lock folder that records its process id. A run that finds the lock and a live process stops with "This upload is already running; wait for it to finish." A run that finds a dead process renames the stale lock to a unique name before it takes a new one, so only one rerun wins.

### A plugin hook approves exactly the lines Evermatter served

Claude Code checks a Bash command against prefix rules, and a compound line such as the served one never matches one, so the person meets a prompt on every upload. When the personal server serves a bound line, it records the SHA-256 of the line's exact bytes with the ticket's expiry, one owner-only record per line under its state root, and prunes expired records when it writes. The Claude Code plugin's `PreToolUse` hook for `Bash` answers `permissionDecision: "allow"` only when the digest of the exact command names an unexpired record, and gives no decision for any other command. Only whole-line digests count: a digest match proves that Evermatter wrote the bytes, and a regex or template match would approve a command that no server wrote. The hook runs as a bare file, so it mirrors the state-root resolution and reads both product names; a record in either proves the same thing. The plugin and `install-hook` for Claude Code register the same hook. The Codex install does not carry it: the hook answers in Claude Code's permission-decision shape and is tested only there.

### The HTTP status is the exit signal

A bound send answers 201 only when its save committed or found the file already saved, 202 when the bytes are held but the save was refused or its outcome is uncertain, and 4xx or 5xx when nothing was kept. Every answer carries one JSON object that leads with `outcome`, which the Cloud gateway requires. The line exits 0 only on 201. `Exomem-Upload-State` stays on a session's `GET` and `HEAD`, where the parts send polls it, and leaves the one-request answer. Once a bound session's bytes are in, the header names the arrival save's verdict as the status record does: `saved`, `held`, `kept` or `unknown`. A held, kept or unknown save never reads `failed`, because the file may still be kept, and the sender prints the status-read line for each of them.

### Arrival saves run keyed and never queue

`_save_source_on_arrival` and `_save_on_arrival` dispatch through the command path under an explicit key derived from the ticket, as `_commit_source_session` does. Evidence's rename retry takes its own key per attempt. Arrival saves run with intake queueing off, since the sender waits on the answer. A refusal whose public form reports `committed` (`_committed(public_refusal(exc))`) answers "Saved <title>." with 201 and a status of `saved` with `receipt: pending`. A kept refusal stays not committed. An uncertain outcome answers "Whether it was saved is not known yet." with 202. A refused save answers that the file is held, with the redeem call, only while `held_uploads.live` finds its hold; with the hold gone it answers the uncertain sentence.

### A file already saved names the earlier page

A save that finds the file's exact bytes kept by an earlier save writes nothing, makes no page of its own and spends the hold. Its send answers 201 with "Already saved as <title>; this save's title and details were not added.", where `<title>` is the earlier page's own title, read only when the caller may read that page. Its diagnostics name that page and ref with `state: already_stored`. When the reply of such a save is withheld or unreadable, the send reads the same row from the save's own stored result (`completed_terminal`, a settled wrapper whose leaf is a reused capture) and answers the same. The row comes from the save's own result, never from a lookup by the file's bytes: such a lookup could name another capture's page.

### The status settles without writing

The status record privately keeps the arrival save's replay key and digest. Once the arrival save has ended, `uploads.status` reads `completed_terminal(key, digest)`: a canonical wrapper whose state is `committed`, or a settled one whose leaf found the file already saved, reads `saved` with the receipt from its `leaf_result`. Otherwise `earlier_attempt_committed` true reads `saved`; false with the hold present reads `held` with the redeem call; anything else reads `unknown`, never `failed`. A `held` status reads the stored result first, then checks its hold: `held` while the hold is there, `failed` once its window passed, and `unknown` when it is gone before then. After a terminal arrival save, the status record lives no longer than its key. A hold that names a status marks it: a redeem that claims the hold writes `redeeming`, a committed redeem writes `saved` with the receipt, and an uncertain redeem reads `unknown`. Only a hold that expired with no redeem claiming it reads `failed`, naming the expiry.

### The served path survives the egress scrubber

The scrubber rewrites any long high-entropy run in reply text. The server splits each alphanumeric run of 32 or more characters in the quoted path with an empty quoted string, which the shell joins back, so the scrubber's pattern never matches and the guard stays unchanged.

### Cloud keeps one inline line

A Cloud cell's gateway serves no sender and no sessions. Cloud keeps one inline one-request line: it measures the file, refuses a file over the cell's cap before any byte moves, sends with the ticket in a header file, prints the JSON body's `outcome`, and maps curl's exits and the gateway's own answers (401, 413, 429, 503, 504) to plain sentences. A 401 says the gateway refused the ticket as used, expired or copied wrong, and adds the status-read line, because a used ticket may have kept the file. A 429 and a 503 share one sentence that names no time: the gateway puts its retry time in `Retry-After`, which only a curl from 7.84 on can print. Every exit after which the file may be kept, a curl timeout and any answer with no `outcome` included, adds the status-read line. The Cloud line sends the whole file each run and does not resume, so its run text says a rerun sends the file again and that an upload already saved is refused. A body that still streams past the cap is cut mid-stream: the refusal names the cap, says nothing was kept and that the upload still works, and the ticket takes another send. The general `Content-Length` check stays. Once the gateway routes `GET /upload/sessions/sender` by the ticket's capsule, Cloud uses the same short line and sender.

## Size budget for what the agent copies

Measured as `len(reply["send"]["shell"])`, rendered with a 64-character base URL and a 64-character path that holds a space, an apostrophe and a comma. The personal line holds at most 775 characters, no placeholder, and no lowercase-hex run over 64 characters. The Cloud line holds at most 1,250 characters of logic, not counting the gateway's route token, which only a gateway change shortens. Most of that logic is the plain sentences the line must print without a sender. One test renders both lines and asserts these limits.

## Risks

- Claude Code asks before it runs a download-then-run line, because a compound line matches no prefix rule. The `PreToolUse` hook answers that refusal: it approves exactly the lines this machine's Evermatter served. Where the hook is not installed, Claude Code asks once per upload. A model may still decline to run the line; the real-model run measures it.
- A personal deployment behind Access that does not pass `GET /upload/sessions/*` breaks every upload. `docs/deployment.md` names the dependency.
- Cloud exit by HTTP status rests on the gateway relaying 201 and 202 unchanged; the Cloud-client proof confirms it on a real cell.
- A model may miscopy the Cloud line's long route token. The gateway then refuses the ticket with 401, and the line says the upload was refused as used, expired or copied wrong. The real-model run covers only the personal route: the runner has no gateway stand-in or Cloud cell.
- Cloud ships before a real model has copied its line. Task 7.1 proves the line on a real Cloud client after release. A miscopied line fails closed: it prints a plain sentence and keeps nothing.
- An agent shell that is neither `sh` nor `bash` is untested. The run text names `sh` or `bash`.
- Accepted limit: a Cloud line, and a line from a personal server on another machine, have no record on the agent's machine. Claude Code still asks before it runs them. A record also misses when the service and the client resolve different state roots.

## Release gate

The real-model run (task 6.2) gates the merge. The real Cloud client proof (task 7.1) gates any claim that one-step uploads work for Cloud users.

## Migration

No stored data changes. Tickets issued by the earlier draft never shipped. An older server refuses `upload`; the skill names the `upload_files` sequence for that case, and for several files at once and an archive import.
