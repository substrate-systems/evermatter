## Context

The code facts below are read on `origin/main` at d65ba407ad.

**Recall room.** The skills catalogue has its own bound and does not charge `budget.used_chars` (`context_views.py:1532-1534`, `:1675-1695`; `skills_context.py:198-201`). The map, the turn slice and task context spend the room (`context_views.py:1627-1636`). So do the reserved carriers: the next action (`read_next_action.MAX_CHARS`, 240), the later-turns move, the agenda (up to a quarter, `agenda.py:41`, `:542`) and the capture policy when it is owed (`capture_carrier.py:93-97`). `records_digest.for_packet` runs last among them (`commands.py:7946`), after `subject_records`, upkeep and the sensed model, and its room is what is left (`records_digest.py:501-519`).

**Strong routes.** The records block ranks routes in `_ROUTES` and treats the first four as strong: exact title or alias, claims match, resolved anchor and method fit (`records_digest.py:58-60`). `for_packet` accepts `linked` pairs and treats every link as weak (`records_digest.py:173-179`). The wrapper passes no `linked` today (`commands.py:7946`).

**Next action.** `read_next_action.attach` runs at `commands.py:7905`, before the records block exists. `state()` (`read_next_action.py:226-266`) never sees a records cut, so `skill_check` wins on the catalogue's turn.

**Row age.** Rows that the block serves in last-change order carry `changed`, the commit time of the row's last write (`records_rows.py:247-257`, `records_digest.py:456-457`). No other served row carries it, and `query_records` rows do not. `items.updated_txn` is the stored last-revision column. Only record writes set it (`collection_store/writer.py:3024-3036`), apart from the legacy import's initial copy (`legacy_import.py:681-692`).

**A renewal field typed `date` gets the note.** A collection that types its renewal field as `date` gets the date-passed note; one that stores the date as text does not.

**The agenda never shows a passed Records date.** `agenda.py` lists Records rows for today and the next seven days only (`_RECORDS_PART`, `agenda.py:149`). Records rows never count as overdue there. A passed renewal date can surface only through a note on the row itself.

**Two constraints.**

1. Room in recall alone does not deliver the keyed rows a question needs: a reserve shows the newest few display rows, with no stable row refs.
2. A next step written as prose in a refusal or a limit line is easy for an agent to skip; a structured field that carries the full call is not.

## Goals / Non-Goals

**Goals.**

- A strongly reached collection stays visible in recall, with its currency and honest truncation.
- The agent gets a structured next step that holds the full query whenever rows were cut.
- Every served row says when it last changed, and a date that passed since then is stated as fact.

**Non-Goals.**

- Widening which turns reach a collection. This change claims no reach gain.
- A server-side extraction model, a hook that forces capture, or any word list that decides meaning. The connected agent stays the only semantic author.
- Edits to `agenda.py`, the agenda contract or the `dated` declaration.
- A collection-store migration.
- System-side surfacing of a newer note that the agent never sees. That cause is proposed separately (`bring-newer-notes-to-records-rows`).
- An identity check on inserts: it does nothing without a declaration, and the cross-vault likely-same pass belongs to the vault-merge programme.

## Decisions

### 1. The block keeps the collection visible; the query call gives the answer

Constraint 1 means that recall room does not deliver the keyed rows a question needs. The block's job is narrower: keep the collection and its currency visible on a strong route, and say what was left out. Each served row carries its row id, the id that `query_records` returns and `edit_record` accepts. An entry that shows fewer rows than exist says so in its lead, for example "showing 5 of 9; the call lists them all, a page at a time". The complete answer comes from the `query_records` call that `next_action` names (decision 3).

### 2. A strong reach gives the block its own bound

When the turn strongly reaches at least one collection, the `records` block is bounded by `records_max_chars` (2,000 characters, the block's existing budget) and charged outside `used_chars`, as the skills catalogue is. The bound counts charged characters, as `used_chars` does. Serialized bytes are measured apart. A block with weak routes only stays inside `max_chars`, as today. No lane gives up room, so no page lead can be lost by construction, and the block's charging order does not change.

The trade-off: on a strong route, `records_max_chars` becomes extra size beyond `max_chars` rather than a share of it. Charged characters grow by at most that bound, and serialized bytes grow beyond it. The skills catalogue already sets this precedent. Task 4.6 measures charged characters and serialized packet bytes before and after, and task 4.5 confirms on the recall owner's 40 control queries that no page lead moves.

The strong routes are the shipped set in `records_digest.py:58-60`, unchanged: exact title or alias, claims match, resolved anchor and method fit. This change adds one: a link to the collection from the page of an Entity that the turn resolves, from the recall-accuracy owner's ruling of 2026-12-01. The wrapper passes `linked` into `for_packet`. A link from any other served lead stays weak.

### 3. The next step is a structured field with the full call

Constraint 2 applies here. The pointer is therefore `next_action`, with the call filled in.

- `records_digest.for_packet` returns each strong reach whose entry carries no rows, or fewer rows than exist: `no_room`, `header` for a skip or a size limit, `unavailable` or a truncated entry.
- While the packet holds a strong Records reach, `read_next_action.attach` holds its full `MAX_CHARS`. `read_next_action.settle_records`, called right after the digest, swaps in the records move when it ranks higher, charges its real length and releases the rest. One module keeps owning the next-action budget.
- The new state is `records_query`. It ranks below `index_warming`, `ambiguous`, `method_reset`, `task_refresh`, `refresh_cut` and `review_due`, and above `method_selected` and `skill_check`. The relative order of the states above it does not change.
- `tool` and `args` hold the surface's spelling of the Records query, with the collection and, when the read reached the rows, `select` (the read's scalar columns in schema order), and `order_by`. They name no page size, because one the size of the block returns only the rows the caller was already shown. `say` is at most 240 characters and tells the agent to run the call before it says what the collection records.
- A surface that cannot call the Records query gets no records move.
- The trade-off: on a turn where `next_action` points at the rows, the skills list is still in that packet, and the catalogue pointer is not owed later. The catalogue is sent once per conversation (`skills_context.py:5`), so a later turn cannot be pointed at it without serving it again.

### 4. Every served row carries `changed`

`changed` is the one name for a row's last change, as rows in last-change order already carry it. No second name is added.

- **Store collections.** One statement per served collection or `query_records` page reads `items` by `(collection_id, item_key)`, then `txns` by `updated_txn`. Each lookup uses a primary key or a unique index. The row carries `changed` and no stated effective time. Every row page of the queried collection carries ages, whichever path builds it: the flat query, a typed page, and the row pages of a query or a filtered total that follows a reference. A related row that a reference brings in carries none.
- **Planning collections** share the query engine and carry no ages. The agenda reads their dates.
- **Legacy rows.** A row whose `updated_txn` equals the collection's legacy import checkpoint carries that checkpoint as `changed` with `changed_basis: "at_or_before"`. The checkpoint bounds the row's last change from above and is not the row's own time.
- **File collections** report the age as unknown, never a file modification time.
- **A caller whose field plan withholds any field** gets no `changed`, because a write to the withheld field would move it. The reply says ages are shown to readers of whole rows.

### 5. The date-passed note reads types and times only

A new module, `record_currency`, holds one pure function over a row's values, the field types, the owner's local day (`time_zone_setting`, as the agenda reads it) and the row's `changed`. It needs no declaration.

- It reads the owner's today from the real clock, as the rest of the read does. The proof seeds a passed date on the harness side (task 4.1), so no product setting changes.
- It fires for each readable field typed `date` whose value is later than the row's last change and earlier than the owner's today.
- It states: "<field> <value> has passed since this row last changed (<last change>)".
- A records-block entry sentence names at most the three most recently changed rows whose note fires, plus a count of the rest.
- The note is a fact about the row, not a task. No write is needed to clear it.
- A value that was already past when the row was written never fires. The note never reads a field name or a word, and never infers a renewal, an ending or an overdue state.
- For a legacy row, a checkpoint earlier than the value proves that the row did not change since the date, so the note says it plainly. Where the checkpoint is not earlier than the value, the note says the row's last change is at or before the checkpoint and does not say whether the date passed since.
- A collection that declares `dated` keeps the agenda as it is. This change adds nothing that reads `dated`. `agenda.py` is neither edited nor imported.

### 6. Overlapping changes are reconciled at archive time

- `serve-records-in-recall` added the records block, and its requirements are not canonical yet. This change adds its requirements beside them and does not modify them. Its tasks 2.3 and 2.4 move here, and its archive is a delivery task of this change.
- `keep-found-context-under-budget` also modifies the vault-skills requirement "The catalogue's turn points the agent at it", for `task_refresh`. This change writes its delta against the current canonical text. The change that archives second carries the other's wording.

### 7. The agent writes a correction back to the row

When a note that the agent already read, or the person, shows that a Records row is out of date, the agent fixes the row. One clause says so: fix it with `edit_record` under `proactive_capture`, citing the source in `why`, and do not search for such a note. Naming the setting keeps the clause an offer for a person who chose `advisory`. Without the last part, an agent that already held every row read page after page for a newer note. The agent judges what is out of date; no word list or detector decides it.

The clause rides in the bootstrap core after the correction rule and in the activation block's `rules`, not `say`, so a hook installed before `rules` existed still renders `say` within 1,600 characters.

- Proof owed: the paid `fix` admissions in task 4.8 must prove the clause on real models; until they do, it is unproven. A base-to-branch `fix` proves that the branch fixes `two-corrections-in-one-note` and `correction-in-a-crowded-vault`. It does not prove that the clause alone did, because the branch also carries the row block and row ages.
- Cost: the clause adds 160 bytes. The bootstrap core ceiling grows by exactly that amount. Every other capture rule keeps its wording.

### 8. Vocabulary

The new closed tokens are protocol values that this change defines: the `records_query` state and `changed_basis`. The date-passed note reads field types, never field names. C4 (vocabulary fixed in code) is absent from the design.

## Risks / Trade-offs

- **Visible rows may still not answer the question.** A reserve alone does not make an agent use the rows it needs. The block is shaped as visibility with honest truncation, and the replays must show the agent runs the named call. Pass^3 on the replays gates release, not the reach benchmark.
- **Agents may ignore the next step.** Prose that names a next step is easy for an agent to skip. The structured field with the full call is this change's answer, and the red-then-green replays must show that it moves agents. If it does not, the change does not ship as a fix. The passed-renewal case may instead be admitted as a regression when base already passes it; the change then claims no gain from the note.
- **Packets grow on strong routes.** A strong route adds at most `records_max_chars` charged characters beyond `max_chars`, and more serialized bytes than that. Task 4.6 measures charged characters and serialized packet bytes per turn before and after.
- **A held-back link costs the age of rows with no link too.** A held-back link reads like one never saved, so a caller from whom egress can hold back a link gets `changed: "withheld"` on every row that does not show a single link value in each field that can hold a link. The records block shows no link, so it withholds ages from such a caller for a collection with a link field.
- **Old debt: write order leaks to field-limited readers.** The block's last-change order already shows the order of writes to a reader whose field plan withholds fields. Withholding `changed` does not hide that order. This change does not fix it.

## Migration Plan

No stored data changes. The collection store and the due-state projection keep their versions. Undo is a revert.
