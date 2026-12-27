<!-- authority:non-specification -->

# Cloud artifact transport rollout

This procedure activates file-handle preservation for selected Cloud cells: a
list of cells first, then every cell by one switch. The gateway signs short-lived
grants; the internal broker fetches only the authorized public HTTPS descriptors;
the runtime stages the bytes and uses the existing Sources/Evidence writers. The
broker is not a custody store. This runbook implements
`serve-cloud-artifact-handles`; it does not authorize a live rollout.

## Release and key prerequisites

The rollout owner records the reviewed runtime/broker image digest, compatible
cellctl image digest, Substrate gateway image digest and platform chart version,
with the release signatures and completed isolation checks. Use the repository's
normal signed release process. `artifactBroker.image` must be digest-pinned and
contain `python -m evermatter.artifact_broker`; do not use a tag or an older runtime
image that lacks the broker entry point.

The dedicated Ed25519 pair is held by the exact BWS entries in
`infra/contracts/bws-cloud-artifact-v1.json`. Read and deliver it through
`secret_handoff.py` using the `cloud_artifact_signing_key` and
`cloud_artifact_public_key` routes in `secret-destinations-v1.json`, source `bws`,
and the next unused destination version. The PEM values use file shape; the
private half goes only to the gateway. The public half goes to the broker and, while
the gateway signs (`cloudGateway.artifactTransportEnabled` is true or
`cloudGateway.uploadCellIds` is set or `cloudGateway.uploadAllCells` is true), to cellctl, which gives it to every cell.
Seal their separate SOPS artifacts, verify the pair in memory, and apply only
those destinations through the existing static-secret deployment procedure.
Refreshing this matrix also requires refreshing its signed active-secret
registry before any subsequent registry-based apply. The gateway alone receives the private PEM from
`cloudGateway.artifactSigningKeySecretName` / `artifactSigningKeySecretKey`
(defaults: `exomem-cloud-artifact-signing-key` / `signing-key`), exposed as
`EVERMATTER_CLOUD_ARTIFACT_SIGNING_KEY`. The broker receives only the public PEM from
`artifactBroker.publicKeySecretName` / `publicKeySecretKey`
(defaults: `exomem-artifact-broker-public-key` / `public-key`), exposed as
`EVERMATTER_ARTIFACT_BROKER_PUBLIC_KEY`. Both Secrets belong in `exomem-cloud`.
Neither cellctl nor a cell receives the private PEM. The upload handoff
(`cloud-upload-handoff.md`) describes what the cells do with the same public PEM. Do not reuse the Cloud
cell-token root or a database credential. Keep key bytes and temporary file
handles out of release receipts, manifests committed to Git and command output.

The broker stays one replica, one process, with Recreate deployment strategy.
Its four transfer slots and replay records are process-local, so overlapping
replicas would invalidate the bounds. It runs as UID/GID 1000 with a read-only
root, no service-account token and only a bounded 1 GiB temporary volume. It has
no vault, database or Kubernetes API access. Broker HTTPS egress reuses
`cells.jobEgressExcept`; the standard private, carrier-grade NAT and metadata
exclusions must remain present. Include any additional private cluster ranges.

## Stage the operation-grant verification key

The cell uses this key to verify operation grants from Substrate. The gateway's
artifact signing key and the deletion-grant key have their own custody paths.

1. Derive the public PEM from Substrate's operation-grant signing key in BWS. Keep the private key in custody.
2. Set `cellOperations.grantPublicKeys` in private platform values to the list containing that public PEM.
3. Render the reviewed platform chart with those values. Confirm that cellctl receives the configured public key.
4. At rollout, check that a test operation with a valid grant logs a passing grant check.

Stage a rotation by listing the current public PEM first and the next public PEM second.
`cellOperations.proofPublicKeys` follows the same order for gateway proofs. Keep its keys distinct from the operation grant keys.
Install a broker release that accepts both gateway verification keys before rotating the gateway signer. The broker reads the pair from `cellOperations.proofPublicKeys`.
Verify current and next proofs through both the serving release and the broker before switching the gateway signer.
Keep the current key until its last signed request or grant expires. The broker restarts when its keys change. Artifact grants issued before that restart need a new request.

## Stage, preflight, activate

1. With `cloudGateway.artifactTransportEnabled=false`, deploy the compatible
   chart/controller and broker using `artifactBroker.enabled=true`, its reviewed
   image, `artifactBroker.cellIds=[]` and `artifactBroker.endpoint=""`. This creates
   the internal Service and broker with no cell ingress. Check the public-key
   reference, ready endpoint `/health/ready` and the broker's actual image digest.
   Owner, ordinary QA and fleet cells retain their environment, digest and
   zero-egress runtime policy.
2. Read the `exomem-artifact-broker` Service in `exomem-cloud` and record its
   actual ClusterIP, port 8767 and endpoints selecting only broker pods. The
   address must be literal RFC1918 IPv4. Set `artifactBroker.endpoint` to
   `http://<actual ClusterIP>:8767` (an optional trailing slash is allowed).
   The chart pins that same address on the existing Service; a mismatch must be
   corrected before activation. Hostnames, TLS URLs, other ports, userinfo,
   paths, queries and fragments are rejected. There is no runtime DNS lookup or
   controller Service-discovery permission.
3. Resolve the reviewer account to its actual cell ID through the authorized
   read-only control-plane view. Set the single canonical
   `artifactBroker.cellIds` list to that reviewer cell only; keep the identifier
   in private operator values, not in repository defaults. Valid identifiers
   are 16 lowercase base32 characters. Cellctl receives the list as JSON in
   `CELLCTL_ARTIFACT_BROKER_CELL_IDS` and the endpoint in
   `CELLCTL_ARTIFACT_BROKER_URL`. Only selected cells receive
   `EVERMATTER_CLOUD_ARTIFACT_BROKER_URL` and an updated render digest. Admission
   allows their exact broker namespace/pod peer on TCP 8767. The broker admits
   only those namespaces' runtime pods, excluding backup/restore Job labels.
4. Wait for the reviewer runtime to converge on the compatible image and
   endpoint. Verify the actual admission policy and both NetworkPolicies before
   enabling issuance. Turn on `cloudGateway.artifactTransportEnabled`; the
   gateway receives `EVERMATTER_CLOUD_ARTIFACT_TRANSPORT_ENABLED=true`, the same
   `EVERMATTER_CLOUD_ARTIFACT_CELL_IDS` JSON list and its separate signing-key
   reference. Enabling issuance without an enabled broker is rejected. The
   gateway's network policy remains unchanged; it does not download files.
   The same switch gives cellctl the public signing key, which it renders into
   every cell as the proof key, so every cell restarts once.

Keep every existing resource/lifecycle setting, identity, saved purpose and
preference unchanged. Do not change owner or ordinary QA cell images merely to
activate the reviewer. The live rollout belongs to its named owner and the
reviewed source/image/chart prerequisites; source verification alone is not live
acceptance.

## Enable the broker for every cell

Do this after the broker has served the listed cells, as the previous section
describes. `artifactBroker.allCells` gives the broker to every existing cell and
to each cell created later, so a new tenant needs no edit. Keep `cellIds` as
set: it stays valid beside the switch. A listed cell keeps its pod. Only the
cells that are not listed restart, once. The chart renders as before while
`allCells` is `false`.

The gateway signs grants only for the cells it selects. The gateway image must
read `EVERMATTER_CLOUD_ARTIFACT_ALL_CELLS`, which the chart sets from `allCells`. An
older gateway image ignores it and signs for the listed cells only. With an older
gateway, the unlisted cells still restart, receive the broker URL and egress,
and then fail every file call with `SAFE_FETCH_FAILED`, because no grant
arrives. Deploy the gateway change first, or in the same release.

The broker has four global transfer slots and keeps 1024 nonce records. Those
bounds suit one canary cell. Under `allCells` every tenant shares them, so
revisit them (decision 4 of `serve-cloud-artifact-handles`) before the number
of tenants grows.

1. Check that the `exomem-artifact-broker` Deployment is Ready and `/health/ready` answers.
2. Check that a listed cell preserved a real client attachment, which qualifies the broker.
3. Check that the gateway image to deploy contains Substrate pull request 262. In the Substrate repository, run `git merge-base --is-ancestor <merge commit of 262> <image source commit>`.
4. Run `kubectl get pods -A -l 'app.kubernetes.io/name=exomem-cell,!exomem.io/cell-job' -o custom-columns=NAMESPACE:.metadata.namespace,STARTED:.status.startTime` and save the output as the before snapshot.
5. Set `artifactBroker.allCells` to `true` in the private operator values.
6. Deploy the platform chart and the compatible cellctl and gateway images by the normal release path.
7. Run the command from step 4 again and compare it with the before snapshot.
8. Check that only cells outside `cellIds` have a new start time, and that each listed cell kept its start time.
9. Pick one newly covered cell. Read its `cell` StatefulSet and check that `EVERMATTER_CLOUD_ARTIFACT_BROKER_URL` is the broker endpoint. A cell on an image older than 0.206.0 carries it as `EXOMEM_CLOUD_ARTIFACT_BROKER_URL`.
10. Read that cell's `runtime-ingress` NetworkPolicy and check that its one egress rule reaches the broker pod on TCP 8767.
11. Operator step: attach a synthetic file in a real client to a tenant on a newly covered cell.
12. Ask the client to preserve the file, then read it back and compare its size and SHA-256 with the original.

Expect step 12 to return the stored path, size and SHA-256 of the attached file.
A real client is required because only a client can produce an attachment handle;
a test call cannot prove the gateway signs for the cell. If step 3 fails, ship
the gateway change before step 5. If step 9 or 10 fails, set `allCells` to
`false` and deploy. Cells then return to the explicit list and render as before.

## Acceptance and rollback

Use isolated synthetic files for write probes. Before a live native attachment
probe, record its exact authorized reviewer tenant and confirm that provider
sends, publishing, payments and other unrelated effects are blocked. Verify a
native file-handle call commits through the canonical writer and returns its
stored reference, path, size and SHA-256. Make a fresh read through the product
and compare the bytes/hash independently with the original synthetic file.
Never infer preservation from a tool menu or a successful HTTP hop.

Verify selected runtime access to the broker on 8767 and denial of DNS, direct
public HTTPS, metadata, other cells, wrong broker labels/namespaces and wrong
ports. Verify unselected runtime and Job access to the broker remains denied.
Record the owner and ordinary QA digests/environment/policy before and after;
they must be unchanged. Check ordinary recall and saved preferences as well.
Bounded transport failures must report file failure without a stored path/hash
or direct-network fallback. Directory Submit/Publish remains held for review.

To roll back, disable `cloudGateway.artifactTransportEnabled` first and wait for
current transfers/grants to finish (grants live at most 60 seconds). Set
`artifactBroker.allCells` to `false` if it is on, empty
`artifactBroker.cellIds`, then wait for the selected runtime's endpoint and
8767 edge to disappear and verify its zero-egress policy. Keep the broker
enabled while the controller restores that policy, then disable the broker.
Canonical stored artifacts remain intact. A broker restart rejects grants
issued before its startup; start a fresh client call rather than replaying one.
Rotate a broker key pair through a coordinated disabled-issuance interval;
the broker does not persist replay state or accept overlapping verifier keys.

## Link acquisition

The broker also fetches a link for a Cloud cell (`acquire-sources-from-links`).
The cell sends the address in a request body with a gateway-signed, single-use
`acquire` grant. The broker hashes the address and refuses a mismatch. It drops
any fragment, checks robots and TDMRep at the first and final origin, and fetches
over public HTTPS on port 443. The broker keeps no copy. It streams the bytes
and the origin's status and signal headers back to the cell. Until the gateway
signs `acquire` grants, a cell answers a link with "this service cannot fetch
links yet; save the text with content and keep url".

1. Deploy the gateway image that signs `acquire` grants. The substrate change is already merged
   (substrate-systems/substrate#408); check the image carries it the way the rollout above checks
   the transport change (`git merge-base --is-ancestor <merge commit> <image source commit>` in the
   Substrate repository). Expect the check to pass; until the cells take the release every link
   call still answers "this service cannot fetch links yet; save the text with content and keep url".
2. Deploy the broker with `artifactBroker.enabled`, `image` and `endpoint` as in the rollout above.
   The `acquire` grant is served on the same 8767 edge and needs no route of its own. Expect the
   `exomem-artifact-broker` Deployment Ready and `/health/ready` answering.
3. Set the pools with `artifactBroker.acquire.smallSlots` and `largeSlots`, the used-grant table with
   `usedGrants`, and the scratch with `scratchMiB`. At saturation the pools and the attachment fetches
   (4 of 100 MiB) hold about 1400 MiB, so keep `scratchMiB` above that; the default leaves about
   400 MiB of headroom. Expect the pod's `tmp` emptyDir to render `scratchMiB`Mi.
4. With no link-acquisition setting a cell runs its own column — hosted on Cloud — and fetches. To
   hold fetching off while the cells take the release, set `cellctl.linkAcquisitionFleetDefault` to
   `{"routes": {"page-capture": "off", "direct-http": "off", "feed-list": "off", "link-only": "off"}}`.
   Expect every cell to restart once with `EVERMATTER_LINK_ACQUISITION` rendered, and a link call on
   one to answer `refused` with "the operator of this service turned this kind of link off" before
   anything is fetched.
5. To open the fleet, set `cellctl.linkAcquisitionFleetDefault` back to `{}` — or keep a narrow
   override such as `{"routes": {"feed-list": "off"}}` — and restrict one cell with
   `cellctl.linkAcquisitionCellSettings` (`{"<cell id>": {"routes": {"page-capture": "off"}}}`).
   A cell's keys win over the fleet default one by one, and an override can only narrow a route
   to `link-only` or `off`, never turn one on. Expect only the cells whose rendered setting changed
   to restart.
6. Fetch one public article from a cell whose setting fetched, and expect `saved` with a captured
   copy. On a cell whose routes are off, expect "the operator of this service turned this kind of
   link off"; on a cell behind a gateway that signs no `acquire` grant, expect "this service cannot
   fetch links yet".

The pools are apart from attachment fetches: a full link pool never delays a
file grant. A cell waits for a slot until its window ends, then the fetch ends
`failed` with "the service is busy; call again". The same text covers a full
used-grant table, which holds each used grant until it expires. File grants keep
their own table of 1024 records.

cellctl reads the broker's `/metrics` on TCP 8771 once a minute, a port that only cellctl's pod reaches, and sends the platform alert
`artifact-broker-acquire-saturated` while any pool or the grant table is full.
It sends nothing while the broker cannot be read. To resolve the alert, raise the
pool sizes and `scratchMiB` together. A broker restart ends every grant issued
before it with "the service restarted; call again", and a fresh call succeeds.

To roll back, set `cellctl.linkAcquisitionFleetDefault` to `{"routes": {"page-capture": "off",
"direct-http": "off", "feed-list": "off", "link-only": "off"}}` and deploy; expect every cell to
restart once and answer `refused` with "the operator of this service turned this kind of link off"
before anything is fetched. To take the
feature out of service, deploy the gateway image that signs no `acquire` grants; cells then answer
"this service cannot fetch links yet" and keep every saved Source.

## Page reads

The broker also reads public pages for a Cloud cell (`read-public-pages-through-one-door`, D6 and D7).
The broker holds the supplier key and the ledger of what each tenant used. A cell has neither. Each read needs a
gateway-signed, single-use `read_page` grant, which names the tenant by a digest. The operation is off while
`artifactBroker.pageReads` lists no cell.

1. Deploy the gateway image that signs `read_page` grants. Until it signs them, a listed cell answers "Reading public
   pages is not available here."
2. Switch off the supplier's storage of requests in the account of the key. Expect its settings page to show it as off.
3. Write the key into a file outside any repository, create the Secret from it, and delete the file:
   `kubectl -n exomem-cloud create secret generic exomem-page-reads-key --from-file=api-key=<file>`
   Expect `secret/exomem-page-reads-key created`. The broker starts without this Secret, but its page reads then stay paused.
4. Set `artifactBroker.pageReads.cellIds=["<cell id>"]` and `artifactBroker.pageReads.state.storageClassName`, and deploy.
   Usually use `exomem-cloud-encrypted`. Each listed cell must also have the broker, or the chart does not render.
   Expect the claim `exomem-artifact-broker-page-reads` to be Bound and the broker to restart once.
5. Read the broker's figures:
   `kubectl -n exomem-cloud exec deploy/exomem-artifact-broker -- python -c "import urllib.request as r; print(r.urlopen('http://127.0.0.1:8771/metrics').read().decode())"`
   Expect `evermatter_artifact_broker_page_reads_working 1` and the balance of the key.
6. Wait until cellctl renders the cell in its upgrade window. Expect the cell to restart once with
   `EVERMATTER_CLOUD_PAGE_READS` and its tools to include `read_public_page`.
7. Read one public page from that cell. Expect "You have used 1 of 500 reads this month."
8. To open the fleet, set `artifactBroker.pageReads.allCells=true` and `artifactBroker.pageReads.limits.accounts` to the
   number of accounts that have the tool. `artifactBroker.allCells` must be true. Without `accounts`, the ceiling of a
   day for all accounts stays at 2,000 reads.

`artifactBroker.pageReads.limits` replaces a limit of D6 by its name in `page_read_spending.Limits`. The broker reads
its settings file again each minute, so a changed limit or a removed cell takes effect without a restart, soon after
Kubernetes brings the changed file to the pod.

### When page reads are paused

People see "Reading public pages is paused." The broker logs the cause, and its figures show it:

| Figure `evermatter_artifact_broker_page_reads_…` | Cause | Repair |
| --- | --- | --- |
| `working 0` | The settings, the key or the ledger cannot be used. | Read the log line `public page reads are paused` and repair what it names. |
| `refused_status 401` | The supplier refuses the key. | Replace the Secret, then restart the broker. |
| `refused_status 402`, or `alert{kind="floor"}` | The credits are used up, or at the floor. | Buy credits; `credits_to_buy` is the need of the next 60 days. Reads go on after the next hourly balance. |
| `alert{kind="unknown"}` | No balance is known. | Check that the broker reaches the supplier. It asks again each minute. |

`alert{kind="low"}` pauses nothing: the balance covers less than 14 days.

The broker takes the key at start. After you replace the Secret, run
`kubectl -n exomem-cloud rollout restart deployment/exomem-artifact-broker`. For some seconds cells answer "Try again in a
moment", for page reads and for file transfers.

A read that cost more than its price closes, for every account, and `closed{read="…"}` shows it with that cost. Correct its
entry in `public-page-reads.yaml` and release that first. Then open it again, which needs no restart:

1. List the closed reads: `kubectl -n exomem-cloud exec deploy/exomem-artifact-broker -- python -m evermatter.page_read_broker`
   Expect one line for each closed read, with its cost.
2. Run the same command with the name of the read at its end. Expect `<read> is open again.`

### Roll back page reads

1. Set `artifactBroker.pageReads.cellIds=[]` and `allCells=false`, and deploy. Expect the broker to restart once without the
   operation. From then on nothing is spent.
2. Wait until cellctl renders the cells. Expect `read_public_page` to leave their tools.

The claim stays with the counts, so an account does not get a second allowance when you turn the reads on again in the
same month. A deleted claim starts all counts anew.
