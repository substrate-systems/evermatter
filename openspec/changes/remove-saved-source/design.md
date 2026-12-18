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
- **A hard delete on the existing delete path.** One transaction, one marker, one check at the store's only door, and one registry of places. This is the choice.

## Decisions

### D1. The person decides, and the agent prepares

`sources.erase` takes one Source reference. The first call changes nothing. It returns the plan and a single-use link. The plan says what goes, which shared files stay, which pages hold copied text, which pages cite the Source, and which backups hold it and until when.

The person confirms on the owner's confirmation page. That page needs a fresh sign-in and refuses a request with an `authorization` header, as it does for a kept save. The other way is `evermatter erase <ref>` at a terminal on the vault's host. No argument of the operation confirms it, so neither a model's mistake nor text in a saved page can.

The same call with the same reference reports progress at any time.

The decision covers the Source, not one revision of it. The commit works out the set again, and the final reply says what went.

Limit: an agent that controls the person's own signed-in browser or terminal can act as the person. Nothing in the service can tell them apart.

### D2. What one Source is

A Source is its whole correction chain and every copy of those pages, also in Trash, found by reference.

Two other pages can hold its content. The page-fields registry says how, through a closed attribute `erase` on the field:

- `with-last-owner`, on `discussion`: the comments page goes with the Source, unless another Source points to it.
- `copied-text`, on `text_from`: the recording's page holds a transcript's words. That text is cleared, and the recording stays.

Code branches on these two values and never on a field name. A page that quotes the Source in its own words belongs to the person. It stays as written and the reply names it.

### D3. One commit is the point of no return

The removal waits, with a retryable answer, while a governed deletion or recovery is open on one of its paths. Then one store commit:

- writes the marker: the reference, the date, the state `purging` and the list of work left;
- writes the keys that block a return: a salted digest of each path, of each page's bytes, of each original's bytes and of the saved address;
- deletes the page rows, the binary records, the held bodies, and the rows that outlive a page by design, which are unit anchors, relationships with their history, identities, earlier paths and retained sensitivity inputs;
- queues the removal of each projected file and writes the ordinary audit rows.

An original's bytes go only when no other binary record in the store holds the same digest. The commit reads that from the store's own table, in the same transaction, because the derived media ledger can answer "unknown".

The store's connection overwrites freed pages (`secure_delete`) for this commit and for the derived rows that follow. Backups copy free pages too, so without this a backup made after the removal could still hold the text.

### D4. The work after the commit finishes by itself

Each step can repeat, and its result is written to the marker:

1. Delete the projected files, the previews and the frames.
2. Delete the original from the pool. This needs a new removal call there, because today only cache eviction deletes a pool file.
3. Delete the replica in each store whose adapter can delete. For the others, record what remains.
4. Drop the rows in each sidecar index, then look for them.
5. Close queued saves, upload holds, fetch jobs and comments jobs that carry the Source.
6. Truncate the write-ahead log.

Then the marker's state becomes `removed`, and the list of work, which holds names, is deleted.

A crash before the commit leaves nothing changed. After it, the next start reads `purging` and goes on.

### D5. Nothing brings it back

Every write to a store-mode vault goes through one commit. That commit compares each new page, binary record and path with the keys, through an index. It does no lookup when the vault has no marker.

- **A file that returns** matches by bytes, or by path with the Source's own reference inside. The importer does not adopt it. The marker records that a file returned, and the person chooses to delete it or to keep it as new. Another file at the same path is an ordinary file.
- **A queued save that was accepted before the removal** is refused at replay, by the time when it was accepted.
- **A fetch or comments job that started before the removal** is refused the same way.
- **A new save after the removal** succeeds and retires the keys that it matches. The person may change their mind.

A service that does not know the marker must not write to the store, so the change raises the store's schema version.

### D6. The list of places

The reply comes from registries, not from a list in the operation. The store's table registry and the sidecar registry get one more attribute for each table: how removal clears it. A third registry covers the files in the state directory. A test walks a used vault and fails on a table or a state file that no registry names.

An entry without both a removal and a check for absence reads `unknown`. The first version closes the entries for pages, indexes, vectors, the pool, previews, queued saves, jobs and speech text. Entries that are still `unknown` at release are listed in the operation's reference page.

### D7. What the reply says

Each place has one state:

| State | Meaning |
|---|---|
| `removed` | A check found nothing there. |
| `remaining` | A copy stays. The reply gives the date when it ends, or says that it has none. |
| `unknown` | The service could not check, with the reason. |

The first sentence can be repeated as it is. It says "removed" only when every place in the service is `removed`. Otherwise it says that the Source is gone from reading and search, and how many places still hold a copy or could not be checked. Backups and a replica store that cannot delete are always listed, also after a full removal.

The name of the Source stays in the change history and in the pages that cite it. The reply says so.

A caller who is not the owner gets the ordinary not-found answer for the old reference.

### D8. Left out of the first version

- File-mode vaults and Cloud cells.
- Removing names from the change history.
- Applying markers again after a backup is restored. The reply says that a restore brings the Source back until that backup ends.
- Removing many Sources at once, and pages that are not Sources.

## Risks

- **A place nobody listed.** The walk test and a byte scan of the whole state directory in the proof are the guard.
- **Larger commits.** Each commit gets one indexed lookup, only in a vault that has a marker.
- **A replica store without delete.** The copy stays until the person deletes it there. The reply names it.
