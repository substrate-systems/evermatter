## Why

An agent that holds a file only as a path on the client's disk keeps it in five steps today. It computes the file's SHA-256, writes the handoff reply to a file, extracts the token, and sends the bytes with `curl`. Then it makes a second `save_source` or `save_evidence` call with the held handle. The server already hashes every byte it receives. The model's digest exists only to seed the ticket, and the second call only redeems a hold the send could have saved. Each step is a place to drop the file. An inline token is rewritten by Evermatter's own egress scrubber. A send refused after its bytes arrive spends the ticket. The second call is one more turn where the save can be forgotten.

The Evidence lane already binds a destination into its ticket and saves on arrival. Binding the save itself into the ticket gives both lanes a one-call, one-line path.

## Depends on

This change builds on two earlier changes. `keep-originals-until-disk-full` runs a ticket's admission before the ticket is spent and puts a ticket back when its send kept nothing, up to `MAX_SENDS` sends. `send-large-uploads-in-parts` sends a large file in resumable parts on every lane, and a destination ticket's parts session already saves on arrival.

## What Changes

- Keeping a file the client cannot attach is two agent steps: call `save_source` or `save_evidence` with `upload={filename}`, then run the served line. The agent repeats the outcome sentence the line prints.
- `save_source` and `save_evidence` accept `upload`, an object of `filename` and an optional `size_bytes` that declares one file on the client's disk. The same field definition serves both tools. A declared `size_bytes` issues the ticket at once. Without one, a personal server issues a save-bound claim with no send rights, and a Cloud cell issues the one-request ticket at once. A declared `size_bytes` still binds the ticket's size check, and an over-cap declaration is still refused at issue. The `filename`-needs-size rule stays on `upload_files`; a claim is exempt because the size arrives at the exchange.
- An `upload` call runs the save's own validation before it issues anything, and the declared file stands in for `files`. A refused save never becomes a spent claim or ticket. One spec list settles the fields `upload` cannot take as sent: the ticket carries some, and each refused field is named at issue.
- The reply binds the call's validated save arguments and principal. When `size_bytes` is declared it issues the single-use ticket. Without one, a personal server issues a save-bound claim the line exchanges, and a Cloud cell issues the one-request ticket at once. A claim counts against the same per-login live-ticket limit as a ticket. The send alone commits the save. It leads with "The file is not kept yet." The run instruction and the line sit in their own field; claim, ticket and status details sit in a marked diagnostics part.
- The reply serves one send line: a multipart `curl` whose token stays in a shell variable, with `<file>` to fill. The line measures the file itself and carries the cap of the path it may use. For a claim it exchanges claim plus measured size for the ticket through the same issue path a declared size takes. The token, its kind and the send target come back in response headers the line reads with `curl -D`. It computes the file's SHA-256 with `sha256sum` or `shasum -a 256`. It sends the digest as a `sha256` form field, omitting it when neither tool prints one.
- A send with no `Content-Length` on a ticket that declares no size is refused before the ticket is spent and loses no send. A `sha256` field is checked against the received bytes, and a mismatch keeps nothing.
- A Source-bound send saves on arrival through the same command `save_source` runs, as an Evidence destination already saves. A failed save keeps the held file redeemable until its hold expires.
- The line runs silent, with no progress meter and no raw HTTP. Its reply prints one plain outcome sentence first, such as "Saved Quarterly report." or "Not saved: the file changed while it was sent. Nothing was kept." Each of the line's own exits prints a plain sentence first: unreachable server, missing file, failed part, dropped connection after bytes moved. Raw curl or HTTP text sits only in diagnostics. Ticket, hash, parts, resume and status details sit only in a marked diagnostics part below. The reply still names a `status` read that `uploads.status` answers, on a Cloud cell too.
- On a personal server the exchange mints the ticket's one kind from the measured size. At or under the cap the line makes one send, whose `Content-Length` the server admits before the ticket is spent. Over it, on a personal server, one resumable session, whose `Upload-Length` the server admits before the ticket is spent. The line keeps a state file in a private temporary folder (`${TMPDIR:-/tmp}`), readable only by the user. The file is named after the upload's status name and deleted on commit. A rerun resumes at the server-reported offset and reuses its stored digest.
- A Cloud cell serves no parts send and writes no claim. A sizeless `upload` takes the one-request ticket at once, capped at the cell's cap. An `upload` over the cap is refused before any byte moves. A declared size fails at issue; the line's own cap check refuses a measured one. A send that still arrives over the cap is refused on its `Content-Length` before the ticket is spent, and the ticket still works. Every refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet. Each one names the field or the change that fixes it. Cloud adopts the exchange once a gateway route for it exists, owned by separate work.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: `save_source` takes `upload` and issues a claim or ticket bound to the save; its send saves on arrival.
- `client-artifact-preservation`: `save_evidence` takes `upload`. The send gains a claim exchange, a `sha256` field, a no-length rule, parts and Cloud refusals.

## Impact

- `src/evermatter/public_tools.py`: the `upload` field on `SaveSource` and `SaveEvidence`, and its translation.
- `src/evermatter/upload_handoff.py`: the claim record that carries the validated save, its exchange through `prepare_upload`, the ticket record, and the served send line.
- `src/evermatter/server_transfer.py`: the claim-exchange route, the `sha256` field, the no-length rule and a Source save on arrival. Status records cover bound claims and tickets, Cloud route included.
- `src/evermatter/_scaffold/_Schema/references/tools.md` and `_FILE_GUIDE` in `src/evermatter/public_surface.py`: the five-step sequence shrinks to a call, a served line and a repeated outcome.
- `tests/test_tool_schema_budget.py`: budget re-measured, and the incident cases in `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`.

## Non-goals

- A parts send or the claim exchange on a Cloud cell. The gateway serves no upload sessions, and the existing sequence has the same cap. An over-cap file cannot be kept on Cloud at all until that work lands in its own change.
- Removing or changing `upload_files`, the held-upload sequence, or the send page; they stay.
- A client with no shell: the page link stays the fallback on the Evidence lane.
- More than one file in a single `upload`.
