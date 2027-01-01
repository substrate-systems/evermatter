## Context

`row_ages` reads when a page of rows last changed, and `record_currency.mark` puts the age and the date-passed note on them. Both know which caller may see an age. Only the flat query, the typed row page and recall's `records` block used them.

## Decisions

### 1. One function marks the replies this change adds

`row_ages.mark_rows` takes the rows of one or more collections and reads all their ages in one statement over the primary key. The typed page, the title lookup and the `subject_records` entry call it. These three replies and the flat query apply the same two disclosure rules through `row_ages.held_links` and `record_currency.mark`:

- A caller whose field plan withholds a field gets no age, and the reply says so once.
- A caller from whom egress can hold back a link reads `changed: "withheld"` on a row that does not show the link.

A title match and a newest row never show a link. For such a caller, each of them in a collection with a link field therefore reads `withheld`.

### 2. The size of a reply includes the ages

A title page and a typed page hold back the largest possible addition for each row before they read it (`row_ages.reserve_bytes`). A `subject_records` entry gets its ages before it is fitted into the packet. Its form without the newest rows also drops the sentence about their ages.

### 3. A typed row carries its id only for the unrestricted owner

A row id names the row's key and its version, so it moves with every write to the row. Beside a withheld age, the id would tell the caller of the write that the age hides. The unrestricted owner always sees the age, so its id never sits beside a withheld one.

A connector that limits the owner confines its writes to the scopes its host grants, so a row it reads whole may still refuse an edit; that owner gets no id either, as in recall's `records` block. For the unrestricted owner, the age statement already reads the version. For any other reader, the id names the version of the values released to that reader. That version costs a read of each whole row, and a page that selects one small field of a large row would be refused. Such a reader gets no id in a typed row. A flat query still gives one, so this rule saves no query: it keeps the typed page and recall's `records` block under one id rule (`records_rows.edits_whole`).

### 4. The id takes the same name everywhere

`collection_refs.place_row_id` holds the rule: `id`, or `row_id` where the collection declares `id`. A typed row can leave out a declared field, so the rule also reads the declared names. Otherwise the row's id would show as the value of that field.

### 5. A `latest` row is marked as a flat query's page row is

That row already carries its key and its version as `record_id` and `item_version`. The id is made of the two, so it tells the caller nothing more. Planning is unchanged.

## Risks / Trade-offs

- **Larger replies.** A row gains an age, and sometimes a note and an id. The reserves keep each reply inside its limit.
- **Entry points kept apart.** The flat query (`row_ages.mark_reply`) and recall's block (`records_rows._ages_held`) still decide on their own whether the caller reads whole rows, over the same shared rule. Moving them onto `mark_rows` is debt this change reports.
- **Unproven benefit.** No real-model run shows that the new ages lead to fewer stale answers. The tests prove the ages and ids are correct.
- **The flat query's own id.** It moves with a write to a link that the caller may not see, as `item_version` does. This change does not alter the flat query.
