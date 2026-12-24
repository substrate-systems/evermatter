# Design: scale agent-led imports

## Context

The import routes are `exomem cloud import` (encrypted archive, a cell Job unpacks it into `_Imports/<import_id>/`) and local `exomem import` (a resumable copy into the same layout). Both end at `adoption_studio`, which files each item as a Source and keeps the staged copy until a discard. Peak disk use is therefore the staged copy plus the filed copy. On a Cloud cell the volume must hold both. The adoption inventory caps at `MAX_CANDIDATES_DEFAULT` (5,000) because a call rewrites the whole run object (`AdoptionRunStore.save`). The eligibility ceiling is `client_artifacts.fetch_budget().max_file_bytes`, which on a Cloud cell is the gateway's client-pull cap of 100 MiB, even for a file that is already on the cell.

## Goals

- Filing a staged import needs about one copy of the data plus one chunk and one large file, not two copies.
- A run can cover any number of candidates.
- A staged file over 100 MiB adopts on Cloud as it does locally, with bounded memory.
- An agent can lead the whole flow from tool text alone.

## Non-goals

- Imports larger than the volume: `add-cloud-media-store` task 5.4.
- The Substrate admission factor: `publish-cloud-import-limits` follow-up.
- Changing what a Source or artifact contains.

## Decisions

The independent critique of the first draft found no route to byte loss: every consume follows a hash match against the Knowledge Base copy. It found four wrong results, in crash bookkeeping, local resume, page identity and link resolution. These decisions settle them.

### D1. Only artifacts in a recorded stage, and only listed files, are consumable

`apply` consumes artifact items. `finish` consumes filed text items. Both consume only from a recorded stage, and only after the Knowledge Base copy is verified.

A text item is not consumed in `apply`, because its note may still be owed. `finish` runs after the notes, so it removes a text copy only for an item whose outcome is `applied` or `already-applied`. The Source page holds the text between its fences. Before `finish` removes the copy, it reads that text with `adopt.text_source_body`, the inverse of the page format that `render_text_source` writes, and compares its bytes and SHA-256 with the plan. The Source page as a whole is not byte-stable, because a later note appends `ingested_into`. Only the fenced text is checked. A page that does not parse, or a text that differs, keeps the copy.

The file watcher no longer matters: the vault scans skip `_Imports/<import_id>/` (task 3.5), so a removal publishes nothing. A text file over `INLINE_TEXT_MAX_BYTES` already imports as an artifact.

`finish` stops starting removals when the call budget runs low. The copies that remain stay in the residual as `unchecked`, not yet verified against their Source pages, and count as unfiled. A finished run takes no second `finish`, so the person reviews them. A copy that stays because its staged file changed after the plan is `copy_changed`. A page of a paged collection removes only its own filed text.

`finish` never offers the discard as a plain next action. It does not verify every filed copy that remains: an artifact copy is checked at `apply`, and a text copy of a run with `consume=false` is not checked at all. A staged copy may therefore be the only good one, so every file left gets the review and a discard that needs the person's agreement.

A stage is recorded when its own manifest lists each staged file with its path, size and SHA-256:

- **Cloud:** the import Job adds a member manifest to its vault-state receipt `cloud-imports/<import_id>.json` for an `adopt` import.
- **Local:** `exomem import` writes a stage record `local-imports/<import_id>.json` in the vault's state folder when the import finishes, from its journal. An open import is not recorded, so a rerun never has to recopy a consumed file. When the vault's state placement is not settled, the importer writes no record and reports that adoption keeps the staged copy.

At removal time, the staged file's stage-relative path, size and SHA-256 must match a manifest entry. A file that a person or a sync tool adds to a stage later is never consumed. A stage under `_Imports/` without a manifest, a restored stage (a restore moves the state folder aside), a moved vault, and discard all leave nothing consumable. A run started with `consume=false` never consumes.

### D2. Order, verification and recovery

After the chunk's batch commits, adoption removes an artifact item's staged copy when all of these hold:

- the outcome is `applied` or `already-applied`;
- the durable artifact matches the planned `original_sha256`, from the batch's write-time hash for a fresh write and a streamed read-back for an already-applied item;
- the D1 manifest proof holds.

The removal uses `held_fs.unlink` with an identity check under the held handle.

The committed Source is the recovery record, not a flag in the run object. When an artifact item's staged copy is missing in a recorded stage, `_read_original`'s caller resolves it through the import index (`_earlier_with_same_bytes`, matching collection, `collection_path` and `original_sha256`) before it reports a failure. This covers every path:

- a stop after commit and before the run object is saved;
- the settled and dedupe paths;
- a batch that raised after it landed;
- `retry_failed`;
- a concurrent run on the same stage.

Repeat-call re-verification and `probe_staleness` skip items whose staged copy is gone and whose Source verifies. A failed removal leaves the item applied and not consumed, never failed. The run reports a `consumed` count separately from `verified_unchanged`. `finish` removes empty stage folders and reports the residual with counts and bytes, and the discard route. The residual separates `unfiled` (failed, unselected, ineligible, over the ceiling, pending, outside the run, a filed text whose Source page no longer holds its text, a filed text whose staged copy changed after the plan, and a filed text not yet verified against its Source page) from the filed copies that remain, and a `summary` sentence names the groups that need review. The review and a discard that needs the person's agreement are offered while any file remains.

### D3. Free space is checked per chunk

Before each chunk, `apply` compares the chunk's bytes plus the reserve against free space. When they do not fit, it stops with a resumable `INSUFFICIENT_SPACE` that gives the measured bytes. The reserve must cover derived state: the index, embeddings, the graph and media sidecars.

### D4. The inventory pages with one collection identity

`start(after=<cursor>)` records rows strictly after the cursor in the scan's deterministic order, up to `max_candidates`, and returns `next_after` while rows remain. The cursor is an opaque token that carries the collection root and label pinned by the first page, so consuming or removing an empty folder cannot change them. Every page is its own run under that identity, so the import index dedupes across pages. Pages order artifacts before text, so a note's embeds resolve against earlier imports.

Link resolution on a paged collection uses the full stat-only walk that `build_inventory` already performs before truncating:

- a link resolves by exact path, or by a bare name that is unique across the whole walk;
- a match by alias only stays unresolved, because later pages' aliases are unknown.

`plan` refuses a page while an earlier page of the same collection still has unapplied plan items, so destinations cannot collide. The cap stays, because it bounds the run object that each call rewrites (D9).

### D5. Large staged artifacts get their own ceiling and one streamed pass

A new `adoption_ceiling()` sets the staged-file ceiling on every runtime. `fetch_budget()` stays the client-pull cap, because `server_transfer` and `upload_handoff` use it.

An artifact is copied in a single streamed pass that hashes while it copies and rolls back on a mismatch. This replaces the separate pre-hash, copy and post-hash passes, so a large file costs one read and one write. The ceiling defaults to what fits one call's time budget on a Cloud volume. A larger file stays in the residual with a code that names it. Background apply for files above one call is a follow-up.

### D6. The agent leads from tool text

The `observe_transfer` description, its `import_handoff` routes and the `adoption_studio` next actions name the whole flow: import, wait for `done`, page through `start` while `next_after` is set, `select`, `plan`, `apply`, `finish`, review the residual, then discard. The skill scaffold gains a generic import reference. A client without a shell is routed to Home. The default (compact) `import_memory` reply carries `apply_stop`, `next_after`, `next_actions` and `finish.residual`, so the stop, the next page and the residual need no `full` reply.

### D7. Proof runs where admission does not double the volume

Substrate admission still multiplies declared bytes by two. On attachable storage, a cell grows its volume or refuses the import. A local-storage cell publishes no limits and keeps legacy admission without growth. The rehearsal therefore proves one-copy filing on a local-storage cell with a fixed volume below twice the data. Making the factor depend on the import kind remains the `publish-cloud-import-limits` follow-up, and attachable cells near the cap need it.

### D8. An apply call lends its boundary to a waiting derived proof

An apply call holds the vault boundary for its whole leaf, which can take most of a request budget. A derived proof that waits that long gives up, and the drain backs off. So the call lends the boundary between two committed chunks. Only a hold that opts in can borrow: the derived receipt proof and the component completion, which are brief and write no canonical content. The lender keeps the cross-process lock, so another process still waits.

A loan first hands off custody of the call's batches, then advances the commit generation, as a release would. The handoff re-proves every batch of the call that shares a path with a new one, so the call prices it at the measured time per proved batch times all of its batches. It lends only when that handoff ends before the earliest borrower gives up, the borrower could not wait for the next chunk, and the handoff fits in the time left for the next chunk. No offer outlives that time. A call in a new process lends only after a first handoff has been measured.

### D9. Filing writes the run object and the bookkeeping once per call

A chunk's fixed cost decided how fast a large import filed. Each chunk of 25 items paid for the run object written twice, the live log read and rewritten, the Sources index and top index rewritten, and two canonical commits. So a call now pays those costs once:

- **Run object.** A call writes `run.json` whole at most once. Each chunk commits its outcomes as `journal.json` beside it, in the same batch as its pages. The journal holds every change since the last full save and names that save's generation, and `load` folds it in. A crash leaves either the older journal or the newer one, and the import index or the `import_chunk` token resolves a committed chunk as before (D2).
- **Bookkeeping.** The run carries the applied items that no Sources index or log has recorded. The call's first chunk batch records the items of earlier calls, and the batch that completes the page records the rest. An `apply` that ends with the page no longer `applying` records what is still owed, so a page whose last chunk files nothing (only duplicates or failures) leaves nothing owed. `finish` and `cancel` record what is still owed too. An `apply` or a `cancel` whose recording fails warns in its reply and keeps the items owed, so the filing it already did is not lost to an error; `finish` or the next `apply` records them. Each recording is one log entry that counts its items and does not list them, with one provenance token and a `files` count. Before a batch records carried items, the run saves an intent with that token and the Source path of each item it carries, so a stop between the intent and the commit never records them twice, and settling the intent drops exactly those items, even when another apply owed more since. A log that cannot be read leaves the intent and the items in place and stops the call with `IMPORT_RECOVERY_UNRESOLVED`, because recording again could log the items twice.
- **Pacing.** The chunk cap rises from 25 to 250 items; the pacer's fixed-plus-rate fit sizes a chunk, and the newest eight timed item chunks carry across calls for 300 s, so a call does not start with probe chunks. The byte and media rates do not carry: they are the dearest seen, so carrying one would price every later call at one slow or failed request.
- **Pages.** `plan` shares one read connection per lexical store for a page and gives it up while a whole-catalogue rebuild runs, because a rebuild publishes only when no other connection holds the sidecar's WAL. A later page's `start` carries the first page's scan summary instead of reading every staged note again.

The Sources index and the log therefore lag the Sources by up to one call while a page files. A run that stops being called mid-page keeps its last call's items unrecorded until a later `apply`, `finish` or `cancel`; a page whose `apply` ended has none owed.

### D10. The rehearsal proves that filed words are found, not that the queues are empty

The rehearsal required empty index queues one hour after each folder. That rule says nothing about a person who searches meanwhile, and a queue length counts work that arrived as well as work that is left: the semantic queue fills only as the derived worker reaches a page. So the run now measures what the person gets.

**Order.** File the first folder, then the second, then observe the cell for two hours. The two hours replace the two one-hour waits. Hosted runners differ much in speed, so the job may use the longest time that GitHub allows, and its deadline leaves more than three hours for all that comes before the observation. An observation that the deadline still cuts short ends with one more reading: the run fails, and its report keeps what it read. Each folder has a **settle point**, 300 seconds after its last `file` call ended. At that point every text page of the folder was filed at least 300 seconds ago. The run waits for it before the discard, because the discard and the next upload stop the cell on purpose.

**Pass rule.** All of these hold:

1. **Census.** The run takes a reading every ten minutes, also while it files, and one at each folder's settle point. In every reading, each text page that was filed more than 300 seconds before the reading began has a row in the word index with the exact hash of the page. Search does not hide it: it has no active custody, or the release rule of `keep-recall-available-during-pending-recovery` releases it. A page counts as filed at the end of the `file` call after which the run object lists it, the same clock as for the samples. A page that is not in order, or that cannot be read, is looked at once more at the end of the same reading. If it is still not in order or still unreadable, it counts as late.
2. **Words, end to end.** 50 text files are sampled by the fixture's seed, spread over all pages of both folders. The fixture writes one word into each that no other file holds. A file's clock starts at the end of the `file` call after which the run object lists it as filed. A search for its word returns its Source page within 300 seconds.
3. **Recall of the marked file.** The existing `recall` criterion stays, after the settle point: a search for the marked file's own phrase returns its Source page. The run then opens that hit by its path, because a hit that still waits can have no `ref`.
4. **No restart.** The cell's container has restart count 0 in each pod that served, and no termination reason. The pods that an upload or a discard replaces on purpose are listed apart.
5. **Meaning.** The run reports how far meaning search has come, and fails only when it made no progress at all: the number of eligible pages that it does not cover is not lower after the second hour than at the settle point of the last folder, and not 0. When that settle point has no reading, the reading after the first hour takes its place. The counts are net: a page that is added or rewritten between the readings and is not covered yet counts against the progress. Slow progress passes, because the agreed goal is words within minutes and meaning over hours. A page is covered when its vectors are current and it has no active custody, because search hides the vectors of a waiting page. The clock starts at the last `file` call. The report states the projected finish: the pages left after the second hour, divided by the pages gained in it.

The census prevents a release in which 50 samples are found while other pages are not. It can judge every page, because it compares stored hashes with the file and runs no search. A reading at the settle points alone would miss a page that stayed late for an hour of filing and then caught up, so every reading applies the 300 seconds. The second look keeps a file that changes during the reading from failing a run of several hours; the report counts the pages that needed it. The samples prove the same promise through the tool that an agent uses.

A reading that could not be taken is `null` in the report and passes nothing. At a settle point it fails the census. Between the settle points the next reading judges the same pages again, and the report lists the gap, because an upload and a discard stop the cell on purpose.

**When a rule fails.** The report says of each late page whether it was hidden or had no exact row. A hidden page with an exact row is a defect of the release. A page without its row starts the postponed repair of the catch-up. No progress at all in rule 5 starts the postponed "one check for each batch". Both are in "Later parts" of `keep-recall-available-during-pending-recovery`, and either one is then built before the release. If a rule fires wrongly, the cost is one more hosted run and the time to read its report; the maintainer pays it.

The existing criteria for the stage proof, the Source hashes, the residual, free space and the compact reply stay. The criterion `index_drained` goes, and `index_queues` stays in the report.

**Evidence, recorded and not judged.** Each reading has a time:

- hidden pages: the waiting pages, how many of them search releases, and how many have no exact row yet. A late sample gets the same state, so the report says whether it was hidden or not indexed;
- the stored checkpoint of the word index: the longest time that it stayed the same while files were filed and readiness reported a lag. An old checkpoint does not mean that a row is missing, so it decides nothing;
- the kind, cause, refusal and result of each repair pass from the cell's log;
- memory by kind from `memory.stat`: `anon`, `file`, `kernel`, `slab`, `sock` and `shmem`, with the current value, the peak and the limit;
- the runner's kernel log, on a pass too.

**How the state is read.** One script runs in the cell's pod. It takes the custody footprint and the after hash of each path's newest active save from `derived_receipts.snapshot_pending_visibility`, the stored hashes from `lexstore.page_content_hashes`, and the vectors' modification times from the serving and the building sidecar (`recall_migration.disk_status` names both). It reads the rows before the files, so a row that arrives between the two cannot make a late page look exact. It returns each page that is not in order with the reason, and the runner compares the page's filing time with the start of the reading. The compact reply of `file` carries counts and no paths, so the runner reads the run object in the pod after each `file` call to learn which pages that call filed. It tries that read four times. If all four fail, the read after the next call lists the pages, but with a later clock, so a lost read fails the census. The state script loads no model and writes nothing. In each reading it reads and hashes the file of every filed page and of every waiting page, and it walks the eligible pages. So it runs only at each settle point and every ten minutes. The search for a sample uses the MCP client, as an agent does, with at most one search in flight.

**One dispatch.** `gh workflow run cloud-rehearsal.yml --ref <branch> -f mode=large-import` starts one job on one hosted runner. That job builds the image of the branch, generates 21,000 files and runs both folders. The file count is already the default. A smoke run observes two times ten minutes and never gives `pass`.

**Files.** `large_import.py` (order, samples, observation, verdict, samples of memory), `large_import_fixture.py` (sample words), `summarize.py`, `README.md` and `tests/test_large_import*.py` in `infra/cloud-rehearsal`; in `cloud-rehearsal.yml` only the mode's description and comments.

**Alternatives.** Two hours after each folder: it does not fit one hosted job. Two jobs, one for each folder: the second would not meet the state that the first left. Queue length as the measure of meaning: it can grow while coverage improves. The census alone: it would pass if search hid a page for a reason that the census does not know. The samples alone: most pages would go unchecked. A limit on the age of the stored checkpoint: rows arrive while it stands still, so the rule would fail runs in which every page is found.

## Risks

- **The word index can be late by itself.** Filing writes the row of each page itself, also during a whole-catalogue pass, and a worker pass retries a row that filing could not write. If a row is late in any reading all the same, the census fails although search hides nothing. The state of each late page says which of the two it was.
- **The probe adds load.** One search at a time, and one state reading in ten minutes, on a cell that is busy anyway.
- **A wrong consume deletes the only staged copy.** D1 and D2 restrict it to manifest-listed artifacts in a recorded stage, verified against the Knowledge Base copy. The person's own folder or device keeps the original bytes in every route, because both importers copy.
- **A loan stalls the call.** A borrower keeps the boundary for as long as its work takes. D8 admits only brief derived holds, and the call stops offering when its room ends.
- **Links across pages.** D4 leaves alias-only matches on a paged collection unresolved rather than guessed.
