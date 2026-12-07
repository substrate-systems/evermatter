## Why

An agent that holds a file only as a path on the client's disk keeps it in four steps today: it computes the file's SHA-256, writes the handoff reply to a file, extracts the token, sends the bytes with `curl`, and makes a second `save_source` or `save_evidence` call with the held handle. The server already hashes every byte it receives, so the model's digest exists only to seed the ticket, and the second call exists only to redeem a hold the send could have saved. Each step is a place to drop the file: an inline token is rewritten by Evermatter's own egress scrubber, a refused send spends the ticket, and the second call is one more turn where the save can be forgotten.

The Evidence lane already binds a destination into its ticket and saves on arrival. Binding the save itself into the ticket gives both lanes a one-call, one-send path.

## What Changes

- `save_source` and `save_evidence` accept `upload`, an object of `filename` and `size_bytes` that declares one file on the client's disk. The same field definition serves both tools, and `size_bytes` is read from the file before the call.
- An `upload` call runs the save's own validation before it issues anything, so a refused save never becomes a spent ticket.
- The reply issues a single-use ticket bound to the call's validated save arguments, so the send alone commits the save.
- The reply serves one send line: a multipart `curl` whose token stays in a shell variable, with `<file>` to fill; the line computes the file's SHA-256 itself with `sha256sum`, falling back to `shasum -a 256`, sends it as a `sha256` form field, and omits the field when neither tool prints a digest.
- A send with no `Content-Length` on a ticket that declares no size is refused before the ticket is spent, and a declared length over the ticket's bound is refused the same way. A `sha256` field is checked against the received bytes, and a mismatch keeps nothing.
- A Source-bound send saves on arrival through the same command `save_source` runs, as an Evidence destination already saves. A failed save keeps the held file redeemable until its hold expires.
- The send's reply leads with the outcome the agent repeats, and the reply names a `status` read that `uploads.status` answers, on a Cloud cell too.
- A file over the one-request cap sends in parts through a resumable session bound to the save; the served line keeps a resumable state file — named after the upload's status name, deleted on commit — in a private temporary folder (`${TMPDIR:-/tmp}`, readable only by the user), so a rerun resumes at the offset the server reports and reuses its stored digest.
- A Cloud cell, which serves no parts send, refuses an `upload` whose declared size exceeds its cap at issue, before any byte moves; the refusal says plainly that nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet. Every refusal names the field or the change that fixes it.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: `save_source` takes `upload` and issues a ticket bound to the save; its send saves on arrival.
- `client-artifact-preservation`: `save_evidence` takes `upload`; the ticket send gains a `sha256` field, a no-length rule, a parts send and a Cloud refusal at issue.

## Impact

`src/exomem/public_tools.py` (the `upload` field on `SaveSource` and `SaveEvidence` and their translations), `src/exomem/upload_handoff.py` (a ticket record that carries the validated save, and the served steps), `src/exomem/server_transfer.py` (the send's `sha256` field, the no-length rule, a Source save on arrival, status records for bound tickets and on the Cloud route), `src/exomem/_scaffold/_Schema/references/tools.md` and `_FILE_GUIDE` in `src/exomem/public_surface.py` (the four-step sequence shrinks to a call and a send), `tests/test_tool_schema_budget.py` (budget measured), and the incident cases in `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`.

## Non-goals

- A parts send on a Cloud cell. The gateway serves no upload sessions, and the existing sequence has the same cap, so an over-cap file cannot be kept on Cloud at all until that work lands in its own change.
- Removing or changing `upload_files`, the held-upload sequence, or the send page; they stay.
- A client with no shell: the page link stays the fallback on the Evidence lane.
- More than one file in a single `upload`.
