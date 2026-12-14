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

`cloudGateway.uploadSessions.cellIds` lists the upload cells that also serve sessions; it is empty by default, and cellctl refuses a listed cell that is not an upload cell. `maxGiB` (default 4) is a ceiling, not a promise: a file needs about three times its size free on the cell's volume (D6) on a cell that keeps shared originals, which every new Cloud cell does: its parts and two copies, from a save or from a pooled Source's commit. Twice applies only to a Source that commits itself, either when the cell keeps no shared originals, or when its file's name has no suffix; a held file needs three times on every cell. The cell's room bounds a file to about a third of its free bytes, whatever this cap allows. It renders `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` with the cell switch `EVERMATTER_CLOUD_UPLOAD_SESSIONS=1` on each listed cell, and the gateway's flag turns on once the list is not empty. A listed cell issues session handoffs at once, and an older gateway answers them 404, so a cell is listed only after the gateway release. A list rather than a switch lets the canary serve sessions alone until task 5.1 passes. Undo empties the list first, then rolls the gateway back.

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

### D8. A session cell serves the sender line

`keep-a-sandbox-file-in-one-step` gives a save's `upload` reply one line. On a personal server the line fetches a sender script from `GET /upload/sessions/sender`, checks its SHA-256 and runs it, and the sender sends in parts above the one-request cap. A Cloud cell serves an inline one-request line, because the gateway relayed no sender and no save-bound session. On a cell that serves sessions (D4) both now exist, so its save reply serves the sender line. A cell with sessions off keeps the inline line.

- **One sender, two forms.** The sender takes the server's base as an argument, as it takes the file's path, so its bytes do not depend on the login's resource and one digest serves every login of a cell. The gateway derives a login's upload URL from its resource, so a base rendered into the script could differ from the base the line holds. The cell renders the sender in its Cloud form. That form reads the verdict from `Exomem-Upload-State`, which is the header the gateway relays, and prints the inline Cloud line's sentences for the gateway's own answers: a refused ticket, a body too large, too many requests or a cell not ready, and a timeout. The personal form keeps `Exomem-Upload-Outcome`. Every exit after which the file may be kept prints the `status` read in both forms.
- **The sender route.** The cell registers `GET /upload/sessions/sender` with its session routes, before `{session_id}`. The gateway admits the client's upload envelope with one login check, then calls the cell with a proof of its own purpose, `upload-sender`, which binds no ticket. It forwards no ticket. The sender's bytes do not depend on the ticket, so the cell needs none, and no proof that could spend a ticket travels on a read. The cell answers `text/plain` with `Cache-Control: no-store`, and the gateway relays the bytes unchanged, because the line pins their digest.
- **A save-bound session.** The cell's create admits a save-bound one-request ticket, as a personal server's does. The gateway's create admission takes either envelope, and its `upload` proof binds the full ticket.
- **The served line.** The line keeps one private upload directory per ticket. A rerun reads a sender that an earlier run kept there once, hashes those bytes and runs the same bytes only when they match the pinned digest. Otherwise it fetches the sender with the ticket in an `Authorization` header that curl reads from standard input, checks the digest and runs it. Once the sender holds its per-upload lock, it writes the verified bytes into that directory atomically. Its terminal cleanup removes them, and an interrupted send keeps them. The handoff envelope lives 900 seconds, but a session lives 24 hours after its last part (D7). After the 900 seconds a fetch is refused, and a line that fetched on every run would strand a live session. The ticket also appears in the line itself, so the agent's shell holds it in its arguments while the line runs; standard input keeps it out of curl's own arguments only.
- **The Cloud line's budget.** The inline line's 1,250-character limit applies to the sender line on a session cell too, and one test renders it.

### D9. What ends a kept upload

A Cloud gateway answers 401, 404 or 410 itself when it cannot admit a login for the moment or when a cell is deselected. Such a status does not prove that a session is gone. The gateway therefore marks a terminal refusal with its own header, `Exomem-Upload-Refusal`, which it never copies from a cell, in one of two codes:

- `UPLOAD_SESSION_AUTHORITY_ENDED` on a 401 for a verified expired capsule of the requested session, or for a login family or grant that it confirmed ended.
- `UPLOAD_SESSION_GONE` on a 404 or 410 that the cell marked as its own session-gone answer, after the gateway verified the session's capsule. A session that expired 24 hours after its last part, or that the cell swept after its commit, answers this way while its capsule still lives.

The cell marks an answer as gone only when it knows the session is gone: its record file does not exist, the session has expired, or the secret does not match. Any other failure to read the record, such as `EIO` or `EMFILE` on a busy cell, answers a retryable 503 with no mark. A record that reads but does not parse also answers 503, until the expiry sweep removes it one session lifetime after its file last changed; every part rewrites the record, so the session would have expired by then, and it then answers as gone. The cell marks that answer with `Exomem-Upload-Cell-Refusal: UPLOAD_SESSION_GONE`, a header that survives `HEAD`, because a `HEAD` answer has no body and the rerun check is a `HEAD`. The gateway reads that header and never relays it. A bare 404 is not enough: a cell whose session routes are off answers the framework's 404, as during the D4 undo, while cell and gateway pods restart out of step, or when the closed-template policy refuses the switch on a cell that the gateway still lists. A live session must not be marked gone in that window.

On either code a Cloud client discards its kept files and opens no new session. A save-bound ticket is spent at create, and its envelope ends after 900 seconds, so no line can open a second session with it. The sender prints the `status` read, which says whether the file was saved, and tells the agent to save again if it was not. The three-step open line has no `status` step: it says the file may have been saved, and to ask for a new handoff if it was not.

On any other answer a Cloud client keeps the files. The sender prints the `status` read, and says to try later after a 429 or 503. Both clients say to run the line again after a bare 401, 404 or 410, and after any other status that HTTP defines as "try later" (RFC 9110, RFC 6585) or the 409 of a busy session. The clients treat any other status as one that a rerun repeats. The three-step open line then names a new handoff run from another directory, where no kept upload stands in its way. The sender names the same save once more, whose new ticket keeps its files in a directory of its own. One table in `upload_handoff` holds the statuses and codes that end an upload; both clients' end test, and the statuses that reach it, are rendered from it.

The gateway relays a cell's refusal of the open without a state or an outcome header, so the sender cannot print the cell's reason sentence. It prints the refusal's JSON in diagnostics, and says to run the line again only after a "try later" status. The Cloud reply's run instruction tells the agent to use the reason in that JSON's `outcome`.

The personal clients keep their own rules for what ends an upload. The three-step lines drop their kept files on 401, 404 or 410. The personal sender drops them on 404 or 410 and keeps them on 401. The personal three-step open line shares the Cloud line's rule for every other status: it says to run it again only after a "try later" status, and names a new handoff otherwise.

### D10. Archive order with `keep-a-sandbox-file-in-one-step`

That change's requirement "A Cloud cell keeps one inline one-request line" holds for every Cloud cell. This change modifies it to cells without sessions, so `keep-a-sandbox-file-in-one-step` archives first. Its task 7.1 proves the inline line on a real Cloud client; on a session cell the sender line replaces it, so 7.1 runs on a cell that is not listed, or proves the sender line where sessions are on.

Rejected: serving the sender publicly, as a personal server does. On Cloud the route lives behind the gateway's login check, so a public sender would need a second, unauthenticated gateway route.

## Wire contract

`infra/contracts/cloud-upload-sessions-v1.json` is the one place for paths, headers and their two spellings, the relative `Location`, envelope prefixes, the ticket each envelope maps to, proof purposes with their exact fields, the capsule's fields and life, the composite secret's grammar, and the relay rules. The cell's tests and the gateway's tests both load it, and the gateway's test compares each of its wire constants with it; Substrate keeps a copy under its drift check.

## Risks

- The cell's room bounds a file to about a third of the volume's free bytes, less other open sessions' unsent bytes, because a file needs about three times its size on a cell that keeps shared originals, which every new Cloud cell does; twice applies only to a Source that commits itself, either when the cell keeps no shared originals, or when its file's name has no suffix; `maxGiB` is only a ceiling that caps it further. A refused upload writes nothing, so it never makes the cell grow. The refusal names the largest file the cell can take now.
- A session file above the media store's offload bound stays resident on the cell volume (`add-cloud-media-store` D12): it is never offloaded, so it keeps taking room that later uploads need.
- D6 fences only session uploads. A Cloud vault write outside a session checks no room on the volume; that is old debt outside this change.
- On a Cloud cell a session file's save copies it twice under the cell's write boundary, so other writes wait for those copies. Redeeming a hold by renaming it into a stage is a named follow-up.
- An abandoned session (a sandbox reset, a send from another directory, a lost session file) holds its whole declared length and one of its binding's four open-session slots until it expires 24 hours after its last part, or after it opened if no part arrived: its received bytes stay on disk in its part file, and its unsent bytes count as reserved room. When a Cloud session opens for the same binding, digest and target, the cell retires the older receiving one and counts its room as free, so the same save with the same arguments needs no room beside it. A save with other arguments, or an older session that a part holds at that moment, still needs room beside it.
- The fence is a check, not a reservation for the commit's copies: two sessions that both pass it can still collide when their commits or redeeming saves run at the same time.
- The 900-second edge read timeout bounds one part, not the session; a 32 MiB part needs about 0.3 Mbit/s.
