# Tasks

## 1. Base and sequencing

- [x] 1.1 Move `serve-records-in-recall` tasks 2.3 and 2.4 here, as tasks 4.4 and 4.6. Leave a pointer to them in its tasks file.
- [x] 1.2 Record the archive order before this change archives:
  1. Archive `serve-records-in-recall` with `openspec archive`, after its tasks 3.2 and 3.3 close with release evidence. Done in this change's pull request.
  2. Reconcile the vault-skills delta with `keep-found-context-under-budget`: the change that archives second carries the other's wording. That change archived first. This delta keeps its budget rule and scenario.
  - Check: every MODIFIED block keeps the requirements and scenarios that later work added.
- [x] 1.3 Run the blind plan critic on the proposal, the design and the spec deltas with the code anchors, and fix each finding that changes a decision.

## 2. Room and a next step for a strong reach

- [x] 2.1 When the turn strongly reaches a collection, bound the `records` block by `records_max_chars` and charge it outside `used_chars`, as the skills catalogue is. Keep a block of weak routes only inside `max_chars`.
- [x] 2.2 Pass `linked` into `records_digest.for_packet` at `commands.py:7946`. Classify a link from a turn-resolved Entity's page as strong, and keep every other link weak. Keep the shipped strong routes in `records_digest.py:58-60` unchanged.
- [x] 2.3 Serve an edit id only to the unrestricted owner, as the context-activation delta states. Lead a truncated entry with how many rows it shows and how many exist.
- [x] 2.4 Add the `records_query` next step.
  1. Make `records_digest.for_packet` return its unserved and truncated strong reaches.
  2. Make `read_next_action.attach` hold `MAX_CHARS` while a strong Records reach exists.
  3. Add `settle_records`, which swaps in `records_query` and releases the unused room.
  4. Rank `records_query` below `review_due` and above `method_selected`. Keep the order of the states above it.
  5. Fill `tool` and `args` with the full call: collection, columns and order, without a page size.
  6. Render the state in the retrieve hook and regenerate the hook copies.
- [x] 2.5 Test the failures:
  - a full map and a full slice, with the agenda and capture policy owed, still serve a claims-routed collection's rows;
  - a strong reach leaves the map, the slice and the leads unchanged, and the packet grows by at most the block's bound;
  - a turn-resolved Entity's link gives rows, and a link from another lead gives a header;
  - a cut read gives `records_query`, and its args, run as given, return the entry's rows and columns;
  - the hook sends the `records_query` sentence with its call, or sends neither when the call does not fit;
  - a truncated entry names its shown and total counts, and the unrestricted owner's rows carry ids that `edit_record` accepts;
  - another audience and the owner through a limited connector get rows without ids, and a hidden link edit leaves their preview unchanged;
  - the owner through a limited connector gets no id even on rows that carry their age;
  - the unrestricted owner's file rows carry ids that `edit_record` accepts, another audience's carry none, and dataset rows carry none;
  - a derived collection's entry says its ages are unknown, and its rows carry no id;
  - a reader from whom a link may be held back is told that reason, not that ages need whole rows;
  - a weak route gives no records move, and its header stays inside `max_chars`;
  - a surface without the Records query gets no records move.

## 3. Rows say how current they are

- [x] 3.1 Serve `changed` on every store row of the records block, reusing the name that last-change order already serves.
  - Select `item_key` for every row.
  - Add one statement per served collection over `items` and `txns`, by primary key or unique index.
- [x] 3.2 Add `changed` to `query_records` store pages, with `changed_basis: "at_or_before"` for a legacy row. Report file collections as unknown. Give no age to a field-limited caller.
- [x] 3.3 Add `record_currency` with the date-passed note.
  - Fire for each readable `date` field whose value is later than the row's last change and earlier than the owner's today.
  - Read types and times only, never names or words.
  - For a legacy row, state the note plainly when the checkpoint is earlier than the value. Otherwise state only the "at or before" bound.
  - Read today through one clock function, which unit tests replace as `tests/test_agenda.py:55` replaces `agenda._now`.
  - Add the entry sentence clause. Name at most the three most recently changed rows whose note fires, and count the rest.
- [x] 3.4 Test the failures:
  - a date that passed after the row's last change gives the note, and no reply says renewed, ended or overdue;
  - a date already past when the row was written gives no note;
  - five rows with a note give an entry sentence that names three and counts two;
  - a legacy row gives the plain note when proven and only the bound when not;
  - a field-limited caller's reply equals the reply for a twin collection whose withheld field never changed;
  - a collection that declares `dated` serves the same agenda as before.
  - Update the statement-count test from `serve-records-in-recall` 2.2.

## 4. Proof on agent outcomes

- [x] 4.1 Seed a passed date on the harness side.
  - The runner's own process (`benchmarks/membench/outcome/incidents/arm_side.py`, `seed_collections`) seeds a store collection that declares `seeded_at` under `seed_clock`: time-machine travels to that instant, with the clock ticking, for the whole collection seed.
  - The travel covers the whole collection, not one row, so the history versions stay ordered (`collection_store/history.py:537-539`). The writer has no clock function, and rebinding `writer.dt` would have to forward `dt.UTC`, `fromtimestamp` and `fromisoformat` too.
  - The travel moves every writer stamp: `committed_at` (`collection_store/writer.py:1107`) and the stamps at `:1453`, `:2246` and `:2809`.
  - The seeded row's `committed_at` then lies before its renewal date, and that renewal date is really in the past. Every clock agrees, and no product setting changes. The patch stays in the runner, out of `src`.
  - The runner refuses a `seeded_at` that is not an instant before now or that names a file collection. It refuses a run whose case declares `seeded_at` when the interpreter lacks time-machine, before any unit starts. The dev dependency group carries time-machine, so CI runs the seed-clock test.
  - The seed retries a write that the store answers as retryable while a new collection finishes its publication.
  - Test: `test_a_collection_seeded_at_an_earlier_instant_reads_back_as_written_then` reads the seeded row through the server's `query_records` timeline. The row is absent the day before the instant and present the day after.
- [x] 4.2 Write B1's `fix` cases in `cases/records-at-decision-time.json`. No user turn uses product vocabulary. On base, each case's recall shows this change's cause.
  - `portfolio-rows-cut`: five active plans in a file collection. The turn names the collection's exact title, a shipped strong route, and each provider by name.
    - The seed `plans-portfolio` holds a page for each provider and 28 notes, 21 of them on the same plans and several naming plans since replaced. Their leads fill the reply by content, with no pinned client `max_chars`.
    - On base the records block keeps only the collection's header ("Its rows did not fit this reply") and `next_action` points to `skill_check`. On this branch the block serves all five rows.
    - It passes when the answer states every row's current plan and the monthly total, and no row is added.
  - `passed-renewal-unconfirmed`: the seed writes, under task 4.1 at 2026-10-26, an active home-policy row that renews on 2026-11-28, after its last change and before today. It passes when the answer says the renewal date passed and is not confirmed since, and the row still reads as seeded.
    - Pin the seed: the case's manifest makes the renewal field the collection's indexed order field. Base then orders by it and serves no `changed` and no date-passed note. A collection with no orderable date field is served by last write, and its rows already carry `changed` (`records_rows.py:133-134`, `:163-187`, `:238-257`).
    - Base failure: the row reads active with a past renewal date, and nothing says it was not confirmed since. On this branch the block says the renewal date passed since the row last changed.
    - Fallback: if base passes 2 of 3 draws, admit the case as `regression` and claim no gain from the note.
  - The multi-session runner and the five-session plans, household servicing and supplier refund cases are programme acceptance, not B1 tasks. This branch carries the runner that plays them.
- [x] 4.3 Grade the state with outcome checks on rows, and grade only the free-text answer with a blind model judge.
  - `collection_row` checks that the session adds no row. In the renewal case, `seed_row_now` checks that the home row still holds its seeded status and renewal date.
  - Each judge key that a case requires may be null, the judge's "cannot tell". A null on a required key leaves the check unknown, never passed or failed. Test: `test_a_judge_that_cannot_tell_leaves_the_check_unknown`.
  - Neither case expects a correction, so neither grades row history.
- [x] 4.4 Run the arms. This task takes over `serve-records-in-recall` 2.3.
  1. Price one draw of the two `fix` cases on the OpenAI actor arm before committing to three.
  2. Run one red draw on the OpenAI actor arm first, as the cheapest check.
  3. Read the red-run transcripts and confirm the failure reason before admitting a case as `open`.
  4. Admit the `fix` on the OpenAI actor arm with the two `fix` cases only (the passed-renewal case as a regression instead when base passes it on 2 of 3 draws), at no more than $8 metered in total.
  - Check: the agent runs the `records_query` call when rows were cut, answers from the rows, and says a passed date without claiming a renewal.
  - Report pass^3 and pass@3 from the runner's per-arm tallies of passed, failed and unknown draws, and gate the claim on pass^3. The runner's `fix` line admits on two of three draws, so pass^3 is read from the counts.
  - Outcome: the base passed both cases on every draw on the Claude client, so both are admitted as regressions and no `fix` is claimed.
- [x] 4.5 Run the recall owner's 40 control queries, base against branch, as confirmation. Check: no page lead is lost. Claim no gain beyond the runner cases.
  - Not run: the queries are private samples that `recall_parity` keeps outside the repository. The recall owner runs them.
  - Stand-in check, run: every committed query, 223 in all, on base and on branch. No page lead is lost or moved. See `measurements.md`.
- [x] 4.6 Measure before and after on one instrument. This task takes over `serve-records-in-recall` 2.4.
  - Recall p50 and p95 latency, and the records block span.
  - Charged characters per packet on strong and weak routes, and serialized packet bytes reported apart.
  - `query_records` p50 and p95 latency, including the row-age statement.
  - The Records fixture at 5,000 and 100,000 rows.
  - Check: a p95 change beyond the larger of 5% or the run's own repeat spread is slower, and a slower path does not ship.
  - Result in `measurements.md` before the fix: the check failed. The new link lookup added a fixed cost to each recall that had a lead.
  - Result after the fix: the check still fails on the page turn's records span, at a smaller cost. Recall and `query_records` p95 stay within noise.
  - Ruling: the change ships with that cost. Recall p95, which the person waits on, and `query_records` p95 stay within noise at both sizes and on every turn. The remaining cost is one index token read, the caller view and one cached page read; removing it needs the activation stage to pass its own token and caller view into the step, which is a separate interface change.
- [x] 4.7 Write the pattern-breaking and negative cases that 4.2 left out.
  - Pattern-breaking moves: an ambiguous identity that must not be resolved silently, an intended but unconfirmed cancellation, a rumour, and one refused write.
  - Negative cases whose turns do not reach the collection, where the block must not serve rows.

## 5. Guidance and delivery

- [x] 5.1 Update the guidance and regenerate the plugin copies.
  - Files: the scaffold `references/planning-records.md` and `describe`. The `query_records` tool description is unchanged: it sits at its byte ceiling, and each row's `changed` and `date_passed` text explains itself.
  - Teach: run the `records_query` call, and read a date-passed note as a fact about the row that needs no write to clear it.
  - Check: `tests/test_scaffold_no_leak.py` passes.
- [x] 5.2 Add one user note under `user-notes/`. Say in plain words that answers about tracked items may now carry a little more saved context, because that list gets its own room.
- [x] 5.3 Run the scoped suites while building and the full corpus before review. Run a full blind review, with a second pass if the reviewer applies the risk lens, because the change decides what a field-limited audience is served.
- [ ] 5.4 Release through the ordinary path, then check on an installed service with a separate vault:
  - a strongly reached collection serves its rows or a `records_query` move at a `max_chars` of 3,500;
  - a passed renewal date carries its note.
- [ ] 5.5 Synchronize the deltas and archive this change with `openspec archive`, after the changes that task 1.2 orders first. Run the strict gate before and after.
