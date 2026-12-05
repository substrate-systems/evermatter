# Proposal

## Why

People save exports as files: a library's loan list, a club's fixtures, the notices of a residents' association. Each file holds rows that have ids. Once they are Records, a person can ask across them, add their own fields and refresh them from a newer export. Today the rows stay in the file unless the person asks, for three reasons:

- **Nothing says that a saved file holds tables.** The save reply names the file and stops.
- **The agent must write everything by hand.** `records.import` previews a file only against a collection that exists. So the agent reads the rows itself, writes a schema and a mapping, and revises the collection again to save the mapping.
- **The automatic limits refuse correct work.** Under silent capture an agent may create a collection without asking. But the server refuses a saved import in it, more than 12 fields, or a fourth creation in a day. One export often holds several tables, and some are wide.

## What Changes

- **The save reply names the tables.** For a JSON, CSV or TSV file it gives each table's path and row count, with the ready preview call.
- **A preview drafts the calls.** `records.import` `preview` works without a collection. For a table it returns a ready `records.create` call, with the fields typed from the rows, a key and a saved import. When collections already hold some of the file's ids, it names them. When their rows also agree on a field that identifies a row, it drafts no create unless the agent asks for one. For such a collection it returns the ready `records.revise` call that adds the fields the collection lacks, and says how many rows would match. The agent reviews the draft and sends it. Then it starts the import by the saved name.
- **The automatic limits leave room for real rows.** A field that a saved import fills does not count toward the 12 fields, the manifest may hold `imports`, and the daily limit becomes 10.

Creating, revising, importing and retiring stay the calls that they are today, with their authority, history and retries. This change adds no new way to write.

It builds on `keep-fields-an-import-does-not-name`: a second file's import fills its own fields and leaves the first file's alone.

## What a person gets

An agent that saves an export sees its tables in the reply. A table that stands on its own takes three calls: preview, create and start. A file that shares its rows with a collection takes four: the same preview, a preview against that collection, revise and start. A table whose rows need a value from a third file, or whose rows are spread over one file each, still needs the agent's own work.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `records`: an import preview works without a collection and drafts the create or revise call.
- `structured-source-preservation`: a save reply names the file's tables.

The active change `capture-structured-work-automatically` owns the automatic limits, so this change edits them there.

## Impact

The code is `source_inspection.py` and the save replies, the importer's preview with its routing and request shape, and `automatic_collection.py`. The change adds no store schema, operation, model call, timer or service.

The drafts need a collection store. A vault without one, which includes every Cloud cell today, gets the tables in the reply, and no ready import call.
