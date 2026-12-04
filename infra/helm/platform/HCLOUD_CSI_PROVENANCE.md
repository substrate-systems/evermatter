# Hetzner CSI provenance and LUKS contract

The platform pins the official `hcloud-csi` chart at `2.24.2` from
`https://charts.hetzner.cloud`. The controller and node driver use the
immutable multi-platform image index
`docker.io/hetznercloud/hcloud-csi-driver:v2.24.2@sha256:c231060c9d24d485c8ac25eeb3dd445994ce1abb7417c5a49b88301931a9fe29`.

The matching upstream source is tag `v2.24.2`, commit
`28d7071bdc4c5f5deba1a09da6aa10bc2af32004`. Its Kubernetes guide documents
node-publish Secret references on a StorageClass, and `internal/driver/node.go`
reads the exact `encryption-passphrase` key from `NodePublishVolume` Secrets.
The mount implementation and integration tests identify initialized encrypted
devices as `crypto_LUKS`. These are the interfaces used by
`exomem-hcloud-encrypted-retain`; changing the chart, image, Secret key, or K3s
minor version requires a fresh real-volume create/mount/remount test.

## Source evidence

- <https://github.com/hetznercloud/csi-driver/releases/tag/v2.24.2>
- <https://github.com/hetznercloud/csi-driver/blob/v2.24.2/docs/kubernetes/guides/volumes-encrypted-with-luks.md>
- <https://github.com/hetznercloud/csi-driver/blob/v2.24.2/internal/driver/node.go>
- <https://github.com/hetznercloud/csi-driver/blob/v2.24.2/internal/volumes/mount.go>
- <https://github.com/hetznercloud/csi-driver/blob/v2.24.2/test/integration/volumes_test.go>

Release `v2.24.2` recovers stale LUKS mappings during volume publication.
It checks the backing device before it reuses an active mapping.

A disposable K3s cluster exercised the pinned chart with both filesystem and
raw block claims. The sidecars were the 2.21.1 chart's set that `values.yaml`
pins by digest: csi-attacher v4.11.0, csi-resizer v2.1.0, csi-provisioner
v6.2.0, livenessprobe v2.18.0 and node-driver-registrar v2.16.0. The 2.24.2
chart's own sidecars are newer and were not exercised. Both claims matched the selected node's
location. Both kept their test data after a provider detach and reattach.
The outer passphrase opened the raw block volume and could not open its inner
LUKS2 layer.

Static validation proves the pinned chart renders on the K3s `1.35` Kubernetes
API surface and that the StorageClass passes the supported node-publish Secret
parameters. The real-volume check also verifies that Hetzner can attach the
encrypted volume.

The 2.24.2 chart also removes cluster-wide Secret `get` and `list` from the
controller's ClusterRole. Every platform StorageClass passes its passphrase
only as a node-publish Secret, which kubelet reads, so the controller no
longer reads cell passphrase Secrets.
