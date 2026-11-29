## Why

A note can name an existing Entity in plain text. The graph, recall and the Entity's inbound links currently derive these connections from links in the saved page. Deriving the connection with the page's other graph rows lets readers find the note and preserves the authored text.

## What Changes

- The graph derives one `mentions` edge, with the new origin `name_mention`, from a page or unit to each active Entity whose exact title or alias the page names in prose without linking it. It uses the longest unambiguous identity match and excludes the page's own Entity and any Entity it already links.
- The edge is a derived graph row like every other one. It derives from the page's bytes and the vault's Entity names, so file mode and store mode derive equal rows. In store mode it derives in the same derivation drain batch as the page's other graph rows, from the intent that the page's write commits.
- The edge follows the Entity's names. A renamed Entity, an added or removed alias, a new Entity and a retired one re-derive the pages that name them. A name that no page was recorded under before is found through the lexical rows. A small number of those pages re-derive at once, and the rest are queued as ordinary derivation work and reported as pending.
- Every reader labels the edge with its origin. It never counts as an authored link: the census and the audit report it on its own.
- The `mentions` relation in the core pack gains the `name_mention` origin. Nothing changes in any page's text.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-graph`: derived `mentions` edges for unlinked Entity names, how they follow Entity names, how readers label and count them, and their cost bound.

## Impact

- Code: the shared `name_mentions` matcher, `relation_registry` and the core relations pack, `epistemic_graph.page_graph_rows` and its callers, dependent re-derivation in both modes, the census and audit, and edge readers.
- Data: one graph edge per page and named Entity. The lexical catalogue gains candidate terms, and pending name changes use the existing derivation receipts. Page bytes stay unchanged.
- Uses the derivation drain and its dependent re-derivation from `make-vault-store-canonical` task 2.3. The store owner reviews the store-mode part before merge. The save-time offer has its own release decision.
