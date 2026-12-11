# Tasks

## 1. Dates as data

- [ ] 1.1 Validate the `dated` manifest declaration (at least `starts` or `due`, date or datetime roles, `closed_states` checked against declared choices only, no derived collection) and the Planning default from `window_start`; verify refusal of a non-date field and of a derived collection, a deadline-only collection and the default on a plan with a start only.
- [ ] 1.2 Add the `awaits` status attribute and `status.waiting`, and load an overlay that duplicates a shipped key with a warning; verify a vault `awaits` status, an equal duplicate, a duplicate with other attributes and that no warning makes the overlay unavailable.
- [ ] 1.3 Add `window_start` and `window_end` together on a permitted Planning write through the manifest revision helper, with the `plan_revise` audit event; verify the added fields, a refused write, an undeclared other field, a manifest the helper cannot edit and a curation step.

## 2. Date index

- [ ] 2.1 Add `item_dates` and its state rows through a store migration, and check its revision number against every other open change that adds a migration; verify the migration on a copy of a populated store keeps every row.
- [ ] 2.2 Maintain the index on write, retract and declaration change, with bounded backfill and a warming state that names its cause; verify retract, a late declaration and a backfill run with the records-summary capability off.

## 3. Agenda in recall

- [ ] 3.1 Read the five lists with indexed queries against the owner's local day, with registry `IN` lists for open and awaiting statuses; verify the lists, closed rows, open-ended windows, an end-only window as a due date before, on and after its end, a datetime at 23:30 local time and a date-only row in a zone behind UTC.
- [ ] 3.2 Reserve the block's room before the packet body, place it after `positions`, add the `user_summary` line, keep it in the compact reply and make the `limits` sentence about unread plans agree with it; verify a full map, `max_chars` 500, the order and the agreement.
- [ ] 3.3 Gate the block to the owner, with `available: false` and a reason for a ceiling or a failed boundary read; verify a non-owner and an owner with a ceiling.
- [ ] 3.4 Add `time_zone` to `memory_settings` in its own owner-scoped file with pinned tzdata validation; verify a valid zone, a refused value, a reset and the UTC fallback note.
- [ ] 3.5 Render the agenda's counts line and rows in the retrieve hook within its ceiling; verify a hook session's context carries them.

## 4. Capture guidance

- [ ] 4.1 Update the capture and curate skills (booked events to dated Records when one fits, otherwise a windowed plan item; a deadline to the plan's `due` field when it declares one, otherwise `window_end` alone; awaited items to `waiting`; lifecycle updates on the person's report; one question per conversation on overdue or ended items), `planning-records.md`, the capability envelope text and the `add_plan_item` and `edit_plan_item` descriptions; regenerate the surface contract and generated guidance through their producers.
- [ ] 4.2 Find how a vault's `_Schema` copy of the scaffold guidance picks up this text on upgrade, and implement or document the path.
- [ ] 4.3 Add the user note.

## 5. Delivery acceptance

- [ ] 5.1 Pass a real-model capture-then-ask check on an invented vault before merge, and record it in the eval-runs collection.
- [ ] 5.2 Measure engineering turns before and after the agenda block on the same instrument and decide whether the cap holds. The coordinator runs it.
- [ ] 5.3 Check whether the owner's ChatGPT connector has a ceiling that withholds the agenda. The coordinator runs it.
- [ ] 5.4 Complete the blind reviews, integrated CI and the ordinary release, and record the accepted and released commits.
- [ ] 5.5 Before the install, take a store backup on the personal cell and verify it.
- [ ] 5.6 After the backfill, check the agenda live on the personal cell with a fresh client and record pass^3 against the owner's key.
- [ ] 5.7 Synchronize and archive the change; verify strict OpenSpec validation.
