# Proposal

## Why

An agent that fills in a field for the first time has only the tool text.
For three fields that text does not say which values they take, so agents send a form that they know from elsewhere and get an error that does not help them.

- `options.aggregate` of `query_records` and `query_plan_items` takes a string, such as `group:status`. The text says only "aggregate". Agents send an object with `group_by` and `count`, and learn only that a string was expected.
- `options.scope` of `search_memory` takes one of three values. Agents send a folder or a kind of content, and the refusal does not name the field that takes it.
- `create_note` needs more fields for some types than for others. An agent learns this from the refusal.

## What Changes

- The tool text names the forms of `aggregate`, the values of `scope` and the fields that each note type needs beyond the common ones. The last text is made from the note type registry.
- An object in `aggregate` that means exactly one of the string forms is read as that form. Every other object is refused. Where the typed query of `query_records` can answer it, the refusal holds the complete call, with the caller's columns, filters and dates.
- A `scope` that is none of the three values is refused with the field that takes it and its value, when there is such a field. When the value names a folder inside the one that the field takes, the refusal names the part that the field leaves out.
- `read_instructions` on `create_note` also names the needs of the types that a vault adds.

To make room, the texts of other fields are shorter. That a new key registers itself now stands at `project` of `create_note` and no longer at `projects`; the list for OpenAI apps keeps it at `projects`. The text of `more` in `query_records` still says that it is a token.

## Alternatives

- **Translate every object to the typed query.** Its reply has another form, and a collection that is kept in files does not answer it. The caller would get a different kind of answer than the field gives.
- **Read a folder in `scope` as a filter.** That narrows a search without saying so.
- **Fill in the fields of a note.** A save keeps its rules. Evermatter does not know the date on which an experiment started.

## Capabilities

### Modified Capabilities

- `command-surface`: what these three fields say and how another form is read or refused.

## Impact

Each string that `aggregate` took before is read as before. No save, stored file or setting changes.
The object is read before the query starts. So a saved view, the collection store, a collection in files and the Rust read engine all get the same string.
