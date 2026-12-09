## Why

Evermatter Cloud refuses any single file larger than 100 MiB. A personal server sends such a file in parts through a resumable session, but a Cloud cell serves no session route, and the Substrate gateway relays only one-request uploads. Recordings and videos therefore cannot be kept on Cloud at all. Task 5.3 of `add-cloud-media-store` (D8) already chose the fix: the gateway proxies the cell's existing resumable sessions.

## What changes

- The Substrate gateway serves `POST /upload/sessions` and `HEAD`, `PATCH`, `GET` and `DELETE` on `/upload/sessions/{id}` for each cell selected for uploads. It verifies the caller, rechecks the login on every request, signs a fresh origin proof bound to the session, and streams each part to the cell.
- Session creation takes the Cloud handoff token of a resumable ticket. The gateway answers with an `Exomem-Upload-Secret` that joins its own signed session capsule and the cell's secret. The served shell lines and `evermatter attach` resend that value unchanged, so an agent's Cloud flow is the personal server's flow.
- The gateway also relays `POST /upload/exchange`, which trades a save-bound claim plus the measured file size for a ticket (the one-step upload route).
- A Cloud cell serves the session routes when `EVERMATTER_CLOUD_UPLOAD_SESSIONS` is on, and offers a session in its upload handoff only then. Each session request needs the gateway's proof for that session. Authority inside a request comes from the gateway's proof; a commit that runs after the request has ended checks the stored binding instead.
- One chart value, `cloudGateway.uploadSessions` (`enabled`, `maxGiB`), turns sessions on and sets the per-file cap, rendered to the gateway and to every upload cell.
- A held file on a Cloud cell is redeemed up to the session cap, because its bytes are already on the cell. Pulls through the artifact broker keep their 100 MiB cap and fixed deadlines.
- A file that the cell cannot hold through its commit is refused before the ticket is spent, and the refusal names the room.
- `infra/contracts/cloud-upload-sessions-v1.json` pins the wire contract that both repositories test against.

## Capabilities

### Modified capabilities

- `attachment-source-ingestion`: Cloud lifts its transfer exclusion for resumable sessions.
- `client-artifact-preservation`: a Cloud upload cell sends a large file in parts through its gateway, and its held files redeem up to the session cap.

## Impact

A Cloud agent can keep a file larger than 100 MiB, up to the configured cap and the room on its cell. A cell's free disk also bounds a file until the cell grows; a file larger than a cell's disk stays out of reach (deferred to a direct object-store path, `add-cloud-media-store` design). The gateway release must precede the chart that turns sessions on. Undo: set `cloudGateway.uploadSessions.enabled` to false, which withdraws the cell routes; then the gateway can roll back. Live capsules end when the gateway's signing key rotates; the client then opens a new session.
