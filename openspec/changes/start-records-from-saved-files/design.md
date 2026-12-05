# Design

## Context

1. **A save already parses the file.** When a JSON, CSV or TSV file is preserved, the server parses up to 1 MiB of it and writes a source page with the format, the hash, the row count and the JSON field names (`source_inspection.py`). For JSON it describes one array: the whole file, or an array under one of six key names. A reader who may not read the file may still find its card.
2. **An import preview already knows a lot.** It reads the first 100 rows for paths, types and nested shapes. With a valid mapping it passes every row through the job's own rules and counts how many would be inserted and how many match stored rows (`importer._preview`). It needs a collection, and it is owner-only: the caller must own the whole vault. It has one second for the whole call.
3. **A collection can hold its mapping.** A named entry under `imports` in the manifest lets a newer file of the same kind import by name.
4. **Field drafts exist for one row.** `add_record` with `new_collection` drafts a minimal manifest, and `new_fields` drafts the `records.revise` call that adds fields to one.
5. **The automatic limits are an allowlist.** A create with `automatic: true` may hold only a minimal manifest's keys, which leaves out `imports`. It may have at most 12 fields, and the vault at most 3 such creations in 24 hours.

## Goals and non-goals

Goals:

- An agent that saves an export learns from the reply which tables it holds.
- The agent does not write a schema or a mapping by hand for a table whose rows carry their own id.
- Silent capture allows the collections that real rows need.

Non-goals:

- The server creates no collection on its own. Most tables in an export are lookup lists that nobody will ask about, and the agent judges that.
- No new write operation, transaction or undo. A combined create and import was considered and left out: the create runs on its own writer and its publication can stay pending, so one call could not promise both.

## Decisions

### 1. The save reply names the tables

A table is an array of two or more objects, at any depth that an import row path can name, or the rows of a CSV or TSV file. The server finds it by structure and never reads a key name or a value as a word.

When a save stores a JSON, CSV or TSV file, through any door, its reply lists at most 20 tables, each with its row path and row count, largest first, and says how many more there are. It uses the parse that the save already makes, with the same limits. A Source save keeps the file without parsing it, so its door inspects the staged copy once, before the save installs it, with the same limits. For a file over 1 MiB, which the save does not inspect, the reply says so and gives the preview call. A preview streams a CSV file, but it parses a JSON file whole to list its tables and does so up to 8 MiB. So for JSON the reply states that limit and that a larger file needs its row path in `mapping.rows`.

Each table has the ready preview call where a collection store exists, the format can be imported and the caller may preview. TSV has no importer, so its tables have none. Where the tables have the call, the reply's text leads with the rule of decision 5 for the vault's capture setting.

An `imports.file` run files text data as Source pages. Its finished reply lists the tables of the files that it filed. It reads the files in filing order until it has read 8 MiB, lists at most 20 files, and gives the number of files that it did not check. A preview call names the file that adoption stored beside its page, else the page that holds the file.

A Source save of text keeps no file, and an import reads only a kept file. So when the text as a whole holds tables, its reply names how many and the row count of the largest, and gives no preview call. The text holds tables when it parses whole as JSON that holds a table, or as CSV with a header and at least two rows that all have the same two or more fields. Two lines of prose with commas are not one. Where the caller may preview, the reply's text leads with the rule of decision 5, then names the evidence save that keeps the same text as a file, whose reply lists each table with its preview. This tests the text's shape with the two parsers, not its meaning: whether the table is worth keeping stays the agent's call under that rule. A save that reuses a Source, keeps text for custody only, or holds more than 1 MiB names no table.

The dataset card does not change. A nested path can hold data, such as an address used as a key, and a reader who may not read the file may find the card. The reply goes only to the caller that sent the file.

`query_dataset` does not change. It keeps its own choice of the array to read, because stored citations and dataset collections rest on that choice.

### 2. A preview without a collection

`records.import` with `mode: "preview"` and a `source_ref` takes no `collection`, no `format` and no `mapping` when the caller has none. The server derives the format from the file. The authority is the preview's own today: owner-only, and the file's release check.

- **Without a row path**, the reply lists the file's tables with the preview call for each. When the file has one table, the reply goes on as if the call had named it.
- **With `mapping.rows`**, the reply has the sections that describe rows today: fields, nested shape, time fields and errors. It adds `collections` and `draft`.

A count from a read that the time limit stopped says "at least".

`collections` lists the Records collections that already hold some of these rows. The server takes the first 500 values of each key candidate, for at most 5 candidates. It looks them up in each collection whose natural key is one field of the same type, through the natural-key index. An integer candidate also matches a key of type `number`, because `new_collection` types every JSON number as `number` and both types store a whole number alike. The search runs as soon as the first 500 rows are read, before the rest of the file, so a long file cannot use up the time that the search needs. Reading those rows and searching have their own half second from their start, or the rest of the call's second when that is longer, so a slow resolution of the file cannot use it up either. It lists a collection only when values match, with the count: "Modules holds 24 of 24 ids". It compares the rows of the 12 collections with the most matches, because many lists number their rows from 1 and the one that holds these rows need not hold the most ids. It lists at most 5 of them, those whose rows agree most first, and says how many more it found. A comparison cut short by the time limit makes the search partial. A file of another shape that shares the ids is found this way. But ids that number rows from 1 match every other list numbered so. So for each matched row the reply also checks the fields that the file and the collection name alike, beside the key. It checks only a field whose values all differ in the file, because such a field identifies a row, while a flag or a category agrees by chance. It counts the rows that hold the stored value in at least one of them, and names only the fields that agree. When rows compare and none agrees, these are other rows with the same ids, and the reply offers no call for that collection. When no such field is in both, the ids alone show nothing: the reply lists the collection with its calls and does not lead with it. Nothing is refused because of the list.

Each listed collection has the ready preview calls that could be right, and the facts to choose by:

- **A refresh.** One call for each saved import that has the same format and row path and takes its key from the matching path. Each names the mapped paths that this table lacks, and the import with the fewest comes first. A refresh rewrites every field that its mapping names, so a matched row that lacks a path loses its stored value. Each call therefore names the fields that it would clear and on how many of the matched rows that the lookup read. An older export's import usually lacks none or a few, because exports often leave out empty values and an import accepts a row without them.
- **An extension.** The preview that drafts one (decision 3), when the table has paths that none of these saved imports maps, or when no saved import fits. The reply names those paths.

Two files about the same rows can share a format, a row path and an id. So the server does not choose between a refresh and an extension. A file of the same kind shows few absent and few new paths, and another file shows many of both. Every call is a preview, so a wrong choice shows its effect before anything is written.

### 3. The draft

The draft is the next call, ready to send.

- **Without `collection`**, it is `records.create` with a manifest path, a manifest text and a `why` that names the file. It carries `automatic: true` under silent capture only, because under the other settings the person asks for the create or confirms it, and the server refuses `automatic` there.
- **With an existing store collection, an unsaved mapping and `draft: "revise"`**, which the extension preview of decision 2 carries, it is `records.revise` with the current guards and the manifest with the new fields and the new saved import. Every other byte of the manifest stays, by the rule that `new_fields` uses. No other preview of a collection drafts, so a refresh through a saved import and an agent's check of its own mapping stay as they are today.

The server drafts from every row that it reads within the preview's time limit. The reply says whether that was the whole table, and if not, whether the time limit or a row that does not parse stopped the read. The rules:

- **Title.** The preview takes a `title`. Without one, the title is the file's name without its extension: the name it was handed over with, which its page records, because a Source keeps the file under a dated name. It is followed by the last name of the row path when the file has several tables, and by as many names before it as it takes to differ from the file's other tables. The manifest path comes from the title as it does for `new_collection`. A title that names a collection gets a number, and the reply says so.
- **Fields.** One for each path, outside nested arrays, that holds a text, number, boolean or a list of those in at least one row. A path that is always empty or null is left out. The draft also declares the fields that a `time` mapping names.
- **Types.** JSON values give the type. Every JSON number is `number`, as `new_collection` types it, because a newer file may hold a fraction where this one has a whole number. Only an integer key is `integer`. A path whose values have mixed types is left out and listed. CSV text gives `number`, `boolean` or `date` only when every filled cell parses as that type, and `string` otherwise.
- **Times stay as they are.** A date-time text is drafted as `string`. The server does not guess a zone or a day. The preview's `time` section lists such paths, and the agent adds a `time` mapping and previews again when it knows the zone.
- **Names.** A field takes the last part of its path, made a valid field name. When two paths would have one name, each takes its parent's name in front.
- **The key.** A key candidate is a field that every row read fills with a different value and that is an integer or a text. Decimals, booleans, lists, dates and date-times are never candidates. The draft takes the first candidate in column order whose values have no spaces, else the first candidate. In a short table a later field is often unique by accident, such as an integer count, so the reply lists the other candidates and says that a collection's key can never change. Spaces mark a title or a name more often than an id, but an id can hold them, such as the call number `QA 76`, and the values' shape cannot tell the two apart. So when there is another candidate, `next` asks the agent to check the key in the file before it sends the create. The agent picks one with `natural_key` in the preview. When there is no candidate, the reply says so and drafts nothing, because a collection without a key would store each refresh twice.
- **An existing collection.** The key is always mapped, from the path that the mapping names, else from the candidate whose values match the most stored keys. The reply says how many of the rows read match a stored row and how many do not, before anything is written. An import would insert the rows that do not match. A drafted field whose name the collection already has is left out and listed: two files often use one name for different things. The agent names it in the mapping when they mean the same.
- **What the agent names stays.** Fields that the mapping already names keep their names and paths, and the draft adds the rest. So the agent renames a field by naming it and previewing again.
- **Too many fields.** A mapping takes at most 64. With more, the draft holds the first 64 and the reply lists the rest.
- **Invalid rows.** The drafted import has `on_invalid: skip`, so one bad row does not stop the others. The job already counts and lists rejected rows.
- **The saved name** is the file's name without its extension, made a valid name, with a number when it is taken. A collection holds at most 16 saved imports. When it is full, the reply says so and gives the start call with the whole mapping instead of a name.

The reply says "no draft" with the reason when the server cannot make one: the collection has a key of several fields, is derived, or has a manifest whose fields cannot be edited in place; or no candidate matches a stored key. Without a collection, it drafts no create while the search for matching collections is partial, because a collection that the search did not reach may hold these rows. It says that the search did not finish and gives the same preview call to send again, and the preview with `draft: "create"` for a host where the search keeps running out of time. Nor does it draft a create when the matched rows of a listed collection agree on a field that identifies a row (decision 2), because a create would split the rows in two. Then `next` leads with that collection's call. The reply also gives the same preview with `draft: "create"`, which drafts the create for an agent that has a reason to keep the rows apart.

The reply ends with the `records.import` start call that uses the saved name, to send after the create or the revise.

A revise changes the manifest, and an import job is bound to the manifest that it started with. When an import into the collection is running, or is paused and still bound to the current manifest, the reply says so and gives its status call instead of the revise call. A paused job that an earlier revise left behind can never continue, so it does not hold an extension back.

Extending a collection follows the same setting as creating one. The server checks the setting on a create with `automatic: true`, and it does not check it on a revise, which is today's confirmed path. So a draft's `next` leads with the rule of decision 5 for the current setting, the same text that a save reply leads with.

### 4. The automatic limits

This change edits them in `capture-structured-work-automatically`, where they are stated:

- A field that a saved import of the collection fills does not count toward the 12. The limit exists because a field that an agent guesses costs every later row. An imported field holds real values. The manifest itself answers which fields those are, at creation and at each later addition.
- The allowlist admits `imports`. Every other key stays refused.
- The daily limit is 10 instead of 3, for every automatic creation. It is a stop for a loop. One export often holds several tables, so 3 refuses correct work. Ten is a judgement, not a measurement.

An agent could name an import that no file fills. The limits are not a security boundary, as that change already says. The inventory still reports which collections were created automatically.

To undo a creation, the agent retires the collection with `records.revise`, as today. Its rows and its file stay.

### 5. Teaching it

The save reply's text carries the rule for the vault's capture setting and leads with it, so an agent without the skill gets it too. Under silent capture: keep each table that the person will likely ask about or refresh, without asking, and say so in one sentence. Leave lookup lists and settings alone. Keep nothing only when the person said not to file or enter anything from the file; a request to keep or save the file is not that. Under advisory capture, propose it and send the calls after the person confirms. Under off, keep a table only when the person asks. One table in the code holds the rule. A draft's `next` states it, and the served contract and the shipped skill point to it without restating it, so they cannot drift apart.

## What is left out, and what it costs a person

- **A later conversation is not told.** If the agent ignores the reply, or files arrive through a browser with no agent, they become tables only when an agent previews them. A good notice must know which tables are worth a person's attention, and nothing shows that yet.
- **Importing only the rows that match.** An extension also inserts the rows that the collection does not hold. The preview says how many before the agent decides.
- **Joins across files that do not share the row's id**, and rows spread over one file each.
- **Rows that a newer export drops.** They stay, and look current.
- **A second file that gives a shared name another meaning in every row**, such as a `name` that holds a session where the collection holds a person. Its ids match, but the reply offers no call, and the agent previews against the collection with `draft: "revise"` itself.
- **A file about the same rows that shares only the ids with its collection**, or only fields whose values repeat, such as a newer export of an id and a count. The reply lists the collection with its calls but drafts the create, and the agent sends the listed call when the file is of the same kind.
- **TSV files, spreadsheets and objects keyed by id.** The importer reads none of them as rows.
- **Hiding a retired collection from the collection list.** It is still listed, with its lifecycle, but a collection whose lifecycle has a status that is not live offers no call and never leads, so the create is drafted.

## Running and maintenance cost

The save reply costs one walk over a document that is already parsed, and a Source save one read of its staged copy, at most 1 MiB. The `imports.file` reply reads at most 8 MiB more, once per run. A preview keeps its limit of one second for the whole call, except that the lookup keeps its own half second when resolving the file used the second. An extension draft reads after the survey, so it keeps the same half second for its first 500 rows. `collections` is the new cost: at most 2,500 indexed lookups for each collection with a matching key type, one read of the stored manifests, and the stored values of at most 500 matched rows in each of the 12 compared collections. It stops at the time limit and says which part it did not check. `records.revise` validates every stored row once under the writer's lock, as it does today.

The build measures a save with a 1 MiB data file, and a preview in a generated vault with 20,000 pages and 300 collections, before and after on the same instrument. It also runs a drafted revise on a collection of 50,000 rows, to see what the existing operation costs there.

## Tools considered

- **Frictionless** infers table schemas and types. It does not find arrays inside nested JSON or propose keys, and the draft must be in Evermatter's own manifest form in any case.
- **GenSON** infers the shape of JSON, without counts or uniqueness.
- **DuckDB** would add a second SQL engine to every process.

The preview's own sampler already gives paths, types and nested shapes. The new code is the table walk, the key candidates and the draft.

## Risks

- **Agents may import lists that nobody needs.** The real-model check counts how often they do. If it is often, the rule in decision 5 changes before release.
- **A draft can look better than it is.** It is made from one file. The agent sees the fields and one sample value for each, and may change them before it sends the call.
