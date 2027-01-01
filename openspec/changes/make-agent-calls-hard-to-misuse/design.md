# Design

## Refusal assembly

`_wire_refusal` builds the refusal from the pydantic `ValidationError` of the typed tool's wire model. It collects every `missing` error and the first remaining error of each other field location, in that order, and renders the field paths in the tool's own names. Nested union errors keep the existing `_type_errors` rule: every missing field, then the first other error per field, so a union does not flood the message. `_checked` merges its unknown and missing lists into one refusal. Internal command field names (`item_id`, `expected_item_version` and similar) never appear: the formatter reads only the typed model's fields.

## Where a misplaced field belongs

The lookup reads the `TOOLS` table, which is schema data, and nothing about the caller's value. A first version also ranked this tool's fields by the type of the value, and moved the value into the one free field of that type. Served over MCP, that moved `dry_run: true` into `refresh_presentation`, so an agent that followed the retry committed an edit it meant to preview, and `page: 2` into `limit`. A type says nothing about meaning, so no type decides anything.

A second version moved a value only under a close spelling and offered it as `retry`. Served over MCP, a close spelling proved to be the opposite field as often as the right one: `no_overwrite: true` pointed at `overwrite`, `replace_first` and `replace_once` at `replace_all`, `skip_missing` at `create_missing`, and `ascending: true` at `descending`. An agent follows `retry` as the call that can succeed, so each of these flipped the caller's meaning. Spelling cannot tell a field from its opposite, and no list of opposites may decide it. So an unknown field gets no `retry` at all: the refusal names what to fix and the caller, who knows what it meant, corrects the call.

For each unknown field the refusal applies one precedence, stated here once:

1. This tool's close spellings: `difflib.get_close_matches` over this tool's own declared field names, three at most, best first. The names are a closed set that the schema fixes, so this reads spelling and not meaning. The message names them first, and they come first in `candidates`.
2. The other typed tools that declare the exact name: three at most, then "and N more". They follow the close spellings in the message.
3. With neither, `candidates` lists this call's missing required fields first, then the tool's other fields in declared order, five at most. With other tools named and no close spelling, there are no `candidates`, because the tool answers the question.

So `edit_record` given `id` lists `record` first, and `edit_plan_item` given `item` names `plan_item` as the nearest field and then add_record and add_plan_item as the tools that take `item`.

The refusal bypasses `capabilities.active_spell_call` because it offers no call to spell. This is also why the refusal is an exception to the `return-minimal-agent-replies` rule on naming at most three fields: it names every missing field. The spec says so.

## Record key refusal

A row id is `<head>.<version>` (`page_ids.part_id`). A record key is the memory id that `memory_refs.normalize_id` accepts, so any UUID-form value is shaped like one. The command refuses such a `record` or `plan_item` value from its shape before the save can queue (`collection_refs.unbindable_row_refusal`), except for an edit that the key alone may name (`take-an-edit-that-names-its-row-by-key`). Where the caller may read a row with that key, the refusal names the row's current id and shows what the row has in the fields that the edit sent (`row_refusal`). A long value is cut and the row's text is never shown; the refusal names such a part and the call that reads it. The read has a time limit. When it ends, and where no readable row has the key, the refusal says that the value is shaped like a key and where the row `id` is found.

The key is refused before the command checks the rest of the edit. So a call with a key and another mistake, such as a value of the wrong type, can cost a second refusal. The check refuses nothing else: a well-formed row id and any other form that the commit binds (a JSON text naming a record and its item version) go on to the commit, which decides whether the row exists.

The operator chose to keep the stale-edit check and refuse the key (2026-11-30): the row `id` carries the version of the row that the agent saw, and a key carries none. Binding a key to the current version was rejected because it would apply an edit to a version the agent never read. The keep-every-write-attempt change keeps identity binding at commit.

## Reply id

The Records and Planning write receipts already carry the row key and its committed version. The reply adds `id = part_id(key, version)` beside them. A reply carries no collection columns, so a collection's own `id` field cannot collide with it, and edit_record and edit_plan_item already accept the short id as `record` and `plan_item`. A reply that did not commit carries no `id`.
