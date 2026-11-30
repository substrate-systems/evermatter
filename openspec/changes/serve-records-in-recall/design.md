# Design

## Context

Recall builds a maps packet by default (`working_set_runtime.py:90-101`). The turn slice compiles leads only (`commands.py:7958`), and keeps anchors, ambiguity and related leads (`context_views.py:1756-1808`). The only row reader, `working_set_state._from_records`, returns one field of the newest row (`working_set_state.py:493-570`). It returns nothing for a store-held collection, because a recall request binds no collection writer (`working_set_state.py:401-417`).

A collection anchor's signature holds its title, field names and claim values. The manifest body is passed as empty (`working_set_index.py:1702-1726`). The index embeds anchor signatures and scores them against a calibrated chance band (`working_set_index.py:2529`, `ranking_config.py:93-100`). A collection matched only by that band resolves as partial, but the packet never lists a partial reached only by the band or by retrieval (`working_set_resolve.py:2524-2586`, `working_set.py:985-1000`).

`subject_records` already serves newest rows for a subject after the guard (`subject_records.py:117-218`, attached at `commands.py:7587`). It reads them through `query_engine.runtime.read_session` (`query_engine/runtime.py:703-745`). That session opens a read-only snapshot on the request thread under `OperationAuthorization(mutation=False)`. It admits each collection through `admit_lookup` and the caller's field plan, charges row visits, and stops a statement at its deadline through SQLite's progress handler.

The Records load target covers collections of up to 100,000 rows, with filtered queries at p95 300 ms for 5,000 rows and 1 s for 100,000 (`openspec/specs/records/spec.md`). Warm recall has a p95 budget of 1,000 ms (`openspec/specs/conversation-aware-activation/spec.md`).

No row of the primary-source roster covers this storage-read question. The design reuses the read path that `subject_records` already proves.

## Decisions

1. **One block, after the guard.** A new module, `records_digest`, builds the `records` block from the guarded packet. It attaches it after `subject_records` and after the reserved `next_action`, so the block can never crowd out the agent's next move. The block counts inside `max_chars` as `subject_records` does, and `records_max_chars` caps it within that. It depends only on the turn, so it takes no continuity generation, and held methods and `methods.reset` do not touch it. The hook renderer (`_hooks/exomem_retrieve_nudge.py`) renders it as a named block, ranked after `subject_records`, so hook clients see it. When its room runs out, the hook cuts whole entries and counts what it dropped.
2. **Rows only for strong reach.** A collection gets rows through exactly four routes: a resolved collection anchor, a claims route, an exact alias, or a task-context collection method. Every other route gets a header and the pointer, with no rows. That includes a lexical partial, an ambiguous, carried or named match, a related lead and a skills-block turn item. A band-only match never reaches the packet, so this change serves nothing for it; the later reach change decides whether it gets a header. Every entry states its `reached_by`. At most `records_max_collections` entries carry rows; the rest are listed by title and pointer.
3. **Reach widening is a separate change.** This change does not alter the anchor signature or add new reach routes. A collection may declare no summary, topics or field descriptions, and enriching the declared description cannot reach such a collection. Evidence about which reach signal works comes first, and then its own change follows. Link-target reach arrives when collection links resolve, as another owner's change.
4. **Fields that cannot miss the state.** The order field is the first that exists of: `subject.order`; the leading date or datetime field of a declared index; the only date or datetime field; otherwise, for a store collection, the store's last-write order (`updated_txn`). A dateless file collection gets a header and the pointer. Under last-write order each row shows its last write time (`txns.committed_at`) as its date, and the lead sentence says "by last change". Each row shows its natural key and then the declared non-link scalar fields in schema order. When the key holds a link field or a withheld component, the row shows its record ref in place of the key, but only under the hashed key scheme. When the field plan withholds the item key, or the key holds a link component under an ordered scheme, the ref would spell the key, so the entry gets a header and the pointer, as `subject_records` does. Link fields are left out in this change, so recall needs no link projection. When fields would be cut, the entry shows fewer rows before it cuts fields, and it says how many fields and rows were left out. Every choice is made over the caller's field plan, so a withheld field is never shown or used to order. The convention lists `_STATE_FIELDS` and `_DATE_FIELDS` in `working_set_state.py` are not reused; they are old debt.
5. **One snapshot per turn, shared, leaving a slot free.** The block shares one `read_session` snapshot with `subject_records` for every store collection in the turn. Recall takes a reader slot only while at least one other slot stays free for the agent's own `query_records`. It checks and takes the slot in one step under the readers guard. Otherwise it reports `unavailable` with the pointer. Because the snapshot is shared, `subject_records` follows the same slot rule and wall-clock bound and can report unavailable too. The read runs under the request's declared purpose scope. A new wall-clock deadline of the smaller of `records_deadline_ms` and the budget left before the guard reserve bounds both opening the reader and reading. The existing CPU-time `Deadline` is not reused for it. When the recall budget is already spent, the block reports `skipped`.
6. **No unbounded reads.** Before reading, the block checks whether the order field leads a declared index or the collection is small enough to scan within the deadline. For a collection whose rows are released one by one, only the index rule decides, and the header's reason never mentions size, so it cannot hint at withheld rows. Otherwise it serves the header and the pointer, and keeps that decision for the collection's current version and release mode. A file collection larger than the scan bound gets a header and the pointer only.
7. **Release like `subject_records`.** Rows pass the same row admission and release checks as `subject_records` rows (`reference_resolution.row_filter`/`rows_released`), and the terminal egress postfilter covers the block. A row or field the caller may not read is never counted, shown, used to order, or hinted at.
8. **Honest states.** The block state is `ready`, `partial`, `unavailable` or `skipped`. Each entry is one of these:
   - `ready`;
   - `partial`, when the deadline cut the read;
   - `header`, when reach was weak or the read would be unbounded;
   - `unavailable`, when busy, unreadable or out of time, with a reason that names the next call;
   - `omitted`, when beyond the cap;
   - `no_room`, when the reply's character budget had no room left, with a count of entries not shown.

   When room is short, the block degrades in order: rows, then headers, then the counted `no_room`.

   `total` is exact only when every row is released alike, and otherwise `null`, never 0. `truncated` is true whenever the total is unknown or larger than the rows shown. Each entry leads with one sentence that the agent can repeat, for example: "Newest 5 of 37 rows of Garden Log, by date, read at 12:40; the rest: <call>." The call is spelled for the caller's surface through `capabilities.active_call_text`. For a declared order, it names the same order, so its first page repeats the rows shown. For last-write order, `query_records` has no equivalent sort, and the lead sentence says that the call's order differs.
9. **One state per collection.** When `subject_records` already serves a collection this turn, the block shows only that entry's header. The slice item keeps its one-field state line. For a file collection, that line comes from the old convention fields and can name a different row than the block's declared order. The block's lead sentence names its order, so the agent can tell them apart, and the convention fields stay recorded as old debt.
10. **Budgets and timing in the registries.** `records_max_chars` (2,000), `records_max_collections` (3), `records_rows` (5, at most 10), `records_deadline_ms` (400) and the scan bound live in the activation conventions registry. A registered `working_set.records` timing span measures the block in production. Values are cut with the link-safe `bounded_statement`.

## Release and undo

Ordinary release ships it. Replies gain a block that older clients ignore. Undo is a revert. Setting `records_max_collections` to 0 in the registry turns the block off without a release. Row values reach the reply after the guard, so the review applies the risk lens with two passes.

## Proof

- On generated vaults, a turn that names a collection, or routes to it through its claims, serves its newest rows with keys, scalar fields, dates, `read_at` and the pointer. One collection's fields are all plain strings and it declares no dates, so rows order by last write.
- A collection reached only through a weak route gets the header and pointer, not rows. A collection matched only by the similarity band gets no entry.
- Hook clients render the block.
- For a declared order, the block's rows equal the first page of the call it names.
- When only one reader slot is free, the block reports unavailable, and the agent's `query_records` still runs.
- A store-held collection serves rows in a recall request.
- A withheld row or field is never served, counted or used to order.
- Busy, deadline and spent-budget cases report their states, with no partial read shown as whole.
- A statement-count test at one and three collections.
- Before and after on the Records benchmark fixture at 5,000 and 100,000 rows, and recall latency on the same instrument.
- A real-model check: given the block, the agent states the recorded status instead of calling it unknown. Given only a header for a weakly reached collection, the agent queries it before answering.
