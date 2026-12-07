## Why

An agent that holds a file only as a path on the client's disk keeps it in five steps today. It computes the file's SHA-256, writes the handoff reply to a file, extracts the token, and sends the bytes with `curl`. Then it makes a second `save_source` or `save_evidence` call with the held handle. The server already hashes every byte it receives. The model's digest exists only to seed the ticket, and the second call only redeems a hold the send could have saved. Each step is a place to drop the file. An inline token is rewritten by Evermatter's own egress scrubber. A send refused after its bytes arrive spends the ticket. The second call is one more turn where the save can be forgotten.

The Evidence lane already binds a destination into its ticket and saves on arrival. Binding the save itself into the ticket gives both lanes a one-call, one-send path.

## Depends on

This change builds on two unmerged pull requests. `fix/keep-originals-until-disk-full` runs a ticket's admission before the claim and puts a ticket back when its send kept nothing, up to `MAX_SENDS` sends. `fix/large-uploads-resumable` sends a large file in resumable parts on every lane, and a destination ticket's parts session already saves on arrival.

## What Changes

- `save_source` and `save_evidence` accept `upload`, an object of `filename` and `size_bytes` that declares one file on the client's disk. The same field definition serves both tools, and `size_bytes` is read from the file before the call.
- An `upload` call runs the save's own validation before it issues anything, and the declared file stands in for `files`. A refused save never becomes a spent ticket. One spec list settles the fields `upload` cannot take as sent: the ticket carries some, and each refused field is named at issue.
- The reply issues a single-use ticket bound to the call's validated save arguments, so the send alone commits the save.
- The reply serves one send line: a multipart `curl` whose token stays in a shell variable, with `<file>` to fill. The line computes the file's SHA-256 itself with `sha256sum`, falling back to `shasum -a 256`. It sends the digest as a `sha256` form field, and omits the field when neither tool prints one.
- A send with no `Content-Length` on a ticket that declares no size is refused before the claim and spends no send. A `sha256` field is checked against the received bytes, and a mismatch keeps nothing.
- A Source-bound send saves on arrival through the same command `save_source` runs, as an Evidence destination already saves. A failed save keeps the held file redeemable until its hold expires.
- The send's reply leads with the outcome the agent repeats. The reply also names a `status` read that `uploads.status` answers, on a Cloud cell too.
- A file over the one-request cap sends in parts through the same served line. The line opens a resumable session bound to the save. It keeps a state file in a private temporary folder (`${TMPDIR:-/tmp}`, readable only by the user). The file is named after the upload's status name and deleted on commit; a rerun resumes at the server-reported offset and reuses its stored digest.
- A Cloud cell serves no parts send. It refuses an `upload` whose declared size exceeds its cap at issue, before any byte moves. The refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet. Every refusal names the field or the change that fixes it.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: `save_source` takes `upload` and issues a ticket bound to the save; its send saves on arrival.
- `client-artifact-preservation`: `save_evidence` takes `upload`; the ticket send gains a `sha256` field, a no-length rule, a parts send and a Cloud refusal at issue.

## Impact

- `src/exomem/public_tools.py`: the `upload` field on `SaveSource` and `SaveEvidence`, and its translation.
- `src/exomem/upload_handoff.py`: a ticket record that carries the validated save, and the served send line.
- `src/exomem/server_transfer.py`: the `sha256` field, the no-length rule, a Source save on arrival, and status records for bound tickets, Cloud route included.
- `src/exomem/_scaffold/_Schema/references/tools.md` and `_FILE_GUIDE` in `src/exomem/public_surface.py`: the five-step sequence shrinks to a call and a send.
- `tests/test_tool_schema_budget.py`: budget re-measured, and the incident cases in `benchmarks/membench/outcome/incidents/cases/attachment-upload-routing.json`.

## Non-goals

- A parts send on a Cloud cell. The gateway serves no upload sessions, and the existing sequence has the same cap. An over-cap file cannot be kept on Cloud at all until that work lands in its own change.
- Removing or changing `upload_files`, the held-upload sequence, or the send page; they stay.
- A client with no shell: the page link stays the fallback on the Evidence lane.
- More than one file in a single `upload`.
