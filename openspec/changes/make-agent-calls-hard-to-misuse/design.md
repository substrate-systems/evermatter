# Design

## Refusal assembly

`_wire_refusal` builds the refusal from the pydantic `ValidationError` of the typed tool's wire model. It collects every `missing` error and the first remaining error of each other field location, in that order, and renders the field paths in the tool's own names. Nested union errors keep the existing `_type_errors` rule: every missing field, then the first other error per field, so a union does not flood the message. `_checked` merges its unknown and missing lists into one refusal. Internal command field names (`item_id`, `expected_item_version` and similar) never appear: the formatter reads only the typed model's fields.

## Where a misplaced field belongs

The lookup reads the `TOOLS` table, which is schema data. For an unknown field name it finds the typed tools whose models declare that name and whose field type accepts the caller's value type. When the current tool declares a field of the same value type under another name, that field is named instead. When another typed tool takes the field, the refusal names that tool and does not also list this tool's same-type fields. Otherwise it lists every free field of this tool that takes the value's type, up to five, a required field that the call lacks first. When nothing fits, the refusal keeps today's close matches. A moved field rides in `retry` only when the moved call validates against the tool's own model, which means the move also supplies every missing required value. No word list decides meaning: the match is on declared field names and value types only.

## Record key refusal

A row id is `<head>.<version>` (`page_ids.part_id`). A record key is the memory id that `memory_refs.normalize_id` accepts. The typed model for `edit_record` and `edit_plan_item` refuses a `record` or `plan_item` value that `normalize_id` accepts, before translation, with a message in the tool's own names: the value is the record's key, the call takes the row `id` from the add or edit reply or from the query tool's row (`row_id` where the collection declares its own `id` field), and nothing was saved. The check reads the value's shape and no page, so it refuses nothing else: a row id that an earlier queued save will create, and any other form that the commit binds (a JSON text naming a record and its item version), still queue.

The operator chose to keep the stale-edit check and refuse the key (2026-11-30): the row `id` carries the version of the row that the agent saw, and a key carries none. Binding a key to the current version was rejected because it would apply an edit to a version the agent never read. The keep-every-write-attempt change keeps identity binding at commit.

## Reply id

The Records and Planning write receipts already carry the row key and its committed version. The reply adds `id = part_id(key, version)` beside them. A reply carries no collection columns, so a collection's own `id` field cannot collide with it, and edit_record and edit_plan_item already accept the short id as `record` and `plan_item`. A queued write's reply carries no `id` until it commits.
