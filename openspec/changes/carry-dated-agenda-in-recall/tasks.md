# Tasks

## 1. Dates as data

- [ ] 1.1 Validate the `dated` manifest declaration, including `closed_states` and `awaiting_states`, and the Planning window default; verify refusal of a non-date field, refusal of a value in both state lists, and the default on a plan with windows.
- [ ] 1.2 Add the `awaits` status attribute and `status.waiting`, and load an overlay that duplicates a shipped key with a finding; verify a vault `awaits` status and a vault that already saved `waiting`.
- [ ] 1.3 Add Planning's own missing optional fields on a permitted Planning write through the manifest revision helper; verify the added fields, a refused write and an undeclared other field.

## 2. Date index

- [ ] 2.1 Add `item_dates` and its state rows through a store migration; verify the migration on a copy of a populated store keeps every row.
- [ ] 2.2 Maintain the index on write, retract and declaration change, with bounded backfill and a warming state that names its cause; verify retract, a late declaration and a backfill run with the records-summary capability off.

## 3. Agenda in recall

- [ ] 3.1 Read the five lists with indexed queries against the owner's local date, with registry `IN` lists for open and awaiting values; verify the lists, closed rows, open-ended windows and a datetime at 23:30 local time.
- [ ] 3.2 Reserve the block's room before the packet body, place it after `positions`, add the `user_summary` line and keep it in the compact reply; verify a full map, `max_chars` 500 and the order.
- [ ] 3.3 Gate the block to the owner, with `available: false` and a reason for a ceiling or a failed boundary read; verify a non-owner and an owner with a ceiling.
- [ ] 3.4 Add `time_zone` to `memory_settings` with pinned tzdata validation; verify a valid zone, a refused value and the UTC fallback note.

## 4. Capture guidance

- [ ] 4.1 Update the capture and curate skills (booked events to dated Records, actions to Planning, lifecycle updates on the person's report, one question on overdue or ended items), `planning-records.md`, the capability envelope text and the `add_plan_item` and `edit_plan_item` descriptions; regenerate the surface contract and generated guidance through their producers.

## 5. Delivery acceptance

- [ ] 5.1 Pass a real-model capture-then-ask check on an invented vault before merge, and record it in the eval-runs collection.
- [ ] 5.2 Complete the blind reviews, integrated CI and the ordinary release, and record the accepted and released commits.
- [ ] 5.3 Before the install, take a store backup on the personal cell and verify it.
- [ ] 5.4 After the backfill, check the agenda live on the personal cell with a fresh client and record pass^3 against the owner's key.
- [ ] 5.5 Synchronize and archive the change; verify strict OpenSpec validation.
