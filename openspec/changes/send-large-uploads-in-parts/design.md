## Context

A personal server already serves tus 1.0 upload sessions under `/upload/sessions`. Before this change only two clients used them: `evermatter attach` for a local file, and a Source ticket without a hold. Every other `upload_files` ticket refused a file above a fixed 100 MiB. Three constants held the largest file: the ticket's `MAX_BYTES`, the preserve path's `MAX_UPLOAD_BYTES` and the transfer default. The session limit was a fourth value, `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` with a 2 GiB default.

Disk admission keeps its floors, eviction and room checks. A session checks room, free disk and the vault's upload allowance when it opens, and the save checks them again before it keeps the bytes. This change alters only what a held session's commit allocates (D6).

## Decisions

### D1. One setting bounds a file, with a 10 GiB default

`EVERMATTER_UPLOAD_SESSION_MAX_BYTES` is the largest file that an upload session, a plain `/upload` request on either listener, a held upload and a pulled file handle may carry on a standalone server. `upload_sessions.max_bytes_from_env()` is its only reader. An import archive has a lower bound (D8).

The default is 10 GiB. A session carries any length in parts of at most 64 MiB, so the limit no longer protects memory or one request. The disk checks bound what the server stores. The default only stops a mistaken declaration, and 10 GiB keeps a long recording. A session's time to live counts from its last accepted part, so a slow send can keep going while parts keep arriving. An operator who needs more raises the setting.

A Cloud cell keeps the cap that its artifact broker grants, because the gateway owns that route.

### D2. Two request limits: the listener's and the proxy edge's

`EVERMATTER_UPLOAD_MAX_BYTES` stays the most that one plain request carries, 100 MiB by default. `single_request_max_bytes()` clamps it to the per-file setting, and the loopback limit is clamped the same way.

`EVERMATTER_UPLOAD_EDGE_MAX_BYTES`, default 100 MiB, is the proxy edge's body cap. A ticket sends at most the smaller of the two in one request, through `ticket_request_max_bytes()`, and sends a larger file in parts. `upload_sessions` holds both settings and the one 100 MiB default. A deployment with no proxy in front of the listener raises both.

Upgrade effect: before this change a ticket took at most the smaller of `EVERMATTER_UPLOAD_MAX_BYTES` and a fixed 100 MiB. With the edge setting at its default, a ticket routes exactly as before. A deployment that raised `EVERMATTER_UPLOAD_MAX_BYTES` still gets one-request tickets of at most 100 MiB, and larger files in parts, until it raises the edge setting too.

### D3. The ticket routes by declared size on every lane

`prepare_upload` compares `size_bytes` with the ticket's request limit (D2). Above it, on a personal server, every lane gets a resumable ticket. The ticket uses the existing delegated store and its `source-` session prefix, so sessions opened before the upgrade still resume. A Source without a hold still publishes when the session commits. Every other ticket ends as a hold:

- An Evidence or held Source ticket holds the file under the session secret, and the reply's `save` step redeems it.
- An import ticket holds the archive under the name that `imports.file` derives from the ticket token.
- An import identity rides on the hold, so a replayed import finds the earlier Source.
- An Evidence ticket with a destination saves on arrival and records the same `upload-…` status that a one-request send records. Each part that the session accepts extends that status record to the session's expiry plus one hold's life, so the status never lapses while its session lives. A session that keeps nothing settles that status as `refused` or `failed`, with its code and reason: bytes that fail the digest, a cancelled session, and an open refused after the claim. A save that fails with a retryable code parks the session as retryable and sets the status to `waiting`, with the park's code, its reason and what retries it; the commit that follows sets `saved`. A session that expires while receiving settles the status `failed` with nothing kept. One that expires while committing settles it `unknown`, because the save may have finished, with a reason that says to check before resending. A retryable park that expires still settles `failed` with the park's code. A terminal status write waits for the status lock until it lands; a non-terminal write may skip.

The save on arrival runs in the session's background commit, outside any MCP request, so a file of several gigabytes fits no request budget. Evidence with `scope` and `category`, and a Source without a hold, therefore keep a large file as its last part arrives. A hold remains only where a later call needs its handle: `imports.file`, or a save that takes fields the ticket does not carry. The reply then says that this save copies and hashes the whole file and can take a while.

A resumable ticket requires `expected_sha256` and the owner's unrestricted login, as a large Source did before. A caller that passes its own `max_bytes` keeps a one-request ticket.

The active change `add-link-capture` also modifies the requirement "A personal Source handoff can carry a large original". This delta starts from that change's text and changes only the import identity scenario. Whichever change archives second refreshes its block so that both edits remain.

### D4. The reply's steps are plain shell lines

An agent in a remote sandbox has `sh` and `curl`, not `evermatter`. The reply gives three steps after the ticket:

1. `open` creates the session and prints the `Location` and secret headers.
2. `send` loops: it asks the session for its offset, then sends the next part with `tail`, `head` and `curl`. A rerun continues from the server's offset. When a part does not move the offset, the line prints the HTTP status and the server's answer and exits non-zero.
3. `check` reads the session until it reports `committed`, with the receipt that the one-request send returns.

The `open` line base64-encodes the metadata in the shell. The MCP reply scrubber treats a long base64 run as a credential, and it redacted a digest that the server had encoded.

### D5. Each refusal names its remedy

- Above the per-file setting: `TOO_LARGE: this file is <size> bytes and this server keeps one file of at most <limit> bytes. The server's EVERMATTER_UPLOAD_SESSION_MAX_BYTES setting raises that limit`.
- A one-request send that exceeds its ticket tells the agent to ask `upload_files` again with `size_bytes` and `filename`.
- A login that cannot open an upload in parts keeps the code `UPLOAD_HANDOFF_UNAVAILABLE`, and its reason says that the owner's own login can, or that a file within the request limit goes through.
- A send page ticket with no digest, for a file above the request limit, says that a sandbox can send it in parts with `expected_sha256`, or that the person can run `evermatter attach` on the server.
- A typed refusal raised before any session record restores the ticket when it can still be used, and the status keeps `not_received` with `last_refusal` set to that refusal's code.

### D6. A held commit links the part instead of copying it

A held session's commit gives the verified part a second name in the hold store with a hard link. Both stores sit under the vault's private state directory, so the link costs no bytes. The part keeps its own name until the session finishes, so a retried commit can hold it again. The file is one copy on disk until a save makes the vault's copy, and a save on arrival no longer needs three copies.

Where the link fails, because the stores sit on different volumes or the volume has no hard links, the hold copies the file. It first checks the room and free disk for that copy, under the allocation lock, as a one-request hold does.

`commit_copy_count` counts nothing for a held session without a destination: its commit allocates nothing, and the later save checks its own room. A held session with a destination counts the copies of its save, as an Evidence session does.

### D7. Batches use each item's lane and one hold-quota rule

A batch item above one request gets the same part-sending ticket and steps that a single call gives it. The batch pre-check refuses only what that single call would refuse: the per-file cap, or one request on a Cloud cell or under the caller's own `max_bytes`. When any item goes in parts, the batch reply carries each item's own steps. One hold-quota rule runs at issue and at send: the binding's held bytes count against the session cap whenever it holds or is issued a part-sent file, and otherwise against the one-request limit. A refusal names whether the count or the bytes caused it, with the bytes already held and the limit.

### D8. The import lane is bounded by what one import unpacks

`imports.file` refuses an archive whose members unpack to more than `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES` (default 512 MiB), and a zip member above 2 GiB. An archive's members take about its own size or more, so `upload_files` with lane `import` refuses a declared `size_bytes` above that cap with `ARCHIVE_TOO_LARGE`, before any byte is sent. The refusal names the cap and its setting.

## Risks and trade-offs

- A crash after a save on arrival and before the session records its commit can repeat the save when the session recovers. The save reads the file that the destination already holds and compares its hash, so the result is one stored file and an `already_stored` row even when the duplicate index cannot answer.
- A large upload of any lane now needs the owner's unrestricted login. A restricted login is refused for a file above one request, as a large Source was before, and its refusal now names the cause and the remedy.
- The hold shares the part's file. The session writes no more to a verified part, and redeeming the hold hashes the bytes again, so a changed file is refused.
- An uncompressed tar of many small members can be a little larger than what it unpacks to. Near the import cap, the ticket can refuse such an archive; compressing it or raising the setting sends it.
- Each part adds one offset request. Parts are a fixed 32 MiB, within the default 100 MiB proxy-edge cap; the edge setting decides whether a file routes in parts, not the size of those parts. One login keeps at most four sessions open at once.

## Deferred

The browser send page still sends one request. A person in a browser sends a file within the request limit; a larger file goes from an assistant's sandbox in parts or through `evermatter attach`. A follow-up in this programme adds parts to the page.

## Rollback

Set `EVERMATTER_UPLOAD_SESSION_MAX_BYTES=2147483648` to restore the old session ceiling. Revert the release to restore the 100 MiB ticket refusal.
