## 1. Tool surface

- [ ] 1.1 Change `DecideReviewItem.review_item` in `public_tools.py` to a string or a list of up to 20 strings.
- [ ] 1.2 Add to the `review_item` description that `dismiss` takes a list of kept-save references.
- [ ] 1.3 Pass a list through the translation and the reverse spelling as the triage command's `item_id`.
- [ ] 1.4 Accept a list in `op_triage_memory` for `dismiss` on kept-save references only, and refuse it otherwise.
- [ ] 1.5 Measure the surface with `scripts/measure-tool-schema-bytes.py`.
- [ ] 1.6 Raise the `decide_review_item` ceiling and `TOTAL_BUDGET` by the measured growth, rounded up to 10 B, with a comment naming this change.
- [ ] 1.7 If the field change alters `tool_surface_contract.json`, regenerate it with `scripts/dump-tool-schemas.py`.

## 2. Prepare

- [ ] 2.1 Add a list path to `write_intake_settle.prepare` that collapses repeated references and refuses more than 20.
- [ ] 2.2 Check every reference before writing: kept-save reference, reached by the caller, `kept` or `failed`, known outcome.
- [ ] 2.3 On any failed check, write nothing and name each failing reference with what to change.
- [ ] 2.4 For an outcome-unknown save, give its own next step from `unknown_step` in the refusal.
- [ ] 2.5 In one write transaction, write a mark on every row with one digest, one expiry, its own version and the anchor id.
- [ ] 2.6 Store the ordered member ids on the anchor's mark.
- [ ] 2.7 Return the reply of design decision 8, and the one-command reply where no page serves a link.
- [ ] 2.8 Keep a single string and a list of one on today's single path.

## 3. Page and confirm

- [ ] 3.1 Make a link resolve only through its anchor, and refuse a member's own id with the shared secret.
- [ ] 3.2 Return every member's title, command, recorded refusal, later-save mark, kept input and changed state from `preview`.
- [ ] 3.3 Make the preview read no target for a shared link.
- [ ] 3.4 Render the list page in `write_intake_confirmation.py` with escaped values and a "Remove N saves" button.
- [ ] 3.5 In `confirm`, dismiss each member whose mark holds the link and whose version is unchanged, in one transaction.
- [ ] 3.6 Clear the link's mark from every member left alone, in the same transaction.
- [ ] 3.7 Release the kept inputs and pinned files of removed rows after the commit.
- [ ] 3.8 Render the result page: the count removed first, then each save left alone and why.

## 4. Local command

- [ ] 4.1 Let `evermatter intake dismiss` take one or more references.
- [ ] 4.2 Handle each reference as today's single dismissal, report each result and exit non-zero on any failure.

## 5. Agent guidance

- [ ] 5.1 Add to `DISMISSAL_OFFER` that one call can name several failed saves.

## 6. Tests

- [ ] 6.1 Add the regression scenarios of design.md to `tests/test_write_intake_settle.py`.
- [ ] 6.2 In `tests/test_write_intake_confirmation.py`, cover escaping and the refusal of an MCP token and a REST key.
- [ ] 6.3 Cover the local command with three references, one of them applied already.
- [ ] 6.4 Prove that an upgrade leaves every kept and failed save unchanged.
- [ ] 6.5 Run the tests scoped to the changed modules and the tool schema budget test.

## 7. Real-model check

- [ ] 7.1 State the cost of the run and get agreement before any paid run.
- [ ] 7.2 Run one case: a reply names three failed saves that later saves answered; the agent prepares one call naming all three.
- [ ] 7.3 Add the case to the real-model set as a permanent regression case.

## 8. Delivery

- [ ] 8.1 Add one user note under `user-notes/`.
- [ ] 8.2 Run the strict OpenSpec gate before and after the archive.
- [ ] 8.3 Archive this change after `keep-every-write-attempt`, `name-every-failed-save` and `settle-unknown-save-outcomes`.

## 9. Acceptance

- [ ] 9.1 On the installed release, prepare one link for several failed saves from a hosted client.
- [ ] 9.2 Confirm the link and check that the next reply's notice no longer names those saves.
