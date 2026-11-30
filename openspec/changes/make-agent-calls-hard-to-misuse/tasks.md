# Tasks

## 1. Refusals

- [x] 1.1 Build the typed-tool refusal from every pydantic error, in the tool's own field names, and merge `_checked`'s unknown and missing lists.
- [x] 1.2 Point a misplaced field to the field or tool that takes it, from declared names and value types, with `retry_with` carrying the caller's value.

## 2. Row identity

- [x] 2.1 Refuse a key-shaped or malformed `record`/`item` value in edit_record and edit_plan_item before translation.
- [x] 2.2 Return the committed row id in Records and Planning write replies.

## 3. Proof

- [x] 3.1 Add one table-driven test over every typed write tool: a call missing everything gets one refusal naming every required field; a key-shaped id is refused with nothing queued.
- [ ] 3.2 Replay the observed calls against a served instance and record the replies.
- [ ] 3.3 Run the base-versus-changed replay cases on real models.

## 4. Delivery

- [ ] 4.1 Add the user note.
- [ ] 4.2 Independent review, CI, merge and the ordinary release.
- [ ] 4.3 Check the refused calls against the upgraded personal service, then sync and archive this change.
