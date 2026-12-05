## Context

A personal server already serves tus 1.0 upload sessions under `/upload/sessions`. Before this change only two clients used them: `evermatter attach` for a local file, and a Source ticket without a hold. Every other `upload_files` ticket refused a file above a fixed 100 MiB. Three constants held the largest file: the ticket's `MAX_BYTES`, the preserve path's `MAX_UPLOAD_BYTES` and the transfer default. The session limit was a fourth value, `EXOMEM_UPLOAD_SESSION_MAX_BYTES` with a 2 GiB default.

Disk admission stays as it is. A session checks room, free disk and the vault's upload allowance when it opens, and the hold and the save check them again before they keep the bytes.

## Decisions

### D1. One setting bounds a file, with a 10 GiB default

`EXOMEM_UPLOAD_SESSION_MAX_BYTES` (shown to operators as `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`) is the largest file that one upload may carry on any route of a standalone server. `upload_sessions.max_bytes_from_env()` is its only reader. The session limit, the file-handle pull, the held upload, the plain `/upload` request on both listeners and the ticket all read it.

The default is 10 GiB. A session carries any length in parts of at most 64 MiB, so the limit no longer protects memory or one request. The disk checks bound what the server stores. The default only stops a mistaken declaration, and 10 GiB keeps a long recording. Nothing in the code argues for more: a session lasts 24 hours, which covers 10 GiB at about 125 KB/s. An operator who needs more raises the setting.

A Cloud cell keeps the cap that its artifact broker grants, because the gateway owns that route.

### D2. The single-request limit stays and never exceeds the setting

`EXOMEM_UPLOAD_MAX_BYTES` stays the most that one plain request carries, 100 MiB by default because of the proxy edge's body cap. `single_request_max_bytes()` clamps it to the per-file setting, and the loopback limit is clamped the same way. A file above the single-request limit therefore goes in parts. A file above the per-file setting is refused before any byte moves.

### D3. The ticket routes by declared size on every lane

`prepare_upload` compares `size_bytes` with the single-request limit. Above it, on a personal server, every lane gets a resumable ticket. The ticket uses the existing delegated store and its `source-` session prefix, so sessions opened before the upgrade still resume. A Source without a hold still publishes when the session commits. Every other ticket ends as a hold:

- An Evidence or held Source ticket holds the file under the session secret, and the reply's `save` step redeems it.
- An import ticket holds the archive under the name that `imports.file` derives from the ticket token.
- An import identity rides on the hold, so a replayed import finds the earlier Source.
- An Evidence ticket with a destination saves on arrival and records the same `upload-…` status that a one-request send records.

A resumable ticket requires `expected_sha256` and the owner's unrestricted login, as a large Source did before. A caller that passes its own `max_bytes` keeps a one-request ticket.

The active change `add-link-capture` also modifies the requirement "A personal Source handoff can carry a large original". This delta starts from that change's text and changes only the import identity scenario. Whichever change archives second refreshes its block so that both edits remain.

### D4. The reply's steps are plain shell lines

An agent in a remote sandbox has `sh` and `curl`, not `evermatter`. The reply gives three steps after the ticket:

1. `open` creates the session and prints the `Location` and secret headers.
2. `send` loops: it asks the session for its offset, then sends the next part with `tail`, `head` and `curl`. A rerun continues from the server's offset.
3. `check` reads the session until it reports `committed`, with the receipt that the one-request send returns.

The `open` line base64-encodes the metadata in the shell. The MCP reply scrubber treats a long base64 run as a credential, and it redacted a digest that the server had encoded.

### D5. The size refusal names its remedy

Above the per-file setting, the refusal reads: `TOO_LARGE: this file is <size> bytes and this server keeps one file of at most <limit> bytes. The server's EVERMATTER_UPLOAD_SESSION_MAX_BYTES setting raises that limit`. A one-request send that exceeds its ticket tells the agent to ask `upload_files` again with `size_bytes` and `filename`.

## Risks and trade-offs

- A crash after a save on arrival and before the session records its commit can repeat the save when the session recovers. The save finds the earlier file by its bytes, so the result is one stored file and an `already_stored` row.
- A large upload of any lane now needs the owner's unrestricted login. A restricted login gets `UPLOAD_HANDOFF_UNAVAILABLE` for a file above one request, as a large Source did before.
- Each part adds one offset request. A 10 GiB file in 32 MiB parts makes about 320 part requests and 320 offset requests, each bounded as before. One login keeps at most four sessions open at once.

## Rollback

Set `EVERMATTER_UPLOAD_SESSION_MAX_BYTES=2147483648` to restore the old session ceiling. Revert the release to restore the 100 MiB ticket refusal.
