## Why

A person who brings a large export into Evermatter finds its chats by their words at once. By meaning they find a chat only when all of it has been encoded, and the encoding of a large export takes hours. Until then a question in other words than the chat's own finds nothing of the import, and the person concludes that the import failed.

## What Changes

- While many pages wait, as after an import, the background work first encodes the opening of each page, and then the rest. So most chats can be found soon by the subject that they open with, and by all that they say later.
- A page with only its opening encoded still counts as waiting. The search counts it so, and its opening never lowers its own rank. Other pages with an opening can rank above it.
- Notes that are saved while an import is encoded still go first, in full.
- The opening is one short passage of the title and the first words. The full encoding replaces it.

## Capabilities

### Modified Capabilities

- `find-recall-efficiency`: the order in which a large import becomes findable by meaning, and what a search says meanwhile.

## Impact

The drain in `vault_store/vectors.py`, one small new table in the vector sidecar, and the passage search, the joined rank and the count of waiting pages in Python and in the Rust engine. It lands after the change that puts new saves before an import. No present table changes its form, and an older release on the same store encodes such a page in full. File mode does not change.

The closest existing part is the order that puts new saves first. The gap is that a page's rows are served only when all of them exist.
