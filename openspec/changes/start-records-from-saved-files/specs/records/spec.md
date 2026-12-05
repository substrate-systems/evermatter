## ADDED Requirements

### Requirement: An import preview works without a collection

`records.import` with `mode: "preview"` and a `source_ref` SHALL accept a call without a `collection`, a `format` or a `mapping`, under the same authority and time limit as a preview with one. It SHALL derive the format from the file. It SHALL write nothing.

#### Scenario: A caller who is not the owner

- **WHEN** a caller who may not preview today sends a preview without a collection
- **THEN** the reply is the refusal that a preview with a collection gives

### Requirement: A preview finds the file's tables

A preview without a row path SHALL list the file's tables with the ready preview call for each, and SHALL go on with the table when the file has one. For a table it SHALL report its rows, fields, nested shape, time fields and errors as a preview does today. A count from a read that the time limit stopped SHALL say "at least".

#### Scenario: A file with two tables

- **WHEN** an agent previews a saved JSON file with two tables and no row path
- **THEN** the reply lists both tables, each with its row count and the preview call that names its row path

#### Scenario: A file without a table

- **WHEN** an agent previews a saved JSON file that holds no array of objects
- **THEN** the reply says that the file holds no table

### Requirement: A preview names the collections that hold the same rows

A preview of a table without a `collection` SHALL look up the values of the table's key candidates in the Records collections whose natural key is one field of the same type, or of type `number` for an integer candidate, and SHALL list at most 5 collections where values match, with the number that match.

#### Scenario: Another file about the same rows

- **WHEN** a collection holds 24 modules and an agent previews a file of another shape that holds the same 24 ids
- **THEN** the reply says that the collection holds 24 of 24 ids, gives the preview that drafts its extension and drafts no create

### Requirement: A listed collection says whether its rows agree

For the matched rows of a listed collection, the reply SHALL count those that hold the stored value in a field that both name alike, beside the key, whose values all differ in the file. It SHALL name only the fields that agree, and SHALL offer no call for a collection where rows compare and none agrees.

#### Scenario: Two lists numbered from 1

- **WHEN** a collection holds 20 countries with `id` 1 to 20 and a `name`, and an agent previews 4 venues with `id` 1 to 4 and a `name`
- **THEN** the reply says that no matched row agrees on `name`, offers no call for the countries and drafts the create

#### Scenario: A flag agrees by chance

- **WHEN** the countries and the venues also both have a boolean `active` that holds the same values
- **THEN** the reply compares only `name`, says that no matched row agrees on it and offers no call for the countries

### Requirement: The list of matching collections is a hint

For a listed collection the reply SHALL carry one preview call through each saved import that has the same format and row path and takes its key from the matching path, with the mapped paths that the table lacks, fewest first. It SHALL carry the preview that drafts an extension when the table has paths that no such import maps, and SHALL name those paths. The server SHALL NOT refuse a call because of the list. When the time limit stops the search, the reply SHALL say that the list is partial.

#### Scenario: A newer export finds its collection

- **WHEN** a collection was made from an earlier export and an agent previews a newer export of the same shape
- **THEN** the reply names the collection with its matching ids and the ready call through the saved import

#### Scenario: Another file with the same format, row path and id

- **WHEN** a collection was made from a CSV file with `id`, `name` and `credits`, and an agent previews a CSV file with `id`, `name`, `kind` and `hours`
- **THEN** the reply carries the call through the saved import with `credits` as absent, and the extension preview with `kind` and `hours` as new

#### Scenario: A newer export leaves out an empty field

- **WHEN** a saved import maps `note` and no row of the newer export has a `note`
- **THEN** the reply carries the call through the saved import with `note` as absent, and no extension call

#### Scenario: Two lists of one shape

- **WHEN** a collection holds countries as `id` and `name` and an agent previews venues as `id` and `name` with no equal id
- **THEN** the reply does not name the countries collection


### Requirement: A refresh call names what it clears

Each call through a saved import SHALL name the fields that the refresh would clear and on how many of the matched rows read, because a refresh rewrites every field that its mapping names.

#### Scenario: A refresh clears a field

- **WHEN** a saved import maps `note`, and one matched row of a newer export lacks `note` while its stored row holds one
- **THEN** the call through the saved import says that it clears `note` on 1 matched row

### Requirement: A preview drafts a collection from a table

A preview of a table without a `collection` SHALL return a `records.create` call that is ready to send as it is, and the start call to send after it. The create SHALL carry `automatic: true` when the effective `proactive_capture` is `silent`, and SHALL NOT carry it otherwise. The title SHALL be the preview's `title`, or come from the file's name and the row path.

#### Scenario: Three calls make a collection

- **WHEN** an agent previews a table of 18 fixtures, sends the drafted create and then the start call, changing nothing
- **THEN** the collection holds the 18 rows, and a newer file imports through the saved import by name

#### Scenario: Two tables of one file

- **WHEN** an agent drafts a collection from each of the tables `home.players[]` and `away.players[]` of one file and names no title
- **THEN** the two drafts have different titles and manifest paths

#### Scenario: The person confirms the create

- **WHEN** the effective `proactive_capture` is `advisory`, and the agent sends the drafted create and the start call after the person confirms
- **THEN** the collection is created and holds the rows

### Requirement: A preview drafts no create where the rows may be kept

While the list of matching collections is partial, a preview without a `collection` SHALL draft no create and SHALL give the same preview call to send again. When matched rows of a listed collection agree on a field whose values all differ in the file, it SHALL draft no create, SHALL lead with that collection's call, and SHALL give the preview with `draft: "create"` that drafts one.

#### Scenario: The search does not finish

- **WHEN** the time limit stops the search for collections that hold the table's ids
- **THEN** the reply says that the search did not finish, drafts no create and gives the same preview call, and the preview that asks for the create

#### Scenario: A collection holds the ids

- **WHEN** an agent previews a file whose ids a collection holds, whose rows hold the stored `label` of each matched row, and the collection's extension preview is listed
- **THEN** the reply drafts no create, leads with that extension preview, and gives the preview that drafts a create

#### Scenario: Only the ids are shared

- **WHEN** a collection holds countries with `id` 1 to 20 and a `name`, and an agent previews 4 fixtures with `id` 1 to 4, `home` and `away`
- **THEN** the reply lists the countries with their calls, does not lead with them and drafts the create

### Requirement: A collection that is not live offers no call

A listed collection SHALL carry its lifecycle. A collection whose lifecycle has a status that is not of the `live` class in the statuses registry SHALL offer no call and SHALL NOT lead the reply.

#### Scenario: A retired collection holds the rows

- **WHEN** an agent retires the collection that holds an export's rows and then previews the same export
- **THEN** the reply lists the collection as retired, offers no call for it and drafts the create

#### Scenario: A collection with another live status holds the rows

- **WHEN** the collection that holds an export's rows has the lifecycle `published` and an agent previews the same export
- **THEN** the reply leads with that collection's call and drafts no create

### Requirement: A drafted manifest holds the table's fields and mapping

A drafted manifest SHALL declare one field for each path outside nested arrays that holds a text, number, boolean or a list of those, and the fields that a `time` mapping names, and SHALL save the mapping under `imports`. Fields that the mapping names SHALL keep their names and paths.

#### Scenario: The agent names a field

- **WHEN** the mapping in the preview names `venue` for the path `place.name`
- **THEN** the draft uses `venue` for that path and drafts the other fields

### Requirement: A drafted collection has a key from the rows

A key candidate SHALL be an integer or text field, other than a date or a date-time, that every row read fills with a different value. The draft SHALL take the `natural_key` that the preview names, else the first candidate in column order without spaces in its values, else the first candidate. It SHALL list the other candidates, and its `next` SHALL say that the key cannot change and ask to check it in the file before the create. Without a candidate, it SHALL say so and draft nothing.

#### Scenario: A title is unique by accident

- **WHEN** 9 notices each have a different `title`, a different `score` with decimals and an integer `id`, in that order
- **THEN** the draft's key is `id`, and the reply lists `title` as another candidate and does not list `score`

#### Scenario: An integer is unique by accident

- **WHEN** 2 modules have the codes `m1` and `m2` under `id` and the integers 3 and 5 under a later `credits`
- **THEN** the draft's key is `id`

#### Scenario: An id with spaces

- **WHEN** 3 books have call numbers such as `QA 76` under `call_no` and one-word titles under `title`
- **THEN** the draft's `next` names `call_no` and `title` and asks to check the key in the file before it asks for the create

#### Scenario: No field can be the key

- **WHEN** every field of a table repeats a value or is empty in some row
- **THEN** the reply says that no field can be the key and carries no create call

### Requirement: Drafted types come only from the values

Every JSON number SHALL be drafted as `number`, except an integer key, which SHALL be `integer`. A path whose values have mixed types SHALL be left out of a draft and listed. CSV text SHALL give a type other than `string` only when every filled cell parses as it. A date-time text SHALL be drafted as `string`, with no zone or day guessed.

#### Scenario: A refresh with a fraction

- **WHEN** a field held whole numbers in the first file and holds 2.5 in a newer file
- **THEN** the newer file imports through the saved import with no rejected row

#### Scenario: A code that looks like a number

- **WHEN** a CSV column holds `12` in most rows and `12a` in one
- **THEN** the draft types it as `string`

### Requirement: A draft names its fields and its limits

Two paths that would give one field name SHALL each take the parent's name in front. A draft SHALL hold at most 64 fields and SHALL list the paths beyond them. The reply SHALL say whether the draft was made from the whole table, and if not, what stopped the read.

#### Scenario: Two names in one row

- **WHEN** the rows hold `name` and `teacher.name`
- **THEN** the draft has two fields with different names, each mapped to its own path

#### Scenario: A row that does not parse

- **WHEN** the 151st element of a JSON table does not parse
- **THEN** the reply says that the draft comes from the first 150 rows because the next row does not parse

### Requirement: A preview drafts the extension of a collection

A preview with a store collection, an unsaved mapping and `draft: "revise"` SHALL return a ready `records.revise` call that adds the drafted fields which the collection lacks and saves the mapping, and that changes nothing else in the manifest. It SHALL map the natural key, from the path that the mapping names or from the candidate whose values match the most stored keys. The reply SHALL say how many of the rows read match a stored row and how many an import would insert.

#### Scenario: A second file fills its own fields

- **WHEN** a collection holds modules with `id`, `name` and `credits`, and an agent previews a second file with `id`, `name`, `kind` and `hours`, then sends the drafted revise and the start
- **THEN** the rows with the same `id` gain `kind` and `hours`, every stored `name` and `credits` stays, and the preview said that `name` was left out

#### Scenario: Some rows do not match

- **WHEN** the second file holds 24 rows and 18 of their ids are stored
- **THEN** the preview says that 18 rows match and 6 would be inserted, before any call that writes

### Requirement: An extension draft protects what the collection holds

A drafted field whose name the collection declares SHALL be left out and listed, unless the mapping names it. While an import into the collection is running, or is paused and still bound to the current manifest, the reply SHALL give its status call instead of a revise call.

#### Scenario: A stranded job holds nothing back

- **WHEN** a paused import was bound to an earlier version of the manifest
- **THEN** the reply carries the revise call

#### Scenario: An import is paused

- **WHEN** an import into the collection is paused and still bound to the current manifest
- **THEN** the reply says so and gives its status call instead of a revise call

### Requirement: An extension draft says when it cannot be used

When the collection has a key of several fields, is derived, cannot be edited in place, or no candidate matches a stored key, the reply SHALL say so and draft nothing. Any other preview of a collection SHALL draft nothing. With a draft, the reply SHALL state what the effective `proactive_capture` allows the agent to do with it.

#### Scenario: A refresh through a saved import

- **WHEN** an agent previews a newer export through the collection's saved import
- **THEN** the reply drafts no revise

#### Scenario: No key matches

- **WHEN** no candidate in the file matches a stored key and the mapping names no path for the key
- **THEN** the reply says so and carries no revise call

#### Scenario: Advisory capture

- **WHEN** the effective `proactive_capture` is `advisory`
- **THEN** the reply says to propose the extension to the person and to send it after they confirm
