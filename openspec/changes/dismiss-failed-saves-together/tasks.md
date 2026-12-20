## 1. Tool surface

- [x] 1.1 Change `DecideReviewItem.review_item` in `public_tools.py` to a string or a list of strings, with no item limit.
- [x] 1.2 Add to the `review_item` description that `dismiss` takes a list of kept-save references.
- [x] 1.3 In `_decide_review_item`, refuse a list for `accept` before the `connect_memory` route.
- [x] 1.4 In `_decide_review_item`, refuse a list for every decision other than `dismiss`.
- [x] 1.5 Route a `dismiss` list to a new leaf command, `dismiss_saves`, and keep a string on `triage_memory`.
- [x] 1.6 Register `dismiss_saves` with the write grant that `triage_memory` uses, and no `prepare_arguments` hook.
- [x] 1.7 Add the `dismiss_saves` route, its claim and its reverse spelling to the `decide_review_item` tool entry.
- [x] 1.8 Leave `_bind_triage_arguments` and `op_triage_memory.item_id` unchanged.
- [x] 1.9 Measure the surface with `scripts/measure-tool-schema-bytes.py`.
- [x] 1.10 Keep the measured list form within the existing per-tool and total limits.
- [x] 1.11 If the change alters `tool_surface_contract.json`, regenerate it with `scripts/dump-tool-schemas.py`.

## 2. Prepare

- [x] 2.1 Add the list path to `write_intake_settle` that `dismiss_saves` calls.
- [x] 2.2 Collapse repeated references, then refuse more than 20 distinct ones with a message to split the list.
- [x] 2.3 Check every reference before writing: kept-save reference, reached, and `kept` or `failed`.
- [x] 2.4 Refuse a row with `MUTATION_OUTCOME_UNKNOWN` in any state, read from `error_code`, not from `unresolved_effect_sql`.
- [x] 2.5 Refuse a `commit_reached` row unless its error code is `BATCH_CLEANUP_COMMIT_CONFIRMED`.
- [x] 2.6 Answer a missing reference and an unreachable reference with the same words, as a single prepare does.
- [x] 2.7 On any failed check, write nothing and name each failing reference with what to change.
- [x] 2.8 For an outcome-unknown save, give its own `unknown_step` in the refusal.
- [x] 2.9 For a `commit_reached` save without a confirmed cleanup, say to prepare that save alone.
- [x] 2.10 In one write transaction, write a mark on every row with one digest, one expiry, its own version and the anchor id.
- [x] 2.11 Store the ordered member ids on the anchor's mark only.
- [x] 2.12 Read `later_save_at` only when the store has the table `intake_later_counts`; otherwise read `superseded_at` alone.
- [x] 2.13 Return the reply of design decision 9, with the follow-up-failed count and the replaces-earlier-links sentence.
- [x] 2.14 Without a confirmation page, print one command for the saves without a confirmed cleanup.
- [x] 2.15 Print a second command with `--effect-checked` for the confirmed-cleanup saves; leave out an empty one.
- [x] 2.16 Keep a single string and a list of one on today's single path.

## 3. Page and confirm

- [x] 3.1 Read the anchor by id without the `_row` filter, whatever its state.
- [x] 3.2 Resolve a shared link on the anchor's digest, member list and expiry, not on its version or state.
- [x] 3.3 Refuse a link whose id names a row whose mark names another row as its anchor.
- [x] 3.4 In `preview`, read each member by id without the `_row` filter and give it one of the five outcomes of decision 8.
- [x] 3.5 In `preview`, return each member's title, command, refusal message, later-save mark and kept input.
- [x] 3.6 In `preview`, read `later_save_at` only when the store has the table `intake_later_counts`.
- [x] 3.7 Make the preview read no target for a shared link.
- [x] 3.8 Cut each kept input at 4 KiB, each title, command and refusal message at 512 B, and the reason at 1,000 characters.
- [x] 3.9 Render the list page in `write_intake_confirmation.py` with escaped values and a "Remove N saves" button.
- [x] 3.10 Show "Input shortened. Ask your assistant to prepare this save alone to see all of it." on a cut input.
- [x] 3.10a For a confirmed-cleanup save, show "Saved; a follow-up step failed." before its refusal message.
- [x] 3.11 In `confirm`, apply the five outcomes in one transaction and delete only the unchanged open members.
- [x] 3.12 Report "already removed" only when no row has the member's id.
- [x] 3.13 Clear the link's mark from every member not removed, in the same transaction.
- [x] 3.14 Release the kept inputs and pinned files of removed rows after the commit.
- [x] 3.15 Render the result page: the count removed first, then each save not removed and why.

## 4. Local command

- [x] 4.1 Let `evermatter intake dismiss` take one or more references.
- [x] 4.2 Handle each reference as today's single dismissal, report each result and exit non-zero on any failure.

## 5. Agent guidance

- [x] 5.1 Change `DISMISSAL_OFFER` to "It stays listed until the person dismisses it."
- [x] 5.2 Add `DISMISSAL_GATHER` with the text of design decision 2, which covers saves whose follow-up failed.
- [x] 5.3 In `write_intake_notice.lines`, add `DISMISSAL_GATHER` once after the named lines when a named failed save takes a dismissal.
- [x] 5.4 In `write_intake._unsettled_sentence`, use `DISMISSAL_GATHER` once in place of `DISMISSAL_OFFER`.
- [x] 5.5 Update the tests that assert the old per-line offer: `tests/test_write_intake_notice.py`, `tests/test_write_intake_supersede.py`, `tests/test_write_intake.py`.
- [x] 5.6 Make each updated test assert the MODIFIED scenario: the short per-line sentence and one `DISMISSAL_GATHER` per notice.

## 6. Tests

- [x] 6.1 Add the regression scenarios of design.md to `tests/test_write_intake_settle.py`.
- [x] 6.2 In `tests/test_write_intake_confirmation.py`, cover escaping, cutting, and the refusal of an MCP token and a REST key.
- [x] 6.3 Cover the local command with three references, one of them applied already.
- [x] 6.4 Cover the routing: a list with `accept` or `settle` reaches neither `connect_memory` nor `triage_memory`.
- [x] 6.5 Run the tests scoped to the changed modules and the tool schema budget test.

## 7. Real-model check

- [x] 7.1 State the cost of the run and get agreement before any paid run.
- [x] 7.2 Run one case over several turns: three saves fail at separate turns, and two of them get corrections that land.
- [x] 7.3 In the same case, leave the third failure uncorrected, and let the person not give it up.
- [x] 7.4 In the same case, let one save land with a failed follow-up, and have the agent tell the person.
- [x] 7.5 Pass the case when the one link, made at the end, names the two corrected saves and the follow-up save, not the third.
- [x] 7.6 Keep the case as a named real-model journey. Replay it when shared dismissal or its save notices change.

## 8. Delivery

- [x] 8.1 Add one user note under `user-notes/`.
- [ ] 8.2 Run the strict OpenSpec gate before and after the archive.
- [ ] 8.3 Archive this change only after `keep-every-write-attempt`, `name-every-failed-save` and `settle-unknown-save-outcomes` are archived.
- [ ] 8.4 Before the archive, check that the canonical requirement "A named line says only what the agent can do with that save" holds the scenario "A not-confirmed save names one check", which only `settle-unknown-save-outcomes` adds.

## 9. Acceptance

- [ ] 9.1 On the installed release, from a hosted client, let saves fail and get corrected over several turns.
- [ ] 9.2 Check that the agent prepares one link at the end, and that the person confirms it once.
- [ ] 9.3 Check that the next reply's notice no longer names the removed saves.
