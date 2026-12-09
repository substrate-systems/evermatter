## Context

A personal server serves tus 1.0.0 upload sessions (`upload_sessions.py`, routes in `server_transfer.py`). A Cloud cell is one process on one volume and runs the same code, but registers only `POST /upload` and `GET /download`. The Substrate gateway relays `POST /upload` by streaming the body and signs a 60-second origin proof for every forwarded request. Cloud authority differs from a personal server's: a cell holds no login state, so `origin_login_state` refuses there by design, and the gateway's proof names the login instead.

## Decisions

### D1. The cell's session, behind the gateway

The gateway proxies the cell's existing sessions. Rejected: presigned object-store multipart, as Cloud folder import uses. It still lands the bytes on the cell volume, and it needs client-side encryption to the cell's recipient plus a cell hold, which a sandbox agent's shell lines cannot do. Files larger than a cell's disk stay deferred to the direct object-store path in `add-cloud-media-store`.

### D2. A session capsule inside the secret

Creation's handoff capsule lives 900 seconds; a multi-GiB send outlives it, and every part must reach the right cell under the right login. On a created session the gateway signs a session capsule (Ed25519, the artifact signing key, audience `exomem-cloud-upload-session`, 72-hour life from creation) holding the login's origin fields and the session id. It returns `Exomem-Upload-Secret: <capsule as lowercase hex>:<cell secret>`. Hex survives output scrubbing, as the handoff token's capsule does. Every later request resends that value; the gateway splits it at the first colon, verifies the capsule, requires the path id to equal the capsule's session id, rechecks the login as it is now, and forwards only the cell secret with a proof of purpose `upload-session`. The shell lines and `evermatter attach` need no new header. A revoked login is refused on its next part.

A signing-key rotation ends live capsules. Such a session can be neither resumed nor deleted; it expires 24 hours after its last part, or after it opened if no part arrived, and until then it holds its whole declared length (its received bytes stay on disk in its part file, and its unsent bytes count as reserved room) and one of its binding's four open-session slots. The runbook says to rotate between uploads. Rejected for now: verifying capsules against the previous key for their 72-hour life, which the gateway would need a second key slot for.

### D3. Cloud authority inside and outside a request

Inside a request, `prepare_upload`, `claim_upload(resumable=True)` and `source_principal` accept a Cloud principal when `cloud_origin.matches(who)` holds for the verified proof. The background commit, timer retries and startup recovery run without a request; there they check the stored binding and governance, as `origin_revalidates_in_background()` does. Accepted gap: a login revoked after its last part still gets its Source. The gateway has refused every request after the revocation. The modified requirement "A resumable Source rechecks its issuing authority until publication" states this.

### D4. A cell list, one cap

`cloudGateway.uploadSessions.cellIds` lists the upload cells that also serve sessions; it is empty by default, and cellctl refuses a listed cell that is not an upload cell. `maxGiB` (default 4) is a ceiling, not a promise: a file needs about three times its size free on the cell's volume (D6) on a cell that keeps shared originals, which every new Cloud cell does: its parts and two copies, from a save or from a pooled Source's commit. Twice applies only to a Source that commits itself, when it names its file and that name has no suffix or the cell keeps no shared originals; a held file needs three times on every cell. The cell's room bounds a file to about a third of its free bytes, whatever this cap allows. It renders `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` with the cell switch `EVERMATTER_CLOUD_UPLOAD_SESSIONS=1` on each listed cell, and the gateway's flag turns on once the list is not empty. A listed cell issues session handoffs at once, and an older gateway answers them 404, so a cell is listed only after the gateway release. A list rather than a switch lets the canary serve sessions alone until task 5.1 passes. Undo empties the list first, then rolls the gateway back.

### D5. Held files and pulls keep separate limits

With sessions on, a Cloud cell's `fetch_budget()` admits one call's files up to the session cap, and its `pull_cap` keeps every pull through the artifact broker at the broker's 100 MiB and fixed deadlines, because a pull crosses the network on those deadlines. A held file is already on the cell, so its redemption takes the session cap, the reasoning `adoption_ceiling` uses. The callers whose limit rises with it, each as on a personal server:

- `stage_artifact`: a held file redeems up to the cap; a broker pull still meets `pull_cap`.
- The upload handoff's limit (`upload_handoff.py`) and a hold's own cap (`server_transfer.py`): a session would be useless without them.
- The fetched-Source intake allowance (`write_intake.py`): it bounds the same held files.

`copy-as-sources` keeps the broker cap on a Cloud cell. It reads a text file whole only up to 4 MiB, but it hashes a larger selected file whole inside the request before it skips it as not text. That hash at the session cap on other servers is old debt.

### D6. Room for the commit peak

Before the ticket is spent, the session's open requires room for the commit's peak. `prepare_upload` makes the same check when it issues the ticket, and the open repeats it because the room can change between the two. On a cell with an upload floor, the peak is computed by the function the commit reserves with, as before.

A served cell sets no upload floor and keeps no room ledger. There the check fences exactly this: the session's parts, plus the commit's copies of the file, must fit in the volume's free bytes, less the bytes that other open sessions have still to send. A Cloud session is one of two kinds, told apart by its target's `hold`. A held session reaches the vault through a save that checks no room: the save that redeems the hold, or the save on arrival (`_save_on_arrival`, then `preserve_artifacts`) of a destination session. That save copies the file twice: it spools the stream to the temporary directory, which is on the vault's volume on a cell, then copies the spool into its batch or pool stage, while the held file stays on disk. For a held session the check counts at least two copies, or the commit's own count when that is larger. A session without a hold, such as a Source that `upload_files` issues without `hold`, commits itself (`_commit_source_session`) with no save; the check counts its commit's copies, as the path with an upload floor does. The count of other sessions' unsent bytes is the one that session creation already uses (`_open_sessions` in `upload_sessions.py`).

The refusal is `507 UPLOAD_SESSION_NO_SPACE`. It says that nothing was kept, names the largest file the vault can take now (free bytes less the others' unsent bytes, divided by the copies plus one), and tells the agent to tell the person that limit. It does not invite the agent to free room or delete anything. The ticket stays usable. This turns a commit or a save that fails for room after every part has arrived into a refusal before any byte moves.

### D7. The gateway's own pool and limits

Session requests take slots from their own in-flight pool and rate bucket, apart from MCP's, so parts sent back to back for hours never starve MCP calls. The limits:

| Where | Limit |
|---|---|
| Gateway, per process | 16 session requests in flight (`EXOMEM_GATEWAY_MAX_UPLOAD_SESSIONS`, 1–128) |
| Gateway, per tenant | 4 session requests in flight, whatever the client |
| Gateway, per tenant and client | 600 session requests a minute |
| Gateway, per part | a declared body of at most 65 MiB, and 60 seconds without a byte ends the part |
| Cell, per part | 64 MiB |
| Cell, per binding | 4 open sessions |
| Session | 24 hours after its last part, or after it opened if no part arrived; its capsule 72 hours from creation |

A busy answer is a 429 with `Retry-After`. A part that the idle bound ends keeps the bytes that arrived, and the client resumes from the cell's offset.

## Wire contract

`infra/contracts/cloud-upload-sessions-v1.json` is the one place for paths, headers and their two spellings, the relative `Location`, envelope prefixes, the ticket each envelope maps to, proof purposes with their exact fields, the capsule's fields and life, the composite secret's grammar, and the relay rules. The cell's tests and the gateway's tests both load it, and the gateway's test compares each of its wire constants with it; Substrate keeps a copy under its drift check.

## Risks

- The cell's room bounds a file to about a third of the volume's free bytes, less other open sessions' unsent bytes, because a file needs about three times its size on a cell that keeps shared originals, which every new Cloud cell does; twice applies only to a Source that commits itself, when it names its file and that name has no suffix or the cell keeps no shared originals; `maxGiB` is only a ceiling that caps it further. A refused upload writes nothing, so it never makes the cell grow. The refusal names the largest file the cell can take now.
- A session file above the media store's offload bound stays resident on the cell volume (`add-cloud-media-store` D12): it is never offloaded, so it keeps taking room that later uploads need.
- D6 fences only session uploads. A Cloud vault write outside a session checks no room on the volume; that is old debt outside this change.
- On a Cloud cell a session file's save copies it twice under the cell's write boundary, so other writes wait for those copies. Redeeming a hold by renaming it into a stage is a named follow-up.
- An abandoned session (a sandbox reset, a send from another directory, a lost session file) holds its whole declared length and one of its binding's four open-session slots until it expires 24 hours after its last part, or after it opened if no part arrived: its received bytes stay on disk in its part file, and its unsent bytes count as reserved room. No served step cancels it, so a retry after a sandbox reset needs room beside it. Follow-up: when a session opens for the same binding, digest and target, the cell supersedes the older receiving one.
- The fence is a check, not a reservation for the commit's copies: two sessions that both pass it can still collide when their commits or redeeming saves run at the same time.
- The 900-second edge read timeout bounds one part, not the session; a 32 MiB part needs about 0.3 Mbit/s.
