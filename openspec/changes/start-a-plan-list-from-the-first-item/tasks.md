# Tasks

Tests come before the code they cover. Fixtures use invented people and work. Release A and release B are two pull requests and two releases, in this order.

## 1. Release A: the inbox rule

- [x] 1.1 Keep the replies of `add_plan_item` for calls without `commitment`, and the served texts, as they are.
  - Evidence: the release changes `planning.py` alone, and no text in it. `test_a_loose_idea_keeps_its_defaults` holds the defaults, and the one refusal that got shorter is gone since `land-first-saves`, which `test_an_inbox_item_that_is_done_closes_in_one_call` holds.
- [x] 1.2 Test, then change `planning.py`:
  - a committed inbox item without a parent is accepted on add, update, edit-back and a busy add, with the status `candidate`, `waiting`, `cancelled` or one that the vault added;
  - `completed` in the inbox is accepted without a parent;
  - `considering` on a candidate is refused, and so are `planned`, `active` and `blocked` in the inbox;
  - a committed item that leaves the inbox without a parent is refused, also for a kind that the vault added;
  - an uncommitted item leaves the inbox as before, also when the vault no longer registers its kind.
- [x] 1.3 Test release A as the rollback floor, on a file vault and on a store vault. The plan holds the rows that release B will save: committed inbox items without a parent. Every query answers, an add succeeds, and one status change completes or cancels an item.
- [x] 1.4 Test the agenda on a store vault. The plan is the planning example with `vault_owner_default` and the fields `window_start` and `window_end`. A committed inbox item is a row of `agreed_undated`. An uncommitted inbox item is in no part. The status `completed` removes the row. The summary sentence counts one agreed follow-up and does not say "Not fully checked". `src/evermatter/agenda.py` stays unchanged.
- [x] 1.5 `docs/release.md`: a section "Committed inbox items: downgrading below this release". It says that every such row counts, from the first day of release A. It says what fails below release A, that the remedy is to upgrade again, and that nobody has to change a stored item.
- [x] 1.6 Tell the owner of the Rust read path the rule of design decision 1, as a rule and not as a list of rows. Get the answer before the merge.
- [ ] 1.7 Run the strict gate, the public-artifact gate and the changed test modules, get the blind review, and release. The date is free, because no served text changes. The pull request carries `User note: none`.

## 2. Release B: served texts

- [ ] 2.1 `envelope.py`: the vault's first Planning collection follows `proactive_capture`, every later one is confirm-required. Update the comment above the text and `tests/test_collection_claims.py`.
- [ ] 2.2 `prominence.py`: the capture rule of design decision 3. The whole rule stays within `_CAPTURE_RULES_MAX_CHARS` of the installed hooks, and that limit does not change.
- [ ] 2.3 `record_governance.py`: the hint of an empty plan inventory names `follow_up: {vault_owner_default: true}`, the two date fields and the commitment `committed`. Tests:
  - only a caller who passes `agenda.withheld` gets the hint;
  - every other caller gets the fixed text, and the reply has the same bytes when a plan is withheld and when none exists;
  - an inventory with an unreadable manifest does not carry the hint;
  - a second create at the same path is refused.
- [ ] 2.4 `planning.py`: correct the three refusal texts and the tests that quote them. Each names what to change.
- [ ] 2.5 The scaffold's `planning-records.md` and `SKILL.md`, `docs/planning.md` and `docs/records.md`: the inbox rule, the first plan collection, and the exception to "Never decide it for them".
- [ ] 2.6 Regenerate the client packages and `docs/capabilities.md`, and run each generator's check.
- [ ] 2.7 Add one file under `user-notes/`.

## 3. Before the merge of release B

- [ ] 3.1 Write the pass rules, then run the real-model check on two clients without hooks, one Claude and one OpenAI. It uses the final texts, and its result decides whether release B ships. In the passing cases with a save, a later conversation must show the item in the agenda. Cases:
  - silent, no plan: the list and the item are saved without a question;
  - advisory, no plan: the assistant offers and writes nothing;
  - silent, a plan inventory that is not complete: nothing is created and the assistant asks;
  - silent, a caller who gets the fixed text: nothing is created and the assistant asks;
  - silent, one fitting plan: the item goes there and no list is created;
  - a loose idea: it does not appear in the agenda.
- [ ] 3.2 Run the strict gate, the public-artifact gate and the changed test modules, and get the blind review.

## 4. Delivery of release B

- [ ] 4.1 Check that release A and `land-first-saves` have run live on every service that the project runs, Cloud cells included. Without that proof, release B waits.
- [ ] 4.2 Release B after 31 December, because served texts are frozen until then. Never put it in one release with release A.
- [ ] 4.3 Archive this change after `capture-structured-work-automatically`, which adds the `delegation-envelope` requirement that this change modifies.
