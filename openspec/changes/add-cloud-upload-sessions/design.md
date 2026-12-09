## Context

A personal server serves tus 1.0.0 upload sessions (`upload_sessions.py`, routes in `server_transfer.py`). A Cloud cell is one process on one volume and runs the same code, but registers only `POST /upload` and `GET /download`. The Substrate gateway relays `POST /upload` by streaming the body and signs a 60-second origin proof for every forwarded request. Cloud authority differs from a personal server's: a cell holds no login state, so `origin_login_state` refuses there by design, and the gateway's proof names the login instead.

## Decisions

### D1. The cell's session, behind the gateway

The gateway proxies the cell's existing sessions. Rejected: presigned object-store multipart, as Cloud folder import uses. It still lands the bytes on the cell volume, and it needs client-side encryption to the cell's recipient plus a cell hold, which a sandbox agent's shell lines cannot do. Files larger than a cell's disk stay deferred to the direct object-store path in `add-cloud-media-store`.

### D2. A session capsule inside the secret

Creation's handoff capsule lives 900 seconds; a multi-GiB send outlives it, and every part must reach the right cell under the right login. On a created session the gateway signs a session capsule (Ed25519, the artifact signing key, audience `exomem-cloud-upload-session`, 72-hour life) holding the login's origin fields and the session id. It returns `Exomem-Upload-Secret: <capsule as lowercase hex>:<cell secret>`. Hex survives output scrubbing, as the handoff token's capsule does. Every later request resends that value; the gateway splits it at the first colon, verifies the capsule, requires the path id to equal the capsule's session id, rechecks the login as it is now, and forwards only the cell secret with a proof of purpose `upload-session`. The shell lines and `evermatter attach` need no new header. A revoked login is refused on its next part. A signing-key rotation ends live capsules; the client then opens a new session.

### D3. Cloud authority inside and outside a request

Inside a request, `prepare_upload`, `claim_upload(resumable=True)` and `source_principal` accept a Cloud principal when `cloud_origin.matches(who)` holds for the verified proof. The background commit, timer retries and startup recovery run without a request; there they check the stored binding and governance, as `origin_revalidates_in_background()` does. Accepted gap: a login revoked after its last part still gets its Source. The gateway has refused every request after the revocation.

### D4. One switch, one cap

`cloudGateway.uploadSessions.enabled` and `maxGiB` render `EVERMATTER_CLOUD_UPLOAD_SESSIONS=1` and `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` on upload cells and the matching flag on the gateway. On a cell, an absent or false switch means no session routes and no session in a handoff, whatever the cap. Undo turns the switch off first, then rolls the gateway back.

### D5. Held files and pulls keep separate limits

On a Cloud cell, `fetch_budget()` and the artifact broker's grant cap stay at 100 MiB with fixed deadlines, because a pull crosses the network on those deadlines. A held file is already on the cell, so its redemption takes the session cap, the reasoning `adoption_ceiling` uses.

### D6. Room for the commit peak

Creation, and `prepare_upload` before the ticket is spent, require room for the commit's peak, computed by the same function the commit reserves with. The refusal names the cell's room and says nothing was kept. This turns a late wait on `MEDIA_SPACE_BUSY` into a refusal before any byte moves.

### D7. The gateway's own pool

Session and exchange requests take slots from their own in-flight pool and rate bucket, apart from MCP's, so parts sent back to back for hours never starve MCP calls.

### D8. The claim exchange relay

`POST /upload/exchange` carries a Cloud-enveloped claim. The gateway signs a proof of purpose `upload-exchange` bound to the claim's SHA-256, adds a fresh route capsule so the cell can envelope the ticket it mints, and relays the answer headers and the cell's small JSON. The cell's exchange belongs to `keep-a-sandbox-file-in-one-step`; its Cloud registration follows whichever change reaches `main` second.

## Wire contract

`infra/contracts/cloud-upload-sessions-v1.json` is the one place for paths, headers, envelope prefixes, the ticket each envelope maps to, proof purposes with their exact fields, the capsule's fields and life, and the composite secret's grammar. The cell's tests and the gateway's tests both load it; Substrate keeps a copy under its drift check.

## Risks

- A cell's free disk bounds a file, below the configured cap until the cell grows. The refusal names the room.
- The 900-second edge read timeout bounds one part, not the session; a 32 MiB part needs about 0.3 Mbit/s.
