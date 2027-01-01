<!-- authority:non-specification -->

# Evermatter Cloud security model

Evermatter Cloud is the managed Evermatter service of Substrate Systems OÜ. Each account gets one cell that runs
this repository's server. Each section states a claim, mostly from the
[privacy page](https://evermatter.ai/privacy), then the evidence for it, a check and its limits.

Terms: the _operator_ is Substrate Systems. _Substrate_ is the control-plane web app on Vercel, which issues
access tokens. _Home_ is its signed-in account page. _cellctl_ is the controller that creates and reconciles
cells. The _gateway_ routes authenticated requests to cells. The _edge_ terminates public TLS. The _key
custodian_ creates each cell's object-storage key and purges the backups of a deleted cell.

## How to read the evidence

The platform that runs the service is cellctl, the fleet configuration and Substrate. The operator will move the
platform to private repositories. A trust set stays public in this repository, so that you can read what limits
the platform.

Each section labels its evidence as one of three kinds:

- **Public code** is source that anyone can read: the trust set and the product.
- **Provenance** is what anyone can prove: public CI built a published image digest from that source.
- **Operator's statement** is what the operator states and you cannot check. It covers which image digests
  run, which policies are installed, and how the platform outside the trust set behaves. Each statement names
  the public policy or the key custodian that limits it, or says that none does.

The trust set is:

- the admission and access policies of the platform chart. This page links each one that it cites:
  [operator-access.yaml](../infra/helm/platform/templates/operator-access.yaml),
  [routine-reader.yaml](../infra/helm/platform/templates/routine-reader.yaml),
  [operator-deploy.yaml](../infra/helm/platform/templates/operator-deploy.yaml),
  [cell-deletion-policy.yaml](../infra/helm/platform/templates/cell-deletion-policy.yaml), and the policies in
  [cellctl.yaml](../infra/helm/platform/templates/cellctl.yaml) and
  [key-custodian.yaml](../infra/helm/platform/templates/key-custodian.yaml);
- the deletion-grant [contract](../infra/contracts/cell-deletion-grants-v1.json) and its two verifiers:
  [deletion_grant.py](../infra/key-custodian/src/keycustodian/deletion_grant.py) in the key custodian, and
  [cell_deletion_grant.py](../src/evermatter/cell_deletion_grant.py) in the product;
- the key custodian, a package of its own in [infra/key-custodian](../infra/key-custodian/) with an image of
  its own.

A conformance suite for the cell runtime will join the trust set. It is not built yet.

The product is the server in `src/evermatter/`, its tests and its release workflow.

Every code link on this page goes to the trust set or the product. The rest of the platform source is still
public, in this repository under `infra/` and in the Substrate repository, until the platform moves. This page
does not link it, and labels what it does as the operator's statement. A **Changing** line names the OpenSpec
change under `openspec/changes/` that plans a fix. Deployment values are not public, so this page marks each
control that is off by default.

## Isolation between accounts

**Claim.** Each account runs in its own isolated cell. Other accounts cannot reach your data.

**Public code.**
- The admission policy `exomem-cellctl-scope` in
  [cellctl.yaml](../infra/helm/platform/templates/cellctl.yaml) limits every write that cellctl makes. cellctl
  can write only inside a namespace named for one cell, and to the few objects outside it that the policy
  names. It can create a namespace only with the Pod Security `restricted` labels.
- The same policy lets cellctl write only three NetworkPolicies, each of a fixed shape: `default-deny`,
  `runtime-ingress` and `job-egress`. `runtime-ingress` admits traffic to the cell only from the gateway and
  from cellctl.
- The admission policy `exomem-cellctl-isolation` in the same file refuses a cell workload in a namespace whose
  `default-deny` NetworkPolicy does not deny all traffic.
- The cell accepts only a request that carries the cell's own bearer (`CloudCellTokenVerifier` in
  [server_auth.py](../src/evermatter/server_auth.py)).

**Operator's statement.**
- cellctl gives each cell a namespace of its own, with those labels and those NetworkPolicies. The two
  admission policies limit this statement: they refuse a cellctl write of any other shape.
- The gateway takes the cell from the access token, and refuses a request that names a tenant or a cell. Its
  database role reads only the cell ID, the tenant ID and the desired state of a cell. No public policy limits
  the gateway.

**Check.** POST a request that names a cell in a header. The gateway answers `400 HOSTED_SELECTOR_REJECTED`.

**Limits.** All cells share one cluster, and most share nodes and kernels. Cell Jobs, such as backups, can
reach any public HTTPS address: `job-egress` admits TCP 443 outside the private ranges. One fleet-wide bearer
key, which the gateway holds, derives every cell's bearer. Substrate issues every token that the gateway
accepts, and mints Home's own. Its database role can write the access-token tables, and only named columns of
the cell tables. A compromise of Substrate or of that credential reaches every cell.

**Changing.** `contain-cloud-controller-compromise` replaces the shared bearer with signed gateway proofs. The
cell already checks those proofs, but only reports what it would refuse (`ENFORCE` in
[cloud_containment.py](../src/evermatter/cloud_containment.py)).

## Lists sent to another service

**Claim.** When you ask your assistant to hand a list of tracks to Soundiiz, that list leaves the service. Nothing
else goes with it, and your cell opens no connection to Soundiiz.

**Public code.**
- The cell gives the list to the artifact broker, a service inside the cluster. The request names a provider and
  has no field for an address ([cloud_list_transport.py](../src/evermatter/cloud_list_transport.py)).
- The broker takes a list only with a grant that the gateway signed for that cell and that exact list. A grant
  lives for 60 seconds and works once ([provider_broker.py](../src/evermatter/provider_broker.py)).
- The broker sends the title, the description, the destination and, for each track, its title, artists, album and
  ISRC. It sends no account name, cell ID or credential. The address comes from
  [connected-sources.yaml](../src/evermatter/vocabulary/packs/core/connected-sources.yaml).
- The same file sets the limits: how many lists one cell and all cells together can send.
- The broker returns the import link and its expiry, and only a link on the provider's own host. It writes no
  list, link or grant to its logs or metrics.

**Operator's statement.** The operator chooses which cells the broker serves. The broker refuses a cell that the
platform's settings mark as a business cell. The cell refuses too. No public policy limits this statement.

**Check.** Run `pytest tests/test_cloud_list_delivery.py`.

**Limits.** Soundiiz sees the list and the address of the operator's server, and its own terms apply from there. A
compromised cell cannot choose an address or change a list that the gateway signed. It could still send the
lists that its owner's client asks for, within the limits. A compromised gateway could sign any list for any cell
that the broker serves. The broker holds its counters and used grants in memory. A restart clears both, so a cell
can then send more lists than its daily limit. A restarted broker refuses every grant from before the restart.

## Listening history from ListenBrainz

**Claim.** When you connect ListenBrainz in Home, your vault receives the listens of the account that you signed in
with, and of no other account. Your cell never receives your ListenBrainz token. After you disconnect, nothing more is
fetched, also when your vault is restored from an older backup. A fetch can still happen for up to five minutes.

**Public code.**
- The cell stores a random identifier of the connection. It sends the broker that identifier and no account name or
  cell ID ([cloud_source_transport.py](../src/evermatter/cloud_source_transport.py)).
- For each identifier, the broker asks the account service whether the connection is live, for which account and for
  which cell. It keeps a yes for at most five minutes, in memory. Without an answer it fetches nothing
  ([source_broker.py](../src/evermatter/source_broker.py)).
- The broker fetches from two addresses only: the number of listens and a page of listens. Both come from
  [connected-sources.yaml](../src/evermatter/vocabulary/packs/core/connected-sources.yaml).
- The broker writes no account name, identifier or listen to its logs or metrics.
- The identifier is in the cell's own state and in its backups. It is in no reply and in no export of the vault.
- A collection that names another account is not filled. It follows a new account name only after you confirmed the
  name in Home ([source_refresh.py](../src/evermatter/source_refresh.py)).

**Operator's statement.** The account service checks the token once and does not store it. The operator chooses which
cells may fetch. No public code shows either.

**Check.** Run `pytest tests/test_cloud_source_broker.py tests/test_cloud_source_refresh.py`.

**Limits.** ListenBrainz sees the account name, the time of the oldest listen asked for, and the address of the
operator's server. Whoever holds a live identifier and can reach the broker can fetch the listens of that one account,
until the connection ends. With the identifier alone, the account service also tells the account name, its confirmed
earlier name, the cell ID and the end date. The listens stay in your vault after a disconnect.

## Encryption at rest and in transit

**Claim.** The knowledge store and its backups are encrypted at rest. Connections from your client are
encrypted in transit. Traffic from the edge to the gateway, and from the gateway to your cell, is not yet
encrypted.

**Public code.** The cell encrypts each stored original before upload (`_upload_encrypted` in
[media_store.py](../src/evermatter/media_store.py)). The media edge moves only that ciphertext
([media_edge.py](../src/evermatter/media_edge.py)), and `mediaEdge.enabled` is off by default.

**Operator's statement.** No public policy limits these statements.
- cellctl refuses to create a cell volume with an empty passphrase, except for the shared legacy class and
  local volumes.
- Dedicated hosts encrypt their disk array with LUKS2.
- The cluster encrypts its Secrets at rest.
- The edge terminates TLS on the cluster. The DNS record of the Cloud endpoint is not proxied, so no third
  party terminates TLS in front of the edge.

**Check.** Inspect the TLS certificate of the Cloud MCP endpoint.

**Limits.** These are also the operator's statements.
- Two hops use plain HTTP: from the edge to the gateway, and from the gateway to the cell. Pod traffic between
  nodes uses unencrypted VXLAN. Only a node outside the provider's private network joins over WireGuard.
  The gateway's requests to a cell also carry a key with which the cell makes download tickets for one login.
  For up to 15 minutes, whoever reads that traffic could make such tickets for the files of that cell.
- Older cells share one volume passphrase. Dedicated-host cells have no per-cell volume key. A Tang key server
  on a K3s server node unlocks their disks unattended.
- Exports and export staging have only the storage provider's encryption.
- A page that keeps a typed secret on request stands unencrypted in an export. An Evermatter release that is older than
  this option shows its text in a search and in every read.

**Changing.** `move-cloud-cells-to-local-storage` gives each local cell volume its own cell-derived key before
cells move. `encrypt-cloud-pod-traffic` encrypts pod traffic between nodes.

## Who holds which keys

**Claim.** Substrate Systems holds each cell's storage and backup keys on the server that runs the cell,
and in encrypted recovery copies whose key it keeps off its servers. The internet-facing edge cannot
read them.

**Public code.**
- For a new cell, the key custodian alone creates the cell's object-storage key (`ensure_cell_key` in
  [custodian.py](../infra/key-custodian/src/keycustodian/custodian.py)). It limits the key to that cell's
  prefix in the backup bucket (`create_prefix_key` in
  [b2_keys.py](../infra/key-custodian/src/keycustodian/storage/b2_keys.py)). `keyCustodian.enabled` is off by
  default.
- The admission policy `exomem-key-custodian-scope` in
  [key-custodian.yaml](../infra/helm/platform/templates/key-custodian.yaml) lets the key custodian write two
  objects only. They are that key's Secret in a cell namespace, and its own record of finished purges.
- `exomem-cellctl-scope` names the only Secrets that cellctl may write. The custodian's key Secret is not one
  of them, so cellctl cannot write a new cell's object-storage key.

**Operator's statement.**
- cellctl wraps each cell's root key under a master key that cellctl holds. The volume passphrase derives from
  that root key, which also wraps the backup password and the media keys. The control database receives
  wrapped keys only. No public policy limits this statement.
- The platform source also holds the master key, the fleet-wide bearer key and the shared volume passphrase,
  as SOPS/age ciphertext. Only their age key is kept off the servers. No public policy limits this statement.
- The edge has namespaced RBAC and watches only its own namespace. No public policy limits this statement.

**Check.** Read the validations of `exomem-key-custodian-scope`. Then verify the key custodian image, as
"Image provenance and admission" describes.

**Limits.** cellctl can unwrap every cell's keys. It can also render a Job that reads a cell's object-storage
key, as the first comment in `key-custodian.yaml` says.
An older cell keeps the object-storage key that cellctl stored, wrapped, before the key custodian existed.
cellctl unwraps that key and writes it into the cell's `cell-credentials` Secret until the cell is deleted
(`_stored_object_storage_key` in cellctl), so the custodian's scope does not cover that key.

**Changing.** `contain-cloud-controller-compromise` closes the pod template and moves the backup password
into the cell.

## What operators can do day to day

**Claim.** Nobody reaches your content by accident; reaching it is a deliberate act. As the privacy page
says, administrator access to the server that runs your cell can reach your data and its keys.

**Public code.**
- The ClusterRole `exomem-operator-read` in
  [operator-access.yaml](../infra/helm/platform/templates/operator-access.yaml) grants read access to workload
  status and logs. It grants no Secrets and no exec, attach, port-forward or proxy.
- [routine-reader.yaml](../infra/helm/platform/templates/routine-reader.yaml) binds that role to one service
  account, the routine reader.
- The admission policy `exomem-cell-connect-guard` in `operator-access.yaml` refuses exec, attach,
  port-forward and ephemeral containers in a cell namespace to every identity outside the break-glass group,
  the cluster administrator included.
- The role and the policy act only on requests to the cluster API.

**Operator's statement.** Operators and their agents do everyday work with the routine reader's token. The
operator revokes that token when it deletes the token's Secret. The role above limits what the token can do.

**Check.** Read the role, the binding and the admission policy.

**Limits.** Root on the server reaches a cell without the cluster API. It can read what a running cell
holds, including its open volume, and the cluster audit log records only requests to the cluster API. The
routine reader's token does not expire. The role reads every pod's logs, so the claim also depends on
content-free logging. A cluster administrator can delete the admission policy, so the policy stops accidents,
not intent.

**Changing.** `make-cloud-cells-operator-resistant` issues the routine reader on the Cloud node, and adds an
opt-in tenant lock under the owner's own key.

## Break-glass

**Claim.** Reaching your content takes administrator access to the server, or an emergency credential for
one cell that lasts at most an hour. The credential reaches only that cell and only what its role allows.

**Public code.**
- The role `exomem-break-glass-cell` in
  [operator-access.yaml](../infra/helm/platform/templates/operator-access.yaml) allows exec into pods and
  the read of a pod that exec makes first, and nothing else. It reads no Secret, lists nothing and allows no
  pod logs.
- No binding gives the group `exomem:break-glass` a role. Each opening binds only its own user, with a
  RoleBinding of that role. Admission refuses a binding of any other role to a break-glass user.
- The admission policy `exomem-break-glass-binding` in the same file admits such a RoleBinding only in one
  cell's namespace or in a scratch namespace of that cell. The user must be named for that cell and one
  opening, and the binding must carry a lifetime label of at most 55 minutes. Only the reaper may delete the
  binding, except while its namespace is going away. Anyone else may only shorten the lifetime.

**Operator's statement.** No standing credential carries that group. The issue procedure asks for a client
certificate that lasts one hour, and refuses a certificate that lasts longer. The server's signing cap, which
holds every certificate to that hour, is off by default. It applies from the operator window that switches pod
traffic between nodes to the encrypted backend. The reaper in cellctl's image deletes each lapsed binding.
Before it deletes the last binding of a namespace, it deletes every pod there, which ends the session, and the
cell restarts once. The issue procedure, the signing cap and the reaper are not in the trust set, and no
public policy limits them.

**Check.** Read the role and the binding policy. A new opening's certificate shows `notAfter` within one hour
of its issue.

**Limits.** An administrator can delete the policy, the role or the reaper, and can read a Secret with the
server's own kubeconfig, so these limits stop accidents, not intent. An opening can exec into the cell's pods
until its binding lapses, and a shell there sees what the pod's own environment holds. A pod then stops
within its termination grace, which the 55-minute lifetime leaves room for inside the hour.
Substrate's database credential can mint a
token for any account, and Substrate's admin token can set a cell image. The cluster audit log does not
record either Substrate request. An image change appears there only as its effect, cellctl's StatefulSet
update.

**Changing.** `make-cloud-cells-operator-resistant` adds presence-gated administrator credentials. The
signing cap shares its server restart with the backend switch of `encrypt-cloud-pod-traffic`.

## Audit logging

**Claim.** The server records actions taken through the cluster, including the issue and use of the
emergency credential. The record is not tamper-proof evidence.

**Public code.** `install_hosted_log_redaction` in [privacy_log.py](../src/evermatter/privacy_log.py) keeps
content out of the cell's logs.

**Operator's statement.** The cluster's audit policy records metadata for every request except system lease
renewals. It records full bodies for namespace, volume claim and StatefulSet changes. The log stays on the
node for at most 7 days, in at most four 100 MB files. No public policy limits this statement.

**Check.** Run `pytest tests/test_privacy_structured_redaction.py` and the `never_carry` tests in
`tests/test_cloud_cell.py`.

**Limits.** A node administrator can rewrite the log. Actions outside the cluster API leave no entry. cellctl
holds the code for an off-node access record, which is off by default. After each change to the cell, cellctl
or the gateway, a canary procedure searches their logs. It does not scan the edge or Substrate, and its
results are not published.

**Changing.** `make-cloud-cells-operator-resistant` turns on the off-node access record and adds a tenant
access log.

## Export

**Claim.** An export is a plain ZIP, not encrypted to your own key. Home links to it for 5 minutes, and
the service deletes it after a stated number of hours.

**Public code.** The cell builds the ZIP and holds no storage credential. It uploads the ZIP to presigned
URLs ([cloud_export.py](../src/evermatter/cloud_export.py)).

**Operator's statement.** cellctl stores the ZIP, signs short links and deletes every version at expiry. By
default it keeps a ready export for 24 hours and a link for 300 seconds. A bucket rule removes a missed export
after about 8 days by default. No public policy limits this statement.

**Check.** Open an export link after 5 minutes. It fails.

**Limits.** Home's export is a Substrate setting that is off by default, so Home offers no export. Substrate
and cellctl read the retention time separately, so they can disagree.

**Changing.** `contain-cloud-controller-compromise` encrypts owner exports to a recipient in your browser.

## Operator-run export

**Claim.** While Home's export is off, an operator runs exports. The archive is encrypted to age
recipients that you supply.

**Public code.** [cloud_operator_portability.py](../src/evermatter/cloud_operator_portability.py) builds the
archive from a restored backup. `exomem-cell-connect-guard` in
[operator-access.yaml](../infra/helm/platform/templates/operator-access.yaml) covers export scratch
namespaces, so a session there needs break-glass.

**Operator's statement.** The operator restores a backup into a scratch namespace with the platform's restore
tooling. The procedure, not code, encrypts the archive. The procedure refuses any recipient that the operator
or escrow holds a key for.

**Check.** Read the namespace pattern in the guard's expression.

**Limits.** Root on the node can read the plaintext restore, so keeping it from the operator rests on the
procedure.

## Deletion and what it proves

**Claim.** Deletion revokes sessions and client access, closes routing, and destroys the cell's compute,
storage and live keys. Platform backups can still hold copies of its keys. They expire on a stated date, or the
date shows as unknown. Where the key custodian manages a cell's backups, they expire automatically, normally
within about 40 days. Otherwise an operator deletes them by hand after deletion completes.

**Public code.**
- The key custodian purges a cell's backups only on a deletion grant that verifies. It waits until the cell's
  namespace is gone and the grant's `purge_after` time has passed (`Purger` in
  [custodian.py](../infra/key-custodian/src/keycustodian/custodian.py)).
- `verify_grant` in [deletion_grant.py](../infra/key-custodian/src/keycustodian/deletion_grant.py) accepts a
  grant only with an Ed25519 signature from a configured key, the exact claim set and a grace of at least one
  day. The media edge has the same verifier in [cell_deletion_grant.py](../src/evermatter/cell_deletion_grant.py).
  The [contract](../infra/contracts/cell-deletion-grants-v1.json) holds the grants that both verifiers accept
  or refuse alike.
- [cell-deletion-policy.yaml](../infra/helm/platform/templates/cell-deletion-policy.yaml) gives both executors,
  the key custodian and the media edge, the grant public keys and the hold list. Neither executor purges a cell on the hold list. The admission
  policies let neither cellctl nor the key custodian write that ConfigMap.
- `exomem-cellctl-scope` lets cellctl delete only a cell namespace and a short list of named objects in it.

**Operator's statement.**
- Substrate signs the grant when it deletes a cell, with a grace of 7 days. Substrate holds the signing key,
  and cellctl only relays the grant. The verifiers limit this statement: they refuse a grant that no
  configured key signed, and a grace under one day.
- Once every cell row reads deleted, Substrate marks the account deleted, cancels billing, revokes consent,
  deletes sessions and scrubs the account. No public policy limits this statement.
- cellctl clears the wrapped keys first. It then removes the namespace, the volume and the staging objects,
  in order. `exomem-cellctl-scope` limits what cellctl can delete, not whether it deletes.

**What it proves.** The cell row records when its live keys were retired and destroyed. Its
`keys_expire_at` is a forecast: the latest end among the control-database backup, datastore snapshot and
locked-bucket windows. The deployment renders each window from the provider's own settings, with the time of
the readback.
The date stays empty while any window is unknown, and until `cellctl`'s own listing shows the purge's hide
or no backup version. It stays empty for a cell in the legacy bucket. It stays empty for good when a source
was older than the configured maximum age at the cell's last live key.
The status reports the copies expired only after the date has passed, `cellctl`'s listings find no version in
the cell's backup and media buckets, and no node-local snapshot from before the last live key remains. It never
says that the keys are destroyed. Bytes of an updated database row or a freed etcd page can outlive the date
until their space is reused. The date, the render and the status are the operator's statement: `cellctl`, the
render and Substrate sit outside the trust set, and no public policy limits them.

**Check.** Read the grant contract. Run the tests that check each verifier against it:
`infra/key-custodian/tests/test_custodian_purge.py` and `tests/test_media_edge_purge.py`.

**Limits.** These are also the operator's statements. No public policy limits the bucket rules or the
key watcher; the key custodian limits the locked backups.
- etcd snapshots keep encrypted copies of cell Secrets in object storage for up to 31 days, plus the
  provider's delay.
- Control-database backups keep the wrapped keys until the backup bucket's age rule ends them. The render
  reads that rule back from the provider. The age rule needs the nightly backup to run, so the key watcher
  alerts when the newest finished backup set is older than 36 hours, and when the bucket's rules change.
- Snapshots on the server node keep copies until K3s prunes them. `node_snapshots_cleared_at` records when
  none taken before the last live key remain. No public policy limits the pruning.
- Locked backups stay about 31 days by default, plus the provider's delay, because their 30-day lock
  outlasts the 7-day grace. The bucket setting allows a lock of up to 60 days.
- With the key custodian off, no component purges backups. An old cell's backups in the legacy bucket
  wait for an operator to empty them. No public policy limits how long they stay.

**Changing.** `automate-cell-storage-deletion` still needs its final live verification.

## Backups

**Claim.** Backups are encrypted. Backblaze holds them. The privacy page says where it holds those of
cells and of the account database.

**Public code.** The key custodian limits each cell's backup key to that cell's prefix in the backup bucket
(`create_prefix_key` in [b2_keys.py](../infra/key-custodian/src/keycustodian/storage/b2_keys.py)). So a key
that the custodian made cannot read another cell's backups.

**Operator's statement.** Each cell's restic repository has its own backup password, wrapped under the cell's
root key. The backup bucket adds provider encryption and a compliance Object Lock of 30 days by default. The
region of each bucket is a deployment value. No public policy limits these statements.

**Check.** No check is independent of the operator.

**Limits.** The backup password is in a Secret on the node, so the operator can decrypt backups. A password
or a card number that a person asks to keep is part of its page, so the backups and an export hold it too.

**Changing.** `contain-cloud-controller-compromise` moves the backup password into the cell, with escrow.

## Image provenance and admission

**Claim.** Each released image carries a build attestation from the release workflow of the repository that built it.

**Provenance.** [release-please.yml](../.github/workflows/release-please.yml) builds the cell image and the
key custodian image on a release tag. It attests each image, and publishes the bundles as
`evermatter-image-*.sigstore.json` release assets (releases before the name switch carry `exomem-image-*`). The key custodian has an image of its own from the first
release whose tag contains `infra/key-custodian/`. An earlier release ran the key custodian from the cellctl
image. The workflow attests the cellctl image the same way today.
The cell image's FFmpeg and PyAV layers may come from the build cache of an earlier release. The workflow
accepts that cache only from its own run on a release tag, at that tag's commit, so the `v*` tag ruleset
protects it as it protects the release itself.

**Public code.**
- `exomem-cellctl-scope` in [cellctl.yaml](../infra/helm/platform/templates/cellctl.yaml) lets cellctl run
  only digest-pinned images from a configured cell repository.
- The policies `exomem-release-image-*` in
  [operator-deploy.yaml](../infra/helm/platform/templates/operator-deploy.yaml) admit an image only with a
  release attestation. The release workflow of the repository that built the image must sign it, on a release
  tag. They cover a cell image that cellctl sets, and a cellctl image that the deploy identity sets.
  `operatorDeploy.enabled` is off by default.

**Operator's statement.** The operator states which image digests run. Its deploy tooling checks the
attestation of a cell image before it sets that image. The policies above limit these statements only where
they are installed.

**Check.** Run `gh attestation verify oci://ghcr.io/substrate-systems/evermatter:<version>-cloud --repo
substrate-systems/evermatter --signer-workflow substrate-systems/evermatter/.github/workflows/release-please.yml --source-ref
refs/tags/v<version>`. For the key custodian, use
`oci://ghcr.io/substrate-systems/evermatter-key-custodian@sha256:<digest>`. A release cut before the
repository moved is in `ghcr.io/artexis10/exomem`, built by `Artexis10/exomem`.

**Limits.** No admission policy covers the key custodian image yet, so no policy checks its attestation.
Where `operatorDeploy.enabled` is off, admission checks no signatures, and Substrate's admin token can set a
cell image without the deploy check.

**Changing.** `require-attested-cloud-deploys` makes admission verify each image's attestation.
`adopt-fair-source-licence` moves the platform to private repositories. The platform's own release key then
signs the cellctl image, and the trust-set images keep their public attestations.

## Secret-key leak detection

**Claim.** The service detects object-storage keys it did not create.

**Operator's statement.** A scheduled workflow compares the storage account's keys and buckets with a pinned
set every hour, and alerts outside the cluster. CI runs a secret scan on changes to the platform source. No
public policy limits these statements.

**Check.** Until the platform moves, read the watcher's run history in the Actions tab of this repository.

**Limits.** The watcher finds new or changed keys, not misuse of a known key. Its pinned set is not
public.

## What the service is not

Evermatter Cloud is not zero-knowledge or end-to-end encrypted. The edge and gateway see requests and
responses. Substrate Systems holds the keys, so it could deliberately read your content.

The rest of this section is the operator's statement. When Home and its viewer are on, Substrate on Vercel
sees what they show. Both are Substrate settings that are off by default. Home's own grants do not appear in
your app list.

## Claims that rest on deployment values or third parties

No code proves these claims from the privacy page.

- "Hetzner for the servers in Germany" rests on a deployment value. The platform's default location is in
  Germany, and the platform also accepts one in Finland.
- The regions in which Backblaze holds each kind of file rest on deployment values: the region of each bucket.
- "Paddle handles payment-card details" rests on a third party, Paddle.
