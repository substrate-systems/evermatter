# Tasks

## 1. Refusals

- [x] 1.1 Build the typed-tool refusal from every pydantic error, in the tool's own field names, and merge `_checked`'s unknown and missing lists.
- [x] 1.2 Point a misplaced field to this tool's close spellings, then to the other typed tools that declare the exact name, from declared field names alone, and offer no `retry` for an unknown field.

## 2. Row identity

- [x] 2.1 Return the committed row id in Records and Planning write replies.
- [x] 2.2 Refuse a bare record key as `record` or `plan_item` in edit_record and edit_plan_item before translation, reading no page.

## 3. Proof

- [x] 3.1 Add one table-driven test over every typed write tool: a call missing everything gets one refusal naming every required field; a record key is refused with nothing queued while the store is busy, and a row id still queues.
- [ ] 3.2 Replay the observed calls against a served instance and record the replies.
- [ ] 3.3 Run the base-versus-changed replay cases on real models.

## 4. Delivery

- [x] 4.1 Add the user note.
- [ ] 4.2 Independent review, CI, merge and the ordinary release.
- [ ] 4.3 Check the refused calls against the upgraded personal service, then sync and archive this change.
