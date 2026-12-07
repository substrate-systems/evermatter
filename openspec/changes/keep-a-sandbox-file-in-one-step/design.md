## Context

An agent on a sandboxed client holds many of its files only as paths on disk. The existing path to custody is `upload_files` plus a second save call: a five-step sequence the skill spells out. This change builds on two unmerged pull requests, `fix/keep-originals-until-disk-full` and `fix/large-uploads-resumable`. The machinery the one-step route needs mostly exists:

- A ticket record already binds the lane, an expected digest, a byte cap, the issuing session and a declared file. It can carry an Evidence `destination` (`prepare_upload`, `_destination`, `status_name`, `update_status`, `read_status`, `_send_step`, `_destination_steps`, `_file_steps` in `src/exomem/upload_handoff.py`).
- The send route parses a fixed multipart form (`max_files=1`, `max_fields=3`; fields `file`, `lane`, `hold`, `filename`). It admits from `Content-Length` before the ticket is spent and saves on arrival for a destination ticket. A send refused before it kept anything leaves the ticket usable, up to `MAX_SENDS` sends.
- The send-path helpers: `_ticket_admission`, `_hold_ticket_upload`, `_receive_ticket_upload`, `_record_send_outcome`, `_save_on_arrival`, `register_cloud_upload_route` in `src/exomem/server_transfer.py`; `restore_ticket` in `src/exomem/upload_handoff.py`.
- `held_uploads.hold` hashes every received byte and compares `expected_sha256` (`src/exomem/held_uploads.py`).
- A resumable Source session exists on a personal server, opened when an upload exceeds the one-shot cap. It publishes through the governed Source commit (`src/exomem/upload_sessions.py` and the session route in `src/exomem/server_transfer.py`). `fix/large-uploads-resumable` extends that session to every lane and to sessions that save on arrival.
- `uploads.status` reads a status store for the session a ticket binds (`src/exomem/commands.py`). Today only a personal destination ticket gets a record (`src/exomem/upload_handoff.py`).
- The Cloud send route shares `_receive_ticket_upload`. A Cloud ticket carries a gateway-bound route and never a page (`src/exomem/server_transfer.py`, `src/exomem/cloud_artifact_transport.py`).
- The wire models and their translations live in `src/exomem/public_tools.py`; the schema byte budget is measured by `tests/test_tool_schema_budget.py`.

## Goals

- One `save_source` or `save_evidence` call plus one served line keeps a file the client cannot attach.
- The model never hashes or measures: the served line computes the digest and the size, and the server checks the digest against the received bytes.
- No second save call, no handoff file, no inline token.
- The person hears one plain outcome sentence; the upload's mechanics stay in diagnostics.

## Non-goals

- A parts send or the claim exchange on a Cloud cell; the gateway serves no upload sessions, and that work is its own change.
- Any change to `upload_files`, the held-upload sequence, or the send page.
- A no-shell path; the page link remains the fallback for the Evidence lane.
- More than one file per `upload`.

## Decisions

### One `upload` field on both saves

`save_source` and `save_evidence` take `upload` — `{filename, size_bytes?}` — from a single field definition, so the two tools cannot drift apart. `scope` and `category` are shared the same way today. `size_bytes` is optional. With only `filename` declared, a personal server writes a save-bound claim rather than a ticket. The served line measures the file and exchanges the claim plus the size for it. A declared size still goes to `prepare_upload` and lands on the ticket as `declared_file`. Admission and refusal still happen at issue (`src/exomem/upload_handoff.py`). The `filename`-needs-`size_bytes` rule stays for `upload_files`; a save-bound claim is exempt because the size arrives at the exchange. `upload` declares no digest. The served line computes the file's SHA-256 itself, and `held_uploads.hold` hashes every byte already (`src/exomem/held_uploads.py`). The digest is a check the bytes produce, never a field the agent sends. `upload` excludes `files` and `content`, which supply their own bytes. The spec's excluded-field list settles every other field the call cannot take as sent. It says what the ticket carries and what is refused at issue.

### The save validates at issue

An `upload` call runs the save's own argument validation before a claim or ticket is written. `_destination` checks `scope` and `category` the same way today (`src/exomem/upload_handoff.py`). The declared file stands in for `files`. Each branch that asks whether files were sent — `link`, a metadata-only `correction`, `expected_sha256`, `import_identity` — answers as it will when the held file arrives. A refused save then never becomes a spent claim or ticket. Nothing is written, so nothing can be sent against an argument the save would reject later.

### A sizeless call writes a claim on a personal server; the line exchanges it for the ticket

The record an `upload` call writes carries the call's validated save arguments for its lane. That is the Evidence destination fields, or a Source's `title`, `source_kind`, `url` and the rest. It sits under the caller's principal with a short expiry. A declared `size_bytes` goes straight through `prepare_upload`, which writes the send ticket in the slot the `destination` record uses today (`src/exomem/upload_handoff.py`).

With no declared size the next step depends on the cell. A personal server writes a save-bound claim: the same record minus send rights, so no send route accepts it. The claim lives in the ticket store and counts against the same per-login live-ticket limit as a ticket (`held_uploads.HOLD_MAX_COUNT`, `UPLOAD_HANDOFF_QUOTA`). The served line measures the file and exchanges claim plus size through `prepare_upload`. That call decides one request against parts and checks admission and the Evidence allowance. It refuses a non-owner's parts send, and mints the token kind and store the size needs. The exchange answers in response headers: the token, its kind and the send target. The line reads them with `curl -D` and parses no body. A refusal leads with the plain sentence the line prints. The exchange consumes the claim: one claim yields one ticket of one kind. A refused exchange leaves the claim usable until it expires, as a refused send leaves its ticket. A send refused before it keeps anything leaves the ticket usable, up to `MAX_SENDS` sends (`claim_upload`, `restore_ticket`, `src/exomem/upload_handoff.py`).

A Cloud cell writes no claim. It has one send shape, the gateway `/upload` route, so the exchange's one job — picking the ticket kind — has nothing to pick. A sizeless call issues the one-request ticket at once through the Cloud branch of `prepare_upload`, which binds the gateway's route (`cloud_origin.current()`). Cloud adopts the exchange once a gateway route for it exists; that work is owned by a separate change.

### One served send line

The reply's `next` is a single multipart `curl` generated server-side, in the shape `_send_step` already produces (`src/exomem/upload_handoff.py`). The token never appears inline: Evermatter's own egress scrubber rewrites a bearer value in reply text. It stays in a shell variable, and `<file>` is the only placeholder. The line measures the file it is run against, and carries the cap of the path it may use. An over-cap file is refused before any byte moves with the line's plain refusal. For a claim it first exchanges claim plus size for the send ticket. The exchange's response headers carry the token, its kind and the send target, which it reads with `curl -D`. A declared size, or a ticket already minted on a Cloud cell, sends at once. That one line therefore still picks between a single send and a parts session, through the ticket kind it holds or the exchange returns. It computes the file's SHA-256 itself with `sha256sum`, falling back to `shasum -a 256`. It sends the result as a `sha256` form field, and omits the field when neither tool prints a digest. A form field is why the form's allowance grows. `_hold_ticket_upload` admits `file`, `lane`, `hold` and `filename` under `max_fields=3` (`src/exomem/server_transfer.py`). The allowance rises to 4, and `sha256` joins the admitted set rather than riding a header, keeping the line one command. The line runs silent: no progress meter and no raw HTTP. It prints the reply as served, which leads with one plain outcome sentence.

### The server checks the digest, and the length gate moves ahead of the ticket spend

A `sha256` form field is checked against the received bytes through the same comparison `expected_sha256` already gets in `held_uploads.hold` (`src/exomem/held_uploads.py`). A mismatch refuses the send and keeps nothing. When the line could not compute a digest the field is absent, and the server keeps its own hash. That is the accepted risk under Risks, which the Evidence lane already accepts today. The length refusal narrows to the case that still costs a send. A send with no `Content-Length` is refused before the ticket is spent, and only on a ticket that declares no size. Every save-bound ticket carries a size, so that shape only comes from `upload_files`. A declared length over the ticket's bound keeps the baseline's existing early refusal. Today a no-length body is only bounded mid-body (`bounded_receive` in `_hold_ticket_upload`, `src/exomem/server_transfer.py`). That bounding spends one of the ticket's `MAX_SENDS` sends; on a sizeless ticket the gate moves ahead of the spend, so it spends none.

### A Source send saves on arrival

A Source-bound ticket's send saves the held bytes through the same command `save_source` runs, under the ticket's principal. `_save_on_arrival` runs `preserve_artifacts` the same way for an Evidence destination today (`src/exomem/server_transfer.py`). A refused save keeps the hold redeemable by `save_source` until it expires, matching "A failed save on arrival keeps the hold". The resumable Source path publishes through the governed Source commit (`_source_session_destination` and `publish`, `src/exomem/server_transfer.py`). Arrival and parts land in the same place.

### Both replies lead with one plain sentence

The call's reply leads with "The file is not kept yet.", so a repeated lead neither claims custody nor shows mechanics. The run instruction and the served line sit in their own field. The claim or ticket, the `status` name and the rest sit in a marked diagnostics part. The send's reply leads with one plain outcome sentence the agent repeats to the person. A save prints "Saved Quarterly report."; a refusal prints "Not saved: the file changed while it was sent. Nothing was kept." Each of the line's own exits prints a plain sentence first too: an unreachable server, a missing file, or a failed part. A timeout or dropped connection after bytes moved says "Whether it was saved is not known yet." Raw curl or HTTP text sits only in the diagnostics part, beside the `status` read for an after-bytes exit. The destination route already leads with its outcome; the diagnostics part is the new shape. Every reply carries a `status` name that cannot redeem the claim or ticket (`status_name`). A claim's name survives the exchange: the minted ticket's record stores it. `update_status`, `extend_status` and `end_arrival` write under the stored name, so the claim's status keeps updating. `read_status` reads it (`src/exomem/upload_handoff.py`). `uploads.status` answers it (`src/exomem/commands.py`). Only a personal destination ticket writes a status record today. The writes extend to every save-bound claim and ticket. The Cloud send route shares `_receive_ticket_upload` (`src/exomem/server_transfer.py`). It writes the same records on the cell, where its own `uploads.status` reads them.

### Over the one-request cap, the send is resumable

A file the served line measures over the one-request cap gets a resumable ticket at the exchange, on a personal server. The same line opens one resumable session bound to the save through the machinery `fix/large-uploads-resumable` extends (`src/exomem/upload_sessions.py`). The server admits the session's `Upload-Length` before the ticket is spent. The token's kind fixes the path: `prepare_upload` mints exactly one of a send ticket or a session ticket, in its own store and prefix. The line sends parts no larger than the listener's request limit. It puts its own digest in `Upload-Metadata`, so the ticket need not carry one. `claim_upload` accepts the send's digest when the ticket has none (`src/exomem/upload_handoff.py`). The line keeps a resumable state file in a private temporary folder (`${TMPDIR:-/tmp}`, readable only by the user). The file is named after the upload's status name and deleted on commit. It is never written beside the original, which may be read-only or synced. Run again, the line resumes from that file and reuses its stored digest at the offset the server reports. The session's last part commits the save on arrival, through the save-on-arrival session `fix/large-uploads-resumable` adds. A large file still takes one call and one line.

### On Cloud, over the cap means refused before a byte moves

A Cloud cell serves no resumable session and no claim exchange. `prepare_upload` already refuses `size_bytes` over the limit at issue when no session is offered (`src/exomem/upload_handoff.py`). The gateway signs the cell's cap into its fetch grants (`src/exomem/cloud_artifact_transport.py`). An `upload` that declares more than the cell's cap is refused at issue, before a ticket is written. With no declared size the call issues the one-request ticket at once, capped at the cell's cap. The served line carries that cap and refuses an over-cap file before any byte moves, printing the plain refusal. A send that still arrives over the cap is refused on its `Content-Length` before `claim_upload` spends the ticket. The ticket loses no send and still works (`_ticket_admission`, `register_cloud_upload_route`, `src/exomem/server_transfer.py`). The refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet. This change accepts the bound rather than ship a Cloud parts send it cannot exercise; the gateway work is a separate change.

## Risks

- An accepted risk: an `upload` ticket binds no digest. A stolen token inside its validity could plant a file as the bound save. A stolen claim exchanges for a ticket inside the same window. That is the risk the Evidence lane accepts today. An over-cap file on a Cloud cell cannot be kept there at all; the existing sequence has the same cap. That holds until the gateway serves a parts send, which this change defers rather than fakes.
- The Cloud cap is the gateway's grant bound, not the cell's choice, so the refusal can only name it. Files that need more wait on the deferred gateway work.
- The parts send's state file lives in a private temporary folder the OS may reap. A sandbox rebuilt between turns loses it too. A lost state file means a fresh `upload`, never a resumed one.
- `upload` adds fields to two published tool schemas; `tests/test_tool_schema_budget.py` bounds the growth and its budget is re-measured.

## Migration

`upload_files` and the held-upload sequence stay unchanged and keep working. An agent can still issue a ticket, send, and redeem the hold in a second call. The skill keeps one fallback sentence pointing at that sequence for one trigger only: an older server that refuses `upload`. `_FILE_GUIDE` keeps naming it. No ticket or hold format changes for the existing routes.
