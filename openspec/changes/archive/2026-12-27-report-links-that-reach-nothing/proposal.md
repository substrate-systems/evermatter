## Why

Owners can inspect one collection's references. They need a health check across stored collections before deciding which row links to repair.

## What Changes

- Add the opt-in `row_link_reach` audit for declared references and links, including those in child tables.
- Report confirmed failures and say when a field or collection could not be checked.
- List links to unavailable collections with the rows that hold them.

## Capabilities

### Modified Capabilities

- `action-first-audit`: Report links that lead nowhere in declared fields of stored collections.
- `structured-collections`: Open a row link that names a file other than a page.

## Impact

The owner-only audit reads collections and borrows the published page index. It takes no new arguments and performs no writes.

The check decides with the resolver that every read of a row uses, so a link that it reports as leading nowhere leads nowhere in an ordinary read too. It can report less than a read finds: it does not walk the vault when the page index is not ready. That resolver now also opens a link that names a file other than a page, such as a PDF, for each reader who may see the file. A file that the reader may not see answers like one that does not exist.
