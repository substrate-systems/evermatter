## Context

`add-cloud-media-store` writes every bound original through to one bucket and lets eviction remove the volume's copy. `collect-released-media` gives each stored name one upload (D1) and lets one lifecycle rule delete a hidden version after a grace (D2). An original that left the volume then depends on one account.

What the provider documents about [replication](https://www.backblaze.com/docs/cloud-storage-cloud-replication), read on 2026-12-27:

- A rule can copy into a bucket of another account. The destination account creates the key, and its bucket maps the source key to it ([native API](https://www.backblaze.com/docs/cloud-storage-create-a-cloud-replication-rule-with-the-native-api)).
- Hide markers and deletions are not copied. Lifecycle rules of the two buckets are independent.
- A copy keeps its upload time and file info, and gets a new file ID.
- Existing files are copied when the rule asks for it. A large file is copied after it is finished.
- There is no promised delay. A file whose copy failed is not tried again without a new rule or a new upload.
- Replication costs storage for the copy, and no traffic.

Two points are not documented and need a check (task 1.1): that a copy keeps its name exactly, and what the destination does with a copy that arrives under a name that it hid before.

## Goals / Non-Goals

**Goals:**
- No single account credential can destroy an original that has left its volume.
- An original stays readable when the first bucket loses it.
- A deletion by the owner, and the deletion of a memory, reach the copy.

**Non-Goals:**
- A second provider. The failure of the whole provider stays a risk.
- Copies of originals that stay on the volume because no store is selected. The cell's backup holds those.
- Protection against a credential for both accounts.

## Decisions

### D1. The provider copies; the edge checks

A replication rule on the media bucket copies every object into a bucket of a second account in the EU. The rule includes the files that already exist.

The edge never writes the bytes a second time, so an upload costs a cell and the edge nothing more. In exchange, a copy has no promised delay. So nothing relies on time: the edge looks for the copy itself (D2).

Alternatives:
- **Replicas from the cell.** `original-replica-custody` already keeps a verified second copy on personal installs, with checks and repair. A Cloud cell would need a second edge, a second credential, a second upload of each original, a release path for replicas that does not exist, and a rendered policy. It verifies more than this design does. Choose it if copies must go to a second provider.
- **The edge writes both buckets.** Each upload would then wait for two provider writes, and the edge would need a durable queue for the second one.
- **Originals in the cell's backup.** The backup reads the volume. An evicted original is not on it.

### D2. Eviction waits for the copy

HEAD by version gains one response header, `x-exomem-copy`, with the values `present` and `absent`. The edge asks the second bucket for the name and compares size and recorded digest. The header is missing when no copy bucket is configured.

The store policy gains `require_copy`. With it, the last check before an eviction needs `present`. Without the header, the check fails, so a wrong setup keeps originals on the volume. Room for a large import then becomes free later, or not at all while no copy arrives. The owner pays for that with a refused upload, and the alert of D5 tells the operator.

Eviction stays off for Cloud cells until the copy runs and `require_copy` is set. Offload and uploads do not wait.

### D3. A read uses the copy when the first bucket has lost the version

When the provider answers that a version does not exist, the edge opens the name in the second bucket. One name has one upload, so the name selects the same bytes. The cell already hashes the ciphertext against its reference and decrypts it, so wrong bytes fail closed. The edge does this for GET only. HEAD keeps reporting the version as absent, so no cell evicts or reuses on the strength of the copy alone.

Each such read means that something was lost. The edge counts it, and the alert of D5 fires on the first one.

Filling the first bucket again is operator work. The restored objects get new version IDs, so the edge keeps reading them from the copy until a later change writes new references.

### D4. A deletion reaches the copy through its hide marker

Once a day the edge lists both buckets. It hides a name in the copy when the first bucket shows a hide marker for it and the copy still shows the name. The copy's lifecycle rule deletes hidden and superseded versions after the same grace as the first bucket's rule.

- The marker is the only evidence that counts. A name that is missing from the first bucket without a marker is treated as lost, and its copy stays.
- Released originals and the names of a deleted cell both get a marker (`collect-released-media` D3, `automate-cell-storage-deletion` D3), so one rule covers both.
- The marker lives as long as the grace, so the pass can fail for days and still find it. The alert of D5 fires when a pass has not finished for two days.
- A deletion leaves the copy at most one day later than the first bucket, plus the provider's own lifecycle run.

Alternative: **hide both names in one step.** A copy that arrives after the hide would stay for good, and each caller would need a second failure path.

### D5. What is reported

The pass counts current names of the first bucket that are older than one day and have no matching copy. The edge reports that count, the time of the last finished pass and the number of reads from the copy, without names. An alert fires when an object stays without a copy, when a pass is two days old, and on a read from the copy. For missing copies the operator adds a new rule that includes existing files.

### D6. Accounts and keys

| Key | Account | Restricted to | Capabilities | Held by |
|---|---|---|---|---|
| Replication source | First | Media bucket | `readFiles` | The replication rule |
| Replication destination | Second | Copy bucket | `writeFiles`, `writeFileRetentions`, `writeFileLegalHolds` | The replication rule |
| Edge, copy | Second | Copy bucket | `listFiles`, `readFiles`, `writeFiles` | The media edge |
| Watcher, copy | Second | Copy bucket | `listFiles` | The key watcher |

- No key has `deleteFiles`. The two accounts do not join one provider group, because a group administrator can reach the content of its members.
- The owner keys of the two accounts have separate custody, as `make-cloud-cells-operator-resistant` D6 defines it. No service holds either.
- The key watcher pins the keys, the settings of both buckets and the replication rule. It counts hide markers in the copy with the budget that it uses for the first bucket.
- The copy bucket is private, keeps versions, encrypts at rest and has the media bucket's two lifecycle settings.

Alternative: **a lock on the copy.** A lock counts from the upload, so it protects young originals only. Keeping it alive needs an extender, as the backup bucket has, and a locked version cannot follow a deletion.

## Risks / Trade-offs

- **A compromised edge can hide in both buckets.** It holds `writeFiles` for both. The grace, the watcher's count in both buckets and the rescue bound that, as they do for one bucket today.
- **A compromised first account can hide every name, and the pass follows.** The watcher alerts on the burst, and the rescue then has to remove the markers in both buckets within the grace.
- **A compromised first account can write new versions under old names.** The rule copies them, and the old copies become superseded. They stay for the grace, and the watcher counts them.
- **A copy proves presence, not content.** The edge compares size and recorded digest. The provider computed neither again. A read still fails closed on wrong bytes.
- **Storage doubles.** The allowance of a customer does not change, and the operator pays.
- **Listing both buckets each day** grows with the number of objects. The provider lists 1,000 names per call.

## Migration Plan

1. Run the check of task 1.1 on disposable buckets.
2. Create the copy bucket and the keys, and add the replication rule with existing files.
3. Release the edge and the cell. Without the second key, both behave as before.
4. Give the edge the second key. Wait until the count of objects without a copy is 0.
5. Set `require_copy` and turn eviction on for one cell, then for the others.

Undo: turn eviction off first, then remove the rule. The copies stay until their bucket is removed.

## Open Questions

None that block the build. Task 1.1 can change D3 and D4. If a copy does not keep its name, the change stops there and the cell's own replicas (D1) become the plan.
