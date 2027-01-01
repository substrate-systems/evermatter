<!-- authority:non-specification -->

# Remove one saved item from a Cloud account for good

Use this procedure when an account holder asks that one saved item goes from their Cloud account, its history and its backups.
It builds a clean copy of the account without the item, moves the cell to it, and destroys the old disk.
The older backups expire after that, and the case stays open until they have.

`infra/scripts/cloud_item_removal.py` does every step. The design is in the OpenSpec change `remove-item-from-cloud-cell`.

**Status:** not qualified. Do not run it on an account of a person before the table in [Qualification](#qualification) is filled.

Each run on a live account needs explicit operator approval, apart from the approval of the account holder.

## Before the first case

1. The control database has the table `exomem_cloud_removal_cases`, its counter and the column `removal_active`.
2. The operator has an age key pair. The private key stays outside the cluster.
3. The operator has a private store outside the cluster for the exported cases.
4. Export the cases once, also while there is none, and put the file into that store. A check of an older copy needs it.

   `infra/scripts/cloud_removal_cases.py export --recipient "$OPERATOR_AGE" --out cases.age`

## Set up

Run every step on the K3s server, as root, from a checkout of the reviewed release.
Load the connection of the control database's owner into the environment that `psql` reads: `PGHOST`, `PGUSER`, `PGDATABASE` and a password file.

```bash
REMOVE="python3 infra/scripts/cloud_item_removal.py"
```

No step prints a word of the account. Do not copy the owner's part of a plan, a title or a path into a record.

## Receive the request

1. Answer only to the address that the control database has for the account. Never use the reply address of a mail.
2. Ask the account holder to save one note in their own Evermatter, with these lines:

   ```text
   Item: <the reference of the item>
   Recipient: <their own public age key>
   ```

   Any connected app shows the reference when they ask "give me the memory reference of this page".
   `age-keygen` makes the key. They keep the private part.
3. Ask them to send back the reference of that note, and nothing about the item.

## Mail rule

Take an approval, a refusal or an agreement only from a mail that meets each of these conditions:

- The sender is the address of the account. A changed address counts from seven days after the change (`email_verified_at`).
- The sender is proven: DMARC passed. Where the domain publishes no DMARC policy, DKIM or SPF passed for that same domain.
- The result is in the header that the operator's own mail server wrote.

When the sender cannot be proven, say so. The account holder can change the address of the account to one that can prove its sender.

Anyone who holds the mailbox of an account without a second factor can sign in and write the mail.
The wait below lowers that risk. It does not remove it.

## Make the plan

1. Choose the day on which the run can start, after the wait. The last date in the plan counts from it.
2. Make the plan. The cell serves during the search. Then it restarts once, because the end of the opening that fetches the plan deletes every pod of the cell. Tell the account holder.

   ```bash
   $REMOVE plan "$CELL_ID" --note "$NOTE_REF" --recipient "$OPERATOR_AGE" \
     --start 2027-02-01 --window "08:00 to 12:00 UTC" --speeds "$SPEEDS"
   ```

   Take `SPEEDS` from [Qualification](#qualification). Name each disk of this cell that was deleted earlier without proof of its destruction with `--retired KIND=DAY`.
   Expect `run=<id>`, one line with `digest`, `blocks` and `open`, and the paths of both parts.
3. Send `owner.age` to the account's address. Only the account holder can read it.
   Say that a plan without an answer is dropped 30 days after this mail.
4. Read `blocks`. `operator.json` names the remedy of each one. Some are for the operator and some for the account holder.
5. The account holder answers in the request note, as their part says. Then make the next plan with `--after <run id>`.
   It goes on with the same case. Repeat until a plan shows a `digest`, no block and `open=0`.
6. When nobody answers, drop the plan: `$REMOVE drop "$RUN_ID"`.

## Take the approval

1. The account holder sends a mail with the line `I approve <digest>`. Apply the [mail rule](#mail-rule).
2. Record it. The times are those of the first request and of the approval.

   ```bash
   $REMOVE approve "$RUN_ID" --digest "$DIGEST" --at "$APPROVED_AT" --asked-at "$ASKED_AT" --requester "$USER_ID"
   ```

   Add `--second-factor` only when the control database shows a second factor that is active now and was so seven days before the request.
   The wait is then 24 hours. Without it the wait is seven days.
3. Write to the account's address what was approved: the reference of the request note, the digest and the end of the wait.
   Say that a mail stops the run at any time before it starts.
4. Something in the account can change during the wait, and then the run refuses. Make a new plan with `--after`, and ask for a new approval.
   The wait goes on when nothing more goes than before. Otherwise it starts again. `approve` prints its end.

## Run it

**Warning:** do not deploy the platform chart between `stop` and `open`. The chart can start parts that the run has stopped.

The cell is away from `stop` to `open`. Start inside the agreed window, and never when `back` could not end inside it.

1. Write the case: `$REMOVE accept "$RUN_ID" --recipient "$OPERATOR_AGE"`.
2. Each step that changes the case writes `cases.age` in the folder of the run and says so. Copy it to the operator's store.
   Download it from there again, and give that download to the run: `$REMOVE read-back "$RUN_ID" --file "$DOWNLOADED"`.
   No step but `back` starts before this.
3. Run these steps one after another. Each must end with `step=<name>`.

   | Step | Expect |
   | --- | --- |
   | `stop` | The cell is stopped, and `cellctl` runs again for the other cells. |
   | `keep` | A backup of the stopped cell, for the case that the disk is lost. |
   | `apply` | Counts of files and rows, and no fault. |
   | `clean-backup` | The id of the clean restore point. |
   | `swap` | The cell's claim names the new volume. |
   | `start` | The cell is ready, and its routes stay closed. |
   | `verify` | Counts again, and no fault. Run it again when it answers `WORK_WAITS`. |
   | `open` | The routes are open. |

4. When a step before `open` fails, run `$REMOVE back "$RUN_ID"`. The cell starts on its old volume, and nothing is lost.
   Then tell the account holder that nothing was removed.
   When `back` fails too, keep the cell stopped and open a recovery incident.
5. **After `open` there is no way back.** The owner's new saves are on the new volume. Repair a later fault forward.
   When `open` itself stops halfway, run `read-back`, then `open` again.

## Finish it

Do these steps on the same day. The cell serves, and makes no backup during `retire-points`.

1. `check-backup` restores the clean restore point to an empty volume and compares it.
2. `list-points` prints every older restore point. Check that the clean one and later ones are not in the list.
3. `retire-points` removes exactly those, prunes the repository and reads all of it.
4. `destroy` destroys the old volume. Then check that the provider no longer lists the volume that it names.
5. `$REMOVE status "$RUN_ID"` must name nothing that is left.

## Close it

The custody operator lists both buckets, the backups and the media files, outside the cluster.
Use the retention reader's key for the backups and the key watcher's list key for the media bucket. Keep both keys away from the run.
List without a limit, for the exact prefix of the cell:

```bash
aws s3api list-object-versions --bucket "$BUCKET" --prefix "cells/$CELL_ID/" > versions.json
aws s3api list-multipart-uploads --bucket "$BUCKET" --prefix "cells/$CELL_ID/" > uploads.json
aws s3api list-object-versions --bucket "$MEDIA_BUCKET" --prefix "cells/$CELL_ID/" > media-versions.json
aws s3api list-multipart-uploads --bucket "$MEDIA_BUCKET" --prefix "cells/$CELL_ID/" > media-uploads.json
$REMOVE close "$RUN_ID" --versions versions.json --uploads uploads.json \
  --media-versions media-versions.json --media-uploads media-uploads.json
```

The step needs all four listings, also for a cell that never stored a media file. An empty listing is fine.
It refuses a listing with a limit, and one that does not name the prefix of this cell. A current `aws` tool writes the prefix into each listing.
It cannot see which bucket a listing came from, so check both names.

- `left=<n> ends_by=<day>`: older copies still exist. Record the day and run `close` again after it, with new listings.
- `MISSED`: a day that the account holder was given has passed. Keep the case open, and find out why before you give a new day.
- `the case is closed`: no older version is left.

A cell with backups in the old bucket needs the deletion by version in [Cloud key custody](cloud-key-custody.md#clean-up-after-a-cell-deletion).

Replace the earlier exports in the operator's store with the last one. Delete the mails of the case.

## Write to the account holder

Write twice: after `destroy`, and when the case is closed. Name nothing of the item but its reference.

The first message says:

- The item, its Trash copies and its history are gone from the account, with their counts.
- The day from `close`. Until then an older backup copy still exists, encrypted and locked. Nobody can shorten that time.
- The line ids of the places that stay, such as a page of their own that quotes the item. Their part of the plan says which they are.
- Earlier restore points and some undo steps are gone. Learned order starts again.
- Three limits. The provider of a rented disk can keep encrypted remains of it. A download of the item in earlier days went through temporary files of a server, and deleted blocks stay there until they are written again. The same holds for the disk of a server that the account was on earlier.
- Their own copies are theirs to delete, the plan too.

The second message says that the last older copy has expired, with the day on which that was checked.

## Before an older copy opens

A backup from before a removal still holds the item. So each of these asks the record of the cases first:

- an in-place restore ([Cloud operator restore](cloud-operator-restore.md#restore-a-cell-in-place));
- the restore of one original ([same runbook](cloud-operator-restore.md#restore-one-original));
- an export from a backup ([Cloud operator export](cloud-operator-export.md));
- a hidden backup ([Recover a hidden Cloud backup repository](cloud-backup-object-recovery.md));
- the start of a cell after a node loss or an etcd restore that used an older copy ([Cloud node loss](cloud-node-loss.md)).

There are two sources, and one is enough: the exported cases in the operator's store, and the table in the control database.
A source counts as a proof only when it was not itself restored from an older copy after the time of the copy in question.

1. Ask that about the operator's store. Its version history shows a restore.
2. Ask it about the control database. The provider's restore history and the record of platform incidents show one.
3. When the store qualifies, decrypt its last export outside the cluster:

   `age --decrypt --identity "$OPERATOR_KEY" --output cases.json cases.age`

   When only the control database qualifies, write the record from it instead:

   `infra/scripts/cloud_removal_cases.py dump --out cases.json`

   When the export cannot be read and the database was restored, stop. Go on as soon as one of them can be used again.
   When the running number of the table is lower than that of the export, the table is no proof. Load the missing cases into it first, and then export again:

   `infra/scripts/cloud_removal_cases.py load --exported cases.json`

   It adds only cases that the table lacks and raises the number. It changes no case.
   When it says that the table has a case in another state, nothing was loaded. Go on with the export as the source.
4. Get the time that the copy itself records. The log of its restore Job shows it, and `restic cat snapshot` does too.
5. Check it. Exit code 0 and `no removal is later than this copy` allow the copy.

   ```bash
   infra/scripts/cloud_removal_cases.py check --cell "$CELL_ID" --copy-time "$COPY_TIME" \
     --exported cases.json --exported-not-brought-back
   ```

   `cloud_restore.sh restore` takes `cases.json` and makes this check itself, before the cell stops.
   By giving it the file you state that step 1 or 2 holds for it.
   For the restore of one original, print the first time that is allowed: the same command with `floor` and without `--copy-time`.
6. When the check says that a case has not ended, finish its run or go back first.
7. When the copy is too old, use a later one. Delete `cases.json` after use.

### When both records are lost

Ask the account holder which items were removed since the day of the copy. Put a random code into the question, and apply the [mail rule](#mail-rule).
The answer "none" with that code opens the copy. Give it to the check with the code of the question, for example for the code `k7m2-q9x4`:

```bash
infra/scripts/cloud_removal_cases.py check --cell "$CELL_ID" --copy-time "$COPY_TIME" --owner-answer k7m2-q9x4=none
```

`cloud_restore.sh restore` takes `answer:k7m2-q9x4=none` in the place of `cases.json`.
Any other answer opens nothing. When they name an item, use a later copy or go on below.

### When every later copy is lost

Then the older copy is the last one of the whole account, and the account holder decides.

1. Copy the encrypted repository to operator-only scratch with a read-only key, as step 2 of [Verify the copy in scratch](cloud-backup-object-recovery.md#verify-the-copy-in-scratch) does.
   Do it before you ask, because parts of a hidden backup can end within days. Do not load the password.
2. Write to the account's address. Name each item that was removed after that copy, by its reference and the day of its removal.
   Say that this is the last copy, that all these items come back with it, and that the encrypted copy is kept for 90 days. Give that day and a random code.
3. An agreement counts under the mail rule, with the code, and when it names all the items. Then set each of their cases to `undone`, because the check refuses the copy until then:

   `infra/scripts/cloud_removal_cases.py undone --cell "$CELL_ID" --copy-time "$COPY_TIME" --item "$ITEM_ID"`

   Give `--item` once for each item. The command refuses when these are not exactly the items that the copy brings back.
   Export the cases, put the file into the operator's store, and restore with that export.
   The account holder can ask for a new removal in the ordinary way.
4. A refusal needs the mail rule and the code too. It can be taken back until the copy ends.
   When they ask that the copy goes sooner, confirm that to the account's address and delete it seven days later. A mail stops it.
5. Without an answer, write again after 30 and after 60 days. Nothing opens.
6. Delete the encrypted copy after the restore has opened, and otherwise on the day that the mail gave.
   Delete it at once when a later copy turns up.

## Qualification

Fill this table on disposable cells, in both storage modes, before the first run on an account. Record the release, the date and the run ids.
A cell on a node's own disk runs only with the annotation `exomem.io/disposable-cell=true` on its namespace, and with `--free-gib`.

| What | Result |
| --- | --- |
| A whole run for a note, an upload, a pasted text, a saved link, a chat import and an evidence file, each with a Trash copy | open |
| A stop after each step, then `back` | open |
| An older copy is refused, and a later one opens | open |
| The day from `close` against the real end of a locked version | open |
| `SPEEDS`: seconds for a run, for each GiB and for each thousand pages | open |
