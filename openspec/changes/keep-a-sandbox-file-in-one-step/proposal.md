## Why

An agent that holds a file only as a path on the client's disk keeps it in five steps today. It computes the file's SHA-256, writes the handoff reply to a file, extracts the token, and sends the bytes with `curl`. Then it makes a second `save_source` or `save_evidence` call with the held handle. The server already hashes every byte it receives. The model's digest exists only to seed the ticket, and the second call only redeems a hold the send could have saved. Each step is a place to drop the file. An inline token is rewritten by Evermatter's own egress scrubber. A send refused after its bytes arrive spends the ticket. The second call is one more turn where the save can be forgotten.

The Evidence lane already binds a destination into its ticket and saves on arrival. Binding the save itself into the ticket gives both lanes a one-call, one-line path.

## Depends on

This change builds on two earlier changes. `keep-originals-until-disk-full` runs a ticket's admission before the ticket is spent and puts a ticket back when its send kept nothing, up to `MAX_SENDS` sends. `send-large-uploads-in-parts` sends a large file in resumable parts on every lane, and a destination ticket's parts session already saves on arrival.

## What Changes

- Keeping a file the client cannot attach is two agent steps. The agent calls `save_source` or `save_evidence` with `upload={path}`, then runs the served line exactly as given. It tells the person the first line the run prints. In Claude Code the two steps run with no prompt only where Evermatter's approval hook is installed. Elsewhere, Claude Code asks once per upload.
- `upload` is an object of an absolute `path` and an optional `filename`. The same field definition serves both tools. The server quotes the path into the line, so the agent fills in nothing. The kept name is the path's last segment unless `filename` names another. A path that is not absolute is refused at issue, naming the field.
- An `upload` call runs the save's own validation before it issues anything, and the declared file stands in for `files`. A refused save never becomes a spent ticket. One spec list settles the fields `upload` cannot take as sent: the ticket carries some, and each refused field is named at issue.
- The call issues one single-use ticket bound to the validated save and the issuing session. It counts against the per-login live-ticket limit. The send alone commits the save. The reply leads with "The file is not kept yet." The run instruction and the line sit in their own field; ticket and status details sit in a marked diagnostics part.
- On a personal server the line fetches a sender script from `GET /upload/sessions/sender` and runs it only when its SHA-256 is the digest the server put into the line. The server fills the script with its caps and outcome sentences when it serves it. The sender measures the file. At or under the one-request cap it sends one request with the ticket. Over it, it opens one resumable session with the same ticket and sends the file in parts that resume after a cut. Only a parts send hashes the file: the server checks the joined parts against that digest, so a file that changed between resumed runs fails instead of saving a spliced copy.
- `POST /upload/sessions` accepts the save-bound ticket with any length up to the session cap. It checks the owner's authority, the session hold quota, the allowance and disk room before it spends the ticket. Each refusal is typed and leaves the ticket usable.
- The HTTP status is the send's exit signal: 201 when the save committed, 202 when the bytes are held but the save was refused or its outcome is uncertain, and 4xx or 5xx when nothing was kept. Every answer carries a JSON body that leads with a plain `outcome` sentence. The line exits 0 only on 201.
- A Source-bound send saves on arrival through the same command `save_source` runs, as an Evidence destination already saves. Arrival saves run under a key derived from the ticket and never queue. A save that committed answers "Saved <title>." even when its reply was withheld. A failed save keeps the held file redeemable until its hold expires.
- `uploads.status` settles a withheld arrival save without writing: it reads the save's stored result by that key. A committed save reads `saved` with its receipt, a save proven not committed reads `held` with the redeem call, and anything else reads `unknown`, never `failed`. A redeem of the held file by any path marks the status `saved` once it commits.
- The sender runs silent and prints one plain sentence for every exit. One run of an upload holds a lock in its resume folder; a second run while the first lives says so and stops, and a rerun after a dead run takes the lock over.
- A personal server records the SHA-256 of each line it serves, with the ticket's expiry, as one owner-only file under its state root, and prunes expired records when it writes. A `PreToolUse` hook for `Bash` answers `allow` only for a command whose SHA-256 names an unexpired record. It relaxes Claude Code's permission prompt for exactly the lines Evermatter served; every other command gets no decision. The Claude Code plugin and `install-hook` for Claude Code register it. A Cloud line and a remote server's line have no local record and keep the prompt.
- A Cloud cell keeps one inline one-request line, because its gateway has no route to serve the sender yet. The line checks the measured size against the cell's cap before any byte moves and names the gateway's own answers in plain sentences. A body that still streams past the cap is cut, and the ticket stays usable.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: `save_source` takes `upload` and issues one ticket bound to the save; its send saves on arrival, and its status settles a withheld save.
- `client-artifact-preservation`: `save_evidence` takes `upload`. The send gains a served sender, a session route that takes the bound ticket, the HTTP status as exit signal, parts that resume under a lock, Cloud refusals, and a Claude Code hook that approves the lines a personal server served.

## Impact

- `src/evermatter/public_tools.py` and `src/evermatter/commands.py`: the `upload` field on `SaveSource` and `SaveEvidence`, its translation and its validation at issue.
- `src/evermatter/upload_handoff.py`: the bound ticket, the served line, the status settle and the Cloud line.
- `src/evermatter/upload_sender.sh`: the sender script, shipped as package data.
- `src/evermatter/server_transfer.py`: the sender route, the session route's bound ticket, the send answers, the over-cap cut and the keyed arrival saves.
- `src/evermatter/held_uploads.py`: a hold that names a status marks it on redeem.
- `src/evermatter/_hooks/evermatter_upload_line_approval.py` and `src/evermatter/_hooks/evermatter-upload-line-approval.sh`: the `PreToolUse` approval hook. `src/evermatter/package_skills.py` registers it in `plugins/claude-code/hooks/hooks.json`, and `src/evermatter/install_hook.py` installs, refreshes and uninstalls it for Claude Code.
- `<state root>/served-upload-lines/`: the served-line records, written by `upload_handoff.record_served_line`.
- `src/evermatter/_scaffold/_Schema/references/tools.md` and `_FILE_GUIDE` in `src/evermatter/public_surface.py`: the five-step sequence shrinks to a call and a served line.
- `docs/deployment.md`: every upload fetches the sender through the existing `GET /upload/sessions/*` Access bypass.
- `tests/test_tool_schema_budget.py`: budget re-measured, and the incident cases in `benchmarks/membench/outcome/incidents/cases/one-step-upload.json`.

## Non-goals

- A parts send or a served sender on a Cloud cell. The gateway serves neither yet; that work belongs to the Cloud programme.
- Removing `upload_files`, the held-upload sequence, or the send page, or changing how they behave; they stay. Only `upload_files`' description changes, to name it for several files or an archive import.
- A client with no shell: the page link stays the fallback on the Evidence lane.
- More than one file in a single `upload`.
