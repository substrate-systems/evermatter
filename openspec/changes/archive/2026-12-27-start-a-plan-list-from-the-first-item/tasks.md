# Tasks

Tests come before the code they cover. Fixtures use invented people and work. Release B is withdrawn, so its tasks are not part of this change any more.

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
- [x] 1.7 Run the strict gate, the public-artifact gate and the changed test modules, get the blind review, and release.
  - Evidence: released in v0.262.0, except the rule for finished items, which is on `main`.
