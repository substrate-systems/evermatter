## Why

Evermatter Cloud refuses any single file larger than 100 MiB. A personal server sends such a file in parts through a resumable session, but a Cloud cell serves no session route, and the Substrate gateway relays only one-request uploads. Recordings and videos therefore cannot be kept on Cloud at all. Task 5.3 of `add-cloud-media-store` (D8) already chose the fix: the gateway proxies the cell's existing resumable sessions.

## What changes

- The Substrate gateway serves `POST /upload/sessions` and `HEAD`, `PATCH`, `GET` and `DELETE` on `/upload/sessions/{id}`. It verifies the caller, rechecks the login on every request, signs a fresh origin proof bound to the session, and streams each part to the cell.
- Session creation takes the Cloud handoff token of a resumable ticket. The gateway answers with an `Exomem-Upload-Secret` that joins its own signed session capsule and the cell's secret, and relays the cell's relative `Location`. The served shell lines and `evermatter attach` resend that secret unchanged, so they need no new header; the Cloud secret is longer than a personal server's.
- A Cloud cell serves the session routes when `EVERMATTER_CLOUD_UPLOAD_SESSIONS` is on, and offers a session in its upload handoff only then. Each session request needs the gateway's proof for that session. Authority inside a request comes from the gateway's proof; a commit that runs after the request has ended checks the stored binding instead.
- The chart value `cloudGateway.uploadSessions` lists the cells that serve sessions (`cellIds`, empty by default) and sets the per-file ceiling (`maxGiB`, 4 by default). The gateway serves its routes once the list is not empty.
- A held file on a Cloud cell is redeemed up to the session cap, because its bytes are already on the cell. Pulls through the artifact broker keep their 100 MiB cap and fixed deadlines.
- A file that the cell cannot hold through its commit, or through the save that redeems its hold, is refused before the ticket is spent. The cell counts the bytes that other open sessions have still to send, and the refusal names the largest file it can take now.
- `infra/contracts/cloud-upload-sessions-v1.json` pins the wire contract that both repositories test against.

## Capabilities

### Modified capabilities

- `attachment-source-ingestion`: Cloud lifts its transfer exclusion for resumable sessions, and a resumable handoff's cap is the file's size within the session maximum.
- `client-artifact-preservation`: a Cloud upload cell sends a large file in parts through its gateway, its held files redeem up to the session cap, and its background commit checks the stored binding.

## Impact

A Cloud agent can keep a file larger than 100 MiB. The cell's room bounds it to a third to a half of the volume's free bytes, less other open sessions' unsent bytes, because a file needs two to three times its size free: three for a file that a save keeps, two for a Source that commits itself; `maxGiB` is a ceiling that caps it further. A refused upload writes nothing, so it never makes the cell grow. Rollout: release the gateway, list the canary cell alone, prove a 1 GiB upload with one interruption, then list the other upload cells. Undo: empty `cellIds`, which withdraws the cell routes; then the gateway can roll back. A signing-key rotation strands live sessions until they expire (design D2).
