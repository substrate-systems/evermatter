## Why

An assistant cannot save a file larger than 100 MiB through `upload_files` on a personal server (incident of 2026-12-05). The ticket path refuses such a file outright. Only a Source without a hold gets a resumable session, and its next step runs the `evermatter` command, which a remote sandbox does not have. Three separate constants hold the largest file that one upload may carry, so raising one leaves the others in force.

## What changes

- One setting, `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` (`EXOMEM_` also accepted), bounds one file in an upload session, a plain request, a held upload and a pulled file handle on a standalone server. Its default rises from 2 GiB to 10 GiB. The fixed 100 MiB ticket constant and the duplicate preserve and transfer constants are removed.
- An import archive has a lower bound. `upload_files` with lane `import` refuses an archive larger than `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES` (default 512 MiB), the most that one import unpacks, before any byte is sent. The unpack still refuses a zip member above 2 GiB.
- `EVERMATTER_UPLOAD_MAX_BYTES` stays the most that one plain request carries. It never exceeds the per-file setting. A new `EVERMATTER_UPLOAD_EDGE_MAX_BYTES` (default 100 MiB, the proxy edge's body cap) bounds what a ticket sends in one request.
- `upload_files` routes by the declared `size_bytes`. Above the ticket's request limit, every lane gets a resumable session: Evidence, Source with or without a hold, an import identity, the import lane, and an Evidence ticket that saves on arrival. The reply gives ordered `open`, `send` and `check` steps as shell lines that need only `sh` and `curl`. The session ends as the one-request send ends: a held file, a save to the ticket's destination, or a published Source.
- A held session's commit links the verified part into the hold store instead of copying it, so the file is one copy on disk until a save makes the vault's copy.
- Each part that a session accepts keeps the destination ticket's status record alive for as long as the session lives.
- A batch routes each item by its own lane: a large item gets the same part-sending ticket and steps as a single call, and the batch reply carries those per-item steps. One hold-quota rule at issue and send counts held bytes against the session cap once a part-sent file is involved.
- A destination save that fails for a retryable reason parks as `waiting` and retries; a session that expires while committing reports `unknown` because the save may have landed. Terminal upload status writes wait until they land.
- A typed refusal before any session record restores the ticket and leaves the status `not_received` with `last_refusal`.
- A file above the per-file setting is refused with `TOO_LARGE`. The refusal names the file's size, the limit and the setting that raises it.
- A login that cannot open an upload in parts is told so, and told that the owner's login can or that a file within one request goes through.
- A send page ticket without a digest, for a file above one request, says what the person can do: an assistant sends it in parts from a sandbox, or the person runs `evermatter attach` on the server.
- `evermatter attach` follows a ticket session that saves on arrival and prints its saved receipt.
- Evermatter Cloud keeps its gateway's own cap and route.

Deferred: the browser send page in parts. The page still sends one request, so a person in a browser sends a file of at most 100 MiB. A follow-up in this programme adds parts to the page.

## Capabilities

### Modified capabilities

- `client-artifact-preservation`: every personal upload lane sends a file larger than one request in parts. One setting bounds a file on the session, request, hold and pull routes, and the import lane refuses an archive above the import expansion cap.
- `local-client-ingress`: a session that an upload ticket opens takes that ticket's lane, hold, destination and import identity.

## Impact

Clients that send a file within one request see no change. A client that sends a larger file now gets session steps instead of a refusal. A large ticket upload still requires the owner's unrestricted login, as a large Source did before, and a restricted login's refusal names that cause. Disk admission keeps its floors, eviction and room checks. A held session's commit no longer copies the file, so it reserves room only for the copies that a save on arrival makes. The change needs no migration. Setting `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` back to 2147483648 restores the old ceiling.
