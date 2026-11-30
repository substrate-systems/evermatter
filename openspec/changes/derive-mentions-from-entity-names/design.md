## Context

The graph derives every row of a page from the page's bytes and a few inputs (`epistemic_graph.page_graph_rows`). The resolver is the input that maps a link's name to a page. A link to a page that does not exist yet is recorded in `graph_dependencies` under its lookup keys, and `dependent_paths` re-derives those pages when a page with that key appears, is renamed or is removed. In store mode a governed write commits the page's bytes and one derivation intent per path; the graph rows then derive in the derivation drain on the single store thread (`vault_store/derivation.py`), in transactions of their own, before any other store work. Dependent pages re-derive there too (`make-vault-store-canonical` task 2.3).

This change introduces the shared `name_mentions` matcher. It finds the exact titles and aliases of Entities in prose and skips code, links, images, HTML, headings, block IDs and URLs. It takes the longest match. An ambiguous longest match yields no mention, and no shorter match replaces it. A one-word name must match the written case of the title or alias after NFC normalisation.

Architecture evidence: the "Context is wrong, bloated, stale, or missing" row of the agentic engineering routing table (Effective context engineering). A connection that exists in the store lets recall and graph context reach a note from the Entity it names, at no cost to the agent's context until a reader follows it.

## Goals / Non-Goals

Goals:

- Every exact, unambiguous, unlinked name of an active Entity, in the authored prose of a graph page, yields one labelled connection, in both modes (D7 lists the exclusions).
- The connection follows the Entity's names as they change, without a whole-vault pass.
- In store mode the connection derives in the same drain batch as the page's other graph rows, so it is never behind them.

Non-goals:

- No page text or write receipt changes.
- No fuzzy matching, stemming, inflection or translation.
- No per-occurrence rejection in this change. Task 3.1 measures precision, and a low result returns the change to design.

## Decisions

### D1. The edge

For each graph page, the derivation finds the page's Entity names with `name_mentions` and derives one edge per Entity:

- Relation `mentions`, origin `name_mention`. The source is the unit whose lines hold the first mention, or the page's file node when no unit holds it. The target is the Entity's file node.
- Metadata: the name as written, the number of mentions in that source and the first line.
- No edge to the page's own Entity, to an Entity the page already links anywhere, or for a name that two or more active Entities answer to.
- No edge from the text that a model extracted into a companion page, from a table header row, or to an Entity whose page sets `name_mentions: skip` (D7).
- A wikilink in the body or the frontmatter links every page that it can resolve to for some reader: each match of each resolution step, and each page that left its path or file name. A link that is ambiguous for the owner because a withheld page shares the Entity's file name still links the Entity, so the stored rows do not depend on which pages a reader may see.

`name_mention` joins the closed origin set in `relation_registry` and the `mentions` entry of the core pack. It is the one member of `relation_registry.DERIVED_ORIGINS`, the set that every edge reader excludes when it means written links. This change taught these readers to exclude it: find ranking, find's graph hits and referent corroboration (through `neighbors_for`), the dreamer's link families, the sensed model's page neighbours, and the census's authored and plain-link shares. A reader that re-resolves links in its own view carries the stored derived rows unchanged. The relation is the registry's existing `mentions`, so no relation key is added to code (C4).

### D2. The name index is an input, not a read

`page_graph_rows` takes the vault's Entity name index as an input. It holds the active titles and aliases of the Entities that do not set `name_mentions: skip` (D7), by identity key, and marks ambiguous keys. A pass builds it once, as it builds the resolver. File mode and store mode derive equal rows for the same inputs. In store mode the drain uses the resident corpus after `advance_corpus_for_store_commit` when it proves the drain's canonical revision. Otherwise the drain reads Entity frontmatter from its own transaction.

The index is vault-wide, never per reader. Graph rows do not depend on who reads them. A restricted reader sees a `name_mention` edge only when the existing two-ended edge admission admits both ends.

### D3. The edge follows the Entity's names

1. Each `name_mention` edge records a dependency under the identity key of the name. An Entity create, rename, alias edit, retirement or removal revisits pages with matching dependencies. The lexical index also supplies candidates for newly eligible matches. An existing dependency on a name does not cover pages that use an unmatched spelling, including case changes in a one-word name. Re-run the exact matcher on each candidate.
2. Each changed name key starts a name walk, stored in the `graph_name_mention_pass` table: an owner object of the vault store, and a table of the graph sidecar in file mode. A walk first revisits the pages that recorded the name, then the lexical candidates. That first phase keeps its own cursor, not a `graph_dependency_pass` row: such a row belongs to one page revision, a newer edit supersedes it, and the page's receipt waits on it, while a walk belongs to a name key, survives an edit that keeps the name, and no read waits on it. A candidate re-derives only when the walk's old or new spellings take words in its prose, so a lowercase use of a one-word name costs one read and no re-derivation.
3. The Entity's own batch runs the first step of its walks: at most 20 lookups, 20 re-derived pages and 100 candidate checks. Each walk in a step takes at most an even share of the pages and checks left for the walks still owed a turn, and what it leaves passes to the walks after it, so a long walk holds back no other walk. Readers do not wait for walks. While a walk runs for one of an Entity's current names, or for a name that the Entity's own change started, the Entity's inbound read reports its mention list as `pending` and serves the mentions that exist. A restricted reader hears the state of a walk only when an Entity it may see started or restarted it.
   - In store mode the Entity's receipt completes after the first step. The store thread runs the remaining steps after every due intent, one step per stretch, and status reports the walks as `name_changes_pending` and `name_changes_failed`. A step of several walks that fails charges none of them: each of its walks then steps alone, on the same drain or the next, as the intents of a failed batch derive one by one. Only a walk whose own step fails is charged, so no walk is charged for a page it did not reach. That walk stops at the failing page. It retries alone with backoff, also after a store start, and after three failed attempts status reports it under `name_changes_failed`. The pages after that page in the same walk wait; other walks keep running. A step that succeeds, or a restart, returns the walk to the shared steps. A page that fails inside the Entity's own first step fails the Entity's intent once. Its retry leaves the first step to the store thread, so the Entity's own rows land, and the walk is charged only when its own step meets the failing page. Once a walk has failed on a page, the read reports `incomplete` instead of `pending`, until a step that succeeds takes the walk past the page that failed, so a walk that keeps failing never reads as ordinary progress. The walk marks the failure where the failed step would have ended, at or past the failing page. A step that would have ended the walk, or a position in another order than the mark (a scan position against an index mark, or the reverse), keeps the failure until the walk ends.
   - In file mode a write's graph refresh lands the Entity's own rows and starts its walks without a read barrier, so the graph stays available. The Entity's receipt stays queued while walks remain, and the graph drain runs one step each time it repairs the Entity. File mode records no walk failures. A page that keeps failing holds its drain batch: the batch rolls back, its receipts stay queued, and the read keeps reporting `pending`, as a page that a topology change must re-derive already does. This is old debt of file-mode drains, and the store is the source of truth.
4. A later write restarts only the keys whose names it changes, and every other walk keeps its progress. A restarted key keeps the spellings, the Entities, the failed attempts and the failure mark of its earlier walk, whichever Entity started that walk, and it runs at once. A walk therefore names every Entity that started or restarted it, so a withheld Entity that restarts a visible Entity's walk changes nothing that a restricted reader of the visible Entity hears. Walks without a lexical index share one scan, and each scanned page is checked against every name behind the scan. A name change never moves the store's owner pass cursor. While that pass is pending, walks run as usual and scan when the lexical index is not current, and the pass re-derives the pages it has not reached with the current names.

### D4. Readers label and count it

Edge reads, inbound links, recall connections and graph context carry the origin, so an agent and a person can tell a derived mention from a link. Find hits never carry a derived edge, because find reads only written edges (D1). Traversal ranks the edge by the traversal profiles' position for the `mention` family. Recall connections rank it last, by the `associative` behaviour of `mentions`, and activation's `recall` traversal profile leaves out the `mention` family. An Entity's mention fan-in grows with the vault. A recall connections read that serves n connections per seed therefore takes, per seed and direction, the first 4n + 1 derived edges in neighbour order whose other end the reader may see: 4n to serve from, and one more that shows the bound was passed. It seeks past the other edges a page of rows at a time. The caller's own admission turns a withheld end away first, and a store-mode read decides the rest of a page in one batch. The seek stops only at the request's read budget, and a seek that stops there serves the mentions admitted so far. Only a task-links read for an unrestricted caller then marks the seed truncated, and its task lead carries `links_truncated: true`. A restricted read carries no mark, because a mark would disclose how many withheld mentions exist, so it serves fewer mentions than the reader may see. The connections read decides that on the caller's release level, not on its reader filter, because a bound store filters the owner's reads too: it asks the graph read for marks only for a caller from whom nothing is withheld. The inbound seek reads the `idx_graph_name_mentions` partial index, which the statement names with `INDEXED BY` when the read's schema holds it; the outbound seek reads the seed page's own rows through an index on the source path. A store that an older build set up gains that index in its owner pass, and until then the inbound seek runs unpinned: slower, never failed. A task lead past that bound carries `links_truncated: true`, so its `links_omitted` reads as a floor. The census counts `name_mention` edges on their own, outside the authored and plain-link shares. The `orphan_entity` audit keeps counting authored inbound links: wikilinks in a page's body and frontmatter, which include the links that authored relations write. It reports Entities that are only mentioned as their own count, so a missing link stays visible. The audit counts a link by the Entity's basename too, and it ignores links inside code spans.

### D5. Cost

The name scan walks registered name prefixes and stops at the first missing continuation. The name index builds once per pass or commit. Deriving a page reads only that page and the name index; a walk step also reads the candidate pages that it checks, within its bound. The lexical catalogue indexes the matcher's normalized words from the same body as the graph. A changed name seeks candidate pages by those words, then checks each page with the exact matcher. The catalogue's normal page records supply a bounded scan when the text index is unavailable, and one scan serves every walk. A step makes at most 20 lookups, checks at most 100 candidate pages and re-derives at most 20 pages. The store thread yields after each step. The name index is cached per Entity name generation, which every commit at an Entity path and every overlay change renews, whether or not the walk table exists yet. Task 2.2 measures this cost against the budgets that task names, at the store load target.

### D6. Stored edges, not a read-time scan

A reader could instead find unlinked names when it reads, as an unlinked-mentions panel does. That serves one page's own view, but four consumers need stored edges. Multi-hop graph context follows mentions from pages it has not read. An Entity's inbound read pages a hub's mentions through a partial index on the Entity and the source path, so an owner's page costs about its size. The census counts mentions across the vault. File mode and store mode must agree row for row. A read-time scan would read every candidate page on each request, and it would leave the census and the parity check nothing to count.

### D7. Three exclusions for one-word matches

A one-word name goes wrong in two ways. Text that a model extracted from an image or a recording gives no context, so a short alias, a one-letter name or an interface label matches a screen fragment. A common word that titles an Entity matches that word in a table's header row, where it names a column: a Concept titled "Surface" matches a column headed "Surface". Each rule below reads structure that a page or the Markdown parser declares, never a word list.

- Machine-extracted text. A companion page whose `media_type` is a kind that a model reads (`media_engines.MODEL_ENGINES`: image, audio and video) derives no mention from the text that the model extracted. `preserve.machine_text_span` finds that text with the sidecar's own boundaries, the same `_extraction_end` that every extraction edit uses. The caption under `## Description` and the owner's notes behind the preserved-notes sentinel still derive. A legacy page whose `## Preserved notes` title follows non-empty extracted text has no sentinel, so nothing proves who wrote what follows, and the whole page derives nothing. `name_mentions.page_prose_regions` applies the span. The graph rows, the lexical candidate terms and a name walk's check all read their text through it, so file mode and store mode agree. Document kinds (pdf, docx, xlsx, pptx, email), including a scanned PDF that OCR reads, still derive. The residual risk is a name that matches a fragment of OCR text on such a page.
- Table header rows. A table's header row derives no mention. `markdown_regions.table_header_spans` finds each row with the Markdown parser's table rule, and `markup_regions` adds it to the prose that the matcher skips, as it adds headings. A pipe in prose or in code makes no table. A cell in the table body is data and still derives, as does a sentence next to the table.
- A per-Entity switch. An Entity page can set the closed frontmatter field `name_mentions` to `skip`. `derive` is the default, and any other value derives. `name_mentions.index_frontmatter` reads the field, so a skipped Entity leaves the name index as a retired Entity does. Its names change, so the name walks of both modes drop its derived edges, and setting the field back restores them. `entity_types.NAME_MENTIONS_FIELD` and `NAME_MENTIONS_SKIP` hold the name and the value, and a facet cannot redeclare the field. The value is `skip`, not `off`, because YAML 1.1 reads a bare `off` as false.

Concepts derive by default. A Concept titled with an ordinary word can still match ordinary prose, and the owner, or an agent that the owner asks, sets `name_mentions: skip` on that Entity.

Alternatives set aside:

- A type-level default, such as `skip` for concepts. It removes every correct match of a properly named concept along with the wrong ones, and a vault overlay stays inert in file mode until the next rebuild.
- Corpus statistics, such as how often a name occurs. They end page-local derivation and the parity of file mode and store mode.
- A minimum name length. It drops one-letter product names that are right.
- A stop-list of words. It is a word list in code (C6).

Task 3.1 round 2 measures the result on fresh seeds.

## Risks / Trade-offs

- An Entity whose name is also an everyday word gets edges from unrelated uses, outside a table header row, until the owner sets `name_mentions: skip` on it (D7). The edge is labelled, recall connections rank it last by its `associative` behaviour, activation's `recall` profile leaves it out, and find ignores it. Task 3.1 measures precision before release.
- The ambiguity rule is vault-wide. A restricted reader who sees one Entity, and a page that names it without an edge, can infer that another Entity shares the name. Link resolution already resolves names vault-wide, so this adds no new class of inference.
- A restricted connections read that runs out of its read budget serves fewer mentions with no mark. From a visible mention that the inbound read shows and the connections read leaves out, the reader may infer a lower bound on the withheld mentions that sort before it. A mark would disclose the withheld fan-in itself.
- The matcher cuts at most four punctuation characters from each edge of a word, or leaves at most four. A registered spelling that keeps more than four edge punctuation characters inside more than four characters of decoration is not found. This loses a connection and never adds a wrong one, and it keeps the work per word constant.
- A hub Entity named in thousands of pages gains thousands of edges. The hub case is part of the load target and of task 2.2.
- In file mode an overlay change does not renew the Entity names. The graph keeps each Entity's stored spellings until that Entity's page re-derives or the graph rebuilds, so file mode can trail store mode in that window. Store mode renews the names with the overlay change and its owner pass.

## Proof

- One workflow test through the MCP door: a note names an Entity without a link, and the Entity's inbound links and graph context show the note with origin `name_mention`. Creating an Entity after a note names it adds the edge. Adding an alias that makes the name ambiguous removes it. Moving the Entity's page to a new path keeps it.
- Store mode's rows equal a file-mode rebuild of the same bytes, including after an Entity title change.
- A restricted reader sees an edge only when both ends are admitted.
- An image companion page names one Entity in its extracted text, a second in its caption and a third in the owner's notes behind the sentinel, and an authored note names the first: the note, the caption and the notes get edges, the extracted text gets none, and a name walk offers the companion no key for the first. A legacy page with no ownership boundary derives nothing. A document page still derives from its extracted text.
- An Entity's title in a table's header row derives no edge, and the same word in a sentence beside the table does.
- Setting `name_mentions: skip` on an Entity page removes its derived edges, and setting it back restores them, in file mode and in store mode.
- Task 2.2 for cost, task 3.1 for precision.
