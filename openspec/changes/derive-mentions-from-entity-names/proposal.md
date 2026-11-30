## Why

A note can name an existing Entity in plain text. The graph, recall and the Entity's inbound links currently derive these connections from links in the saved page. Deriving the connection with the page's other graph rows lets readers find the note and preserves the authored text.

## What Changes

- The graph derives one `mentions` edge, with the new origin `name_mention`, from a page or unit to each active Entity whose exact title or alias the page names in prose without linking it. It uses the longest match. An ambiguous longest match yields no mention, and no shorter match replaces it. It excludes the page's own Entity and any Entity the page already links.
- Text that a model extracted from an image, audio or video companion page derives no name mention. The caption, and notes the owner keeps behind the page's preserved-notes marker, still derive. A table's header row derives none either.
- An Entity page can set the frontmatter field `name_mentions: skip` to keep its names out of derivation. The default derives.
- The edge is a derived graph row like every other one. It derives from the page's bytes and the vault's Entity names, so file mode and store mode derive equal rows. In store mode it derives in the same derivation drain batch as the page's other graph rows, from the intent that the page's write commits.
- The edge follows the Entity's names. A renamed Entity, an added or removed alias, a new Entity and a retired one re-derive the pages that name them. Each changed name starts a name walk, kept in its own durable table beside the derivation queue. The walk revisits the pages that recorded the name, then the pages that the lexical rows offer as candidates. The Entity's own derivation runs the first bounded step, and its receipt then completes; the remaining steps run later, and in store mode status reports them as `name_changes_pending` and `name_changes_failed`.
- Name dependents may lag their Entity's receipt, and link dependents do not. A name change can reach every page that uses the words, while a link change reaches a bounded set that an index names.
- Readers that mean written links exclude the derived origin. Find ranking, find's graph hits and referent corroboration ignore the edge. Edge reads, inbound links, recall connections and graph context return it with its origin. The census and the audit report it on its own. While a walk for one of an Entity's names runs, the Entity's inbound read reports its mention list as pending. In store mode, once that walk has failed on a page, the read reports the list as incomplete.
- The `mentions` relation in the core pack gains the `name_mention` origin. Nothing changes in any page's text.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-graph`: derived `mentions` edges for unlinked Entity names, how they follow Entity names, how readers label, count and exclude them, and their cost bound.

## Impact

- Code: the shared `name_mentions` matcher, the Markdown table rule in `markdown_regions`, the sidecar's extracted-text boundary in `preserve`, the `name_mentions` field name in `entity_types`, `relation_registry` and the core relations pack, `epistemic_graph.page_graph_rows` and its callers, dependent re-derivation in both modes, the census and audit, and edge readers.
- Data: one graph edge per page and named Entity. The lexical catalogue gains candidate terms, and pending name changes live in the name walk table. Page bytes stay unchanged.
- Upgrade: the graph sidecar schema, the lexical schema and the store owner schema each move to a new version. Every install therefore rebuilds the whole graph and the lexical catalogue, and store mode runs its owner pass. No released build derived name mentions, so that first rebuild already derives under these exclusions and no migration drops an edge. Later, an edit of an Entity's `name_mentions` changes its names, and the name walks of both modes renew its edges. Until those finish, mention lists are incomplete. Status reports the pending work, and an Entity's inbound read reports its own pending walks.
- Uses the derivation drain and its dependent re-derivation from `make-vault-store-canonical` task 2.3. The store owner reviews the store-mode part before merge.
