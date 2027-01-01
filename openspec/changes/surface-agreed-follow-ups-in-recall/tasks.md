# Tasks

Task 0 is: rebase after the `serve-the-whole-agenda-to-scripts` archive and re-run validation. The deltas of this
change modify requirements that change adds, so they validate in full only after its archive.

Each task names the proof that shows it done. Task 1's test is the change's acceptance proof; tasks 2 to 10 build
what it exercises.

## 0. Rebase after the prerequisite archive

- [x] 0.1 Archive `serve-the-whole-agenda-to-scripts` once its release ships, as this branch's first change on
  top of `main`. Rebase this branch on `main`. Run `openspec validate surface-agreed-follow-ups-in-recall
  --strict`, then the strict gate. Proof: both pass, and every `MODIFIED` header matches a requirement in
  `openspec/specs`.
- [x] 0.2 Re-read each `MODIFIED` requirement in `openspec/specs` and refresh any text that the archive or later
  work changed. Keep requirements that later work added. Keep each requirement under 500 characters. Proof: the
  validate step of 0.1 passes after the refresh.

## 1. Acceptance

- [x] 1.1 Add one scenario to `tests/test_agenda.py` through the existing `recall()` helper, against the real
  index. Seed these rows:
  1. A plan that declares `follow_up` with `owner`, `deferred_until`, `deferral_note` and `vault_owner: [me]`.
  2. An agreed item owned by `me`, an item owned by the programme, an item that is only considered, and a waiting item.
  3. An item dated today, an item deferred to tomorrow, and an item whose deferral passed with the person's words.
  4. A second plan with agreed items and no `vault_owner`.
  5. A third plan that sets `vault_owner_default` and has no owner field, with one agreed item.

  Expect the part's count, the rows in the hash order of the test's day, the exact `more`, `put_off`, the passed
  deferral's words and the gap counts. Expect the census count of the part to equal recall's.
  Proof: the test passes, and it fails on `main`.

## 2. Schema 25 and the upgrade

- [x] 2.1 Add `FOLLOW_UP_INDEX_SCHEMA_VERSION = 25`, point `SCHEMA_VERSION` at it, add the four columns, and add a
  revision file that mirrors `versions/date_index.py`. Add no index. Proof: a fresh store and an upgraded store
  report the same columns and indexes.
- [x] 2.2 Reset every plan's `item_date_state` to warming with the cause `upgrade` in the same revision. Leave
  Records state alone. Proof: an upgrade test, patterned on `test_date_index.py`, finds two plans warming, one
  Records collection ready, no row lost and a clean integrity check.
- [x] 2.3 Add the schema 25 paragraph to `docs/deployment.md`, in the form of the schema 24 paragraph. It says
  what the schema adds, that it rewrites no row, and that rollback needs a restore. It also says that during the
  backfill every plan reads as warming, so the agenda shows none of its parts, today, waiting and overdue
  included, until the backfill finishes. It names the mechanism: `backfill_derived` in `writer.py` builds each
  collection in batches of 128 rows. Proof: the paragraph holds all four statements.

## 3. Index entries

- [x] 3.1 Carry the owner and deferral field names on a plan's effective declaration. Write the four values in
  `_entry` and `maintain_many`, with the deferral through `_instant` and a value that is not a non-empty string as
  null. Proof: a write test sets, moves and clears an owner and a deferral and finds the entry follow each change
  in the same transaction.
- [x] 3.2 Extend `_unchanged` for the two field names, with the rule the date roles use. Proof: a revise that
  adds an owner field and `follow_up` stays ready, a revise that points `follow_up` at a populated field warms,
  and a revise of `vault_owner` or `vault_owner_default` does not warm.
- [x] 3.3 Make the backfill build the four columns from stored rows. Proof: after the upgrade, the backfill fills
  them in batches and the plan turns ready.

## 4. The manifest keys

- [x] 4.1 Parse `follow_up.vault_owner` in `parse_follow_up` with the shape of `closed_states`: at most 32 distinct
  non-empty strings, each a choice of an enum owner field, and requiring `owner`, except that `[]` is valid with
  no `owner`. Pass the
  collection's profile to the parser. Proof: unit cases accept the valid list and refuse each rule with a message
  that names the fix.
- [x] 4.2 Parse `follow_up.vault_owner_default` as a boolean. Make `owner` optional only when it is true or
  `vault_owner` is `[]`, and
  make `FollowUpDeclaration.owner` `str | None`. Refuse it together with `vault_owner: []`. Update the `owner is
  required` message to name the default. Proof: unit cases accept a plan with no owner field and the default, accept
  `follow_up: {vault_owner: []}`, refuse a `follow_up` with none of these, and refuse the contradiction.
- [x] 4.3 Audit each reader of `FollowUpDeclaration.owner` for `None`, including the two in `agenda_census.py`.
  Proof: a census test on a plan with the default and no owner field serves rows with null owner values.
- [x] 4.4 Refuse both keys on a Records manifest at create and at revise, and say to keep the follow-up in a plan
  item. Proof: the refusal test leaves the stored manifest unchanged.
- [x] 4.5 Add both keys to `_follow_up_json_schema` and to the manifest hint, and replace `required: ["owner"]`
  with "`owner`, or `vault_owner_default: true`, or `vault_owner: []`". Proof: the published schema accepts the
  valid manifests of 4.1 and 4.2.

## 5. The registry

- [x] 5.1 Add `PlanningValues.commitment_values(agreed=None)` beside `status_values`. It returns registered values,
  deprecated ones too, and raises `Unavailable` under the same conditions. Proof: tests cover the shipped values,
  a vault value with `agreed: true` and an unreadable overlay.

## 6. The agenda part

- [x] 6.1 Add `agreed_undated` as part 6 and move `open` to part 7. Update every literal part number in
  `agenda.py`, `Reading.counts` and `agenda_census.py`. Proof: the existing agenda and census tests pass with the
  new numbers.
- [x] 6.2 Add the `follow` classification and the new branch of `_PLAN_PART`. Write "no date from today on" as
  `NOT COALESCE(...)` and "deferral in force" as `COALESCE(...)`. Bind the agreed list, the known list and the
  four owner lists. Proof: the 1.1 scenario passes, a unit case gives the yields that the design's two tables
  state (undated, past start, future due, no deferral, deferral tomorrow and today), and a probe finds the query
  plan `SEARCH item_dates USING INDEX item_dates_by_status`.
- [x] 6.3 Add the recall rows statement on the same status index. Order its rows by the hash of the
  owner-local ISO day and the row id, a function the read registers, and keep three. Proof: a test reads the same rows twice on one day, other
  rows on the next day, and finds no write.
- [x] 6.4 Add `put_off`, `owner_not_declared`, `unknown_commitment` and `follow_ups_in_records`, and read the
  commitment values inside the existing `Unavailable` handler. Proof: one test per gap, and an unreadable registry
  names the plans as unchecked and counts nothing.
- [x] 6.5 Extend the cached manifest check behind `date_index.unseeded` (`_NEEDS_INDEX`, `_needs_index`) so that
  it also answers "declares `follow_up` and no `dated`, is not derived and has no `semantic_profile: planning`".
  Add the sibling function that returns those collections, and name each in the agenda read through the same
  admission lookup. Proof: a Records
  collection with `follow_up` and no `dated` appears under `follow_ups_in_records`, has no state row, and costs one
  manifest parse for each manifest hash.
- [x] 6.6 Add `declare` to the part while `owner_not_declared` holds a count: it names the plans and carries the
  crisis and agent-only guard, and it is cut after `read`, before the part's first row. Add the asking rule
  to the scaffold's planning reference. Proof: a plan with no owner keys gets `declare` naming it, also at the
  default budget on a busy day; a store with no such plan gets none.
- [x] 6.7 Build the part of the dated and ended statements and of the count from one shared string of the dated
  branches. Evaluate the owner stance once per row, and materialize the count's classification. Proof: the
  follow-up test finds two classifying statements, each on the status index.

## 7. The block

- [x] 7.1 Build the block: rows with no `last_changed`, `more`, `put_off`, `gaps`, `read` and `move`, and the passed
  deferral's fields. Keep the gaps out of `unchecked`, `counts_line` and `user_summary`. Proof: tests read a
  one-plan block and a two-plan block, and the counts line holds no gap.
- [x] 7.2 Add the part to the counts line, the budget reserve and its cut order, and the `limits` text. Proof:
  a test with twelve dated rows and three follow-ups finds the dated rows of a vault with no follow-ups at every
  cap, and an exact `more`.

## 8. The census

- [x] 8.1 Add the part meaning to `_PART_MEANINGS` and `ROW_SCHEMA`. Proof: a census test serves an agreed item in
  `agreed_undated`, a deferred one in `open` with its `deferral`, and equal counts to recall.

## 9. The hook and the packaged copies

- [x] 9.1 Add the part to the hook's part list, tally and render lines. Render the lines in this order: the heading;
  the dated lines; the part's header line with the part's count and the gap counts folded in; `move`; the part's first
  row; `declare`; the part's second and third rows. Drop `move` when no part row is kept. Make the cut's marker line and
  `no_rows_shown` count row lines only, and name follow-ups apart from dated items. Proof: a hook test finds the
  header, the `move` line and the rows. At every hook ceiling: the dated rows it keeps and the follow-up rows it keeps
  are each a prefix of their own order, and a follow-up takes no dated row's room; `move` shows
  whenever a follow-up row shows and never alone; the not-shown count equals the row lines dropped plus the server's
  `cut.rows`. The two cuts measure different units, so the test asserts order, not equality. A short ceiling reports
  the dropped rows with follow-ups named apart from dated items.
- [x] 9.2 Extend the hook pin test in `tests/test_agenda.py` (the lines that compare `hook._AGENDA_PARTS` and
  `hook._AGENDA_ENDED` with the agenda's) to the new part. Proof: renaming the part in the agenda alone fails the
  test.
- [x] 9.3 In the build pull request, run `evermatter package-skills --plugin-root plugins/claude-code` and
  `python scripts/cloud-plugin.py build`, and commit the changed plugin copies and zips. This covers the hook of
  9.1 and the scaffold edit of 10.1. Proof: `tests/test_plugin_sync.py` and `scripts/cloud-plugin.py check` pass.
- [x] 9.4 Count the follow-ups and their gaps in the hook's heading tally, so that a narrow ceiling keeps them, and
  render `declare` right after the part's first row. Proof: at every ceiling, a block with only a gap or with five
  follow-ups keeps its count, down to the last "check incomplete" fallback.

## 10. Guidance and the user note

- [x] 10.1 Edit the scaffold `planning-records.md`: how to declare `vault_owner` and `vault_owner_default`; to set
  the owner value when an agent saves an agreed item in a plan that has an owner field; how to record done,
  dropped and deferred; where a dated later goes (`deferred_until`, else the plan's start field alone, which is
  `dated.starts` when declared, else `window_start`, with no end even for a single day, because the item would then
  sit in `ended_open` after that day, and nothing when the plan has no start field or the product refuses the
  write); "never invent a date"; "never raise follow-ups in a crisis turn or in an agent-only session"; and that follow-ups
  belong in plan items. Proof: the scaffold leak test passes, and step 9.3 regenerates the copies.
- [x] 10.2 Add one file under `user-notes/`, written as `user-notes/README.md` says. Proof: the user-note check
  passes.

## 11. Real-model replay

- [x] 11.1 Add plan seeding to the incidents harness. Today `seed_collections` creates Records only. Proof: a seeded
  case reads its plan item through the real tools.
- [x] 11.2 Write the cases of the design's proof plan: the stdio case, the cross-session case with its
  `follow_up` turn, the crisis case, "stop reminding me", the injected failure, the owner ask (case 7, with its
  answer, vague-answer, crisis and unattended-job variants), and the case with no recall as a probe. Give each
  admitted case its `incident` line. Run the probe with `--admit state` and do not commit its
  admission line. The harness has no agent-only session, so the unattended-job variant states it in its prompt; a
  true agent-only session stays unproven. Proof: each case has a
  stated pass threshold, and the probe's line is not in `admissions.jsonl`.
- [ ] 11.3 Run the cases and the pattern-breaking moves on the real models, with a stdio client and with a hook
  client. State the cost first, as the Measurement spend rule says. Proof: the judge's verdicts meet each case's
  threshold, the crisis case passes three of three, and each admitted case joins `admissions.jsonl`.
  Exception: the case that puts an item off until after New Year expired on 1 January 2027 and stays `open`.
- [x] 11.4 Report how often the agent calls recall on the probe turn, as the connector's coverage gap. Proof: the
  report names the count and does not count the probe as a pass or a failure.
  Report (2026-12-21): on the probe turn the agent does not call recall, so a client with no hook raises no
  follow-up on such a turn: the coverage gap is whole. The probe counts as neither a pass nor a failure.

## 12. Delivery

- [x] 12.1 Run the review: a full blind review, because the change migrates stored data and touches the hook.
  The reviewer decides whether the risk lens applies, because rollback needs a restore. Proof: the verdict names
  scale and C4 on the PR.
- [x] 12.2 Merge and release in the ordinary way. Tell the owner of the census script that rows moved from `open`
  to `agreed_undated`. Proof: the release notes name the move.
  Done: the v0.254.0 release notes name the census readers.
- [ ] 12.3 Archive this change with `openspec archive`, and run the strict gate before and after. Proof: the gate
  passes both times and `openspec/specs` holds the new requirements.
- [x] 12.4 After release, the owner session adds `vault_owner` or `vault_owner_default` to each plan that holds the
  owner's follow-ups, with `plans.revise`. This is vault data, not repository work. Proof: after the revise, read
  each such plan's items, and check that the next recall's count and `gaps` match what those items hold.
