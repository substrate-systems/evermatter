# Design

## Refusal assembly

`_wire_refusal` builds the refusal from the pydantic `ValidationError` of the typed tool's wire model. It collects every `missing` error and the first remaining error of each other field location, in that order, and renders the field paths in the tool's own names. Nested union errors keep the existing `_type_errors` rule: every missing field, then the first other error per field, so a union does not flood the message. `_checked` merges its unknown and missing lists into one refusal. Internal command field names (`item_id`, `expected_item_version` and similar) never appear: the formatter reads only the typed model's fields.

## Where a misplaced field belongs

The lookup reads the `TOOLS` table, which is schema data. For an unknown field name it finds the typed tools whose models declare that name and whose field type accepts the caller's value type. When the current tool declares a field of the same value type under another name, that field is named instead. When nothing fits, the refusal keeps today's close matches. No word list decides meaning: the match is on declared field names and value types only.

## Record and plan item id shape

A row id is `<head>.<version>` (`page_ids.part_id`). A record key is the memory id that `memory_refs.normalize_id` accepts. The typed model for `edit_record` and `edit_plan_item` refuses a value that `normalize_id` accepts as a key, and a value that is neither shape, before translation. Both refusals say to pass the row `id` from the write reply or from `query_records`. The check reads no page: pre-queue validation must not refuse an edit whose row an earlier queued save will create. Binding the id to a row stays at commit, where `ITEM_NOT_FOUND`, `AMBIGUOUS_ITEM` and stale-id refusals keep their current behaviour.

Accepting the key and binding it to the current version was rejected: it would apply an edit to a version the agent never read, which the short-id guard exists to prevent.

## Reply id

The Records and Planning write receipts already carry the row key and its committed version. The reply adds `id = part_id(key, version)` beside them. A reply carries no collection columns, so a collection's own `id` field cannot collide with it, and edit_record and edit_plan_item already accept the short id under `id`. A queued write's reply carries no `id` until it commits.
