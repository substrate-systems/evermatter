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
- It serves one private `GET /upload/send/status` route for the page that lets a person send one file by a link. The
  route requires a gateway proof with the purpose `upload-page-status`, bound to the page token. A send by the page
  uses `POST /upload` with the `upload` proof. A cell gives a link only when the gateway sends a pass in the
  `Evermatter-Upload-Page` header of the MCP request. `infra/contracts/upload-page-v1.json` holds the routes, the
  header, the proofs and every answer.
- It refuses the route with status 503 and `VAULT_READ_ONLY` while the cell
  serves read-only, and leaves the ticket unspent. Either
  `EVERMATTER_VAULT_READ_ONLY` or `EVERMATTER_CLOUD_READ_ONLY` turns the mode on.
  cellctl renders the second from `desired_state` or from the `readOnly` field of
  `cellctl.servingVaultCellSettings`. The same map sets the cell's
  `EVERMATTER_VAULT_LABEL` and its primary: `EVERMATTER_PRIMARY_VAULT_LABEL`,
  `EVERMATTER_PRIMARY_VAULT_ADDRESS` and `EVERMATTER_PRIMARY_VAULT_ID`.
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
| Ingress | One route for `POST /upload`, one for `GET /download`, and one for the page of a link, `GET /upload/send` and `GET /upload/send/status`, on the gateway host. The page's route is live before a gateway sends its first pass, or a link opens nothing. Each adds only the trusted-ingress header and sets no body limit or buffering, so the Traefik edge stays a pass-through for large bodies. |

The cell reads the public half from `artifactBroker.publicKeySecretName` /
`publicKeySecretKey`, the Secret that the artifact broker also uses. The private
half goes only to the gateway. A malformed key stops the cell at startup and
names only the variable; cellctl refuses to start on one.

The chart does not check that this Secret exists. Apply it before the upgrade:
cellctl does not start without it. The artifact transport runbook describes its
delivery.

`cloudGateway.uploadAllCells` selects every cell, including cells enrolled later, and the list
is then ignored. The chart renders it as `EVERMATTER_CLOUD_UPLOAD_ALL_CELLS` on the gateway and
`CELLCTL_UPLOAD_ALL_CELLS` on cellctl, and cellctl gives every cell the upload key. It needs the
same prerequisites as the list. Turn it on only after the gateway runs a release that reads
`EVERMATTER_CLOUD_UPLOAD_ALL_CELLS` and the canary has run a full upload and download; with an older
gateway, the switch gives every cell the tools while the gateway selects none. Every cell that the list
did not already name restarts once when the switch goes on, and once more when it goes off. Resumable
sessions stay per cell. Without it, uploads follow the list only. A cell
in the list restarts once when the list first names it, and again when the
signing pair rotates. Every cell restarts once when cellctl first renders the
proof key, and again when the signing pair rotates. The chart sets
`CELLCTL_UPLOAD_PUBLIC_KEY` whenever the gateway holds the signing key, that is,
when `cloudGateway.artifactTransportEnabled` is true,
`cloudGateway.uploadCellIds` is not empty or `cloudGateway.uploadAllCells` is true. A platform with artifact transport
and an empty list therefore gives every cell the proof key and no cell the upload key.

The chart refuses to render a non-empty list, or `uploadAllCells`, unless these hold:

- `cloudGateway.enabled` and `cellctl.enabled` are true.
- When `cloudIngress.enabled` is true,
  `traefik.ports.websecure.transport.respondingTimeouts.readTimeout` is at least
  `900s`. Traefik cuts a request that takes longer than this value to send its
  body, and its default is `60s`. The setting covers every route on the edge
  because Traefik has no timeout for one route. Changing it restarts the Traefik
  pod, which causes a short edge outage.
- `cloudGateway.uploadPagePass` is `off`, or that read timeout is at least `3720s` and at least one cell is selected
  for uploads.

`cloudGateway.uploadPagePass` names the cells whose replies hold a link for a person's browser: `off` (the default),
`all`, or a list of cell IDs. Name one test cell first, and only after the gateway serves the page. One named cell is
enough to need the longer read timeout, which then holds for every route of the edge (see "Accepted risk" below).

To undo it, set `"off"` with the quotes: a bare `off` is a boolean in YAML, and the chart refuses it. The gateway gives no new link, and the links that it gave keep working until they end. Leave the
read timeout at `3720s` for 140 minutes after that: a shorter one cuts a long send by an earlier link. `off` does not
stop a link that was given. To stop every upload of a cell at once, take the cell out of `cloudGateway.uploadCellIds`.
With `uploadAllCells` on, that list is ignored: turn it off and list the cells that stay, in the same upgrade. When no
upload cell stays, set `uploadPagePass` to `"off"` in the same upgrade, or the chart refuses the empty list. Take the
cell out of `cloudGateway.uploadSessions.cellIds` too, in the same upgrade, or cellctl does not start.

The read-timeout check runs only when `cloudIngress.enabled` is true. With any
other ingress, set the same timeout there: the chart cannot check it.

This chart does not set the gateway's own body limit or request timeout. The
gateway release must accept a body of at least 101 MiB and allow 900 s for one
request, or 3600 s for a send by a link when `uploadPagePass` is on. Otherwise a
large upload fails at the gateway behind a correct edge.

The edge rule for `GET /download` sets no timeout. The gateway bounds each
download stream with an idle bound (default 60 seconds) and a total cap (default 900 seconds).

## Resumable upload sessions

A file larger than the 101 MiB one-request cap goes in parts through an upload
session. `cloudGateway.uploadSessions.cellIds` lists the upload cells that also
serve sessions; each must also be in `uploadCellIds`, unless `uploadAllCells` is on. It is empty by default.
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

The upload block that the skill ships needs curl 7.55 or later on the agent's side, for
`-H @file`. A reply carries the `send` values (`url` and `ticket`) and no
command: the skill's block sends the file, in one request or in parts.

A listed cell issues session tickets at once. A line that an earlier release issued fetches the sender
script through the gateway at `GET /upload/sessions/sender` for up to 900 seconds. This release keeps that
route, its digest pin and the contract's `sender` entry, and no reply points to them. A follow-up change
removes them after every cell runs this release. Roll out in this order:

1. Release a gateway that relays `GET /upload/sessions/sender` and every session route: substrate-systems/substrate#450 or later. In the Substrate repository, check it with `git merge-base --is-ancestor <merge commit of 450> <image source commit>`.
2. Move the cells to this release, which returns `send` values and no command. A line issued before the move still works, because the sender route stays.
3. Set `cellIds` to the canary cell alone and upgrade the chart. cellctl restarts that cell once.
4. Send a file of at least 1 GiB through an agent with the block, with one interruption, and compare its SHA-256.
5. Add the other upload cells to `cellIds` and upgrade the chart.
6. After the last cell runs this release, open the follow-up change that removes the sender route, the digest pin and the contract entry on the cell and the gateway together.

Until the fleet runs this release, a current skill that meets a server whose reply has no `send.ticket` tells the
person that the server needs an update, and an older skill that finds no command in a new reply tells
the person that the plugin needs an update.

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

## Check a selected cell

1. Call `tools/list` through the gateway; expect `upload_files` and `inspect_memory` with status, with video decoding excluded.
2. Call `transfer_artifact(operation="upload", lane="source", hold=true, expected_sha256=<digest>)`.
3. Run `evermatter attach <file> --handoff-file handoff.json --root <dir>`; expect a held file handle.
4. Call `save_source` with the returned file and the same digest; expect a stored receipt with that hash.
5. Call `transfer_artifact(operation="download", artifact=<path>)`; expect a `link` and no command. Open the link while signed in and compare the downloaded file's SHA-256 with the reply's.

## Accepted risk: the read timeout covers every edge route

The 900 s read timeout applies to the whole `websecure` entrypoint, not to
`POST /upload`. Traefik maps it to the Go server `ReadTimeout` and sets no
`ReadHeaderTimeout`. So a client that sends request headers slowly probably can
hold an edge connection for up to 900 s on any route, not only on the upload
route. With `cloudGateway.uploadPagePass` the value is 3720 s, so such a client
can hold it for about an hour. We have not measured this. We accept the
availability risk for now.

The exit is a dedicated upload entrypoint with its own timeout. That needs a
gateway change, because the gateway must build `upload_url` on another origin.

## Undo

Emptying `cloudGateway.uploadSessions.cellIds` turns the gateway's session
routes off at once. A listed cell keeps its session switch until cellctl
re-renders it: up to one day with upgrade windows on, and never while a manual
entry holds it. Until then, the block finds no session route on the gateway: it sends a file within
one request's limit in one request, and a file above the gateway's limit is refused and keeps nothing. A
save-bound file ends in the "this server cannot take a file this large yet" answer (exit 4); a ticket with a lane
ends in the gateway's own refusal (exit 1). Steps 4 to 6 of
[When the session switch stays on a cell](#when-the-session-switch-stays-on-a-cell)
end that window at once, at the cost of one pod restart outside the window.

1. Empty `cloudGateway.uploadSessions.cellIds` and upgrade the chart. The gateway stops relaying session routes at once.
2. Read the session switch of each formerly listed cell, under both setting prefixes: `kubectl -n exo-cell-<cell> get statefulset cell -o jsonpath='{.spec.template.spec.containers[0].env[*].name}' | tr ' ' '\n' | grep CLOUD_UPLOAD_SESSIONS`. Expect no output.
3. If step 2 prints a name, follow [When the session switch stays on a cell](#when-the-session-switch-stays-on-a-cell).
4. Roll the gateway back to the release before sessions, if the gateway change itself must be undone.
5. Remove the cell from `cloudGateway.uploadCellIds` and upgrade the chart; the gateway stops selecting it, so new uploads to it fail.
6. Wait for cellctl to restart the cell; `upload_files` is withdrawn.
7. Set `cloudGateway.uploadAllCells` to `false` and empty `cloudGateway.uploadCellIds` to withdraw the handoff everywhere. The cells keep the proof key while `cloudGateway.artifactTransportEnabled` is true; with it false, the chart renders as it did before.
8. Emptying the list does not revert the 900 s read timeout. Remove `traefik.ports.websecure.transport.respondingTimeouts.readTimeout` from the private values, or set the earlier value, and upgrade the chart. The Traefik pod restarts, which causes a short edge outage.

Existing capture receipts stay valid. Unused holds and tickets expire through
their normal lifetimes.

### When the session switch stays on a cell

A cell whose image predates the `EVERMATTER_` names reads `EXOMEM_` names, so
cellctl renders its switch as `EXOMEM_CLOUD_UPLOAD_SESSIONS`. Admission checks
only new writes, so a StatefulSet keeps the switch until cellctl rewrites it.
With upgrade windows on, cellctl re-renders a changed cell only in that cell's
window, so the rewrite can take up to one day. Server-side apply keeps an entry
that another field manager owns, such as an entry from a manual edit. That
entry stays after cellctl's rewrite, and the cell keeps serving sessions.

1. Read when cellctl last re-rendered the cell: `kubectl -n exo-cell-<cell> get statefulset cell -o jsonpath='{.metadata.annotations.exomem\.io/render-digest-applied-at}'`. Expect a time after Undo step 1.
2. If that time is before Undo step 1, wait until the cell's next upgrade window ends.
3. Run Undo step 2 again. Expect no output.
4. If it still prints a name, open the StatefulSet: `kubectl -n exo-cell-<cell> edit statefulset cell`.
5. In the first container's `env`, delete the entries that end in `CLOUD_UPLOAD_SESSIONS` and `UPLOAD_SESSION_MAX_BYTES`, then save.
6. Run Undo step 2 again.

Expected result: the cell's pod restarts once, and Undo step 2 prints no output.
