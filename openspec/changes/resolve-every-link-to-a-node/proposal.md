# Let existing links reach recall, and measure link health

## Why

Recall should follow connections, not guess from keywords. Published work on agent memory found that answer quality rose with the number of links between memory pages, and that linked pages plus search beat search alone on questions that need several documents. A common failure has one mechanism: the facts are in the vault, but recall does not connect them.

Two causes sit in code that exists today:

- **A Records `link` value can be reported as missing when it is not.** `_LinkProjector` first borrows the published search corpus. When it cannot, for example while the index warms, it walks the vault and stops after a fixed number of files. On a larger vault most pages never enter its index, so an exact page title or vault path is stored as written with "`LINK_UNRESOLVED` … names no page you can read". A test reproduces both forms.
- **Recall drops the links it has.** A served lead lists at most five links, and a link to a Records collection ranks with generic links in the last tier.

Nothing in the product reports links per page, the broken rate or orphan pages, so these gaps cannot be seen to grow or shrink.

## What Changes

This change is the first stage of a programme that makes the knowledge base densely interlinked (design, "Programme"). It changes no note text.

- **A link-health census.** `evermatter relations census` gains a `links` section, computed from the graph sidecar: link pairs by state, links per page, orphan and isolated rates, entity pages with an inbound link, forward references grouped by target, collection manifests with inbound links and the number of duplicate-fact candidates. Page classes come from registry attributes. A count it cannot compute is reported as unknown.
- **Records links resolve on large vaults.** A path-shaped value resolves by the path and the page's own identity, with no vault index. A bare title still needs the search corpus or a walk of the whole vault; when neither can answer, the value is stored as written. A value that cannot be checked now says so instead of claiming that it names no page. This fixes new writes; values stored as written earlier stay until a later repair stage.
- **Recall serves the links it has.** A lead's link to a collection ranks above generic links, so the link cap does not drop it behind them; the records lane's own change will take these links as a route. Each part ships only when its measured gate passes. Serving the notes that link a turn's entity did not pass its gate, so this change does not ship it.
- **A reach benchmark.** `benchmarks/recall_parity` gains a key-scored reach measurement: for each keyed case, whether one recall call serves the case's decisive pages, and whether search finds them.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-graph`: the link-health census and the Records link resolution rules.
- `recall-read-path`: collection links in served leads.

## Impact

- Code: `__main__.py` and `doctor.py` (the census command and check), `record_governance.py`, `collection_store/link_values.py` and `reference_index.py`, `working_set.py`, `working_set_index.py`, `context_catalogue.py`, `relation_registry.py`, `relation_census.py`, `duplicate_facts.py` and a new `link_health.py`, `benchmarks/recall_parity/`.
- Stored data: none rewritten.
- Tool surface: no new tool or argument. The relation census report gains a `links` section, the text of the Records link warning changes, and recall orders a lead's links differently.
- Related changes: `link-records-and-plans-to-pages` (its citation index stays the row reader); `add-graph-traversal-queries` (its multi-hop recall part belongs to the programme's walk stage); `resolve-relation-fragment-targets` (`[[Target#Unit]]` targets resolve as today); `measure-real-note-connectivity` (the census covers its measurement; its relation-review work stays there).
- Load: the product load target is 20,000 pages, about 100,000 units and 120,000 edges with a 10,000-link hub (`make-vault-store-canonical`). The design sets the budgets this change keeps.
