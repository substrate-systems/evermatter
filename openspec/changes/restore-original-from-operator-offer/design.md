## Context

A Cloud cell's server serves `/mcp`, its health and identity routes, and the gateway-signed upload and download routes. No route lets an operator ask it to act, and cellctl works through Jobs that mount the cell's volume. Fixity runs in the server process. It repairs a damaged original from a verified copy through `_install` (a file at the path) or `_install_pooled` (a pool object). Both re-check the binding and the file version under the vault mutation guard, and both move the damaged bytes to Trash first. Fixity already keeps one verified copy per digest in its private state, when a repair could not put a copy in place.

A diagnostic showed that a missing ordinary file and a missing pool object leave the same live state. That does not stop the runtime from choosing a target: the target follows today's filing rule, not the layout before the loss.

## Goals / Non-Goals

**Goals:**

- An operator restores one original, damaged or missing, filed or pooled, while the cell serves.
- The vault write runs in the serving runtime under its existing guards.
- A restored pool object repairs every filing of its digest.

**Non-Goals:**

- Restoring `text` originals. A Source page write breaks the append-only guard (D10). This is deferred.
- An operator HTTP route or MCP tool. Either would add an authenticated surface for one rare operation.
- Restoring a whole cell. The in-place restore covers that.

## Decisions

### D1. The kept copy is the operator's offer

The operator's bytes arrive as `<sha256>.kept` in fixity's private state, the slot that fixity already writes, rehashes and sweeps. The alternatives were a second inbox with a JSON request, or a new authenticated route. A second inbox duplicates the slot and its sweep. A route adds an operator surface to every cell for an action taken a few times a year. The kept copy is untrusted input: fixity opens it with `O_NOFOLLOW`, requires a regular file, and hashes it before every use.

### D2. The filing's own read rule decides the target

The target is where the filing reads its bytes. A missing `file` row is restored by publishing the pool object when the archive's pool is enabled, its path may share bytes (`originals.may_share_bytes`) and is not in Trash (`originals.may_pool`), the store does not serve the path, and its companion is not retired. The placement rule is the read rule (`originals.pool_reading`, which `original_state` uses) plus two checks: the path may share bytes, and a companion is not retired in an archive without a pool. A suffix-less filing therefore restores at its path even though it would read a present pool object. The restore goes through `original_pool.prepare(replacing=False)` and `publish()`. Every filing of the digest then reads the object, so one restore repairs them all. Any other `file` row, and every `blob` row, is restored at its own path. A `blob` row is written through `archive_members.blob_writer`, because the kept copy holds uncompressed bytes and a member file is compressed. A row whose filing reads neither the pool nor its path, such as one whose companion is retired, records a refusal (D5) and is not retried from that copy. An operator-supplied layout field was rejected: it can be stale, and the runtime already holds the rule.

### D3. Race guards

Each install re-reads under `media_store._guard`:

- The binding still names the digest.
- For a pool publish, no file sits at the path.
- For a file restore, the path is still absent, and the rename does not replace.

A failed check moves nothing, reschedules the row and keeps the kept copy. An owner who moves the original or reuses the path between the offer and the pass fails one of these checks.

### D4. A damaged file over a good pool object

In a pooled archive, a file at a path whose filing would read the pool object hides that object (`originals.pooled` is None while a file sits there). The D2 rule decides whether the filing would read it. When the live pool object for the row's digest hashes to it, fixity moves the damaged file to Trash under the guard. The filing then reads the object, and no copy is written.

### D5. Read-back before `restored`, and no retry after a refusal

After an install, fixity re-reads each affected row through `original_state` and hashes it. Only a matching row becomes `restored`. A row that does not read back, or that D2 refuses, records a refusal: a route entry `{"source": "kept_copy", "refused": <code>, "kept": <file identity>}`. Fixity does not retry the row while the kept copy keeps that identity, so a target it cannot reach costs no hourly staging. A new offer writes a new file, whose identity differs, and clears the refusal for that row. The sweep reads refusals through SQLite's JSON functions (`json_each` over the route), not by matching text, and drops a kept copy once every `missing` or `corrupt_no_copy` row of its digest has refused it.

### D6. The sweep keeps copies for missing rows

A partial index `originals_restorable ON originals(sha256) WHERE state IN ('corrupt_no_copy', 'missing')` replaces `originals_unresolved`, which is dropped with `DROP INDEX IF EXISTS`. `CREATE INDEX IF NOT EXISTS` adds the new index to existing tables. The schema version stays, because a version change rebuilds the table and re-hashes every original. A kept copy stays until the sweep finds no row that needs its digest. A successful repair no longer unlinks it, so a second filing of the same digest can still use it.

### D7. The offer Job reads the snapshot by digest

- **Input.** `exomem cell-original-offer` reads its request from a mounted Secret: the snapshot, the path, the kind and the expected SHA-256. The vault path stays out of the Job spec and the logs.
- **Choosing the bytes.** It tries the pool object for the digest, then the file at the path, through `restic dump`. It decompresses kind `blob`. It takes the first candidate that hashes to the expected SHA-256, so a damaged file in the snapshot cannot hide a good pool object there.
- **Writing the offer.** It writes `<random>.part` in fixity's private state and renames it to `<sha256>.kept`. A leftover `.part` is removed at the next server start.
- **Mounts.** The Job mounts only the host root of `cell-data` (`subPath: host` at `/data/host`) and never the vault, so the volume enforces only that the vault is absent. The command's code enforces that it writes only the kept copy. Its restic cache and temp are `emptyDir` volumes, as in the restic verify Job, because the host-only mount has no `/data/scratch`.
- **Placement and admission.** It runs beside `cell-0`, pinned by pod affinity, as the catalogue-build Job is. It uses the qualified runtime image and the cell's restic repository. The operator creates the Job with the admin identity. cellctl's scope policy (`exomem-cellctl-scope`), which names catalogue-build, binds only cellctl's own service account, so it does not apply. Namespace-wide image qualification does apply, and the runtime image passes it. cellctl deletes only Jobs it names, so it leaves the offer Job alone. Admission is reasoned from the policies here and proved by task 3.2's run.
- **The backup lock.** The runbook checks the backup window first, because the backup's prune takes restic's exclusive lock.

### D8. Kept copies leave backups

`original-fixity/*.kept` joins the state backup excludes. A pending copy holds bytes that the backup holds in their place, except a failed repair's copy of a damaged original, whose source replica stays in its store. Either way the copy is re-creatable.

### D9. The kept copy is hashed while it is copied

The kept-copy slot can now be written by another process. Every install therefore hashes the bytes as it copies them out of the kept copy, and compares the hash before the rename or publish. Fixity removes a kept copy by the identity it read, not by its path.

## Risks / Trade-offs

- **The restore waits for the next fixity pass.** That is up to one hour by default. The operator restores rarely, and a pass interval is shorter than the scratch restore it replaces.
- **A refused restore leaves its row `missing`.** The sweep drops the kept copy, and the row's route names the refusal, so the owner's finding says why. The runbook names the readiness check that shows the restore.
- **The Job mounts the cell's host root read-write beside the running server.** It writes only into fixity's private state. The vault is not mounted. The catalogue-build Job sets the precedent for sharing the volume.
- **Fixity's own kept copies now restore missing originals too.** A copy kept by a failed repair restores a later-missing original of the same digest. That is a restore of the bytes the binding names, and the owner can still remove the binding.
