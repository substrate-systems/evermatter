# Design

## Context

Three things are missing, and deletion is not one of them. The store's commit already deletes a page row, and each index follows the commit's audit rows.

1. Nothing lists every place that a Source's content reaches.
2. The system brings pages back by design. When a file returns to a path that has no page, the importer adopts it as a person's restore. A queued save replays.
3. No decision that only the person can make stands before an act that cannot be undone.

Load target: a personal vault with 100,000 pages and one removal at a time.

## Shapes considered

- **Extend the service-caller eraser.** It proves removal through enrolment at capture time. Sources that a person saved have none, so it would need a census of every old copy. A new store that nobody adds to it would escape without a sign.
- **Encrypt each Source and destroy its key.** Page text, search rows and vectors are plain rows, so this covers only the original file.
- **A hard delete on the existing delete path.** One transaction, one marker, one check that every door asks, and registries of places. This is the choice.

## Decisions

### D1. The person decides, and the agent prepares

`sources.remove` takes one Source reference. It is a new operation beside `sources.erase`, which stays the service callers' own. The call changes nothing. It returns the plan and a single-use link. The plan says what goes, which shared files stay, which pages hold copied text, which pages cite the Source, and which backups hold it and until when.

The person confirms on the owner's confirmation page. That page needs a fresh sign-in and refuses a request with an `authorization` header, as it does for a kept save. The page itself shows the Source's title and the set from the store, so the person does not depend on the agent's account of it. A long list, such as the frames of a video, shows its first entries and its full count. The confirmation carries a digest of the whole set. When the set has changed since the page was shown, the commit refuses and the page shows the new set.

There is no other way to confirm. An install without an owner sign-in has no such page, so it refuses the removal and names the sign-in as what is missing. A confirmation at a terminal was considered and dropped: a command cannot tell from its own environment whether the service has a sign-in, and an agent with a shell could type the answer.

No argument of the operation confirms it, so neither a model's mistake nor text in a saved page can. The same call with the same reference reports progress at any time.

Limit: an agent that controls the person's own signed-in browser can act as the person, and code that runs under the service's own account can write the store. Nothing in the service can tell them apart.

### D2. What one Source is

A Source is its whole correction chain and every copy of those pages, also in Trash, found by reference. Other pages belong to it or hold its content. The page-fields registry says how, through a closed attribute `erase` on the field that links them:

- `with-parent`, on `part_of`, `parent_media` and `container_member`: the page goes with the page it names. This covers the further parts of a long text, each frame of a video with its own original, and each member of a container. A part is found by its path, as its readers find it.
- `with-last-owner`, on `discussion`: the comments page goes with the Source, unless another Source points to it.
- `copied-text`, on `text_from`: the recording's page holds a transcript's words. That text is cleared, and the recording stays.

The set is the closure over these links. Code branches on these three values and never on a field name. A page that quotes the Source in its own words belongs to the person. It stays as written and the reply names it.

### D3. One commit is the point of no return

The marker and the keys live in a small database of their own beside the store, listed in the sidecar registry. A return to file mode rebuilds the vault from its files and leaves this database alone, and the next migration reads it. Two files have no common commit, so the order decides:

1. **Prepare.** Write the marker with the state `prepared`, the reference, the date and the list of work, and the keys that block a return. The keys are digests: of each case-folded path, of each page's bytes, of each original that no other page uses, and of the saved address. A `prepared` marker blocks nothing.
2. **Commit.** One store commit deletes the canonical rows: the pages, the binary records, the held bodies, and the stored relationships with their history. Its audit rows carry the marker's identity in their reason. It also queues one purge intent for each deleted page, and an audited projection intent for each page that stays and had a relationship to the Source.
3. **Settle.** The marker becomes `purging`.

The audit rows decide after a stop. A `prepared` marker whose identity they hold becomes `purging`. Any other is deleted, and nothing was removed. The person's link is spent only by the commit. A return to file mode and a migration settle every `prepared` marker first.

The purge intent clears the unit anchors, the identity rows and the earlier paths, which outlive an ordinary delete by design. So the commit grows with the pages of the set and not with their units or links. It keeps the Source's sensitivity class under its retired name, without text, because pages that cite it may be protected by it. An anchor that a relationship wrote into a page that stays is that page's own text, and it stays.

A removal of many pages can hold the store longer than an ordinary write. It is a rare act that the person confirmed, so the bar for governed write holds leaves it out by name.

While a governed deletion or recovery is open on one of the paths, the confirmation refuses with that reason and the link stays usable. The recovery's own guard answers that question.

An original's bytes go only when no other binary record in the store holds the same digest. The commit reads that from the store's own table, because the derived media ledger can answer "unknown". The file is deleted later, so the work step reads the table again just before it deletes. It holds the guard that a filing of the same bytes also takes from that read until the file is gone. A person who saves the same file again in between keeps it.

**Freed space.** Backups copy free pages too, so a deleted row is not enough. Every connection that writes the store, a sidecar or a state database turns on `secure_delete`, through one shared helper, because the setting holds for one connection only. That setting does not reach a full-text index: its old segments keep the deleted words. The first removal in a vault therefore clears each database file once, which also clears what earlier edits left:

- The full-text index is rebuilt from the store into a new file and swapped in, by the rebuild that exists. The new tables have the `secure-delete` option. `VACUUM` is wrong here: it may renumber rows without an integer key, and the full-text tables point to pages by that number, so search would name the wrong pages.
- Every other database is rewritten with `VACUUM`, when each table that another one points to by row number has an integer primary key. The registries of D6 state this for each file, and the walk test checks it. A file that fails the check is rebuilt, or its place reads `unknown`.

Later removals need neither. A build of SQLite without the option optimizes the full-text tables after every removal instead. The store's own rewrite runs where the store's writer runs and holds the writer lease. Saves wait in the queue for busy stores. It needs free disk of up to twice the file's size. Without that space, the place reads `unknown` with this reason.

### D4. The work after the commit finishes by itself

Each step can repeat, and its result is written to the marker:

1. Delete the projected files and the previews. A file whose bytes are not those of the confirmed set is left alone and reported as a returned file.
2. Delete each original from the pool after the second check of D3. This needs a new removal call there, because today only cache eviction deletes a pool file.
3. Delete each replica version that no other live binding lists, in each store that can delete. Only filings of the same bytes share a stored version, so the digest check of D3 in the store's own table decides this too. The publication guard is held from that read until the version is gone, also when a store comes back later. A read that cannot answer keeps the version. First retire the Source's own replica rows and queued copies, and the damage record of the version that goes. A copy of the original that is still uploading at the commit is deleted when it ends, or listed as remaining. A check then does not take the missing version for damage and does not copy it back. The `filesystem` store gets a removal call for this. A B2 store has a key without a delete right on purpose, so its copy is a kept copy. While a store that can delete is away, the item stays on the work list and the reply says `remaining`.
4. Clear each other place that the registries of D6 name, in the way that its entry says, then check it. These are the sidecar indexes and the state files and databases.
5. Close queued, failed and kept saves, upload holds, fetch jobs and comments jobs that carry the Source, and delete their arguments. They are found by reference, by address or by digest, never by words in their text.
6. Clear the description of the Source in the activity log and the index page, and delete its held exports.
7. Clear the database files as D3 says when this is the vault's first removal, then truncate each write-ahead log. Truncation waits for readers, so it has a deadline. When the deadline passes, the item stays on the work list.

Then the marker's state becomes `removed`, and the list of work, which holds names, is deleted.

A crash before the commit leaves nothing changed. After it, the next start goes on with the work.

### D5. Nothing brings it back

Content enters a store-mode vault through five doors, and each one asks the same function about the keys, through an index:

- the store commit, for pages and for binary records, also when an outside new or renamed file is imported as a record change;
- the record of a held outside edit, which the projector and the importer write in their own transactions;
- the migration into store mode, also after a rollback;
- the pool's hydration of an original from a replica;
- the fetch of an address.

None of them looks anything up when the vault has no marker. The keys hold for a path in any letter case, as the store's paths do.

- **A file that returns** matches by bytes, or by path with the Source's own reference inside. The importer does not adopt it. The marker records that a file returned, and the person chooses to delete it or to keep it as new. Another file at the same path is an ordinary file.
- **A queued save that was accepted before the removal** is refused at replay, by the time when it was accepted.
- **A fetch or comments job that started before the removal** is refused the same way.
- **A new save after the removal** succeeds and retires the keys that it matches. The person may change their mind.

A release from before this change does not read the keys. After a downgrade, a file that returns is adopted as today. The release notes say so. Raising the store's schema version would prevent it, at the cost of blocking every downgrade.

### D6. The list of places

The reply comes from registries, not from a list in the operation. The store's table registry and the sidecar registry get one more attribute for each table. A third registry covers the files in the state directory. An entry is one of three kinds, a closed set that the registry's schema fixes:

- `clear`: how removal clears the place and how its absence is checked;
- `empty`: the place holds nothing that comes from a Source, with the reason. A vector, a face row and a preview come from a Source;
- `kept`: the place is a kept copy, which removal does not rewrite, with how the owner deletes it. Backups, replicas that cannot be deleted, and copies of the store that a migration, a layout change or a rollback left are of this kind.

The change is not finished while a place has no entry. A test walks a used vault and fails on a table or a state file that no registry names.

The places include the less obvious ones: face rows, media-job results and speech text, claims, entity evidence, read and query logs, replay receipts and held exports.

`unknown` therefore has one meaning: a check that should have worked did not.

### D7. What the reply says

Each place has one state:

| State | Meaning |
|---|---|
| `removed` | A check found nothing there. |
| `remaining` | A copy stays. The reply gives the date when it ends, or says that it has none. |
| `unknown` | The service could not check, with the reason. |

The first sentence can be repeated as it is, and it always names what is left. When nothing is left anywhere, it says that the Source is removed. When every `clear` place is proven empty and kept copies exist, it says that the Source is removed from Evermatter and that copies remain in the named places, with their dates. In every other case it says that the Source is gone from reading and search, and which places still hold it or could not be checked. A backup's date is the latest one that its keep rules allow. While a kept copy of the store lies where backups read, each new backup holds the Source again, so the reply gives no end date for backups until the owner has deleted that copy.

The name of the Source stays in the change history and in the pages that cite it. The reply says so.

A caller who is not the owner gets the ordinary not-found answer for the old reference.

### D8. Left out of the first version

- File-mode vaults and Cloud cells. Saving a recording from a link is therefore offered only where removal works: on a personal server in store mode that has an owner sign-in.
- An install without an owner sign-in.
- A delete right for B2.
- Removing names from the change history.
- Applying markers again after a backup is restored. The reply says that a restore brings the Source back until that backup ends.
- Removing many Sources at once, and pages that are not Sources.

## Risks

- **A place nobody listed.** The walk test and a byte scan of the whole state directory in the proof are the guard.
- **Larger commits.** Each door gets one indexed lookup, only in a vault that has a marker.
- **A replica store that never comes back.** The removal would stay open. The owner can give that replica up, and it then counts as a kept copy with no end date.
- **A file that points to rows by number.** A rewrite would silently break it. The registry states it and the walk test checks it, and the proof compares search results before and after.
- **The first removal is slow.** It rewrites each database file once, and saves wait while the store's own file is rewritten. The plan says so before the person confirms.
- **A replica store without delete.** The copy stays until the person deletes it there. The reply names it.
