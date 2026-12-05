## Why

The operator restore runbook's "Restore one original" section restores one original from a backup by writing it into a live Cloud cell from `kubectl exec`. That breaks the live-cell rule: a live cell takes no out-of-process vault writer, and exec stays read-only. The direct write also has three faults:

- An owner can move the original and reuse its path between the operator's read of the backup and the write. The write then lands on the wrong file.
- In a vault that pools original bytes, a missing pool object takes every filing of those bytes with it. Writing one file at one path repairs only that path.
- A damaged ordinary file at a pooled filing's path hides a good pool object. A restore that trusts the path rewrites the stray file instead of using the good bytes.

The serving runtime already has guarded installers for damaged originals in its fixity pass. It has no way to take bytes from an operator, and it never restores a missing original.

## What Changes

- Fixity's existing kept copy (`<private state>/original-fixity/<sha256>.kept`) becomes the one way an operator hands a cell verified bytes. The runtime treats it as untrusted, and it rehashes the copy before every use.
- A kept copy serves every `missing` or `corrupt_no_copy` row of kind `file` or `blob` bound to its digest. A row whose digest has a kept copy is handled in the next pass, outside the re-hash budget.
- Fixity restores a missing original from a kept copy. It puts the bytes where the filing reads them, by the rule the filing's read already follows. A filing that reads the pool republishes the pool object, and every filing of the digest recovers. An archive member is written back compressed at its path. A row that no filing would read is refused, not retried. Any other path gets the file back only if the path is still absent and its binding still names the digest. Both checks run under the vault mutation guard.
- A damaged file at a poolable path, with a good pool object for the same digest, moves to Trash. The filing then reads the pool object, and no backup is needed.
- A row is recorded `restored` only after it reads back with the binding's hash.
- A new command, `exomem cell-original-offer`, runs as a Job in the cell's namespace. It reads one original from a restic snapshot, pool object first and then the path, and writes the kept copy. It never touches the vault. The runbook uses it in place of the exec write, the scratch restore and break-glass, and the cell keeps serving with no restart.
- Kept copies leave cell backups.
- Operators no longer restore `text` originals. That write is a Source page write, which the append-only guard forbids. A route for them is deferred.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `original-fixity`: kept copies serve missing rows and `blob` rows, a missing original restores from a kept copy, and a live pool object repairs a filing hidden by a damaged file.
- `cloud-platform-operations`: an operator restores one original through an offer Job that writes only the cell's kept copy.

## Impact

- `src/exomem/original_fixity.py`: the restore of missing rows, the hidden pool object candidate, read-back, and a partial index that replaces the kept-copy sweep's index. No schema version change, so no cell re-hashes.
- `openspec/specs/original-fixity/spec.md`: the long repair requirement is split into shorter ones, and the Purpose sentence about missing originals changes at archive.
- `src/exomem/cell_original_offer.py` and its `exomem` subcommand.
- `infra/cellctl/src/cellctl/manifests.py`: a job kind for the offer Job and the kept-copy backup exclude.
- `infra/helm/platform/templates/cellctl.yaml`: the admission policy admits the offer Job beside the cell, as it admits catalogue-build, and cellctl's idle and reaper checks ignore it.
- `infra/scripts/cloud_restore_manifests.py`: `original-offer-job`.
- `infra/cloud-rehearsal`: the `original-fixity` mode runs the new runbook blocks.
- `docs/runbooks/cloud-operator-restore.md` and `docs/agent-guidance/live-cell.md`.
