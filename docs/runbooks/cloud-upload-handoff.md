<!-- authority:non-specification -->

# Cloud upload handoff configuration

A Cloud cell can issue the same exact-byte upload handoff as a personal server.
The Substrate gateway signs which OAuth login sent each request, and the cell
verifies that proof with the gateway's public key. This runbook covers the cell
side; the gateway side is in the Substrate Cloud operations runbook. It does not
authorize a live rollout.

## What a configured cell does

- It publishes `upload_files`: `hold=true` uploads, and `download` of a preserved original.
  A download returns the descriptor and a `next_step` command, never a link or blob.
- It serves one private `POST /upload` route. The route requires the cell bearer,
  then a gateway proof bound to the exact ticket, before it claims the ticket.
- It refuses the route while `EVERMATTER_CLOUD_READ_ONLY` is set, and leaves the
  ticket unspent.
- With the session switch on, it also serves the tus session routes:
  `POST /upload/sessions`, and `HEAD`, `PATCH`, `GET`, `DELETE` and `OPTIONS` on
  `/upload/sessions/{id}`. Creation requires a resumable ticket under
  `x-exomem-cloud-upload-ticket` and the `upload` proof bound to it; every
  session request requires the `upload-session` proof for the session id in its
  path, before any body byte is read. The read-only window refuses session
  requests the same way, and a pending commit stays retryable.
- It serves one private `GET /download?path=<vault path>` route. The route requires
  the cell bearer, then a gateway proof with `purpose: "download"` bound to the exact
  path, before it resolves anything. Each request, including each range request, has
  its own proof; there is no ticket. It serves a single byte range, and hydrates an
  evicted original through the media store first.
- It keeps every other Cloud exclusion. It serves no REST route, and serves no
  resumable upload route while the session switch is off.

## Configuration

One list selects the cells on both sides. Set `cloudGateway.uploadCellIds` in the
private platform values to the JSON array of the cells' 16-character base32 IDs.
Keep the IDs in private values, not in the repository. The chart renders that one
list into both consumers, so the two lists cannot differ:

| Consumer | What the chart renders |
|---|---|
| Gateway | `EVERMATTER_CLOUD_UPLOAD_ENABLED=true`, `EVERMATTER_CLOUD_UPLOAD_CELL_IDS` with the list, and `EVERMATTER_CLOUD_ARTIFACT_SIGNING_KEY` from the private signing-key Secret. |
| cellctl | `CELLCTL_UPLOAD_CELL_IDS` with the same list. `CELLCTL_UPLOAD_PUBLIC_KEY` from the public-key Secret, whenever the gateway holds the signing key: `cloudGateway.artifactTransportEnabled` is true or the list is not empty. |
| Selected cell | `EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY`: the PEM public half of the gateway's Ed25519 artifact signing pair. cellctl sets it only on listed cells, and it is the switch that registers the upload and download routes. |
| Every cell | `EVERMATTER_CLOUD_PROOF_PUBLIC_KEY`: the same PEM public key. cellctl sets it on every cell whenever it holds `CELLCTL_UPLOAD_PUBLIC_KEY`. The cell verifies the gateway's request proofs with it, and registers no route for it. |
| Ingress | One route for `POST /upload` and one for `GET /download` on the gateway host. Each adds only the trusted-ingress header and sets no body limit or buffering, so the Traefik edge stays a pass-through for large bodies. |

The cell reads the public half from `artifactBroker.publicKeySecretName` /
`publicKeySecretKey`, the Secret that the artifact broker also uses. The private
half goes only to the gateway. A malformed key stops the cell at startup and
names only the variable; cellctl refuses to start on one.

The chart does not check that this Secret exists. Apply it before the upgrade:
cellctl does not start without it. The artifact transport runbook describes its
delivery.

The gateway has no switch for all cells, so uploads follow the list only. A cell
in the list restarts once when the list first names it, and again when the
signing pair rotates. Every cell restarts once when cellctl first renders the
proof key, and again when the signing pair rotates. The chart sets
`CELLCTL_UPLOAD_PUBLIC_KEY` whenever the gateway holds the signing key, that is,
when `cloudGateway.artifactTransportEnabled` is true or
`cloudGateway.uploadCellIds` is not empty. A platform with artifact transport
and an empty list therefore gives every cell the proof key and no cell the upload key.

The chart refuses to render a non-empty list unless these hold:

- `cloudGateway.enabled` and `cellctl.enabled` are true.
- When `cloudIngress.enabled` is true,
  `traefik.ports.websecure.transport.respondingTimeouts.readTimeout` is at least
  `900s`. Traefik cuts a request that takes longer than this value to send its
  body, and its default is `60s`. The setting covers every route on the edge
  because Traefik has no timeout for one route. Changing it restarts the Traefik
  pod, which causes a short edge outage.

The read-timeout check runs only when `cloudIngress.enabled` is true. With any
other ingress, set the same timeout there: the chart cannot check it.

This chart does not set the gateway's own body limit or request timeout. The
gateway release must accept a body of at least 101 MiB and allow 900 s for one
request, or a large upload fails at the gateway behind a correct edge.

The edge rule for `GET /download` sets no timeout. The gateway bounds each
download stream with an idle bound (default 60 seconds) and a total cap (default 900 seconds).

## Resumable upload sessions

A file larger than the 101 MiB one-request cap goes in parts through an upload
session. `cloudGateway.uploadSessions.cellIds` lists the upload cells that also
serve sessions; each must also be in `uploadCellIds`. It is empty by default.
`maxGiB` (default 4) is the largest file one session commits. It is a ceiling,
not a promise: a file needs about three times its size free on the cell's
volume, for its parts and two copies, on a cell that keeps shared originals,
which every new Cloud cell does. Twice applies only to a Source that commits
itself, either when the cell keeps no shared originals, or when its file's name
has no suffix; a held file needs three times on every cell. So the cell's
room bounds a file to about a third of its free bytes:

| Consumer | What the chart renders |
|---|---|
| Gateway | `EVERMATTER_CLOUD_UPLOAD_SESSIONS_ENABLED=true` once `cellIds` is not empty. |
| cellctl | `CELLCTL_UPLOAD_SESSION_CELL_IDS` and `CELLCTL_UPLOAD_SESSION_MAX_BYTES` (`maxGiB` × 2^30). cellctl refuses to start when a listed cell is not an upload cell. |
| Listed cell | `EVERMATTER_CLOUD_UPLOAD_SESSIONS=1` and `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`. |
| Ingress | `PathPrefix(/upload/sessions)` with only the trusted-ingress header — no body limit or buffering, the `/upload` rule's shape. |

The served shell lines need curl 7.55 or later on the agent's side, for
`--suppress-connect-headers` and `-H @file`.

A listed cell issues session handoffs at once, and an older gateway answers
them 404, so the agent's upload fails. Roll out in this order:

1. Release the gateway that serves `/upload/sessions`.
2. Set `cellIds` to the canary cell alone and upgrade the chart. cellctl restarts that cell once.
3. Send a file of at least 1 GiB through an agent, with one interruption, and compare its SHA-256.
4. Add the other upload cells to `cellIds` and upgrade the chart.

The cell's room bounds a file to about a third of the volume's free bytes,
less the bytes that other open sessions have still to send, because a file
needs about three times its size free. A file above that bound is
refused before any byte moves: the session's open answers
`507 UPLOAD_SESSION_NO_SPACE` with the largest file the cell can take now, and
the handoff stays usable. A refused upload writes nothing, so it never makes the
cell grow.

Rotating the signing pair retires the key every session capsule is checked
against. A live session then cannot be resumed or deleted. It expires 24 hours
after its last part, or after it opened if no part arrived. Until then it holds
its whole declared length (its received bytes stay on disk and its unsent bytes
count as reserved room) and one of its binding's four open-session slots.
Rotate between uploads.

## Workspace members

A cell serves workspace members only when the operator lists it. Set
`cloudGateway.workspaceClaims.cellIds` in the private platform values to the cells' IDs, and
`cloudGateway.workspaceClaims.membershipPublicKey` to the PEM public half of the account
service's membership revision signing key. That key is never the gateway's proof key. The
list is the switch: leave it empty until a workspace is configured, and no cell's manifest
changes. The chart refuses a list without the key, and a list on a platform where the gateway
signs no proofs (`uploadCellIds` and `artifactTransportEnabled` both unset), because a member
cell without the proof key would serve every request as the owner.

| Consumer | What the chart renders |
|---|---|
| cellctl | `CELLCTL_WORKSPACE_CLAIM_CELL_IDS` with the list and `CELLCTL_MEMBERSHIP_PUBLIC_KEY` with the key, only while the list is not empty. cellctl refuses to start on a listed cell without the proof key, or on a key that is not an Ed25519 public key PEM. |
| Listed cell | `EVERMATTER_CLOUD_WORKSPACE_CLAIMS=1` and `EVERMATTER_CLOUD_MEMBERSHIP_PUBLIC_KEY`, under the `EXOMEM_` spelling for an older image. Every other cell gets neither. |
| Admission policy | With `cellOperations.enforcePodTemplates`, a listed cell carries both settings at exactly the chart's values, and no other cell carries either. |

To undo, empty the list and upgrade the chart. The listed cells restart once without the two settings.

## Check a selected cell

1. Call `tools/list` through the gateway; expect `upload_files` and `inspect_memory` with status, with video decoding excluded.
2. Call `transfer_artifact(operation="upload", lane="source", hold=true, expected_sha256=<digest>)`.
3. Run `evermatter attach <file> --handoff-file handoff.json --root <dir>`; expect a held file handle.
4. Call `save_source` with the returned file and the same digest; expect a stored receipt with that hash.
5. Call `transfer_artifact(operation="download", artifact=<path>)`, run its `next_step` (`uvx evermatter@<release> cloud download -- '<path>'`, which writes to the current folder and refuses to replace an existing file unless given `--overwrite`); expect JSON with `path`, `bytes` and `sha256`, and a file whose SHA-256 matches.

## Accepted risk: the read timeout covers every edge route

The 900 s read timeout applies to the whole `websecure` entrypoint, not to
`POST /upload`. Traefik maps it to the Go server `ReadTimeout` and sets no
`ReadHeaderTimeout`. So a client that sends request headers slowly probably can
hold an edge connection for up to 900 s on any route, not only on the upload
route. We have not measured this. We accept the availability risk for now.

The exit is a dedicated upload entrypoint with its own timeout. That needs a
gateway change, because the gateway must build `upload_url` on another origin.

## Undo

1. Empty `cloudGateway.uploadSessions.cellIds` and upgrade the chart; the cells stop serving session routes first, so no cell keeps a route its gateway stopped proving.
2. Read the `cell` StatefulSet of each formerly listed cell; expect no `EVERMATTER_CLOUD_UPLOAD_SESSIONS`. Admission checks only new writes, so a StatefulSet that cellctl has not rewritten keeps the settings.
3. Roll the gateway back to the release before sessions, if the gateway change itself must be undone.
4. Remove the cell from `cloudGateway.uploadCellIds` and upgrade the chart; the gateway stops selecting it, so new uploads to it fail.
5. Wait for cellctl to restart the cell; `upload_files` is withdrawn.
6. Empty `cloudGateway.uploadCellIds` to withdraw the handoff everywhere. The cells keep the proof key while `cloudGateway.artifactTransportEnabled` is true; with it false, the chart renders as it did before.
7. Emptying the list does not revert the 900 s read timeout. Remove `traefik.ports.websecure.transport.respondingTimeouts.readTimeout` from the private values, or set the earlier value, and upgrade the chart. The Traefik pod restarts, which causes a short edge outage.

Existing capture receipts stay valid. Unused holds and tickets expire through
their normal lifetimes.
