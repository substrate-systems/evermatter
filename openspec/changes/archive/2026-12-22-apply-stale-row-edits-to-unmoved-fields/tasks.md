# Tasks

## 1. Apply a stale edit when nothing it writes moved

- [x] 1.1 Hold the merged edit to the version the id names, in the one function that every update prepares through, and bind the current version when nothing the edit writes moved.
- [x] 1.2 Keep the named version in the edit's receipt as `named_item_hash`, and show it in row history, also with `new_fields`.
- [x] 1.3 Name the stale id and the applied id in the reply, and the moved fields in the refusal.
- [x] 1.4 Apply the same check in the busy save before it queues, and check its values as for a current id.
- [x] 1.5 Prove it: an edit of another field applies and history keeps both versions; an edit whose own field, held field, past value, corrected write or body moved is refused; a busy edit queues only when the save would apply it.
- [x] 1.6 Count a removed field as written and as moved, also when a held candidate or a busy save carries the removal.
- [x] 1.7 Check a row that adds fields under them before they are declared, directly and in the busy save, and end a save whose row only its commit refuses as that refusal, never as saved.
- [x] 1.8 Check that row with the values its save writes: measured values converted, a resumed held candidate merged and deleted fields removed, also for a busy save without new fields.

## 2. Name a page by its bare id or the first part of its short id

- [x] 2.1 Try both after the specified steps, and refuse a first part that several visible pages share.
- [x] 2.2 Prove it: both forms read and edit the page, a title spelled like an id keeps its page, and a page the caller may not see is not counted.
