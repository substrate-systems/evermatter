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
- The agent needs no hash and never edits the line. The sender measures the file, and the server hashes the bytes it receives. An agent that sends its own digest in `expected_sha256` has it checked against those bytes. Task 6.2 records no separate shell measurement when the trace has no extra command. With extra commands, it records unknown unless execution evidence establishes what ran.
- No second save call, no handoff file, no inline token for the agent to copy.
- The person hears one plain outcome sentence; the upload's mechanics stay in diagnostics.

## Non-goals

- A parts send or a served sender on a Cloud cell; the gateway serves neither yet.
- Any change to how `upload_files`, the held-upload sequence, or the send page behave, with two exceptions. The tool descriptions change: `save_source` and `save_evidence` name `upload` for one file on disk, and `upload_files` names itself for several files or an archive import. The first exception is the closing clause of `redeem_step`, which tells the agent to report only whether the file is saved. That clause also reaches the Evidence destination reply of `upload_files`. The second is the send page's answer for a save that committed with its reply withheld, which the keyed arrival save now reports as `committed`: the page says the file is saved and that where it was filed is not known yet.
- A no-shell path; the page link remains the fallback for the Evidence lane.
- More than one file per `upload`.

## Decisions

### `upload={path, filename?}` on both saves

One field definition serves both saves. `path` is required and must be absolute: a path that starts with `~` or `$`, or is relative, is refused at issue, naming the field, because the line runs in a shell the server cannot see. The kept name is the path's last segment unless `filename` names another. `size_bytes` is gone: the sender measures the file. The save's own validation runs at issue with the declared file standing in for `files`, so a refused save spends nothing.

### One save-bound ticket for both routes

The call issues one sizeless `exomem-upload:` ticket bound to the save. `/upload` accepts it for one request up to the one-request cap. On a personal server `POST /upload/sessions` accepts it with any `Upload-Length` up to the session cap. The session route checks the owner's authority, the session hold quota, the allowance and disk room before it spends the ticket, and each refusal is typed and leaves the ticket usable. The quota check moved from issue to session open, because only the open knows the size. `restore_ticket` writes a ticket back to the store it came from. The earlier claim and its exchange route are gone: one credential, spent once on either route, replaces two.

A save-bound parts session derives its ID from the ticket's nonce. The server generates an independent random secret and keeps it in the owner-only session record until expiry. A repeat can find one already-created session without scanning the upload store. It returns the same session and secret only after rechecking the issuing login, file length and digest. A missing, changed or expired session cannot create a second session from a spent ticket.

### A served sender, fetched and checked before it runs

The personal line records curl's exit status and checks the fetched sender's digest, even when the shell stops on errors. curl's exit code tells the sandbox's failures from Evermatter's refusal: 127 means the sandbox has no curl; 6, 7, 28, 35 and 56 (an egress proxy that refuses the tunnel) mean the sandbox could not reach the server. Only an HTTP refusal (22) or a body whose digest is not the sender's means Evermatter refused. Any other exit, such as 60 behind a proxy that inspects TLS, says that the sandbox could not complete its request to Evermatter. Every failure prints "Not kept this time:" and its reason, then curl's exit code and the status read as diagnostics. The line keeps the fetched sender in a variable, so it leaves no temporary file. It runs in a subshell, so its `exit` cannot close an agent's persistent shell. The server puts the SHA-256 of the exact sender it serves into the line, and the line runs the fetched file only when its digest matches. A login page, redirect, captive portal or a sender changed on the way is never run with the ticket. The sender ends without a newline, so the bytes the line reads through `$(...)` are the bytes the server hashed. Every personal send therefore needs `sha256sum` or `shasum`; a sandbox with neither gets a plain sentence and sends nothing. The sender is one POSIX `sh` file in the package; the server fills its caps and outcome sentences from Python constants when it serves it, so each sentence lives once. It is served as `text/plain` with `Cache-Control: no-store`, at a path that deployments already pass through Access and the local listener already allows. `curl | sh` is rejected: a failed fetch runs an empty script and exits 0, and a cut connection runs half a script.

If the fetch or digest check fails, the line gives the status read in its diagnostics. The same ticket may have saved the file before a server update changed the sender. Every failure before a send, in the line or in the sender, leads with "Not kept this time:" and a reason in the person's terms. "This time" keeps a rerun from contradicting an earlier run that kept the file. The sentence names no path, step or call: the agent repeats it as it stands.

The sender measures the file and picks one request or parts. It keeps secrets in header files, never in arguments. The ticket's SHA-256 names the workspace. The sender enters the workspace and checks its exact path, owner, and private mode before writing credentials. A rerun uses the same workspace. A parts send keeps its resume state there: the session location, secret, size and digest. The folder goes when the upload ends. Only a parts send hashes the file. A rerun checks the current digest against the recorded one before sending any more bytes. Only this check can catch a change to the prefix the server already holds. The server checks the joined parts against the opening digest before saving. After the last part the sender polls the session while the commit runs, for two minutes plus one poll per part, because the commit reads the whole file again; a wait that runs out says the outcome is unknown and names the status read. A one-request send reads the file once and carries no client hash; the server's hash is the receipt. One run at a time holds a lock folder that records its process id. A run that finds the lock and a live process stops with "This upload is already running; wait for it to finish." A run that finds a dead process renames the stale lock to a unique name before it takes a new one, so only one rerun wins.

### The client applies its shell permission policy

The client applies its existing shell permission policy to `send.shell`. A local process may write files under the same operating system account as Evermatter. A command digest stored under that account cannot prove which process wrote it. The personal line checks the sender's digest before it runs.

### The HTTP status is the exit signal

A bound send answers 201 when its save committed or found the file already saved. It answers 202 when the bytes are held and the save was refused or has an uncertain outcome. It answers 4xx or 5xx when nothing was kept. Every answer carries one JSON object that leads with `outcome`, which the Cloud gateway requires. A personal one-request line exits 0 only when a 201 carries `Exomem-Upload-Outcome`. A Cloud line exits 0 only when the gateway relays 201 and a saved verdict in `Exomem-Upload-State`. Parts poll that state header on a session's `GET` and `HEAD`. Once a bound session's bytes are in, the header names the arrival save's verdict as the status record does: `saved`, `held`, `kept` or `unknown`. A parts send exits 0 only when a `saved` read carries a readable outcome. Both sends print the not-confirmed sentence and the status read if the saved outcome is unreadable. A held, kept or unknown save keeps its verdict, and the sender prints the status read.

Personal saves also frame their small diagnostics object in a response header. The sender prints the whole value, so a filename with braces or non-ASCII characters needs no JSON parsing in the shell. A local file refusal describes the current attempt and points to the status for any earlier attempt. The Cloud gateway validates the entire JSON body and relays the cell's upload state. The inline sender reports that typed verdict and keeps the full receipt in diagnostics. If curl cannot read the verdict or the response drops, the sender asks for a status read.

### Arrival saves run keyed and never queue

`_save_source_on_arrival` and `_save_on_arrival` dispatch through the command path under an explicit key derived from the ticket, as `_commit_source_session` does. Evidence's rename retry takes its own key per attempt. Arrival saves run with intake queueing off, since the sender waits on the answer. A refusal that the vault's one reader of refusals, `write_intake_kept.commit_answer`, proves committed answers "Saved <title>." with 201 and a status of `saved` with `receipt: pending`. A kept refusal stays not committed. An uncertain outcome answers "Whether it was saved is not known yet." with 202. So does a refusal that `commit_answer` cannot settle, such as a commit that may have left parts unapplied, although its public form reports `committed`. A refused save answers that the file is held, with the redeem call, only while `held_uploads.live` finds its hold; with the hold gone it answers the uncertain sentence.

### A file already saved names the earlier page

A save that finds the file's exact bytes kept by an earlier save writes nothing, makes no page of its own and spends the hold. Its send answers 201 with "Already saved as <title>; this save's title and details were not added.", where `<title>` is the earlier page's own title, read only when the caller may read that page. Its diagnostics name that page and ref with `state: already_stored`. When the reply of such a save is withheld or unreadable, the send reads the same row from the save's own stored result (`completed_terminal`, a settled wrapper whose leaf is a reused capture) and answers the same. The personal sender repeats the earlier page's name. The Cloud sender reports the reuse and carries the earlier page in the receipt. The row comes from the save's own result. A lookup by the file's bytes could name another capture's page.

### The status settles without writing

The status record privately keeps the arrival save's replay key and digest. Part sessions extend the status when they open, before the first part can arrive. An accepted part extends the status as it extends the session. Once the arrival save has ended, `uploads.status` reads `completed_terminal(key, digest)`: a canonical wrapper whose state is `committed`, or a settled one whose leaf found the file already saved, reads `saved` with the receipt from its `leaf_result`. Otherwise `earlier_attempt_committed` true reads `saved`; false with the hold present reads `held` with the redeem call; anything else reads `unknown`, never `failed`. Every status answer leads with `outcome`, one sentence that the agent can repeat: "Kept as <title>.", "Not kept: <reason>.", or "Not known yet:" with what to do. The fields after it are for the agent. An `unknown` that can still change, because the save may still finish or the store could not be read now, says to read the status again. An `unknown` that nothing will settle, such as an uncertain replay or a redeem whose hold ended, says to save the same file again: a save of the same bytes answers "Already saved as <title>" and keeps no second copy. A `held` status reads the stored result first, then checks its hold: `held` while the hold is there, `failed` once its window passed, and `unknown` when it is gone before then. A parts save waiting for room tells the caller to rerun the same send line once room returns. The server checks its parked session when the line reads it. After a terminal arrival save, the status record lives no longer than its key. A hold that names a status marks it: a redeem that claims the hold writes `redeeming`, a committed redeem writes `saved` with the receipt, and an uncertain redeem reads `unknown`. Only a hold that expired with no redeem claiming it reads `failed`, naming the expiry.

Ticket issue writes one new status. The serving runtime expires old status records in its existing upload sweep, outside the request path.

A parts session marks arrival and extends the status in one worker write. A one-request send marks arrival in a worker before it reads the body. The status lock can wait without blocking unrelated requests.

When a refused save pins the uploaded file, the pin retains the status identifier. If the parts session parks for an automatic retry, the status reports `waiting` and gives the retry step. After the parts session ends, one bounded read checks that the kept row still owns the file and that its pin is present. If the row is gone, the status reports the session's expiry. If the read is inconclusive, the status says to check again. A redeem that stores those bytes marks this upload saved with its own file receipt. A redeem may save different bytes, so intake's applied state alone cannot confirm the upload.

A late arrival refusal leaves a published save receipt in place. If redemption completed before the send publishes its answer, the send uses that receipt. The private status keeps the receipt that the save recorded. The reuse answer, a parts GET, and the status lookup check disclosure for the current recipient. They share the vault's bounded lifecycle proof. They read the bounded Source page or Evidence sidecar and check the original's path without opening its bytes. The reuse answer reads the title from the disclosed snapshot. If the proof is unavailable or disclosure fails, the saved outcome remains and attribution is withheld. A later permitted status read can name the earlier save. A redeem that found an earlier copy still answers already saved. When the outcome is not known, or an earlier attempt may have saved the file, the agent reads the status before replying or following a recovery step.

### The served path survives the egress scrubber

The scrubber rewrites any long high-entropy run in reply text. The server splits each alphanumeric run of 32 or more characters in the quoted path with an empty quoted string, which the shell joins back, so the scrubber's pattern never matches and the guard stays unchanged.

### Cloud keeps one inline line

Cloud uses one inline request for this flow. The line measures the file, checks the cell's cap, and passes the ticket to curl on standard input. The gateway validates the complete JSON response and relays the typed verdict. The line reports a fresh save, an earlier save, retained bytes, or an unknown outcome from that verdict. It keeps the exact response body in diagnostics.

The gateway's own refusals have no cell verdict. A 401 points to the status because an earlier attempt may have kept the file. A 429 and a 503 say to try again later. A timeout or an unreadable verdict asks for a status read. The line sends the whole file each run. A previously spent ticket cannot save it twice. A body that streams past the cap is cut before the file is kept. The refusal names the limit and says whether the ticket still works.

## Size budget for what the agent copies

Measured as `len(reply["send"]["shell"])`, rendered with a 64-character base URL and a 64-character path that holds a space, an apostrophe and a comma. The personal line holds at most 850 characters, no placeholder, and no lowercase-hex run over 64 characters. The Cloud line holds at most 1,250 characters of logic, not counting the gateway's route token, which only a gateway change shortens. Most of that logic is the plain sentences the line must print without a sender. One test renders both lines and asserts these limits.

## Risks

- A client may ask before executing the served line. A real Claude Code session proves an approved run with its native prompt. The unattended incident runner proves the denial: the model reports that the shell did not run and the file was not kept.
- A personal deployment behind Access that does not pass `GET /upload/sessions/*` breaks every upload. `docs/deployment.md` names the dependency.
- Cloud exit by HTTP status rests on the gateway relaying 201 and 202 unchanged; the Cloud-client proof confirms it on a real cell.
- A model may miscopy the Cloud line's long route token. The gateway then refuses the ticket with 401. The line reports the refusal and lists the status read because a previous attempt may have kept the file. The real-model run covers only the personal route. The runner has no Cloud cell.
- Cloud ships before a real model has copied its line. Task 7.1 proves the line on a real Cloud client after release. A miscopied line fails closed: it prints a plain sentence and keeps nothing.
- An agent shell that is neither `sh` nor `bash` is untested. The run text names `sh` or `bash`.

## What four review rounds settled

Four independent review rounds found defects in the first build. None changed the approach. Each fix is a decision that the code now keeps:

- An arrival save answers from the store's own commit answer. A save whose partial result is lost answers "not known yet", never "saved" or "failed". The send page shows a committed save as saved.
- A busy store refuses a one-file capture with `committed: false`, and keeps the self-retry. Only a refusal among several files reports `committed: null`.
- A spent save-bound ticket sends the agent back to the save, not to a new handoff.
- One list, `UPLOAD_EXCLUDED_FIELDS`, names the save fields that an upload cannot carry, and one function refuses them.
- The runner's denial case proves that the shell did not run when the client refuses it. The admissions record holds the cases measured on a real model. The case of a file that is not there is kept as a regression line and the case of a sandbox that reaches nothing as an open line, because both narrated internal steps. The failing check on both is the narration judge only: the answers were correct and the file was reported as not kept. The case of a sandbox that reaches nothing stays open in the record, and task 6.2 reports it. Leading those answers with an outcome that names no mechanics, and keeping curl's exit out of the agent-facing text, is the next batch's work.

The shape stays: one save, one served line, the client's own shell policy, and the status as the exit signal.

## Release gate

The real-model run (task 6.2) gates the merge. That run binds the sender, the line builder, the tool descriptions, the skill scaffold and the model. A head that leaves them byte-identical reuses the run; any other head runs it again. The interactive check runs in the permission mode that the owner uses. If that mode's classifier refuses a fetched script, the fallback is an inline line that sends in one request, as the Cloud line does. The real Cloud client proof (task 7.1) gates any claim that one-step uploads work for Cloud users.

## Migration

No stored data changes. Tickets issued by the earlier draft never shipped. An older server refuses `upload`; the skill names the `upload_files` sequence for that case, and for several files at once and an archive import.
