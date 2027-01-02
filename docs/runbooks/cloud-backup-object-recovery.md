<!-- authority:non-specification -->

# Recover a hidden Cloud backup repository

Use this procedure when objects in a locked backup repository disappear from its current view.
Recover one cell into encrypted scratch, then check and restore the expected snapshot.
The source bucket stays read-only throughout.

## Select the recovery point

1. Confirm the cell, bucket and exact repository prefix from the operator's recovery record.
2. Select a completed backup from trusted evidence and record its full snapshot ID.
3. Choose a provider timestamp after that backup completed and before the first unwanted change.

Use a UTC timestamp with an explicit `Z`. The current listing may be empty even while the provider still holds earlier versions.
If the evidence cannot identify a complete pre-incident point, record that uncertainty and stop before treating a copy as recovered.

## Verify the copy in scratch

Use rclone's [native B2 recovery view](https://rclone.org/b2/#versions) and the restic version shipped with the cell image.
The version view selects the object name and version that applied at the chosen time.

1. Load a read-only B2 key restricted to the exact bucket and repository prefix.
2. Set `RCLONE_CONFIG_RECOVERY_TYPE` to `b2` and load its `ACCOUNT` and `KEY` settings from custody.
3. Load `RESTIC_PASSWORD_FILE` through the repository's existing custody path, after step 2 of the copy below.
4. Set `recovered_repo` and `recovered_tree` to empty directories on operator-only encrypted scratch.
5. Set `recovery_tmp` to a separate empty directory on the same encrypted scratch.
6. Set `recovery_remote`, `recovery_at` and `snapshot_id` from the recovery record.

The key loader supplies `RCLONE_CONFIG_RECOVERY_ACCOUNT` and `RCLONE_CONFIG_RECOVERY_KEY`. The commands use only this remote.
Include the `recovery:` remote, bucket and complete repository prefix in `recovery_remote`.
Keep file names, snapshot IDs and receipts in the private recovery record.

1. Preview the encrypted repository size. Confirm the approved download budget covers the copy.

   `rclone --config /dev/null size --json --b2-versions=false --b2-version-at "${recovery_at:?}" --exclude '/locks/**' "${recovery_remote:?}"`

   Scratch must hold both the repository copy and the restored files. The preview measures only the copy.

2. Copy the historical view into the empty repository directory. Expect a successful exit.

   `rclone --config /dev/null copy --immutable --b2-versions=false --b2-version-at "${recovery_at:?}" --exclude '/locks/**' "${recovery_remote:?}" "${recovered_repo:?}"`

3. Check all repository data in scratch. Expect a successful exit.

   `TMPDIR="${recovery_tmp:?}" restic --no-cache --no-lock --repo "${recovered_repo:?}" check --read-data`

4. Check that no item was removed from the account after this snapshot. Read the snapshot's own time, then follow [Before an older copy opens](cloud-item-removal.md#before-an-older-copy-opens).
   Stop when the check refuses, and delete the repository copy as that runbook says. Expect `no removal is later than this copy`.

   `TMPDIR="${recovery_tmp:?}" restic --no-cache --no-lock --repo "${recovered_repo:?}" cat snapshot "${snapshot_id:?}" | python3 -I -c 'import json, sys; print(json.load(sys.stdin)["time"])'`

5. Restore the recorded snapshot into the empty restore directory. Expect verification of the restored files.

   `TMPDIR="${recovery_tmp:?}" restic --no-cache --no-lock --repo "${recovered_repo:?}" restore "${snapshot_id:?}" --target "${recovered_tree:?}" --verify`

An incomplete listing or copy, a failed check, or an absent snapshot leaves recovery unverified. Keep the failed receipt.
The cutoff, the verified snapshot ID and the restored data are inputs to any later recovery of the cell.
The [operator restore procedure](cloud-operator-restore.md) owns a separately authorized change to a running cell.

## Rehearse on a disposable cell

1. Back up synthetic files to a separate disposable locked repository. Record the snapshot and file hashes.
2. Use the approved fixture to hide that repository. Confirm that its current view no longer opens.
3. Run this procedure using the recorded pre-hide cutoff. Require both restic commands to succeed.
4. Compare the restored files with the original hashes. Record the result in the private rehearsal evidence.

Keep the disposable bucket within its approved retention and cleanup procedure. The rehearsal is complete when the fixture matches.
