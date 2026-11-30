# Design

## Refusal assembly

`_wire_refusal` builds the refusal from the pydantic `ValidationError` of the typed tool's wire model. It collects every `missing` error and the first remaining error of each other field location, in that order, and renders the field paths in the tool's own names. Nested union errors keep the existing `_type_errors` rule: every missing field, then the first other error per field, so a union does not flood the message. `_checked` merges its unknown and missing lists into one refusal. Internal command field names (`item_id`, `expected_item_version` and similar) never appear: the formatter reads only the typed model's fields.

## Where a misplaced field belongs

The lookup reads the `TOOLS` table, which is schema data, and nothing about the caller's value. A first version also ranked this tool's fields by the type of the value, and moved the value into the one free field of that type. Served over MCP, that moved `dry_run: true` into `refresh_presentation`, so an agent that followed the retry committed an edit it meant to preview, and `page: 2` into `limit`. A type says nothing about meaning, so no type decides anything.

For each unknown field the refusal applies one precedence, stated here once:

1. Another typed tool declares the exact name: the refusal names those tools, three at most, then "and N more", and lists no candidates, because the tool answers the question.
2. Otherwise `difflib.get_close_matches` over this tool's own declared field names gives the `candidates`, best first. The names are a closed set that the schema fixes, so this reads spelling and not meaning. With no close match the refusal lists the first five declared names.

A retry is a third, narrower step on top of rule 2. It exists only when exactly one declared field is a close spelling, the call does not already supply it, and the moved call validates against the tool's own model. A close field that is a list takes the single value in a one-item list, which keeps `file` to `files` on `save_evidence`. `limt` to `limit` keeps its retry. A name with no close spelling (`dry_run`, `validate_only`, `page`, `offset`, `note`, `notes`, `id`) gets none.

The refusal travels as `retry_wire`, the field that carries the typed tool's retry arguments as they are, which `agent_refusal` places in `retry.arguments`. It bypasses `capabilities.active_spell_call` on purpose: that seam spells a grouped command's arguments, and the typed tool's own fields have no grouped-command spelling to translate into. This is also why the refusal is an exception to the `return-minimal-agent-replies` rules on naming at most three fields and on spelling every retry through that seam; the spec says so.

## Record key refusal

A row id is `<head>.<version>` (`page_ids.part_id`). A record key is the memory id that `memory_refs.normalize_id` accepts, so any UUID-form value is shaped like one, and the refusal says the value looks like a record key or another memory id, not that it is this record's key. The typed model for `edit_record` and `edit_plan_item` refuses a `record` or `plan_item` value that `normalize_id` accepts, before translation, with a message in the tool's own names: the value looks like a record key or another memory id, the call takes the row `id` from the add or edit reply or from the query tool's row (`row_id` where the collection declares its own `id` field), and nothing was saved. The check reads the value's shape and no page, so it refuses nothing else: a row id that an earlier queued save will create, and any other form that the commit binds (a JSON text naming a record and its item version), still queue.

The operator chose to keep the stale-edit check and refuse the key (2026-11-30): the row `id` carries the version of the row that the agent saw, and a key carries none. Binding a key to the current version was rejected because it would apply an edit to a version the agent never read. The keep-every-write-attempt change keeps identity binding at commit.

## Reply id

The Records and Planning write receipts already carry the row key and its committed version. The reply adds `id = part_id(key, version)` beside them. A reply carries no collection columns, so a collection's own `id` field cannot collide with it, and edit_record and edit_plan_item already accept the short id as `record` and `plan_item`. A queued write's reply carries no `id` until it commits.
