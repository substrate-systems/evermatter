## Context

An agent on a sandboxed client holds many of its files only as paths on disk. The existing path to custody is `upload_files` plus a second save call: a four-step sequence the skill spells out. The machinery the one-step route needs mostly exists:

- A ticket record already binds the lane, an expected digest, a byte cap, the issuing session and a declared file, and can carry an Evidence `destination` (`prepare_upload`, `_destination`, `status_name`, `update_status`, `read_status`, `_send_step`, `_destination_steps`, `_file_steps` in `src/exomem/upload_handoff.py`).
- The send route parses a fixed multipart form (`max_files=1`, `max_fields=3`; fields `file`, `lane`, `hold`, `filename`), checks `Content-Length` only after the claim has spent the ticket, and saves on arrival for a destination ticket (`_hold_ticket_upload`, `_receive_ticket_upload`, `_record_send_outcome`, `_save_on_arrival`, `register_cloud_upload_route` in `src/exomem/server_transfer.py`).
- `held_uploads.hold` hashes every received byte and compares `expected_sha256` (`src/exomem/held_uploads.py`).
- A resumable Source session exists on a personal server, minted when `size_bytes` exceeds the one-shot cap, and publishes through the governed Source commit (`src/exomem/upload_sessions.py` and the session route in `src/exomem/server_transfer.py`). The in-flight parts work extends that session to every lane and to sessions that save on arrival.
- `uploads.status` reads a status store for the session a ticket binds (`src/exomem/commands.py`), and today only a personal destination ticket gets a record (`src/exomem/upload_handoff.py`).
- The Cloud send route shares `_receive_ticket_upload`; a Cloud ticket carries a gateway-bound route and never a page (`src/exomem/server_transfer.py`, `src/exomem/cloud_artifact_transport.py`).
- The wire models and their translations live in `src/exomem/public_tools.py`; the schema byte budget is measured by `tests/test_tool_schema_budget.py`.

## Goals

- One `save_source` or `save_evidence` call plus one send keeps a file the client cannot attach.
- The model never hashes: the digest is optional, and the server's own hash check enforces it.
- No second save call, no handoff file, no inline token.

## Non-goals

- A parts send on a Cloud cell; the gateway serves no upload sessions, and that work is its own change.
- Any change to `upload_files`, the held-upload sequence, or the send page.
- A no-shell path; the page link remains the fallback for the Evidence lane.
- More than one file per `upload`.

## Decisions

### One `upload` field on both saves

`save_source` and `save_evidence` take `upload` — `{filename, size_bytes, sha256?}` — from a single field definition so the two tools cannot drift apart, the way `scope` and `category` are shared today. `size_bytes` is required and read from the file before the call, because the ticket binds it and the send checks it (`declared_file` in `prepare_upload`, `src/exomem/upload_handoff.py`). `sha256` stays optional: `held_uploads.hold` already hashes every byte (`src/exomem/held_uploads.py`), so the digest is a check, not a prerequisite. `upload` excludes the fields that supply bytes — `files`, `content`, `adoption`, `archive`, `transcriptions` — because two byte sources in one call is ambiguous.

### The save validates at issue

An `upload` call runs the save's own argument validation before a ticket is written, the way `_destination` checks `scope` and `category` today (`src/exomem/upload_handoff.py`). A refused save then never becomes a spent ticket: nothing is written, so nothing can be sent against an argument the save would reject later.

### The ticket is bound to the save

The ticket record carries the call's full validated save arguments for its lane — the Evidence destination fields, or a Source's `title`, `source_kind`, `url` and the rest — the same slot the `destination` record uses today (`src/exomem/upload_handoff.py`). One ticket still opens one send; the claim's spend semantics are unchanged (`claim_upload`, `src/exomem/upload_handoff.py`).

### One served send line

The reply's `next` is a single multipart `curl` generated server-side, in the shape `_send_step` already produces (`src/exomem/upload_handoff.py`): the token never appears inline, because an egress scrubber rewrites a bearer value in reply text, so it stays in a shell variable; `<file>` is the path the agent fills in. When the call declared `sha256`, the line carries it as a form field. A form field is why the form's allowance grows: `_hold_ticket_upload` admits `file`, `lane`, `hold` and `filename` under `max_fields=3` (`src/exomem/server_transfer.py`), and `sha256` joins the admitted set rather than riding a header, so the line stays one command.

### The server checks the digest, and the send declares its length

A `sha256` form field is checked against the bytes as they arrive through the same comparison `expected_sha256` already gets in `held_uploads.hold` (`src/exomem/held_uploads.py`), and a mismatch refuses the send. The send must carry `Content-Length`: a request without it is refused before the ticket is spent. Today the length check runs after the claim has spent the ticket and a no-length body is only bounded mid-body (`bounded_receive` in `_hold_ticket_upload`, `src/exomem/server_transfer.py`), which costs a ticket for a malformed request; the gate moves ahead of the claim.

### A Source send saves on arrival

A Source-bound ticket's send saves the held bytes through the same command `save_source` runs, under the ticket's principal, the way `_save_on_arrival` runs `preserve_artifacts` for an Evidence destination today (`src/exomem/server_transfer.py`). A refused save keeps the hold redeemable by `save_source` until it expires, matching "A failed save on arrival keeps the hold". The resumable Source path already publishes through the governed Source commit (`_source_session_destination` and `publish`, `src/exomem/server_transfer.py`), so arrival and parts land in the same place.

### The reply leads with the outcome and names its status

The send's reply leads with the outcome the agent repeats to the person — saved with its receipt, refused with its code and remedy, or unknown — as the destination route already does, and the ticket reply carries a `status` name that cannot redeem the ticket (`status_name`, `update_status`, `read_status` in `src/exomem/upload_handoff.py`; `uploads.status` in `src/exomem/commands.py`). Only a personal destination ticket writes a status record today (`src/exomem/upload_handoff.py`), so the writes extend to every save-bound ticket, and the Cloud send route — which shares `_receive_ticket_upload` (`src/exomem/server_transfer.py`) — writes the same records on the cell, where its own `uploads.status` reads them.

### Over the one-request cap, the send is resumable

An `upload` over the one-request cap on a personal server is served steps that open the resumable session machinery (`src/exomem/upload_sessions.py`) bound to the save, send parts no larger than the listener's request limit, and keep a resumable state file in a private temporary folder, so an interrupted send resumes at the offset the server reports. The session's last part commits the save on arrival — the save-on-arrival session the in-flight parts work adds — so a large file still takes one call and one recipe.

### On Cloud, over the cap means refused at issue

A Cloud cell serves no resumable session — `prepare_upload` already refuses `size_bytes` over the limit at issue when no session is offered (`src/exomem/upload_handoff.py`), and the gateway signs the cell's cap into its fetch grants (`src/exomem/cloud_artifact_transport.py`). An `upload` call that declares more than the cell's cap is refused before a ticket is written, and the refusal names the cap. The plan accepts this bound rather than ship a Cloud parts send it cannot exercise; the gateway work is a separate change.

## Risks

- Item 9's accepted risk: an over-cap file on a Cloud cell has no one-step path — it keeps the existing held-upload sequence until the gateway serves a parts send. The plan defers that work by name rather than fake it.
- The Cloud cap itself is the gateway's grant bound, not the cell's choice, so the refusal can only name it; files that need more wait on the deferred gateway work.
- The parts send's state file lives in a private temporary folder the OS may reap, and a sandbox rebuilt between turns loses it; a lost state file means a fresh `upload`, never a resumed one.
- `upload` adds fields to two published tool schemas; `tests/test_tool_schema_budget.py` bounds the growth and its budget is re-measured.

## Migration

`upload_files` and the held-upload sequence stay unchanged and keep working; an agent can still issue a ticket, send, and redeem the hold in a second call. The skill keeps one fallback sentence pointing at that sequence for clients the served line does not fit, and `_FILE_GUIDE` keeps naming it. No ticket or hold format changes for the existing routes.
