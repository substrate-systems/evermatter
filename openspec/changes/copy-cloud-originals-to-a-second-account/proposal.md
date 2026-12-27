## Why

After eviction, the media bucket holds the only copy of an original (`add-cloud-media-store` D1). The bucket keeps versions and no running service can delete one. An account's owner key still can, and so can a mistake or a fault inside that one account. Nothing brings an evicted original back after that.

`add-cloud-media-store` D7 rejected a second copy at another provider on cost. A copy in a second account of the same provider costs one more unit of storage and no traffic.

## What Changes

- The provider copies each object of the media bucket into a bucket of another account. No service moves the bytes.
- A cell evicts an original only after the edge has found the copy with the recorded size and digest.
- When the first bucket no longer holds a version, the edge reads the original from the copy. The cell checks its digest, as always.
- Once a day the edge hides in the copy each name that carries a hide marker in the first bucket. The copy's lifecycle rule then deletes it. A name that vanished without a marker stays in the copy.
- The same pass counts the objects without a copy, and an alert fires when one stays without it.
- Until the copy runs, eviction stays off for Cloud cells. Uploads and offload continue.

## Capabilities

### New Capabilities

- `cloud-media-copy`: the second copy of Cloud originals, what waits for it, how a read uses it and how a deletion reaches it.

### Modified Capabilities

None. `cloud-media-store` is not a canonical spec yet. Its eviction requirement stays, and the new capability adds one condition.

## Impact

- `src/evermatter/media_edge.py`, `media_edge_b2.py`, `media_edge_store.py`: a second provider client, one response header, the read from the copy and the daily pass.
- `src/evermatter/media_store.py`: one condition before eviction.
- `infra/terraform/durability` and the root of the second account: a replication rule, the copy bucket and its keys.
- `infra/helm/platform`: the edge's second key and the policy value.
- The key watcher pins the new keys, both buckets' settings and the replication rule.
- Rollback: turn the replication rule off. The cell then finds no copy for new originals and keeps them on its volume.
